"""Audio normalization, validation, and optional ffmpeg fallback conversion."""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger("jarvis.audio")

ALLOWED_AUDIO_MIMES = {
    "audio/webm",
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/mpeg",
    "audio/mp3",
    "audio/ogg",
    "audio/mp4",
    "audio/m4a",
    "audio/x-m4a",
    "audio/aac",
}

_EXT_TO_MIME = {
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "ogg": "audio/ogg",
    "oga": "audio/ogg",
    "opus": "audio/ogg",
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "webm": "audio/webm",
    "aac": "audio/aac",
}

_MIME_TO_EXT = {
    "audio/webm": ".webm",
    "audio/wav": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
}

MIN_AUDIO_BYTES = 1500


def normalize_audio_mime(content_type: str | None, filename: str | None = None) -> str:
    """Strip codec parameters (e.g. ';codecs=opus') and normalize to a Gemini-compatible MIME."""
    raw = (content_type or "").split(";", 1)[0].strip().lower()
    if raw in ALLOWED_AUDIO_MIMES:
        if raw in {"audio/x-wav", "audio/wave"}:
            return "audio/wav"
        if raw in {"audio/m4a", "audio/x-m4a"}:
            return "audio/mp4"
        if raw == "audio/mp3":
            return "audio/mpeg"
        return raw

    ext = (filename or "").lower().rsplit(".", 1)[-1] if filename and "." in filename else ""
    return _EXT_TO_MIME.get(ext, "audio/webm")


def detect_container_hint(data: bytes) -> str | None:
    """Lightweight magic-byte sniff to catch mismatched MIME headers from browsers."""
    if len(data) < 12:
        return None
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return "audio/webm"
    if data[:4] == b"OggS":
        return "audio/ogg"
    if data[:3] == b"ID3" or (data[0] == 0xFF and (data[1] & 0xE0) == 0xE0):
        return "audio/mpeg"
    if data[4:8] == b"ftyp":
        return "audio/mp4"
    return None


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def convert_to_wav_with_ffmpeg(audio_bytes: bytes, source_mime: str = "audio/webm") -> tuple[bytes, str] | None:
    """Convert webm/ogg/m4a/mp4 bytes into clean 16kHz mono PCM16 WAV using ffmpeg if installed."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        logger.info("ffmpeg not installed; skipping audio transcode fallback.")
        return None

    in_ext = _MIME_TO_EXT.get(source_mime, ".webm")
    in_path: Path | None = None
    out_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=in_ext, delete=False) as f_in:
            f_in.write(audio_bytes)
            in_path = Path(f_in.name)
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f_out:
            out_path = Path(f_out.name)

        cmd = [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(in_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "wav",
            str(out_path),
        ]
        res = subprocess.run(cmd, shell=False, capture_output=True, text=True, timeout=15)
        if res.returncode != 0 or not out_path.exists():
            logger.warning("ffmpeg conversion failed: %s", res.stderr.strip()[:240])
            return None

        wav_bytes = out_path.read_bytes()
        if len(wav_bytes) < 512:
            return None
        logger.info(
            "Converted %s (%d bytes) -> audio/wav (%d bytes) via ffmpeg",
            source_mime,
            len(audio_bytes),
            len(wav_bytes),
        )
        return wav_bytes, "audio/wav"
    except Exception as exc:
        logger.warning("ffmpeg fallback error: %s", exc)
        return None
    finally:
        for p in (in_path, out_path):
            if p and p.exists():
                try:
                    p.unlink()
                except OSError:
                    pass


def is_media_invalid_error(exc: Exception) -> bool:
    """Detect Gemini 400 INVALID_ARGUMENT media-decoding failures."""
    msg = str(exc).lower()
    if "invalid_argument" in msg and any(
        kw in msg for kw in ("media", "audio", "empty", "corrupted", "malformed", "unsupported")
    ):
        return True
    if "400" in msg and "unable to process input" in msg:
        return True
    return False
