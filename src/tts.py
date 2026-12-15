"""Text-to-Speech (TTS) audio service using edge-tts with gTTS fallback."""

from __future__ import annotations

import asyncio
import io
import logging
from collections import OrderedDict

import edge_tts
from gtts import gTTS

from src.config import SUPPORTED_LANGUAGES

logger = logging.getLogger(__name__)


class TTSService:
    """Generates MP3 audio bytes in memory for Vietnamese, English, and Chinese."""

    def __init__(self, max_cache: int = 256) -> None:
        self._max_cache = max_cache
        self._audio_cache: OrderedDict[tuple[str, str], bytes] = OrderedDict()

    async def synthesize(self, text: str, lang_code: str) -> bytes | None:
        cleaned = text.strip()
        if not cleaned or lang_code not in SUPPORTED_LANGUAGES:
            return None

        # Trim extremely long TTS payloads so Telegram audio stays responsive
        if len(cleaned) > 1200:
            cleaned = cleaned[:1200].rstrip()

        cache_key = (lang_code, cleaned)
        if cache_key in self._audio_cache:
            self._audio_cache.move_to_end(cache_key)
            return self._audio_cache[cache_key]

        audio = await self._synthesize_edge_tts(cleaned, lang_code)
        if not audio:
            audio = await self._synthesize_gtts(cleaned, lang_code)

        if audio:
            self._audio_cache[cache_key] = audio
            self._audio_cache.move_to_end(cache_key)
            while len(self._audio_cache) > self._max_cache:
                self._audio_cache.popitem(last=False)

        return audio

    async def _synthesize_edge_tts(self, text: str, lang_code: str) -> bytes | None:
        info = SUPPORTED_LANGUAGES[lang_code]
        voices = [info["edge_voice"]]
        if info.get("edge_voice_alt"):
            voices.append(info["edge_voice_alt"])

        for voice in voices:
            try:
                communicate = edge_tts.Communicate(text=text, voice=voice)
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

    async def _synthesize_gtts(self, text: str, lang_code: str) -> bytes | None:
        gtts_lang = SUPPORTED_LANGUAGES[lang_code]["gtts_code"]

        def _generate() -> bytes:
            buf = io.BytesIO()
            tts = gTTS(text=text, lang=gtts_lang)
            tts.write_to_fp(buf)
            return buf.getvalue()

        try:
            data = await asyncio.to_thread(_generate)
            return data if data else None
        except Exception as exc:
            logger.warning("gTTS fallback failed for %s: %s", lang_code, exc)
            return None
