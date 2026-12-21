"""FastAPI backend v3 for Personal JARVIS (resilient voice, artifacts API, WebSocket & PWA hosting)."""

from __future__ import annotations

import asyncio
import base64
import logging
import mimetypes
import secrets
import time
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from audio_utils import MIN_AUDIO_BYTES, ffmpeg_available, normalize_audio_mime
from brain import (
    ALLOWED_PREVIEW_EXTENSIONS,
    InvalidAudioError,
    JarvisBrain,
    list_workspace_artifacts,
    safe_workspace_path,
)
from config import settings
from memory import MemoryStore
from tts import VOICE_PRESETS, synthesize_speech_bytes

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("jarvis.server")


# ---------------------------------------------------------------------------
# WebSocket manager for connected Windows PC Agent
# ---------------------------------------------------------------------------

class AgentConnectionManager:
    def __init__(self, timeout_seconds: float = 15.0) -> None:
        self.timeout_seconds = timeout_seconds
        self._socket: WebSocket | None = None
        self._agent_info: dict[str, Any] = {}
        self._connected_at: float | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._lock = asyncio.Lock()

    @property
    def is_connected(self) -> bool:
        return self._socket is not None

    def status(self) -> dict[str, Any]:
        return {
            "connected": self.is_connected,
            "connected_at": self._connected_at,
            "agent": self._agent_info if self.is_connected else None,
        }

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        async with self._lock:
            if self._socket is not None and self._socket is not ws:
                try:
                    await self._socket.close(code=1000, reason="Replaced by newer agent session")
                except Exception:
                    pass
            self._socket = ws
            self._connected_at = time.time()
            self._agent_info = {"status": "connected"}
        logger.info("Windows PC agent connected.")

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            if self._socket is ws:
                self._socket = None
                self._connected_at = None
                self._agent_info = {}
                for req_id, fut in list(self._pending.items()):
                    if not fut.done():
                        fut.set_result(
                            {"ok": False, "message": "Laptop disconnected before finishing the action."}
                        )
                    self._pending.pop(req_id, None)
        logger.info("Windows PC agent disconnected.")

    def update_info(self, payload: dict[str, Any]) -> None:
        self._agent_info = {
            "agent_id": str(payload.get("agent_id", "windows-pc"))[:64],
            "hostname": str(payload.get("hostname", ""))[:64],
            "capabilities": list(payload.get("capabilities", []))[:40],
            "last_seen": time.time(),
        }

    def resolve_result(self, payload: dict[str, Any]) -> None:
        req_id = str(payload.get("id", ""))
        fut = self._pending.pop(req_id, None)
        if fut and not fut.done():
            result: dict[str, Any] = {
                "ok": bool(payload.get("ok", False)),
                "message": str(payload.get("message", "")),
                "action": str(payload.get("action", "")),
            }
            if payload.get("data") is not None:
                result["data"] = payload["data"]
            fut.set_result(result)

    async def dispatch_action(
        self,
        action: str,
        params: dict[str, Any],
        confirmed: bool = False,
    ) -> dict[str, Any]:
        ws = self._socket
        if ws is None:
            return {
                "ok": False,
                "action": action,
                "message": "Your Windows laptop agent is currently offline.",
            }

        req_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = future

        message = {
            "type": "action",
            "id": req_id,
            "action": action,
            "params": params,
            "confirmed": bool(confirmed),
        }

        try:
            await ws.send_json(message)
            result = await asyncio.wait_for(future, timeout=self.timeout_seconds)
            result.setdefault("action", action)
            return result
        except asyncio.TimeoutError:
            self._pending.pop(req_id, None)
            return {
                "ok": False,
                "action": action,
                "message": "Timed out waiting for your laptop to respond.",
            }
        except Exception as exc:
            self._pending.pop(req_id, None)
            logger.exception("Failed sending action '%s' to agent", action)
            return {
                "ok": False,
                "action": action,
                "message": f"Failed to reach laptop agent: {exc}",
            }


# ---------------------------------------------------------------------------
# App globals, reminder scheduler & lifespan
# ---------------------------------------------------------------------------

memory = MemoryStore(settings.db_path)
agent_manager = AgentConnectionManager(timeout_seconds=settings.agent_timeout_seconds)
brain = JarvisBrain(
    settings=settings,
    memory=memory,
    dispatch_pc_action=agent_manager.dispatch_action,
)

_recent_alerts: list[dict[str, Any]] = []


async def _reminder_loop(stop_event: asyncio.Event) -> None:
    while not stop_event.is_set():
        try:
            due = memory.claim_due_reminders()
            for rem in due:
                alert_text = f"Reminder: {rem['text']}"
                logger.info("Firing %s", alert_text)
                memory.add_message("assistant", alert_text, source="reminder")
                _recent_alerts.append(
                    {"id": rem["id"], "text": rem["text"], "fired_at": time.time()}
                )
                del _recent_alerts[:-20]

                if agent_manager.is_connected:
                    mp3_bytes = b""
                    try:
                        mp3_bytes, _ = await synthesize_speech_bytes(alert_text, settings)
                    except Exception:
                        pass
                    await agent_manager.dispatch_action(
                        "notify",
                        {
                            "title": "JARVIS Reminder",
                            "message": rem["text"],
                            "audio_base64": base64.b64encode(mp3_bytes).decode("ascii")
                            if mp3_bytes
                            else "",
                        },
                        False,
                    )
        except Exception as exc:
            logger.warning("Reminder loop error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if not settings.is_api_key_configured:
        logger.warning(
            "JARVIS_API_KEY is not set! Protected endpoints will return 503 until configured."
        )
    if not settings.is_gemini_configured:
        logger.warning(
            "GEMINI_API_KEY is not set! Voice/text AI replies will report missing key."
        )
    settings.workspace_dir.mkdir(parents=True, exist_ok=True)
    logger.info(
        "JARVIS v3 ready (models=%s, workspace=%s, ffmpeg=%s)",
        settings.model_chain,
        settings.workspace_dir,
        ffmpeg_available(),
    )
    stop_event = asyncio.Event()
    rem_task = asyncio.create_task(_reminder_loop(stop_event))
    try:
        yield
    finally:
        stop_event.set()
        rem_task.cancel()
        logger.info("JARVIS server shutting down.")


app = FastAPI(title="Personal JARVIS API", version="3.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


# ---------------------------------------------------------------------------
# Auth helpers
# ---------------------------------------------------------------------------

def _token_valid(provided: str | None) -> bool:
    if not settings.is_api_key_configured or not provided:
        return False
    return secrets.compare_digest(provided.strip(), settings.api_key)


def require_auth(authorization: str | None = Header(default=None)) -> None:
    if not settings.is_api_key_configured:
        raise HTTPException(
            status_code=503,
            detail="Server misconfigured: set JARVIS_API_KEY in server/.env",
        )
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = authorization[7:].strip()
    if not _token_valid(token):
        raise HTTPException(status_code=401, detail="Invalid API token")


def _json_error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"ok": False, "error": code, "detail": message},
    )


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class TextRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    source: str = Field(default="web", max_length=32)
    include_audio: bool = Field(default=True)
    voice_override: str | None = Field(default=None, max_length=32)
    device_target: str = Field(default="auto", pattern="^(auto|phone|laptop)$")
    image_base64: str | None = Field(default=None)
    image_mime: str = Field(default="image/jpeg", max_length=40)


class NoteCreateRequest(BaseModel):
    title: str = Field(default="Quick Note", max_length=120)
    content: str = Field(..., min_length=1, max_length=4000)


class NotePatchRequest(BaseModel):
    done: bool


class ReminderCreateRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=300)
    minutes_from_now: float = Field(..., gt=0, le=10080)


class ConfirmRequest(BaseModel):
    action_id: str | None = Field(default=None, max_length=64)
    decision: str = Field(..., pattern="^(confirm|cancel)$")
    include_audio: bool = Field(default=True)
    voice_override: str | None = Field(default=None, max_length=32)


class QuickActionRequest(BaseModel):
    action: str = Field(..., min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _build_reply_payload(
    *,
    transcript: str,
    reply: str,
    language: str,
    actions: list[dict[str, Any]],
    artifacts: list[dict[str, Any]] | None,
    pending_confirmation: dict[str, Any] | None,
    include_audio: bool,
    voice_override: str | None = None,
    model_used: str = "",
    latency_ms: int = 0,
) -> dict[str, Any]:
    audio_b64: str | None = None
    voice_used: str | None = None
    if include_audio and reply.strip():
        try:
            mp3_bytes, voice_used = await synthesize_speech_bytes(
                reply,
                settings,
                preferred_lang=language,
                voice_override=voice_override,
            )
            if mp3_bytes:
                audio_b64 = base64.b64encode(mp3_bytes).decode("ascii")
        except Exception as exc:
            logger.warning("TTS synthesis failed: %s", exc)

    return {
        "ok": True,
        "transcript": transcript,
        "reply": reply,
        "language": language,
        "model": model_used,
        "latency_ms": latency_ms,
        "actions": actions,
        "artifacts": artifacts or [],
        "pending_confirmation": pending_confirmation,
        "audio_base64": audio_b64,
        "audio_mime": "audio/mpeg" if audio_b64 else None,
        "voice": voice_used,
        "agent_online": agent_manager.is_connected,
    }


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "version": "3.0.0",
        "ffmpeg": ffmpeg_available(),
    }


@app.get("/api/agent/status", dependencies=[Depends(require_auth)])
async def agent_status(since_alert_id: int = Query(default=0, ge=0)) -> dict[str, Any]:
    new_alerts = [a for a in _recent_alerts if a["id"] > since_alert_id]
    return {
        **agent_manager.status(),
        "gemini_configured": settings.is_gemini_configured,
        "model": settings.gemini_model,
        "model_chain": settings.model_chain,
        "ffmpeg": ffmpeg_available(),
        "voices": list(VOICE_PRESETS.keys()),
        "pending_confirmation": memory.get_latest_confirmation(),
        "alerts": new_alerts,
        "artifact_count": len(list_workspace_artifacts(settings.workspace_dir)),
    }


@app.get("/api/pc/telemetry", dependencies=[Depends(require_auth)])
async def pc_telemetry() -> dict[str, Any]:
    return await agent_manager.dispatch_action("get_system_status", {}, False)


@app.post("/api/pc/quick", dependencies=[Depends(require_auth)])
async def pc_quick_action(body: QuickActionRequest) -> dict[str, Any]:
    safe_direct = {
        "media_play_pause",
        "media_next",
        "media_prev",
        "volume_up",
        "volume_down",
        "volume_mute",
        "open_app",
        "open_folder",
    }
    act = body.action.strip().lower()
    if act == "lock_pc":
        pending = memory.create_confirmation(
            action="lock_pc",
            params={},
            summary="Lock your Windows laptop",
            target="pc",
            ttl_seconds=settings.confirmation_ttl_seconds,
        )
        return {"ok": True, "requires_confirmation": True, "pending_confirmation": pending}
    if act not in safe_direct:
        raise HTTPException(status_code=400, detail=f"Quick action '{act}' is not allowed.")
    return await agent_manager.dispatch_action(act, body.params, False)


@app.post("/api/voice", dependencies=[Depends(require_auth)])
async def voice_command(
    audio: UploadFile = File(...),
    source: str = Form(default="web"),
    include_audio: bool = Form(default=True),
    voice_override: str | None = Form(default=None),
    device_target: str = Form(default="auto"),
    image: UploadFile | None = File(default=None),
) -> JSONResponse:
    audio_bytes = await audio.read()
    mime = normalize_audio_mime(audio.content_type, audio.filename)
    logger.info(
        "Voice upload: filename=%s raw_type=%s normalized=%s bytes=%d target=%s",
        audio.filename,
        audio.content_type,
        mime,
        len(audio_bytes or b""),
        device_target,
    )

    if not audio_bytes or len(audio_bytes) < MIN_AUDIO_BYTES:
        return _json_error(
            400,
            "audio_too_short",
            f"Recording was empty or too short ({len(audio_bytes or b'')} bytes). Hold the mic slightly longer and speak clearly.",
        )
    if len(audio_bytes) > settings.max_audio_bytes:
        return _json_error(
            413,
            "audio_too_large",
            f"Audio clip exceeds max size of {settings.max_audio_bytes // (1024 * 1024)} MB.",
        )

    image_bytes: bytes | None = None
    image_mime = "image/jpeg"
    if image is not None:
        raw_img = await image.read()
        if raw_img and len(raw_img) <= 8 * 1024 * 1024:
            image_bytes = raw_img
            image_mime = (image.content_type or "image/jpeg").split(";", 1)[0].strip().lower()

    target_norm = device_target if device_target in {"auto", "phone", "laptop"} else "auto"

    try:
        result = await brain.process(
            audio_bytes=audio_bytes,
            audio_mime=mime,
            image_bytes=image_bytes,
            image_mime=image_mime,
            device_target=target_norm,
            source=source[:32],
            agent_online=agent_manager.is_connected,
        )
    except InvalidAudioError as exc:
        logger.warning("Invalid audio rejected: %s", exc)
        return _json_error(400, "invalid_audio", str(exc))
    except Exception as exc:
        logger.exception("Error processing /api/voice")
        return _json_error(502, "ai_error", "JARVIS hit a temporary AI error. Please try again.")

    payload = await _build_reply_payload(
        transcript=result.transcript,
        reply=result.reply,
        language=result.language,
        actions=result.actions,
        artifacts=result.artifacts,
        pending_confirmation=result.pending_confirmation,
        include_audio=include_audio,
        voice_override=voice_override,
        model_used=result.model_used,
        latency_ms=result.latency_ms,
    )
    return JSONResponse(payload)


@app.post("/api/text", dependencies=[Depends(require_auth)])
async def text_command(body: TextRequest) -> JSONResponse:
    image_bytes: bytes | None = None
    if body.image_base64:
        try:
            image_bytes = base64.b64decode(body.image_base64)
        except Exception:
            return _json_error(400, "invalid_image", "Snapshot image data was malformed.")

    try:
        result = await brain.process(
            text=body.text,
            image_bytes=image_bytes,
            image_mime=body.image_mime,
            device_target=body.device_target,
            source=body.source,
            agent_online=agent_manager.is_connected,
        )
    except Exception as exc:
        logger.exception("Error processing /api/text")
        return _json_error(502, "ai_error", f"AI processing error: {exc}")

    payload = await _build_reply_payload(
        transcript=result.transcript,
        reply=result.reply,
        language=result.language,
        actions=result.actions,
        artifacts=result.artifacts,
        pending_confirmation=result.pending_confirmation,
        include_audio=body.include_audio,
        voice_override=body.voice_override,
        model_used=result.model_used,
        latency_ms=result.latency_ms,
    )
    return JSONResponse(payload)


@app.post("/api/confirm", dependencies=[Depends(require_auth)])
async def confirm_action(body: ConfirmRequest) -> JSONResponse:
    pending = memory.pop_confirmation(body.action_id)
    if not pending:
        raise HTTPException(status_code=404, detail="No matching pending confirmation found.")

    if body.decision == "cancel":
        reply = f"Cancelled: {pending['summary']}."
        actions: list[dict[str, Any]] = [
            {"tool": pending["action"], "result": {"ok": True, "cancelled": True, "message": reply}}
        ]
    else:
        exec_res = await brain.execute_confirmed_action(pending)
        reply = exec_res.get("message") or (
            "Done." if exec_res.get("ok") else "Could not complete that action."
        )
        actions = [{"tool": pending["action"], "result": exec_res}]

    memory.add_message("assistant", reply, source="confirm", actions=actions)
    payload = await _build_reply_payload(
        transcript=f"{body.decision.title()} action",
        reply=reply,
        language="en",
        actions=actions,
        artifacts=[],
        pending_confirmation=None,
        include_audio=body.include_audio,
        voice_override=body.voice_override,
    )
    return JSONResponse(payload)


# ---------------------------------------------------------------------------
# Workspace Artifacts API (list, fetch, delete, preview, open on laptop)
# ---------------------------------------------------------------------------

@app.get("/api/artifacts", dependencies=[Depends(require_auth)])
async def get_artifacts() -> dict[str, Any]:
    return {"artifacts": list_workspace_artifacts(settings.workspace_dir)}


@app.get("/api/artifacts/{rel_path:path}/preview")
async def preview_artifact(rel_path: str, token: str = Query(default="")) -> Response:
    if not _token_valid(token):
        raise HTTPException(status_code=401, detail="Invalid token")
    target = safe_workspace_path(settings.workspace_dir, rel_path)
    if target is None or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    if target.suffix.lower() not in ALLOWED_PREVIEW_EXTENSIONS:
        raise HTTPException(status_code=400, detail="File type is not previewable")
    media_type, _ = mimetypes.guess_type(target.name)
    if target.suffix.lower() == ".svg":
        media_type = "image/svg+xml"
    elif target.suffix.lower() in {".html", ".htm"}:
        media_type = "text/html; charset=utf-8"
    return Response(
        content=target.read_bytes(),
        media_type=media_type or "text/plain; charset=utf-8",
    )


@app.post("/api/artifacts/{rel_path:path}/open", dependencies=[Depends(require_auth)])
async def open_artifact_on_pc(rel_path: str) -> dict[str, Any]:
    target = safe_workspace_path(settings.workspace_dir, rel_path)
    if target is None or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    canonical = target.relative_to(settings.workspace_dir.resolve()).as_posix()
    return await agent_manager.dispatch_action("preview_file", {"path": canonical}, False)


@app.get("/api/artifacts/{rel_path:path}", dependencies=[Depends(require_auth)])
async def read_artifact(rel_path: str) -> dict[str, Any]:
    target = safe_workspace_path(settings.workspace_dir, rel_path)
    if target is None or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    canonical = target.relative_to(settings.workspace_dir.resolve()).as_posix()
    content = target.read_text(encoding="utf-8", errors="replace")
    return {
        "path": canonical,
        "name": target.name,
        "ext": target.suffix.lower(),
        "size": target.stat().st_size,
        "previewable": target.suffix.lower() in ALLOWED_PREVIEW_EXTENSIONS,
        "content": content,
    }


@app.delete("/api/artifacts/{rel_path:path}", dependencies=[Depends(require_auth)])
async def delete_artifact(rel_path: str) -> dict[str, Any]:
    target = safe_workspace_path(settings.workspace_dir, rel_path)
    if target is None or not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")
    target.unlink()
    return {"ok": True, "path": rel_path}


# ---------------------------------------------------------------------------
# History / Notes / Reminders / Facts / TTS
# ---------------------------------------------------------------------------

@app.get("/api/history", dependencies=[Depends(require_auth)])
async def get_history(limit: int = Query(default=25, ge=1, le=100)) -> dict[str, Any]:
    return {"messages": memory.get_recent_messages(limit=limit)}


@app.delete("/api/history", dependencies=[Depends(require_auth)])
async def clear_history() -> dict[str, Any]:
    return {"deleted": memory.clear_messages()}


@app.get("/api/notes", dependencies=[Depends(require_auth)])
async def list_notes(include_done: bool = Query(default=True)) -> dict[str, Any]:
    return {"notes": memory.list_notes(include_done=include_done)}


@app.post("/api/notes", dependencies=[Depends(require_auth)])
async def create_note(body: NoteCreateRequest) -> dict[str, Any]:
    return {"note": memory.add_note(body.title, body.content)}


@app.patch("/api/notes/{note_id}", dependencies=[Depends(require_auth)])
async def update_note(note_id: int, body: NotePatchRequest) -> dict[str, Any]:
    if not memory.set_note_done(note_id, body.done):
        raise HTTPException(status_code=404, detail="Note not found")
    return {"ok": True, "id": note_id, "done": body.done}


@app.delete("/api/notes/{note_id}", dependencies=[Depends(require_auth)])
async def remove_note(note_id: int) -> dict[str, Any]:
    if not memory.delete_note(note_id):
        raise HTTPException(status_code=404, detail="Note not found")
    return {"ok": True, "id": note_id}


@app.get("/api/reminders", dependencies=[Depends(require_auth)])
async def get_reminders(include_delivered: bool = Query(default=False)) -> dict[str, Any]:
    return {"reminders": memory.list_reminders(include_delivered=include_delivered)}


@app.post("/api/reminders", dependencies=[Depends(require_auth)])
async def create_reminder(body: ReminderCreateRequest) -> dict[str, Any]:
    due_at = time.time() + body.minutes_from_now * 60.0
    return {"reminder": memory.add_reminder(body.text, due_at)}


@app.delete("/api/reminders/{reminder_id}", dependencies=[Depends(require_auth)])
async def remove_reminder(reminder_id: int) -> dict[str, Any]:
    if not memory.delete_reminder(reminder_id):
        raise HTTPException(status_code=404, detail="Reminder not found")
    return {"ok": True, "id": reminder_id}


@app.get("/api/facts", dependencies=[Depends(require_auth)])
async def get_facts() -> dict[str, Any]:
    return {"facts": memory.list_facts()}


@app.delete("/api/facts/{key}", dependencies=[Depends(require_auth)])
async def remove_fact(key: str) -> dict[str, Any]:
    if not memory.delete_fact(key):
        raise HTTPException(status_code=404, detail="Fact not found")
    return {"ok": True, "key": key}


@app.get("/api/tts", dependencies=[Depends(require_auth)])
async def tts_preview(
    text: str = Query(..., min_length=1, max_length=600),
    voice_override: str | None = Query(default=None),
) -> Response:
    mp3_bytes, _ = await synthesize_speech_bytes(
        text, settings, voice_override=voice_override
    )
    if not mp3_bytes:
        raise HTTPException(status_code=500, detail="TTS produced no audio")
    return Response(content=mp3_bytes, media_type="audio/mpeg")


# ---------------------------------------------------------------------------
# WebSocket endpoint for Windows PC agent
# ---------------------------------------------------------------------------

@app.websocket("/ws/agent")
async def agent_websocket(websocket: WebSocket) -> None:
    auth_header = websocket.headers.get("authorization")
    token = None
    if auth_header and auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    if not token:
        token = websocket.query_params.get("token")

    if not _token_valid(token):
        await websocket.close(code=1008, reason="Unauthorized")
        return

    await agent_manager.connect(websocket)
    try:
        while True:
            payload = await websocket.receive_json()
            msg_type = payload.get("type")
            if msg_type == "hello":
                agent_manager.update_info(payload)
                await websocket.send_json({"type": "hello_ack", "ok": True})
            elif msg_type == "ping":
                await websocket.send_json({"type": "pong", "ts": time.time()})
            elif msg_type == "result":
                agent_manager.resolve_result(payload)
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.warning("Agent WebSocket error: %s", exc)
    finally:
        await agent_manager.disconnect(websocket)


# ---------------------------------------------------------------------------
# Optional PWA static hosting
# ---------------------------------------------------------------------------

if settings.serve_web_client and settings.web_client_dir.is_dir():
    app.mount(
        "/",
        StaticFiles(directory=str(settings.web_client_dir), html=True),
        name="web_client",
    )
    logger.info("Serving PWA web_client from %s", settings.web_client_dir)
else:
    @app.get("/")
    async def root() -> FileResponse | dict[str, str]:
        return {"service": "Personal JARVIS API", "docs": "/docs"}
