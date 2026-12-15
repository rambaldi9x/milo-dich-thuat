"""Text-to-Speech (TTS) audio service using edge-tts with gTTS fallback."""

from __future__ import annotations

import asyncio
import io
import logging
from collections import OrderedDict

import edge_tts
from gtts import gTTS

from src.config import AUDIO_RATE_OPTIONS, AUDIO_VOICE_OPTIONS, SUPPORTED_LANGUAGES

logger = logging.getLogger(__name__)

_EDGE_RATE_MAP = {
    "slow": "-20%",
    "normal": "+0%",
    "fast": "+15%",
}


class TTSService:
    """Generates MP3 audio bytes in memory for Vietnamese, English, and Chinese."""

    def __init__(self, max_cache: int = 256) -> None:
        self._max_cache = max_cache
        self._audio_cache: OrderedDict[tuple[str, str, str, str], bytes] = OrderedDict()

    async def synthesize(
        self,
        text: str,
        lang_code: str,
        *,
        voice_gender: str = "female",
        rate: str = "normal",
    ) -> bytes | None:
        cleaned = text.strip()
        if not cleaned or lang_code not in SUPPORTED_LANGUAGES:
            return None

        resolved_voice = voice_gender if voice_gender in AUDIO_VOICE_OPTIONS else "female"
        resolved_rate = rate if rate in AUDIO_RATE_OPTIONS else "normal"

        # Trim extremely long TTS payloads so Telegram audio stays responsive
        if len(cleaned) > 1200:
            cleaned = cleaned[:1200].rstrip()

        cache_key = (lang_code, resolved_voice, resolved_rate, cleaned)
        if cache_key in self._audio_cache:
            self._audio_cache.move_to_end(cache_key)
            return self._audio_cache[cache_key]

        audio = await self._synthesize_edge_tts(
            cleaned,
            lang_code,
            voice_gender=resolved_voice,
            rate=resolved_rate,
        )
        if not audio:
            audio = await self._synthesize_gtts(
                cleaned,
                lang_code,
                slow=(resolved_rate == "slow"),
            )

        if audio:
            self._audio_cache[cache_key] = audio
            self._audio_cache.move_to_end(cache_key)
            while len(self._audio_cache) > self._max_cache:
                self._audio_cache.popitem(last=False)

        return audio

    async def _synthesize_edge_tts(
        self,
        text: str,
        lang_code: str,
        *,
        voice_gender: str = "female",
        rate: str = "normal",
    ) -> bytes | None:
        info = SUPPORTED_LANGUAGES[lang_code]
        primary = info.get("edge_voice_alt") if voice_gender == "male" else info["edge_voice"]
        secondary = info["edge_voice"] if voice_gender == "male" else info.get("edge_voice_alt")
        voices = [v for v in (primary, secondary) if v]
        edge_rate = _EDGE_RATE_MAP.get(rate, "+0%")

        for voice in voices:
            try:
                communicate = edge_tts.Communicate(text=text, voice=voice, rate=edge_rate)
                buffer = bytearray()

                async def _collect() -> bytes:
                    async for chunk in communicate.stream():
                        if chunk.get("type") == "audio":
                            data = chunk.get("data")
                            if data:
                                buffer.extend(data)
                    return bytes(buffer)

                audio_data = await asyncio.wait_for(_collect(), timeout=5.0)
                if audio_data:
                    return audio_data
            except Exception as exc:
                logger.warning("edge-tts failed for %s (%s): %s", lang_code, voice, exc)
        return None

    async def _synthesize_gtts(
        self,
        text: str,
        lang_code: str,
        *,
        slow: bool = False,
    ) -> bytes | None:
        gtts_lang = SUPPORTED_LANGUAGES[lang_code]["gtts_code"]

        def _generate() -> bytes:
            buf = io.BytesIO()
            tts = gTTS(text=text, lang=gtts_lang, slow=slow)
            tts.write_to_fp(buf)
            return buf.getvalue()

        try:
            data = await asyncio.to_thread(_generate)
            return data if data else None
        except Exception as exc:
            logger.warning("gTTS fallback failed for %s: %s", lang_code, exc)
            return None


def is_audio_lang_enabled(
    lang_code: str,
    *,
    audio_lang_mode: str = "auto",
    audio_langs: list[str] | None = None,
) -> bool:
    """Return True when a language is enabled for pronunciation buttons or auto-audio."""
    if audio_lang_mode == "auto":
        return lang_code in SUPPORTED_LANGUAGES
    allowed = set(audio_langs) if audio_langs else set(SUPPORTED_LANGUAGES)
    return lang_code in allowed


def resolve_auto_audio_items(
    *,
    auto_audio: bool,
    audio_langs: list[str],
    source_lang: str,
    original_text: str,
    corrected_source: str | None,
    mode: str,
    target_spoken_items: list[tuple[str, str]],
    audio_lang_mode: str = "custom",
) -> list[tuple[str, str]]:
    """Filter target spoken items by user's audio language preference (falling back to source if needed)."""
    if not auto_audio:
        return []
    if audio_lang_mode == "auto":
        return [(lang, txt) for lang, txt in target_spoken_items if txt]
    allowed = set(audio_langs) if audio_langs else set(SUPPORTED_LANGUAGES)
    selected = [(lang, txt) for lang, txt in target_spoken_items if lang in allowed and txt]
    if not selected and source_lang in allowed:
        fallback_src = (
            corrected_source
            if (mode in {"grammar", "both"} and corrected_source)
            else original_text
        )
        if fallback_src:
            selected.append((source_lang, fallback_src))
    return selected
