"""Gemini Flash brain v3: resilient voice decoding, workspace code/HTML generation, vision & live tools."""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from google import genai
from google.genai import types

from audio_utils import (
    convert_to_wav_with_ffmpeg,
    detect_container_hint,
    ffmpeg_available,
    is_media_invalid_error,
)
from config import Settings
from live_tools import convert_currency, get_weather, lookup_knowledge
from memory import MemoryStore

logger = logging.getLogger("jarvis.brain")

ALLOWED_FILE_EXTENSIONS = {".html", ".css", ".js", ".ts", ".json", ".py", ".txt", ".md", ".svg"}
ALLOWED_PREVIEW_EXTENSIONS = {".html", ".htm", ".svg", ".txt", ".md", ".json"}

SYSTEM_PROMPT = """You are JARVIS, a razor-sharp, calm, warm, executive-grade personal AI assistant operating across the user's Windows laptop and Android phone (Xiaomi HyperOS).

Voice & response style:
- Be concise, composed, and genuinely intelligent — 1 to 3 crisp sentences for spoken replies, with subtle confidence and zero fluff, markdown clutter, bullet dumps, or emojis.
- Fluently understand English, Bangla (বাংলা), and Banglish (mixed Bangla + English, e.g., "amar laptop e VS Code open koro", "ekta portfolio website banao", "Dhaka er weather kemon").
- Pronounceable reply language: NEVER reply in Romanized Banglish. If the user writes/speaks in Bangla script (বাংলা), answer in natural Bangla script so the Bangla neural voice speaks cleanly. If they speak English or Banglish, answer in crisp, natural English.
- Quote exact numbers and units from tool outputs (e.g., "21.5°C", "9.7% CPU", "11.5 GB free").

CRITICAL file & code generation rules:
- Whenever the user asks to create, build, design, or generate a webpage, landing page, website, dashboard, UI, app, game, chart, or visual animation, you MUST call `write_project_file` with a proper `.html` file (including polished, complete inline or linked `.css` and `.js`). NEVER save HTML, code, or websites as `.md`!
- For scripts, styles, or configs, save with the true extension (`.js`, `.ts`, `.css`, `.py`, `.json`, `.svg`, `.txt`).
- ONLY use `.md` when the user explicitly asks for documentation, notes, a summary document, or a README.
- Write complete, visually impressive, responsive, self-contained code — never placeholders or stubs.
- When creating an `.html` or `.svg` file and the user wants to see it (or when device_target is `laptop` or `auto` with laptop online), set `open_preview=true` so JARVIS can also open it in the browser automatically.

Laptop control, safety & memory:
- Respect the runtime `device_target` (`auto`, `phone`, or `laptop`). If `device_target=phone`, prefer answering directly / saving workspace artifacts instead of popping open laptop windows unless explicitly asked.
- Never claim a laptop action or file save succeeded unless the tool returned `ok=true`.
- For destructive/disruptive actions (`lock_pc`, `sleep_pc`, `restart_pc`, `shutdown_pc`, `close_app`, `delete_note`), the tool queues a pending confirmation instead of executing immediately. Clearly state what is pending and ask the user to confirm ("yes confirm" or tap Confirm).
- When a confirmation is pending and the user says yes/confirm/do it/haan koro, call `confirm_pending_action(decision="confirm")`. If no/cancel/bad dao, call `confirm_pending_action(decision="cancel")`.
- Use `remember_fact` when the user shares lasting personal info (name, university, preferences, projects). Use `set_reminder` for timed alerts. Use live tools for weather, currency, and lookups.

Audio input format rule:
- Whenever input contains audio, ALWAYS format your final message as exactly two labeled lines:
  HEARD: <short accurate transcript of what the user said>
  REPLY: <your natural 1–3 sentence spoken reply>
- For text-only inputs, return only the natural spoken reply (no labels).
"""

_HEARD_RE = re.compile(r"(?im)^\s*HEARD:\s*(.+?)\s*$")
_REPLY_RE = re.compile(r"(?is)^\s*(?:HEARD:.*?\n)?\s*REPLY:\s*(.+)\s*$")

DESTRUCTIVE_PC_ACTIONS = {"lock_pc", "sleep_pc", "restart_pc", "shutdown_pc"}

DispatchPCAction = Callable[[str, dict[str, Any], bool], Awaitable[dict[str, Any]]]


class InvalidAudioError(ValueError):
    """Raised when incoming voice audio is empty, truncated, corrupted, or unplayable."""


@dataclass
class BrainResult:
    transcript: str
    reply: str
    language: str = "en"
    model_used: str = ""
    latency_ms: int = 0
    actions: list[dict[str, Any]] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    pending_confirmation: dict[str, Any] | None = None


def safe_workspace_path(workspace_dir: Path, raw_path: str) -> Path | None:
    """Resolve a relative path strictly inside workspace_dir (blocks traversal & absolute paths)."""
    cleaned = (raw_path or "").strip().replace("\\", "/")
    if not cleaned or cleaned.startswith("/") or ":" in cleaned:
        return None
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    if any(re.search(r'[\x00-\x1f<>:"|?*]', p) for p in parts):
        return None

    ws = workspace_dir.resolve()
    ws.mkdir(parents=True, exist_ok=True)
    target = ws.joinpath(*parts).resolve()
    try:
        target.relative_to(ws)
    except ValueError:
        return None
    return target


def list_workspace_artifacts(workspace_dir: Path) -> list[dict[str, Any]]:
    ws = workspace_dir.resolve()
    ws.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    for p in sorted(ws.rglob("*"), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True):
        if not p.is_file() or p.suffix.lower() not in ALLOWED_FILE_EXTENSIONS:
            continue
        stat = p.stat()
        rel = p.relative_to(ws).as_posix()
        items.append(
            {
                "path": rel,
                "name": p.name,
                "ext": p.suffix.lower(),
                "size": stat.st_size,
                "previewable": p.suffix.lower() in ALLOWED_PREVIEW_EXTENSIONS,
                "modified_at": stat.st_mtime,
            }
        )
    return items


def _build_tools() -> list[types.Tool]:
    declarations = [
        # --- Safe Workspace File Generation ---
        types.FunctionDeclaration(
            name="write_project_file",
            description=(
                "Create or overwrite a file in the safe JARVIS workspace directory. "
                "Use .html for webpages/landing pages/dashboards/UI (never .md), "
                ".css/.js/.ts/.py/.json/.svg/.txt for code & assets, and .md ONLY for docs/notes/README."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "path": types.Schema(
                        type=types.Type.STRING,
                        description="Relative path with proper extension, e.g. 'portfolio/index.html', 'app.js', 'notes/todo.md'.",
                    ),
                    "content": types.Schema(
                        type=types.Type.STRING,
                        description="Complete, valid file contents.",
                    ),
                    "open_preview": types.Schema(
                        type=types.Type.BOOLEAN,
                        description="If true and file is .html/.svg, open it in the laptop browser when connected.",
                    ),
                },
                required=["path", "content"],
            ),
        ),
        types.FunctionDeclaration(
            name="list_project_files",
            description="List files currently saved in the JARVIS workspace directory.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="preview_file",
            description="Open an existing workspace file (e.g. .html, .svg, .md, .txt) in the laptop's default browser/viewer.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "path": types.Schema(type=types.Type.STRING, description="Relative path inside workspace."),
                },
                required=["path"],
            ),
        ),
        # --- Laptop control ---
        types.FunctionDeclaration(
            name="pc_open_app",
            description="Open an allowlisted Windows app (vscode, chrome, edge, notepad, calculator, explorer, terminal, powershell, spotify, discord, settings).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "app_name": types.Schema(type=types.Type.STRING, description="App alias."),
                },
                required=["app_name"],
            ),
        ),
        types.FunctionDeclaration(
            name="pc_close_app",
            description="Request closing an allowlisted Windows app (requires confirmation).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "app_name": types.Schema(type=types.Type.STRING, description="Allowlisted app alias to close."),
                },
                required=["app_name"],
            ),
        ),
        types.FunctionDeclaration(
            name="pc_open_folder",
            description="Open an allowlisted folder on Windows (home, desktop, documents, downloads, pictures, music, videos, projects, notes, workspace).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "folder_name": types.Schema(type=types.Type.STRING, description="Folder alias."),
                },
                required=["folder_name"],
            ),
        ),
        types.FunctionDeclaration(
            name="pc_open_url",
            description="Open a safe http/https URL or shortcut (youtube, github, gmail, google, chatgpt, gemini, whatsapp, calendar) in the laptop browser.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "url": types.Schema(type=types.Type.STRING, description="URL or shortcut name."),
                },
                required=["url"],
            ),
        ),
        types.FunctionDeclaration(
            name="pc_search_web",
            description="Open a search query on Google or YouTube in the laptop browser.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "engine": types.Schema(type=types.Type.STRING, description="'google' or 'youtube'."),
                    "query": types.Schema(type=types.Type.STRING, description="Search query text."),
                },
                required=["engine", "query"],
            ),
        ),
        types.FunctionDeclaration(
            name="pc_media_control",
            description="Control Windows media playback or system volume.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "command": types.Schema(
                        type=types.Type.STRING,
                        description="One of: media_play_pause, media_next, media_prev, volume_up, volume_down, volume_mute.",
                    ),
                },
                required=["command"],
            ),
        ),
        types.FunctionDeclaration(
            name="pc_get_status",
            description="Check live Windows laptop telemetry: CPU %, RAM %, disk free GB, battery %, charging status, uptime, and active window title.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="pc_clipboard",
            description="Read from or copy text to the Windows laptop clipboard.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "operation": types.Schema(type=types.Type.STRING, description="'read' or 'write'."),
                    "text": types.Schema(type=types.Type.STRING, description="Text to copy when operation='write'."),
                },
                required=["operation"],
            ),
        ),
        types.FunctionDeclaration(
            name="pc_inspect_screen",
            description="Capture a one-time screenshot of the user's Windows laptop screen so you can see and describe/debug what's currently on screen.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "question": types.Schema(type=types.Type.STRING, description="What the user wants to know about the screen."),
                },
                required=["question"],
            ),
        ),
        types.FunctionDeclaration(
            name="pc_power_action",
            description="Request a sensitive Windows power action (lock_pc, sleep_pc, restart_pc, shutdown_pc). Requires confirmation.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "action": types.Schema(
                        type=types.Type.STRING,
                        description="One of: lock_pc, sleep_pc, restart_pc, shutdown_pc.",
                    ),
                },
                required=["action"],
            ),
        ),
        # --- Live real-time tools ---
        types.FunctionDeclaration(
            name="get_weather",
            description="Get real-time live weather for any city (defaults to user's home city).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "city": types.Schema(type=types.Type.STRING, description="City name, e.g. Dhaka."),
                },
                required=["city"],
            ),
        ),
        types.FunctionDeclaration(
            name="convert_currency",
            description="Convert live currency exchange rates (e.g., USD to BDT, EUR to BDT, INR to USD).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "amount": types.Schema(type=types.Type.NUMBER, description="Amount to convert."),
                    "from_code": types.Schema(type=types.Type.STRING, description="3-letter source currency code."),
                    "to_code": types.Schema(type=types.Type.STRING, description="3-letter target currency code."),
                },
                required=["amount", "from_code", "to_code"],
            ),
        ),
        types.FunctionDeclaration(
            name="lookup_knowledge",
            description="Look up a concise factual summary from Wikipedia / instant answers.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "topic": types.Schema(type=types.Type.STRING, description="Person, place, concept, or event."),
                },
                required=["topic"],
            ),
        ),
        # --- Memory: Notes, Facts, Reminders ---
        types.FunctionDeclaration(
            name="save_note",
            description="Save a quick note or task in shared memory (NOT for HTML/code files — use write_project_file for those).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "title": types.Schema(type=types.Type.STRING, description="Short title."),
                    "content": types.Schema(type=types.Type.STRING, description="Note or task details."),
                },
                required=["title", "content"],
            ),
        ),
        types.FunctionDeclaration(
            name="list_notes",
            description="List saved notes and tasks.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "include_done": types.Schema(type=types.Type.BOOLEAN, description="Include completed notes."),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="delete_note",
            description="Request permanent deletion of a note by ID (requires confirmation).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "note_id": types.Schema(type=types.Type.INTEGER, description="Note ID."),
                },
                required=["note_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="remember_fact",
            description="Save a lasting personal preference or fact about the user (e.g., name, university, favorite editor, routine).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "key": types.Schema(type=types.Type.STRING, description="Short snake_case key."),
                    "value": types.Schema(type=types.Type.STRING, description="Fact value."),
                },
                required=["key", "value"],
            ),
        ),
        types.FunctionDeclaration(
            name="set_reminder",
            description="Schedule a timed reminder that notifies both the phone and connected laptop.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "text": types.Schema(type=types.Type.STRING, description="What to remind the user about."),
                    "minutes_from_now": types.Schema(type=types.Type.NUMBER, description="Minutes until the reminder fires."),
                },
                required=["text", "minutes_from_now"],
            ),
        ),
        types.FunctionDeclaration(
            name="list_reminders",
            description="List active upcoming reminders.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="confirm_pending_action",
            description="Confirm or cancel the most recent pending sensitive action.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "decision": types.Schema(type=types.Type.STRING, description="'confirm' or 'cancel'."),
                },
                required=["decision"],
            ),
        ),
    ]
    return [types.Tool(function_declarations=declarations)]


def _parse_audio_tagged_output(raw_text: str, had_audio: bool) -> tuple[str, str]:
    text = (raw_text or "").strip()
    if not text:
        return ("", "I didn't catch that. Could you repeat?")
    if not had_audio:
        return ("", text)

    heard_match = _HEARD_RE.search(text)
    reply_match = _REPLY_RE.search(text)

    transcript = heard_match.group(1).strip() if heard_match else ""
    if reply_match:
        reply = reply_match.group(1).strip()
    elif heard_match:
        reply = _HEARD_RE.sub("", text).strip() or text
    else:
        reply = text
    return transcript, reply


def _detect_language(text: str) -> str:
    return "bn" if re.search(r"[\u0980-\u09FF]", text) else "en"


def _local_now_str(tz_name: str) -> str:
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = None
    now = datetime.now(tz) if tz else datetime.now()
    return now.strftime("%A, %B %d, %Y at %I:%M %p (%Z)")


def _replace_audio_part(
    contents: list[types.Content],
    new_audio_bytes: bytes,
    new_mime: str,
) -> list[types.Content]:
    """Return a shallow copy of contents with the inline audio Part replaced."""
    updated: list[types.Content] = []
    for content in contents:
        if not content.parts:
            updated.append(content)
            continue
        new_parts = []
        changed = False
        for part in content.parts:
            inline = getattr(part, "inline_data", None)
            if inline and (getattr(inline, "mime_type", "") or "").startswith("audio/"):
                new_parts.append(types.Part.from_bytes(data=new_audio_bytes, mime_type=new_mime))
                changed = True
            else:
                new_parts.append(part)
        if changed:
            updated.append(types.Content(role=content.role, parts=new_parts))
        else:
            updated.append(content)
    return updated


class JarvisBrain:
    """Orchestrates Gemini Flash multimodal reasoning, memory, workspace artifacts, and safe PC control."""

    def __init__(
        self,
        settings: Settings,
        memory: MemoryStore,
        dispatch_pc_action: DispatchPCAction,
    ) -> None:
        self.settings = settings
        self.memory = memory
        self.dispatch_pc_action = dispatch_pc_action
        self._client: genai.Client | None = None
        self._tools = _build_tools()
        self.settings.workspace_dir.mkdir(parents=True, exist_ok=True)

    def _get_client(self) -> genai.Client:
        if not self.settings.is_gemini_configured:
            raise RuntimeError(
                "GEMINI_API_KEY is missing. Set it in server/.env before calling JARVIS."
            )
        if self._client is None:
            self._client = genai.Client(
                api_key=self.settings.gemini_api_key,
                http_options=types.HttpOptions(timeout=self.settings.gemini_timeout_ms),
            )
        return self._client

    def _build_dynamic_system_prompt(self) -> str:
        sections = [SYSTEM_PROMPT.strip()]
        if self.settings.user_name:
            sections.append(f"The user's name is {self.settings.user_name}.")
        sections.append(
            f"Current local date/time: {_local_now_str(self.settings.timezone)}. "
            f"Default city for weather: {self.settings.default_city}."
        )
        facts = self.memory.list_facts(limit=25)
        if facts:
            fact_lines = "; ".join(f"{f['key']}: {f['value']}" for f in facts)
            sections.append(f"Remembered user profile facts: {fact_lines}.")
        return "\n\n".join(sections)

    def _build_history_contents(self) -> list[types.Content]:
        contents: list[types.Content] = []
        recent = self.memory.get_recent_messages(limit=self.settings.max_history_turns)
        for msg in recent:
            role = "user" if msg["role"] == "user" else "model"
            contents.append(
                types.Content(
                    role=role,
                    parts=[types.Part.from_text(text=msg["text"])],
                )
            )
        return contents

    async def _generate_with_fallback(
        self,
        contents: list[types.Content],
        gen_config: types.GenerateContentConfig,
        *,
        audio_bytes: bytes | None = None,
        audio_mime: str = "audio/webm",
    ) -> tuple[Any, str, list[types.Content]]:
        """Call primary Gemini model with fallback chain and automatic ffmpeg WAV retry on bad audio."""
        client = self._get_client()
        last_err: Exception | None = None
        ffmpeg_attempted = False
        working_contents = contents

        for model_name in self.settings.model_chain:
            try:
                response = await asyncio.to_thread(
                    client.models.generate_content,
                    model=model_name,
                    contents=working_contents,
                    config=gen_config,
                )
                return response, model_name, working_contents
            except Exception as exc:
                last_err = exc
                if audio_bytes and is_media_invalid_error(exc):
                    if not ffmpeg_attempted:
                        ffmpeg_attempted = True
                        converted = await asyncio.to_thread(
                            convert_to_wav_with_ffmpeg, audio_bytes, audio_mime
                        )
                        if converted is not None:
                            wav_bytes, wav_mime = converted
                            working_contents = _replace_audio_part(working_contents, wav_bytes, wav_mime)
                            try:
                                response = await asyncio.to_thread(
                                    client.models.generate_content,
                                    model=model_name,
                                    contents=working_contents,
                                    config=gen_config,
                                )
                                return response, model_name, working_contents
                            except Exception as retry_exc:
                                last_err = retry_exc
                                if is_media_invalid_error(retry_exc):
                                    raise InvalidAudioError(
                                        "Recorded audio couldn't be decoded even after WAV conversion. Please hold the mic a bit longer and speak clearly."
                                    ) from retry_exc
                        else:
                            hint = (
                                " Try holding the mic longer or switching browser/mic mode."
                                if ffmpeg_available()
                                else " Tip: install ffmpeg on the server for automatic webm/ogg-to-wav fallback conversion."
                            )
                            raise InvalidAudioError(
                                f"Audio recording was empty, corrupted, or in an unsupported format.{hint}"
                            ) from exc
                    else:
                        raise InvalidAudioError(
                            "Audio recording could not be decoded. Please try speaking again."
                        ) from exc

                logger.warning("Model '%s' failed (%s); trying next fallback...", model_name, exc)

        raise RuntimeError(f"All configured Gemini models failed: {last_err}")

    async def execute_confirmed_action(self, pending: dict[str, Any]) -> dict[str, Any]:
        action = pending["action"]
        params = pending["params"]
        target = pending["target"]

        if target == "pc":
            return await self.dispatch_pc_action(action, params, True)

        if target == "memory" and action == "delete_note":
            note_id = int(params["note_id"])
            deleted = self.memory.delete_note(note_id)
            if deleted:
                return {"ok": True, "message": f"Deleted note #{note_id}.", "action": action}
            return {"ok": False, "message": f"Note #{note_id} was not found.", "action": action}

        return {"ok": False, "message": f"Unsupported confirmed action: {action}", "action": action}

    async def _run_tool(
        self,
        name: str,
        args: dict[str, Any],
        extra_media_parts: list[types.Part],
        artifacts_out: list[dict[str, Any]],
        *,
        device_target: str = "auto",
        agent_online: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        # --- Workspace File Generation ---
        if name == "write_project_file":
            rel_path = str(args.get("path", "")).strip()
            content = str(args.get("content", ""))
            open_preview = bool(args.get("open_preview", False))

            target = safe_workspace_path(self.settings.workspace_dir, rel_path)
            if target is None:
                return {
                    "ok": False,
                    "message": f"Invalid file path '{rel_path}'. Use a relative path inside workspace/.",
                }, None
            ext = target.suffix.lower()
            if ext not in ALLOWED_FILE_EXTENSIONS:
                allowed = ", ".join(sorted(ALLOWED_FILE_EXTENSIONS))
                return {
                    "ok": False,
                    "message": f"Extension '{ext or '(none)'}' is not allowed. Allowed: {allowed}.",
                }, None

            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            canonical_rel = target.relative_to(self.settings.workspace_dir.resolve()).as_posix()
            size = target.stat().st_size

            artifact_meta = {
                "path": canonical_rel,
                "name": target.name,
                "ext": ext,
                "size": size,
                "previewable": ext in ALLOWED_PREVIEW_EXTENSIONS,
                "modified_at": target.stat().st_mtime,
            }
            artifacts_out.append(artifact_meta)

            msg = f"Saved '{canonical_rel}' ({size} bytes)."
            if agent_online and open_preview and ext in ALLOWED_PREVIEW_EXTENSIONS and device_target != "phone":
                preview_res = await self.dispatch_pc_action("preview_file", {"path": canonical_rel}, False)
                if preview_res.get("ok"):
                    msg += " Opened preview in your laptop browser."
            elif agent_online:
                # Best-effort mirror to pc_agent workspace if running on another machine
                await self.dispatch_pc_action(
                    "write_project_file",
                    {"path": canonical_rel, "content": content},
                    False,
                )

            return {"ok": True, "artifact": artifact_meta, "message": msg}, None

        if name == "list_project_files":
            items = list_workspace_artifacts(self.settings.workspace_dir)
            return {"ok": True, "count": len(items), "files": items[:30]}, None

        if name == "preview_file":
            rel_path = str(args.get("path", "")).strip()
            target = safe_workspace_path(self.settings.workspace_dir, rel_path)
            if target is None or not target.exists():
                return {"ok": False, "message": f"File '{rel_path}' not found in workspace."}, None
            canonical_rel = target.relative_to(self.settings.workspace_dir.resolve()).as_posix()
            res = await self.dispatch_pc_action("preview_file", {"path": canonical_rel}, False)
            return res, None

        # --- PC actions ---
        if name == "pc_open_app":
            res = await self.dispatch_pc_action("open_app", {"target": str(args.get("app_name", ""))}, False)
            return res, None

        if name == "pc_close_app":
            app = str(args.get("app_name", "")).strip()
            summary = f"Close '{app}' on your Windows laptop"
            pending = self.memory.create_confirmation(
                action="close_app",
                params={"target": app},
                summary=summary,
                target="pc",
                ttl_seconds=self.settings.confirmation_ttl_seconds,
            )
            return {
                "ok": True,
                "requires_confirmation": True,
                "confirmation_id": pending["id"],
                "message": f"Confirmation required before executing: {summary}.",
            }, pending

        if name == "pc_open_folder":
            res = await self.dispatch_pc_action("open_folder", {"target": str(args.get("folder_name", ""))}, False)
            return res, None

        if name == "pc_open_url":
            res = await self.dispatch_pc_action("open_url", {"url": str(args.get("url", ""))}, False)
            return res, None

        if name == "pc_search_web":
            res = await self.dispatch_pc_action(
                "search_web",
                {
                    "engine": str(args.get("engine", "google")),
                    "query": str(args.get("query", "")),
                },
                False,
            )
            return res, None

        if name == "pc_media_control":
            cmd = str(args.get("command", "")).strip().lower()
            res = await self.dispatch_pc_action(cmd, {}, False)
            return res, None

        if name == "pc_get_status":
            res = await self.dispatch_pc_action("get_system_status", {}, False)
            return res, None

        if name == "pc_clipboard":
            op = str(args.get("operation", "read")).strip().lower()
            if op == "write":
                res = await self.dispatch_pc_action(
                    "write_clipboard", {"text": str(args.get("text", ""))}, False
                )
            else:
                res = await self.dispatch_pc_action("read_clipboard", {}, False)
            return res, None

        if name == "pc_inspect_screen":
            res = await self.dispatch_pc_action("take_screenshot", {}, False)
            if res.get("ok") and res.get("data", {}).get("image_base64"):
                img_b64 = res["data"]["image_base64"]
                mime = res["data"].get("mime", "image/jpeg")
                try:
                    extra_media_parts.append(
                        types.Part.from_bytes(
                            data=base64.b64decode(img_b64),
                            mime_type=mime,
                        )
                    )
                    return {
                        "ok": True,
                        "action": "take_screenshot",
                        "message": "Captured laptop screenshot (attached visually for analysis).",
                        "question": str(args.get("question", "")),
                    }, None
                except Exception as exc:
                    return {"ok": False, "message": f"Failed decoding screenshot: {exc}"}, None
            return res, None

        if name == "pc_power_action":
            action = str(args.get("action", "")).strip().lower()
            if action not in DESTRUCTIVE_PC_ACTIONS:
                return {"ok": False, "message": f"Blocked unrecognized power action '{action}'."}, None
            summary = f"Run '{action.replace('_', ' ')}' on your Windows laptop"
            pending = self.memory.create_confirmation(
                action=action,
                params={},
                summary=summary,
                target="pc",
                ttl_seconds=self.settings.confirmation_ttl_seconds,
            )
            return {
                "ok": True,
                "requires_confirmation": True,
                "confirmation_id": pending["id"],
                "message": f"Confirmation required before executing: {summary}.",
            }, pending

        # --- Live internet tools ---
        if name == "get_weather":
            city = str(args.get("city") or self.settings.default_city).strip()
            return await get_weather(city), None

        if name == "convert_currency":
            amount = float(args.get("amount", 1))
            src = str(args.get("from_code", "USD"))
            dst = str(args.get("to_code", "BDT"))
            return await convert_currency(amount, src, dst), None

        if name == "lookup_knowledge":
            return await lookup_knowledge(str(args.get("topic", ""))), None

        # --- Notes, Facts, Reminders ---
        if name == "save_note":
            note = self.memory.add_note(
                title=str(args.get("title", "Quick Note")),
                content=str(args.get("content", "")),
            )
            return {"ok": True, "note": note, "message": f"Saved note '{note['title']}'."}, None

        if name == "list_notes":
            include_done = bool(args.get("include_done", False))
            notes = self.memory.list_notes(include_done=include_done, limit=15)
            return {"ok": True, "count": len(notes), "notes": notes}, None

        if name == "delete_note":
            note_id = int(args.get("note_id", -1))
            summary = f"Delete note #{note_id} permanently"
            pending = self.memory.create_confirmation(
                action="delete_note",
                params={"note_id": note_id},
                summary=summary,
                target="memory",
                ttl_seconds=self.settings.confirmation_ttl_seconds,
            )
            return {
                "ok": True,
                "requires_confirmation": True,
                "confirmation_id": pending["id"],
                "message": f"Confirmation required before executing: {summary}.",
            }, pending

        if name == "remember_fact":
            fact = self.memory.set_fact(
                key=str(args.get("key", "")),
                value=str(args.get("value", "")),
            )
            return {"ok": True, "fact": fact, "message": f"Remembered {fact['key']}."}, None

        if name == "set_reminder":
            text = str(args.get("text", "")).strip()
            mins = max(0.25, float(args.get("minutes_from_now", 5)))
            due_at = time.time() + mins * 60.0
            rem = self.memory.add_reminder(text, due_at)
            due_label = datetime.fromtimestamp(due_at).strftime("%I:%M %p")
            return {
                "ok": True,
                "reminder": rem,
                "message": f"Reminder set for {due_label}: {text}.",
            }, None

        if name == "list_reminders":
            rems = self.memory.list_reminders(include_delivered=False, limit=15)
            return {"ok": True, "count": len(rems), "reminders": rems}, None

        if name == "confirm_pending_action":
            decision = str(args.get("decision", "")).strip().lower()
            pending = self.memory.pop_confirmation()
            if not pending:
                return {"ok": False, "message": "There is no pending action to confirm."}, None
            if decision == "cancel":
                return {"ok": True, "message": f"Cancelled: {pending['summary']}."}, None
            if decision == "confirm":
                return await self.execute_confirmed_action(pending), None
            return {"ok": False, "message": f"Invalid decision '{decision}'."}, None

        return {"ok": False, "message": f"Unknown tool '{name}'."}, None

    async def process(
        self,
        *,
        text: str | None = None,
        audio_bytes: bytes | None = None,
        audio_mime: str = "audio/webm",
        image_bytes: bytes | None = None,
        image_mime: str = "image/jpeg",
        device_target: str = "auto",
        source: str = "web",
        agent_online: bool = False,
    ) -> BrainResult:
        t0 = time.monotonic()
        had_audio = bool(audio_bytes)
        if not had_audio and not (text and text.strip()) and not image_bytes:
            return BrainResult(
                transcript="",
                reply="I didn't receive any audio or text. Please try again.",
            )

        if not self.settings.is_gemini_configured:
            return BrainResult(
                transcript=text or "",
                reply="GEMINI_API_KEY is missing. Set it in server/.env before calling JARVIS.",
            )

        # Sniff actual container bytes if browser supplied a misleading Content-Type
        effective_audio_mime = audio_mime
        if had_audio and audio_bytes:
            sniffed = detect_container_hint(audio_bytes)
            if sniffed and sniffed != audio_mime:
                logger.info("Audio MIME sniff override: %s -> %s", audio_mime, sniffed)
                effective_audio_mime = sniffed

        contents = self._build_history_contents()

        pending_now = self.memory.get_latest_confirmation()
        context_lines = [
            f"[Runtime context: source={source}, device_target={device_target}, windows_laptop_connected={agent_online}]"
        ]
        if pending_now:
            context_lines.append(
                f"[Pending confirmation awaiting user yes/no: {pending_now['summary']} (id={pending_now['id']})]"
            )

        user_parts: list[types.Part] = [types.Part.from_text(text="\n".join(context_lines))]
        if had_audio and audio_bytes:
            user_parts.append(
                types.Part.from_text(
                    text="Listen carefully to this voice command (English, Bangla, or Banglish), act via tools if needed, and respond using HEARD: / REPLY: lines."
                )
            )
            user_parts.append(types.Part.from_bytes(data=audio_bytes, mime_type=effective_audio_mime))
        if image_bytes:
            user_parts.append(
                types.Part.from_text(text="Attached camera snapshot from the user:")
            )
            user_parts.append(types.Part.from_bytes(data=image_bytes, mime_type=image_mime))
        if text and text.strip():
            user_parts.append(types.Part.from_text(text=text.strip()))

        contents.append(types.Content(role="user", parts=user_parts))

        gen_config = types.GenerateContentConfig(
            system_instruction=self._build_dynamic_system_prompt(),
            tools=self._tools,
            temperature=self.settings.gemini_temperature,
        )

        actions_log: list[dict[str, Any]] = []
        artifacts_created: list[dict[str, Any]] = []
        new_pending: dict[str, Any] | None = None
        final_text = ""
        model_used = self.settings.gemini_model

        for turn in range(4):
            response, model_used, contents = await self._generate_with_fallback(
                contents,
                gen_config,
                audio_bytes=audio_bytes if (had_audio and turn == 0) else None,
                audio_mime=effective_audio_mime,
            )
            function_calls = list(response.function_calls or [])
            if not function_calls:
                final_text = response.text or ""
                break

            if response.candidates and response.candidates[0].content:
                contents.append(response.candidates[0].content)

            fn_response_parts: list[types.Part] = []
            extra_media_parts: list[types.Part] = []

            for fc in function_calls:
                fc_name = fc.name or ""
                fc_args = dict(fc.args or {})
                # Avoid logging huge raw HTML contents in stdout
                log_args = {
                    k: (f"<{len(v)} chars>" if k == "content" and isinstance(v, str) else v)
                    for k, v in fc_args.items()
                }
                logger.info("Tool call [%s]: %s(%s)", model_used, fc_name, log_args)
                tool_res, pending_created = await self._run_tool(
                    fc_name,
                    fc_args,
                    extra_media_parts,
                    artifacts_created,
                    device_target=device_target,
                    agent_online=agent_online,
                )
                clean_log_res = {k: v for k, v in tool_res.items() if k != "data"}
                actions_log.append(
                    {"tool": fc_name, "args": log_args, "result": clean_log_res}
                )
                if pending_created:
                    new_pending = pending_created
                fn_response_parts.append(
                    types.Part.from_function_response(name=fc_name, response=tool_res)
                )

            contents.append(
                types.Content(role="user", parts=[*fn_response_parts, *extra_media_parts])
            )

        transcript, reply = _parse_audio_tagged_output(final_text, had_audio=had_audio)
        if not had_audio:
            transcript = (text or "").strip() or ("(camera snapshot)" if image_bytes else "")
        elif not transcript:
            transcript = "(voice command)"

        self.memory.add_message("user", transcript, source=source)
        self.memory.add_message("assistant", reply, source=source, actions=actions_log or None)

        latency_ms = int((time.monotonic() - t0) * 1000)
        return BrainResult(
            transcript=transcript,
            reply=reply,
            language=_detect_language(reply),
            model_used=model_used,
            latency_ms=latency_ms,
            actions=actions_log,
            artifacts=artifacts_created,
            pending_confirmation=new_pending,
        )
