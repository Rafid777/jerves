"""Windows Local Agent for Personal JARVIS.

Features:
- Global Ctrl+Space push-to-talk hotkey (hold mode or toggle mode via .env).
- Local microphone recording (16kHz mono PCM16 WAV) via sounddevice.
- Sends audio/text to FastAPI backend with Bearer authentication.
- Plays MP3 voice replies natively on Windows using winmm MCI (no heavy audio DLLs).
- Maintains a resilient auto-reconnecting WebSocket connection to /ws/agent for
  remote commands triggered from your Android phone (Xiaomi HyperOS).
"""

from __future__ import annotations

import asyncio
import base64
import ctypes
import inspect
import io
import json
import logging
import os
import platform
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import sounddevice as sd
import websockets
from dotenv import load_dotenv
from pynput import keyboard

from actions import SUPPORTED_CAPABILITIES, execute_action

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("jarvis.agent")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

SERVER_URL = os.getenv("JARVIS_SERVER_URL", "http://127.0.0.1:8000").rstrip("/")
API_KEY = os.getenv("JARVIS_API_KEY", "").strip()
AGENT_ID = os.getenv("JARVIS_AGENT_ID", "windows-pc").strip()
HOTKEY_MODE = os.getenv("HOTKEY_MODE", "hold").strip().lower()  # 'hold' or 'toggle'
SAMPLE_RATE = int(os.getenv("SAMPLE_RATE", "16000"))
MIN_RECORD_SECONDS = float(os.getenv("MIN_RECORD_SECONDS", "0.35"))
MAX_RECORD_SECONDS = float(os.getenv("MAX_RECORD_SECONDS", "25.0"))


def _build_ws_url(http_url: str) -> str:
    if http_url.startswith("https://"):
        return "wss://" + http_url[len("https://") :] + "/ws/agent"
    if http_url.startswith("http://"):
        return "ws://" + http_url[len("http://") :] + "/ws/agent"
    return http_url + "/ws/agent"


WS_URL = os.getenv("JARVIS_WS_URL", _build_ws_url(SERVER_URL)).strip()


# ---------------------------------------------------------------------------
# Native Windows MP3 playback (zero external codec dependencies)
# ---------------------------------------------------------------------------

_audio_lock = threading.Lock()


def play_mp3_bytes(mp3_bytes: bytes) -> None:
    """Play MP3 reply bytes cleanly on Windows using winmm MCI."""
    if not mp3_bytes:
        return
    if os.name != "nt":
        logger.info("Skipping MCI playback on non-Windows OS (%d bytes).", len(mp3_bytes))
        return

    with _audio_lock:
        temp_path: str | None = None
        alias = f"jarvis_reply_{int(time.time() * 1000)}"
        mci = ctypes.windll.winmm.mciSendStringW
        try:
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
                tmp.write(mp3_bytes)
                temp_path = tmp.name

            mci(f'open "{temp_path}" type mpegvideo alias {alias}', None, 0, None)
            mci(f"play {alias} wait", None, 0, None)
        except Exception as exc:
            logger.warning("Audio playback failed: %s", exc)
        finally:
            try:
                mci(f"close {alias}", None, 0, None)
            except Exception:
                pass
            if temp_path and os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass


def play_beep(freq: int = 880, duration_ms: int = 90) -> None:
    """Short subtle audio cue when recording starts/stops on Windows."""
    if os.name != "nt":
        return
    try:
        import winsound

        winsound.Beep(freq, duration_ms)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Audio recorder (sounddevice -> in-memory PCM16 WAV)
# ---------------------------------------------------------------------------

class VoiceRecorder:
    """Thread-safe microphone capture writing 16kHz mono WAV bytes."""

    def __init__(self, sample_rate: int = 16000) -> None:
        self.sample_rate = sample_rate
        self._lock = threading.Lock()
        self._frames: list[np.ndarray] = []
        self._stream: sd.InputStream | None = None
        self._started_at: float = 0.0
        self.is_recording = False

    def _callback(self, indata: np.ndarray, _frames: int, _time_info: Any, status: Any) -> None:
        if status:
            logger.debug("Audio input status: %s", status)
        if self.is_recording:
            self._frames.append(indata.copy())

    def start(self) -> bool:
        with self._lock:
            if self.is_recording:
                return False
            self._frames = []
            try:
                self._stream = sd.InputStream(
                    samplerate=self.sample_rate,
                    channels=1,
                    dtype="int16",
                    callback=self._callback,
                )
                self._stream.start()
                self.is_recording = True
                self._started_at = time.monotonic()
                logger.info("[REC] Listening... (release Ctrl+Space to send)" if HOTKEY_MODE == "hold" else "[REC] Listening... (press Ctrl+Space to stop)")
                threading.Thread(target=play_beep, args=(760, 70), daemon=True).start()
                return True
            except Exception as exc:
                logger.error("Failed to open microphone: %s", exc)
                self._stream = None
                self.is_recording = False
                return False

    def stop(self) -> tuple[bytes, float]:
        with self._lock:
            if not self.is_recording:
                return b"", 0.0
            self.is_recording = False
            duration = max(0.0, time.monotonic() - self._started_at)
            stream = self._stream
            self._stream = None
            frames = list(self._frames)
            self._frames = []

        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

        threading.Thread(target=play_beep, args=(520, 70), daemon=True).start()

        if duration < MIN_RECORD_SECONDS or not frames:
            logger.info("Recording too short (%.2fs); discarded.", duration)
            return b"", duration

        pcm = np.concatenate(frames, axis=0)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)  # int16
            wf.setframerate(self.sample_rate)
            wf.writeframes(pcm.tobytes())
        return buf.getvalue(), duration


# ---------------------------------------------------------------------------
# Backend REST sender
# ---------------------------------------------------------------------------

def send_voice_to_server(wav_bytes: bytes, duration: float) -> None:
    """Upload recorded WAV bytes to /api/voice and play the spoken reply."""
    if not API_KEY:
        logger.error("JARVIS_API_KEY is missing in pc_agent/.env")
        return

    logger.info("[SEND] Sending %.2fs audio (%d KB) to %s...", duration, len(wav_bytes) // 1024, SERVER_URL)
    headers = {"Authorization": f"Bearer {API_KEY}"}
    files = {"audio": ("command.wav", wav_bytes, "audio/wav")}
    data = {"source": "pc_agent", "include_audio": "true"}

    try:
        with httpx.Client(timeout=45.0) as client:
            resp = client.post(f"{SERVER_URL}/api/voice", headers=headers, files=files, data=data)
        if resp.status_code != 200:
            logger.error("Server error (%d): %s", resp.status_code, resp.text)
            return
        payload = resp.json()
    except Exception as exc:
        logger.error("Failed reaching JARVIS server: %s", exc)
        return

    transcript = payload.get("transcript", "")
    reply = payload.get("reply", "")
    if transcript:
        logger.info("[YOU] %s", transcript)
    if reply:
        logger.info("[JARVIS] %s", reply)
    if payload.get("pending_confirmation"):
        pc = payload["pending_confirmation"]
        logger.warning("[CONFIRM NEEDED] %s (say 'yes confirm' or 'cancel')", pc.get("summary"))

    audio_b64 = payload.get("audio_base64")
    if audio_b64:
        mp3_bytes = base64.b64decode(audio_b64)
        play_mp3_bytes(mp3_bytes)


# ---------------------------------------------------------------------------
# Global Ctrl+Space Push-to-Talk listener
# ---------------------------------------------------------------------------

class HotkeyController:
    """Handles global Ctrl+Space across hold-to-talk and toggle-to-talk modes."""

    def __init__(self, recorder: VoiceRecorder) -> None:
        self.recorder = recorder
        self._ctrl_keys: set[keyboard.Key] = set()
        self._space_down = False
        self._busy_sending = threading.Lock()
        self._max_timer: threading.Timer | None = None

    @staticmethod
    def _is_ctrl(key: keyboard.Key | keyboard.KeyCode) -> bool:
        return key in {keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r}

    def _schedule_max_stop(self) -> None:
        self._cancel_max_timer()
        self._max_timer = threading.Timer(MAX_RECORD_SECONDS, self._finish_and_send)
        self._max_timer.daemon = True
        self._max_timer.start()

    def _cancel_max_timer(self) -> None:
        if self._max_timer is not None:
            self._max_timer.cancel()
            self._max_timer = None

    def _finish_and_send(self) -> None:
        self._cancel_max_timer()
        wav_bytes, duration = self.recorder.stop()
        if not wav_bytes:
            return
        if not self._busy_sending.acquire(blocking=False):
            logger.info("Still processing previous command; dropping duplicate clip.")
            return

        def _worker() -> None:
            try:
                send_voice_to_server(wav_bytes, duration)
            finally:
                self._busy_sending.release()

        threading.Thread(target=_worker, daemon=True).start()

    def on_press(self, key: keyboard.Key | keyboard.KeyCode) -> None:
        if self._is_ctrl(key):
            self._ctrl_keys.add(key)  # type: ignore[arg-type]
            return

        if key == keyboard.Key.space and self._ctrl_keys and not self._space_down:
            self._space_down = True
            if HOTKEY_MODE == "toggle":
                if self.recorder.is_recording:
                    self._finish_and_send()
                elif self.recorder.start():
                    self._schedule_max_stop()
            else:
                if self.recorder.start():
                    self._schedule_max_stop()

    def on_release(self, key: keyboard.Key | keyboard.KeyCode) -> None:
        if self._is_ctrl(key):
            self._ctrl_keys.discard(key)  # type: ignore[arg-type]
            if HOTKEY_MODE == "hold" and self.recorder.is_recording and not self._ctrl_keys:
                self._finish_and_send()
            return

        if key == keyboard.Key.space:
            self._space_down = False
            if HOTKEY_MODE == "hold" and self.recorder.is_recording:
                self._finish_and_send()

    def run_forever(self) -> None:
        logger.info("Global hotkey ready: Ctrl+Space (mode=%s)", HOTKEY_MODE)
        with keyboard.Listener(on_press=self.on_press, on_release=self.on_release) as listener:
            listener.join()


# ---------------------------------------------------------------------------
# WebSocket remote command listener (auto-reconnect loop)
# ---------------------------------------------------------------------------

def _ws_header_kwarg() -> str:
    """Support both websockets>=14 (`additional_headers`) and older (`extra_headers`)."""
    sig = inspect.signature(websockets.connect)
    return "additional_headers" if "additional_headers" in sig.parameters else "extra_headers"


async def _heartbeat_loop(ws: Any) -> None:
    while True:
        await asyncio.sleep(25)
        await ws.send(json.dumps({"type": "ping"}))


async def websocket_worker(stop_event: asyncio.Event) -> None:
    """Connect to /ws/agent with exponential backoff and clean Online/Reconnecting logs."""
    backoff = 1.0
    header_kw = _ws_header_kwarg()

    while not stop_event.is_set():
        try:
            logger.info("[STATUS: RECONNECTING] Connecting to %s", WS_URL)
            connect_kwargs = {
                header_kw: {"Authorization": f"Bearer {API_KEY}"},
                "ping_interval": 20,
                "ping_timeout": 20,
            }
            async with websockets.connect(WS_URL, **connect_kwargs) as ws:
                backoff = 1.0
                logger.info("[STATUS: ONLINE] Connected to JARVIS backend (%s).", platform.node())

                hello = {
                    "type": "hello",
                    "agent_id": AGENT_ID,
                    "hostname": platform.node(),
                    "capabilities": SUPPORTED_CAPABILITIES,
                }
                await ws.send(json.dumps(hello))

                hb_task = asyncio.create_task(_heartbeat_loop(ws))
                try:
                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue

                        msg_type = msg.get("type")
                        if msg_type in {"pong", "hello_ack"}:
                            continue

                        if msg_type == "action":
                            req_id = msg.get("id", "")
                            action = str(msg.get("action", ""))
                            params = msg.get("params") or {}
                            confirmed = bool(msg.get("confirmed", False))
                            if action == "notify":
                                title = str(params.get("title", "JARVIS Reminder"))
                                text = str(params.get("message", ""))
                                logger.info("[ALERT] %s: %s", title, text)
                                audio_b64 = str(params.get("audio_base64", ""))
                                if audio_b64:
                                    threading.Thread(
                                        target=play_mp3_bytes,
                                        args=(base64.b64decode(audio_b64),),
                                        daemon=True,
                                    ).start()
                                else:
                                    threading.Thread(
                                        target=play_beep,
                                        args=(980, 180),
                                        daemon=True,
                                    ).start()
                                result = {"ok": True, "message": f"Notified: {text}"}
                            else:
                                logger.info("[REMOTE] %s %s (confirmed=%s)", action, params, confirmed)
                                result = await asyncio.to_thread(
                                    execute_action, action, params, confirmed
                                )
                                log_msg = result.get("message", "")
                                logger.info("[RESULT] %s -> ok=%s %s", action, result.get("ok"), log_msg)

                            out_payload: dict[str, Any] = {
                                "type": "result",
                                "id": req_id,
                                "action": action,
                                "ok": bool(result.get("ok", False)),
                                "message": str(result.get("message", "")),
                            }
                            if result.get("data") is not None:
                                out_payload["data"] = result["data"]
                            await ws.send(json.dumps(out_payload))
                finally:
                    hb_task.cancel()
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("WebSocket disconnected (%s). Reconnecting in %.1fs...", exc, backoff)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2.0, 30.0)


def main() -> None:
    if not API_KEY or API_KEY == "change-me-to-a-long-random-secret":
        logger.error(
            "Missing JARVIS_API_KEY! Copy pc_agent/.env.example to pc_agent/.env and set the same token as server/.env."
        )
        raise SystemExit(1)

    logger.info("Starting Personal JARVIS Windows Agent")
    logger.info("Server: %s | WebSocket: %s | Hotkey: Ctrl+Space (%s)", SERVER_URL, WS_URL, HOTKEY_MODE)

    recorder = VoiceRecorder(sample_rate=SAMPLE_RATE)
    controller = HotkeyController(recorder)

    # Run global hotkey listener in a background daemon thread
    hotkey_thread = threading.Thread(target=controller.run_forever, daemon=True)
    hotkey_thread.start()

    # Run WebSocket listener on the main asyncio loop
    stop_event = asyncio.Event()
    try:
        asyncio.run(websocket_worker(stop_event))
    except KeyboardInterrupt:
        logger.info("Stopping JARVIS Windows Agent...")
        stop_event.set()


if __name__ == "__main__":
    main()
