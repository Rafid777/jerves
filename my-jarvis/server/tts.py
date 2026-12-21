"""Text-to-speech helper powered by edge-tts with automatic English/Bangla voice selection."""

from __future__ import annotations

import logging
import re

import edge_tts

from config import Settings

logger = logging.getLogger("jarvis.tts")

# Bengali Unicode block U+0980..U+09FF
_BENGALI_RE = re.compile(r"[\u0980-\u09FF]")
_URL_RE = re.compile(r"https?://\S+")
_MARKDOWN_RE = re.compile(r"[*_`#>~\[\]]+")
_WHITESPACE_RE = re.compile(r"\s+")

VOICE_PRESETS: dict[str, str] = {
    "en_british": "en-GB-RyanNeural",
    "en_female": "en-US-AriaNeural",
    "en_male": "en-US-GuyNeural",
    "bn_male": "bn-BD-PradeepNeural",
    "bn_female": "bn-BD-NabanitaNeural",
}


def clean_text_for_speech(text: str) -> str:
    """Strip markdown/URLs so spoken replies sound crisp and natural."""
    cleaned = _URL_RE.sub("the link", text)
    cleaned = _MARKDOWN_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned


def detect_voice(
    text: str,
    settings: Settings,
    preferred_lang: str | None = None,
    voice_override: str | None = None,
) -> str:
    """Pick the best neural voice for Bangla script or English."""
    if preferred_lang == "bn" or _BENGALI_RE.search(text):
        if voice_override in {"bn_male", "bn_female"}:
            return VOICE_PRESETS[voice_override]
        return settings.tts_voice_bn
    if voice_override and voice_override in VOICE_PRESETS:
        return VOICE_PRESETS[voice_override]
    return settings.tts_voice_en


async def synthesize_speech_bytes(
    text: str,
    settings: Settings,
    preferred_lang: str | None = None,
    voice_override: str | None = None,
) -> tuple[bytes, str]:
    """Synthesize text into MP3 bytes using edge-tts with fast reliable fallbacks."""
    spoken = clean_text_for_speech(text)
    if not spoken:
        return b"", settings.tts_voice_en

    primary = detect_voice(
        spoken,
        settings,
        preferred_lang=preferred_lang,
        voice_override=voice_override,
    )
    candidates = [primary]
    for fb in ("en-GB-RyanNeural", "en-US-AriaNeural"):
        if fb not in candidates:
            candidates.append(fb)

    last_err: Exception | None = None
    for voice in candidates:
        chunks: list[bytes] = []
        try:
            communicate = edge_tts.Communicate(
                text=spoken,
                voice=voice,
                rate=settings.tts_rate,
            )
            async for chunk in communicate.stream():
                if chunk.get("type") == "audio" and chunk.get("data"):
                    chunks.append(chunk["data"])
            audio = b"".join(chunks)
            if audio:
                return audio, voice
        except Exception as exc:
            last_err = exc
            logger.warning("edge-tts failed with voice=%s (%s); trying fallback", voice, exc)

    if last_err:
        logger.warning("All edge-tts voices failed: %s", last_err)
    return b"", primary
