"""Allowlisted safe Windows actions v3 for the Personal JARVIS local agent.

SECURITY CONTRACT:
- Never executes arbitrary shell commands (`shell=True`, `os.system`, `eval`, etc. are forbidden).
- Every app, folder, URL shortcut, media key, close target, file extension, and power action is strictly allowlisted.
- Generated files are strictly sandboxed inside JARVIS_WORKSPACE_DIR against path traversal.
- Screenshots happen strictly on explicit user command, resized in memory, never saved to disk.
- Destructive actions (lock_pc, sleep_pc, restart_pc, shutdown_pc, close_app) require `confirmed=True`.
"""

from __future__ import annotations

import base64
import ctypes
import io
import logging
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse

logger = logging.getLogger("jarvis.actions")

HOME_DIR = Path.home()
PROJECT_ROOT = Path(__file__).resolve().parent.parent

ALLOWED_FILE_EXTENSIONS = {".html", ".css", ".js", ".ts", ".json", ".py", ".txt", ".md", ".svg"}
ALLOWED_PREVIEW_EXTENSIONS = {".html", ".htm", ".svg", ".txt", ".md", ".json"}

# Safe allowlist of Windows executables / URI schemes (no shell=True ever!)
ALLOWED_APPS: dict[str, dict[str, Any]] = {
    "vscode": {
        "display": "Visual Studio Code",
        "kind": "exe",
        "process": "Code.exe",
        "candidates": [
            str(HOME_DIR / "AppData/Local/Programs/Microsoft VS Code/Code.exe"),
            r"C:\Program Files\Microsoft VS Code\Code.exe",
            "code.cmd",
            "code",
        ],
    },
    "code": {"alias": "vscode"},
    "vs code": {"alias": "vscode"},
    "chrome": {
        "display": "Google Chrome",
        "kind": "exe",
        "process": "chrome.exe",
        "candidates": [
            "chrome.exe",
            "chrome",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ],
    },
    "edge": {
        "display": "Microsoft Edge",
        "kind": "exe",
        "process": "msedge.exe",
        "candidates": [
            "msedge.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ],
    },
    "notepad": {
        "display": "Notepad",
        "kind": "exe",
        "process": "notepad.exe",
        "candidates": ["notepad.exe"],
    },
    "calculator": {
        "display": "Calculator",
        "kind": "exe",
        "process": "CalculatorApp.exe",
        "candidates": ["calc.exe"],
    },
    "calc": {"alias": "calculator"},
    "explorer": {
        "display": "File Explorer",
        "kind": "exe",
        "candidates": ["explorer.exe"],
    },
    "files": {"alias": "explorer"},
    "terminal": {
        "display": "Windows Terminal",
        "kind": "exe",
        "process": "WindowsTerminal.exe",
        "candidates": ["wt.exe", "powershell.exe"],
    },
    "powershell": {
        "display": "PowerShell",
        "kind": "exe",
        "process": "powershell.exe",
        "candidates": ["powershell.exe"],
    },
    "spotify": {
        "display": "Spotify",
        "kind": "uri",
        "process": "Spotify.exe",
        "uri": "spotify:",
    },
    "discord": {
        "display": "Discord",
        "kind": "uri",
        "process": "Discord.exe",
        "uri": "discord:",
    },
    "settings": {
        "display": "Windows Settings",
        "kind": "uri",
        "uri": "ms-settings:",
    },
}

ALLOWED_URL_SHORTCUTS: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "github": "https://github.com",
    "gmail": "https://mail.google.com",
    "google": "https://www.google.com",
    "chatgpt": "https://chatgpt.com",
    "gemini": "https://gemini.google.com",
    "whatsapp": "https://web.whatsapp.com",
    "calendar": "https://calendar.google.com",
}

MEDIA_KEYS: dict[str, tuple[int, str]] = {
    "media_play_pause": (0xB3, "Toggled play/pause."),
    "media_next": (0xB0, "Skipped to next track."),
    "media_prev": (0xB1, "Went to previous track."),
    "volume_up": (0xAF, "Turned volume up."),
    "volume_down": (0xAE, "Turned volume down."),
    "volume_mute": (0xAD, "Toggled mute."),
}

DESTRUCTIVE_ACTIONS = {"lock_pc", "sleep_pc", "restart_pc", "shutdown_pc"}

SUPPORTED_CAPABILITIES = [
    "open_app",
    "close_app",
    "open_folder",
    "open_url",
    "search_web",
    "write_project_file",
    "list_project_files",
    "preview_file",
    "open_in_browser",
    "get_system_status",
    "read_clipboard",
    "write_clipboard",
    "take_screenshot",
    "notify",
    *sorted(MEDIA_KEYS.keys()),
    *sorted(DESTRUCTIVE_ACTIONS),
]


def _get_workspace_dir() -> Path:
    env_dir = os.getenv("JARVIS_WORKSPACE_DIR", "").strip()
    ws = Path(env_dir).expanduser() if env_dir else PROJECT_ROOT / "workspace"
    ws = ws.resolve()
    ws.mkdir(parents=True, exist_ok=True)
    return ws


def _get_allowed_folders() -> dict[str, Path]:
    projects_env = os.getenv("JARVIS_PROJECTS_DIR", "").strip()
    notes_env = os.getenv("JARVIS_NOTES_DIR", "").strip()
    projects_dir = Path(projects_env).expanduser() if projects_env else HOME_DIR / "Projects"
    notes_dir = Path(notes_env).expanduser() if notes_env else HOME_DIR / "Documents" / "JarvisNotes"

    return {
        "home": HOME_DIR,
        "desktop": HOME_DIR / "Desktop",
        "documents": HOME_DIR / "Documents",
        "downloads": HOME_DIR / "Downloads",
        "pictures": HOME_DIR / "Pictures",
        "music": HOME_DIR / "Music",
        "videos": HOME_DIR / "Videos",
        "projects": projects_dir,
        "notes": notes_dir,
        "workspace": _get_workspace_dir(),
        "output": _get_workspace_dir(),
    }


def _safe_rel_path(raw_path: str) -> Path | None:
    """Validate and resolve a relative path strictly inside the sandbox workspace directory."""
    cleaned = (raw_path or "").strip().replace("\\", "/")
    if not cleaned or cleaned.startswith("/") or ":" in cleaned:
        return None
    parts = [p for p in cleaned.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    # Reject hidden/control characters
    if any(re.search(r'[\x00-\x1f<>:"|?*]', p) for p in parts):
        return None

    workspace = _get_workspace_dir()
    target = workspace.joinpath(*parts).resolve()
    try:
        target.relative_to(workspace)
    except ValueError:
        return None
    return target


def _resolve_app(target: str) -> dict[str, Any] | None:
    key = (target or "").strip().lower()
    spec = ALLOWED_APPS.get(key)
    if not spec:
        return None
    if "alias" in spec:
        return ALLOWED_APPS.get(spec["alias"])
    return spec


def _find_executable(candidates: list[str]) -> str | None:
    for candidate in candidates:
        path = Path(candidate)
        if path.is_absolute() and path.exists():
            return str(path)
        found = shutil.which(candidate)
        if found:
            return found
    return None


def _is_windows() -> bool:
    return os.name == "nt"


def _get_active_window_title() -> str:
    if not _is_windows():
        return ""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value[:120]
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# Workspace File & Preview Tools
# ---------------------------------------------------------------------------

def write_project_file(path: str, content: str) -> dict[str, Any]:
    """Write a code/web/doc file safely inside JARVIS_WORKSPACE_DIR with strict extension allowlist."""
    target = _safe_rel_path(path)
    if target is None:
        return {
            "ok": False,
            "message": f"Blocked invalid file path '{path}'. Use a relative path inside workspace/.",
        }

    ext = target.suffix.lower()
    if ext not in ALLOWED_FILE_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_FILE_EXTENSIONS))
        return {
            "ok": False,
            "message": f"File extension '{ext or '(none)'}' is not allowed. Allowed: {allowed}.",
        }

    try:
        workspace = _get_workspace_dir()
        target.parent.mkdir(parents=True, exist_ok=True)
        body = content if isinstance(content, str) else str(content)
        target.write_text(body, encoding="utf-8")
        rel = target.relative_to(workspace).as_posix()
        size = target.stat().st_size
        return {
            "ok": True,
            "message": f"Saved '{rel}' ({size} bytes) to workspace.",
            "data": {
                "path": rel,
                "ext": ext,
                "size": size,
            },
        }
    except Exception as exc:
        logger.exception("Failed writing project file '%s'", path)
        return {"ok": False, "message": f"Failed saving file '{path}': {exc}"}


def list_project_files() -> dict[str, Any]:
    workspace = _get_workspace_dir()
    files: list[dict[str, Any]] = []
    for p in sorted(workspace.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in ALLOWED_FILE_EXTENSIONS:
            continue
        rel = p.relative_to(workspace).as_posix()
        stat = p.stat()
        files.append(
            {
                "path": rel,
                "ext": p.suffix.lower(),
                "size": stat.st_size,
                "modified_at": stat.st_mtime,
            }
        )
    return {
        "ok": True,
        "message": f"Found {len(files)} file(s) in workspace.",
        "data": {"files": files},
    }


def preview_file(path: str) -> dict[str, Any]:
    """Open an allowlisted workspace file (e.g. .html, .svg, .md) in the default Windows browser/viewer."""
    target = _safe_rel_path(path)
    if target is None:
        return {"ok": False, "message": f"Blocked invalid file path '{path}'."}
    if not target.exists() or not target.is_file():
        return {"ok": False, "message": f"File '{path}' does not exist in workspace."}
    if target.suffix.lower() not in ALLOWED_PREVIEW_EXTENSIONS:
        allowed = ", ".join(sorted(ALLOWED_PREVIEW_EXTENSIONS))
        return {
            "ok": False,
            "message": f"Cannot preview '{target.suffix}' directly. Allowed: {allowed}.",
        }
    if not _is_windows():
        return {"ok": False, "message": "preview_file only runs on Windows."}

    try:
        os.startfile(str(target))  # noqa: S606 - strictly sandboxed allowlisted file
        rel = target.relative_to(_get_workspace_dir()).as_posix()
        return {"ok": True, "message": f"Opened '{rel}' in your default viewer/browser."}
    except Exception as exc:
        return {"ok": False, "message": f"Failed opening '{path}': {exc}"}


# ---------------------------------------------------------------------------
# App / Folder / URL / Media / System Actions
# ---------------------------------------------------------------------------

def open_app(target: str) -> dict[str, Any]:
    spec = _resolve_app(target)
    if not spec:
        allowed_names = sorted(k for k, v in ALLOWED_APPS.items() if "alias" not in v)
        return {
            "ok": False,
            "message": f"App '{target}' is not on the allowlist. Allowed: {', '.join(allowed_names)}.",
        }

    display = spec["display"]
    if not _is_windows():
        return {"ok": False, "message": f"open_app('{display}') only runs on Windows."}

    try:
        if spec["kind"] == "uri":
            os.startfile(spec["uri"])  # noqa: S606
            return {"ok": True, "message": f"Opened {display}."}

        exe = _find_executable(spec["candidates"])
        if not exe:
            return {"ok": False, "message": f"Could not find {display} installed on this laptop."}

        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        subprocess.Popen(
            [exe],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        return {"ok": True, "message": f"Opened {display}."}
    except Exception as exc:
        logger.exception("Failed opening app '%s'", display)
        return {"ok": False, "message": f"Failed to open {display}: {exc}"}


def close_app(target: str, confirmed: bool) -> dict[str, Any]:
    if not confirmed:
        return {"ok": False, "message": "Refused close_app because confirmed=true was not provided."}
    spec = _resolve_app(target)
    if not spec or not spec.get("process"):
        return {"ok": False, "message": f"App '{target}' cannot be closed via allowlist."}
    if not _is_windows():
        return {"ok": False, "message": "close_app only runs on Windows."}

    proc_name = spec["process"]
    try:
        res = subprocess.run(
            ["taskkill", "/IM", proc_name],
            shell=False,
            capture_output=True,
            text=True,
            timeout=6,
        )
        if res.returncode == 0:
            return {"ok": True, "message": f"Closed {spec['display']}."}
        return {"ok": False, "message": f"{spec['display']} didn't appear to be running."}
    except Exception as exc:
        return {"ok": False, "message": f"Failed closing {spec['display']}: {exc}"}


def open_folder(target: str) -> dict[str, Any]:
    key = (target or "").strip().lower().replace("my ", "").replace(" folder", "").strip()
    folders = _get_allowed_folders()
    folder_path = folders.get(key)
    if not folder_path:
        return {
            "ok": False,
            "message": f"Folder '{target}' is not on the allowlist. Allowed: {', '.join(sorted(folders))}.",
        }

    resolved = folder_path.resolve()
    if key in {"projects", "notes", "workspace", "output"} and not resolved.exists():
        resolved.mkdir(parents=True, exist_ok=True)
    if not resolved.exists() or not resolved.is_dir():
        return {"ok": False, "message": f"Folder '{key}' does not exist at {resolved}."}
    if not _is_windows():
        return {"ok": False, "message": f"open_folder('{key}') only runs on Windows."}

    try:
        os.startfile(str(resolved))  # noqa: S606
        return {"ok": True, "message": f"Opened {key} folder."}
    except Exception as exc:
        return {"ok": False, "message": f"Failed to open {key} folder: {exc}"}


def open_url(url: str) -> dict[str, Any]:
    raw = (url or "").strip()
    if not raw:
        return {"ok": False, "message": "URL cannot be empty."}

    lower = raw.lower()
    if lower in ALLOWED_URL_SHORTCUTS:
        final_url = ALLOWED_URL_SHORTCUTS[lower]
    else:
        initial = urlparse(raw)
        if initial.scheme and initial.scheme.lower() not in {"http", "https"}:
            return {
                "ok": False,
                "message": "Blocked unsafe URL. Only http:// and https:// URLs are allowed.",
            }
        if not initial.scheme:
            raw = f"https://{raw}"
        parsed = urlparse(raw)
        if (
            parsed.scheme.lower() not in {"http", "https"}
            or not parsed.netloc
            or "." not in (parsed.hostname or "")
        ):
            return {
                "ok": False,
                "message": "Blocked invalid or unsafe URL. Only http:// and https:// URLs are allowed.",
            }
        allowed_domains_env = os.getenv("JARVIS_ALLOWED_DOMAINS", "").strip()
        if allowed_domains_env:
            allowed_domains = [d.strip().lower() for d in allowed_domains_env.split(",") if d.strip()]
            host = parsed.hostname.lower() if parsed.hostname else ""
            if not any(host == d or host.endswith(f".{d}") for d in allowed_domains):
                return {"ok": False, "message": f"Domain '{host}' is not on JARVIS_ALLOWED_DOMAINS."}
        final_url = raw

    if not _is_windows():
        return {"ok": False, "message": "open_url only runs on Windows."}

    try:
        os.startfile(final_url)  # noqa: S606
        return {"ok": True, "message": f"Opened {final_url} in your browser."}
    except Exception as exc:
        return {"ok": False, "message": f"Failed to open URL: {exc}"}


def search_web(engine: str, query: str) -> dict[str, Any]:
    q = (query or "").strip()
    if not q:
        return {"ok": False, "message": "Search query cannot be empty."}
    eng = (engine or "google").strip().lower()
    if eng == "youtube":
        url = f"https://www.youtube.com/results?search_query={quote_plus(q)}"
        label = f"YouTube search for '{q}'"
    else:
        url = f"https://www.google.com/search?q={quote_plus(q)}"
        label = f"Google search for '{q}'"

    if not _is_windows():
        return {"ok": False, "message": "search_web only runs on Windows."}
    try:
        os.startfile(url)  # noqa: S606
        return {"ok": True, "message": f"Opened {label}."}
    except Exception as exc:
        return {"ok": False, "message": f"Failed opening search: {exc}"}


def press_media_key(action: str) -> dict[str, Any]:
    entry = MEDIA_KEYS.get(action)
    if not entry:
        return {"ok": False, "message": f"Unknown media action '{action}'."}
    if not _is_windows():
        return {"ok": False, "message": "Media controls only run on Windows."}

    vk, label = entry
    repeats = 4 if action in {"volume_up", "volume_down"} else 1
    try:
        user32 = ctypes.windll.user32
        for _ in range(repeats):
            user32.keybd_event(vk, 0, 0, 0)
            time.sleep(0.02)
            user32.keybd_event(vk, 0, 2, 0)
        return {"ok": True, "message": label}
    except Exception as exc:
        return {"ok": False, "message": f"Failed pressing media key: {exc}"}


def get_system_status() -> dict[str, Any]:
    try:
        import psutil  # type: ignore[import-untyped]

        cpu_pct = round(psutil.cpu_percent(interval=0.15), 1)
        mem = psutil.virtual_memory()
        disk = psutil.disk_usage(str(HOME_DIR.anchor or HOME_DIR))
        batt = psutil.sensors_battery()
        uptime_secs = max(0, int(time.time() - psutil.boot_time()))
        hours, rem = divmod(uptime_secs, 3600)
        mins = rem // 60

        battery_info = None
        if batt is not None:
            battery_info = {
                "percent": round(batt.percent),
                "plugged": bool(batt.power_plugged),
            }

        active_win = _get_active_window_title()
        summary_parts = [f"CPU {cpu_pct}%", f"RAM {mem.percent:.0f}%"]
        if battery_info:
            state = "charging" if battery_info["plugged"] else "on battery"
            summary_parts.append(f"Battery {battery_info['percent']}% ({state})")
        free_gb = round(disk.free / (1024**3), 1)
        summary_parts.append(f"Disk free {free_gb} GB")

        return {
            "ok": True,
            "message": " | ".join(summary_parts),
            "data": {
                "cpu_percent": cpu_pct,
                "ram_percent": round(mem.percent, 1),
                "ram_used_gb": round(mem.used / (1024**3), 1),
                "ram_total_gb": round(mem.total / (1024**3), 1),
                "disk_free_gb": free_gb,
                "battery": battery_info,
                "uptime": f"{hours}h {mins}m",
                "active_window": active_win,
            },
        }
    except Exception as exc:
        return {"ok": False, "message": f"Failed reading system status: {exc}"}


def read_clipboard() -> dict[str, Any]:
    if not _is_windows():
        return {"ok": False, "message": "Clipboard access only runs on Windows."}
    try:
        CF_UNICODETEXT = 13
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.GetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_wchar_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]

        if not user32.OpenClipboard(None):
            return {"ok": False, "message": "Could not open Windows clipboard."}
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return {"ok": True, "message": "Clipboard is empty.", "data": {"text": ""}}
            text = kernel32.GlobalLock(handle) or ""
            kernel32.GlobalUnlock(handle)
            snippet = str(text)[:2000]
            return {
                "ok": True,
                "message": f"Read {len(snippet)} chars from clipboard.",
                "data": {"text": snippet},
            }
        finally:
            user32.CloseClipboard()
    except Exception as exc:
        return {"ok": False, "message": f"Clipboard read failed: {exc}"}


def write_clipboard(text: str) -> dict[str, Any]:
    if not _is_windows():
        return {"ok": False, "message": "Clipboard access only runs on Windows."}
    try:
        clean = (text or "")[:10000]
        subprocess.run(
            ["clip.exe"],
            input=clean.encode("utf-16le"),
            shell=False,
            check=True,
            timeout=5,
        )
        return {"ok": True, "message": f"Copied {len(clean)} characters to your laptop clipboard."}
    except Exception as exc:
        return {"ok": False, "message": f"Clipboard write failed: {exc}"}


def take_screenshot() -> dict[str, Any]:
    if not _is_windows():
        return {"ok": False, "message": "Screenshot only runs on Windows."}
    try:
        from PIL import ImageGrab  # type: ignore[import-untyped]

        img = ImageGrab.grab()
        img = img.convert("RGB")
        img.thumbnail((1280, 720))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=78, optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return {
            "ok": True,
            "message": f"Captured laptop screen ({img.width}x{img.height}).",
            "data": {"image_base64": b64, "mime": "image/jpeg"},
        }
    except Exception as exc:
        return {"ok": False, "message": f"Screenshot failed: {exc}"}


def execute_power_action(action: str, confirmed: bool) -> dict[str, Any]:
    if not confirmed:
        return {
            "ok": False,
            "message": f"Refused '{action}' because confirmed=true was not provided.",
        }
    if not _is_windows():
        return {"ok": False, "message": f"Power action '{action}' only runs on Windows."}

    commands: dict[str, list[str]] = {
        "lock_pc": ["rundll32.exe", "user32.dll,LockWorkStation"],
        "sleep_pc": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
        "restart_pc": ["shutdown.exe", "/r", "/t", "10", "/c", "JARVIS requested restart"],
        "shutdown_pc": ["shutdown.exe", "/s", "/t", "10", "/c", "JARVIS requested shutdown"],
    }
    cmd = commands.get(action)
    if not cmd:
        return {"ok": False, "message": f"Unknown power action '{action}'."}

    try:
        subprocess.Popen(cmd, shell=False)
        labels = {
            "lock_pc": "Locking your laptop.",
            "sleep_pc": "Putting your laptop to sleep.",
            "restart_pc": "Restarting your laptop in 10 seconds.",
            "shutdown_pc": "Shutting down your laptop in 10 seconds.",
        }
        return {"ok": True, "message": labels[action]}
    except Exception as exc:
        return {"ok": False, "message": f"Failed to run {action}: {exc}"}


def execute_action(action: str, params: dict[str, Any], confirmed: bool = False) -> dict[str, Any]:
    act = (action or "").strip().lower()
    params = params if isinstance(params, dict) else {}

    if act == "open_app":
        return open_app(str(params.get("target", "")))
    if act == "close_app":
        return close_app(str(params.get("target", "")), confirmed=bool(confirmed))
    if act == "open_folder":
        return open_folder(str(params.get("target", "")))
    if act == "open_url":
        return open_url(str(params.get("url", "")))
    if act == "search_web":
        return search_web(str(params.get("engine", "google")), str(params.get("query", "")))
    if act == "write_project_file":
        return write_project_file(
            path=str(params.get("path", "")),
            content=str(params.get("content", "")),
        )
    if act == "list_project_files":
        return list_project_files()
    if act in {"preview_file", "open_in_browser"}:
        return preview_file(str(params.get("path", "")))
    if act == "create_note":
        # Safe legacy redirect: keep notes inside workspace/notes/
        raw_title = re.sub(r"[^a-zA-Z0-9\-_]+", "-", str(params.get("title", "note")).strip().lower()).strip("-_") or "note"
        return write_project_file(f"notes/{raw_title[:50]}.md", str(params.get("content", "")))
    if act in MEDIA_KEYS:
        return press_media_key(act)
    if act == "get_system_status":
        return get_system_status()
    if act == "read_clipboard":
        return read_clipboard()
    if act == "write_clipboard":
        return write_clipboard(str(params.get("text", "")))
    if act == "take_screenshot":
        return take_screenshot()
    if act in DESTRUCTIVE_ACTIONS:
        return execute_power_action(act, confirmed=bool(confirmed))

    return {"ok": False, "message": f"Action '{act}' is not in the allowlist."}
