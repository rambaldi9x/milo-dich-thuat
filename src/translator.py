"""Translation and grammar-correction services for Milo Dịch Thuật."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field, replace

import httpx
from deep_translator import GoogleTranslator

from src.config import SUPPORTED_LANGUAGES, Settings
from src.language import detect_language, normalize_lang_code

logger = logging.getLogger(__name__)

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


@dataclass
class TargetTranslation:
    target_lang: str
    normal_text: str | None = None
    grammar_text: str | None = None
    pinyin: str | None = None
    grammar_note: str | None = None


@dataclass
class TranslationResult:
    source_lang: str
    original_text: str
    corrected_source: str | None = None
    source_grammar_note: str | None = None
    translations: list[TargetTranslation] = field(default_factory=list)
    used_ai: bool = False


class TranslatorService:
    """Provides normal translation, grammar-corrected translation, and AI/free fallbacks."""

    _BING_LANG_MAP = {"vi": "vi", "en": "en", "zh-CN": "zh-Hans"}
    _BROWSER_HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        )
    }

    def __init__(self, settings: Settings, max_cache: int = 256) -> None:
        self._settings = settings
        self._bing_creds: tuple[str, str, str, float] | None = None
        self._bing_lock = asyncio.Lock()
        self._max_cache = max_cache
        self._result_cache: OrderedDict[tuple, TranslationResult] = OrderedDict()
        self._api_client_entry: tuple[httpx.AsyncClient, asyncio.AbstractEventLoop] | None = None
        self._browser_client_entry: tuple[httpx.AsyncClient, asyncio.AbstractEventLoop] | None = None

    async def _get_client(self, *, browser: bool = False) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        entry = self._browser_client_entry if browser else self._api_client_entry
        if entry is not None:
            client, client_loop = entry
            if client_loop is loop and not client.is_closed:
                return client

        client = httpx.AsyncClient(
            timeout=12.0,
            headers=self._BROWSER_HEADERS if browser else None,
            follow_redirects=browser,
        )
        if browser:
            self._browser_client_entry = (client, loop)
        else:
            self._api_client_entry = (client, loop)
        return client

    async def aclose(self) -> None:
        """Close pooled HTTP clients if open on the current event loop."""
        for attr in ("_api_client_entry", "_browser_client_entry"):
            entry = getattr(self, attr, None)
            if entry is not None:
                client, client_loop = entry
                try:
                    if not client.is_closed and client_loop is asyncio.get_running_loop():
                        await client.aclose()
                except Exception:
                    pass
                setattr(self, attr, None)

    @staticmethod
    def _clone_result(result: TranslationResult, *, mode_filter: str | None = None) -> TranslationResult:
        cloned_items: list[TargetTranslation] = []
        for item in result.translations:
            if mode_filter == "normal":
                cloned_items.append(
                    TargetTranslation(
                        target_lang=item.target_lang,
                        normal_text=item.normal_text or item.grammar_text,
                        grammar_text=None,
                        pinyin=None,
                        grammar_note=None,
                    )
                )
            elif mode_filter == "grammar":
                cloned_items.append(
                    TargetTranslation(
                        target_lang=item.target_lang,
                        normal_text=None,
                        grammar_text=item.grammar_text or item.normal_text,
                        pinyin=item.pinyin,
                        grammar_note=item.grammar_note,
                    )
                )
            else:
                cloned_items.append(replace(item))
        return TranslationResult(
            source_lang=result.source_lang,
            original_text=result.original_text,
            corrected_source=None if mode_filter == "normal" else result.corrected_source,
            source_grammar_note=None if mode_filter == "normal" else result.source_grammar_note,
            translations=cloned_items,
            used_ai=False if mode_filter == "normal" else result.used_ai,
        )

    def _cache_scope(self, ai_enabled: bool | None = None) -> str:
        active_ai = self._settings.has_ai_provider() if ai_enabled is None else ai_enabled
        if not active_ai:
            return "free"
        return f"{self._settings.translation_provider}:{self._settings.gemini_model}:{self._settings.openai_model}"

    def _get_cached_result(
        self,
        text: str,
        source_lang: str,
        target_langs: list[str],
        mode: str,
        *,
        ai_enabled: bool | None = None,
    ) -> TranslationResult | None:
        scope = self._cache_scope(ai_enabled)
        targets_key = tuple(target_langs)
        exact_key = (text, source_lang, targets_key, mode, scope)
        if exact_key in self._result_cache:
            self._result_cache.move_to_end(exact_key)
            return self._clone_result(self._result_cache[exact_key])

        if mode in {"normal", "grammar"}:
            both_key = (text, source_lang, targets_key, "both", scope)
            if both_key in self._result_cache:
                self._result_cache.move_to_end(both_key)
                return self._clone_result(self._result_cache[both_key], mode_filter=mode)
        return None

    def _store_cached_result(
        self,
        text: str,
        source_lang: str,
        target_langs: list[str],
        mode: str,
        result: TranslationResult,
        *,
        ai_enabled: bool | None = None,
    ) -> None:
        if not result.translations:
            return
        key = (text, source_lang, tuple(target_langs), mode, self._cache_scope(ai_enabled))
        self._result_cache[key] = self._clone_result(result)
        self._result_cache.move_to_end(key)
        while len(self._result_cache) > self._max_cache:
            self._result_cache.popitem(last=False)

    async def translate(
        self,
        text: str,
        source_lang: str,
        target_langs: list[str],
        mode: str,
        *,
        bypass_cache: bool = False,
        use_ai: bool | None = None,
    ) -> TranslationResult:
        cleaned = text.strip()
        if not cleaned or not target_langs:
            return TranslationResult(source_lang=source_lang, original_text=cleaned)
        if len(cleaned) > 4000:
            cleaned = cleaned[:4000].rstrip()

        ai_enabled = (
            self._settings.has_ai_provider()
            if use_ai is None
            else (bool(use_ai) and self._settings.has_ai_provider())
        )

        if not bypass_cache:
            cached = self._get_cached_result(
                cleaned,
                source_lang,
                target_langs,
                mode,
                ai_enabled=ai_enabled,
            )
            if cached is not None:
                return cached

        result = TranslationResult(
            source_lang=source_lang,
            original_text=cleaned,
        )

        # 1) Normal + Grammar execution (parallel when both & AI provider is active)
        normal_map: dict[str, str] = {}
        grammar_data: dict | None = None

        if mode == "both" and ai_enabled:
            normal_res, grammar_res = await asyncio.gather(
                self._translate_normal_batch(cleaned, source_lang, target_langs, allow_ai_fallback=False),
                self._translate_with_ai(cleaned, source_lang, target_langs),
            )
            normal_map = normal_res
            grammar_data = grammar_res
            if grammar_data is not None:
                result.used_ai = True
            else:
                grammar_data = await self._translate_grammar_free(cleaned, source_lang, target_langs)
            result.corrected_source = grammar_data.get("corrected_source")
            result.source_grammar_note = grammar_data.get("source_grammar_note")
        else:
            if mode in {"normal", "both"}:
                normal_map = await self._translate_normal_batch(
                    cleaned,
                    source_lang,
                    target_langs,
                    allow_ai_fallback=ai_enabled,
                )

            if mode in {"grammar", "both"}:
                if ai_enabled:
                    grammar_data = await self._translate_with_ai(cleaned, source_lang, target_langs)
                    if grammar_data is not None:
                        result.used_ai = True

                if grammar_data is None:
                    grammar_data = await self._translate_grammar_free(cleaned, source_lang, target_langs)

                result.corrected_source = grammar_data.get("corrected_source")
                result.source_grammar_note = grammar_data.get("source_grammar_note")

        grammar_targets = (grammar_data or {}).get("targets", {})

        for lang in target_langs:
            g_item = grammar_targets.get(lang, {})
            normal_txt = normal_map.get(lang)
            grammar_txt = g_item.get("text")

            # If free translators failed on Cloud IP and returned original text, use AI literal text
            if (not normal_txt or (normal_txt == cleaned and lang != source_lang)) and g_item.get("normal_text"):
                normal_txt = g_item["normal_text"]

            # If normal mode failed or wasn't run in 'both', keep clean data
            if mode == "normal" and not normal_txt:
                normal_txt = await self._google_translate(
                    cleaned,
                    source_lang,
                    lang,
                    allow_ai_fallback=ai_enabled,
                )

            result.translations.append(
                TargetTranslation(
                    target_lang=lang,
                    normal_text=normal_txt,
                    grammar_text=grammar_txt,
                    pinyin=g_item.get("pinyin"),
                    grammar_note=g_item.get("note"),
                )
            )

        self._store_cached_result(
            cleaned,
            source_lang,
            target_langs,
            mode,
            result,
            ai_enabled=ai_enabled,
        )
        return result

    async def _translate_normal_batch(
        self,
        text: str,
        source_lang: str,
        target_langs: list[str],
        *,
        allow_ai_fallback: bool = True,
    ) -> dict[str, str]:
        async def _run_one(lang: str) -> str:
            if allow_ai_fallback:
                return await self._google_translate(text, source_lang, lang)
            return await self._google_translate(text, source_lang, lang, allow_ai_fallback=False)

        tasks = [_run_one(lang) for lang in target_langs]
        outputs = await asyncio.gather(*tasks, return_exceptions=True)
        mapped: dict[str, str] = {}
        for lang, out in zip(target_langs, outputs):
            if isinstance(out, Exception):
                logger.warning("Google translate failed for %s -> %s: %s", source_lang, lang, out)
                mapped[lang] = text
            else:
                mapped[lang] = out
        return mapped

    async def _google_translate(
        self,
        text: str,
        source_lang: str,
        target_lang: str,
        *,
        allow_ai_fallback: bool = True,
    ) -> str:
        src_code = SUPPORTED_LANGUAGES[source_lang]["google_code"]
        tgt_code = SUPPORTED_LANGUAGES[target_lang]["google_code"]

        # 1) Fast async Google Translate GTX endpoint
        try:
            client = await self._get_client(browser=True)
            resp = await client.get(
                "https://translate.googleapis.com/translate_a/single",
                params={
                    "client": "gtx",
                    "sl": src_code,
                    "tl": tgt_code,
                    "dt": "t",
                    "q": text,
                },
                timeout=4.0,
            )
            resp.raise_for_status()
            data = resp.json()
            if isinstance(data, list) and data and isinstance(data[0], list):
                translated = "".join(
                    str(seg[0]) for seg in data[0] if isinstance(seg, list) and seg and seg[0]
                ).strip()
                if translated:
                    return translated
        except Exception as exc:
            logger.debug("Google GTX translate failed for %s -> %s: %s", source_lang, target_lang, exc)

        # 2) Fallback: Google clients5 dict-chrome-ex endpoint
        try:
            client = await self._get_client(browser=True)
            resp = await client.get(
                "https://clients5.google.com/translate_a/t",
                params={
                    "client": "dict-chrome-ex",
                    "sl": src_code,
                    "tl": tgt_code,
                    "q": text,
                },
                timeout=4.0,
            )
            resp.raise_for_status()
            data = resp.json()
            translated = self._extract_clients5_text(data)
            if translated:
                return translated
        except Exception as exc:
            logger.debug("Google clients5 translate failed for %s -> %s: %s", source_lang, target_lang, exc)

        # 3) Fallback: Bing Translator
        bing_text = await self._bing_translate(text, source_lang, target_lang)
        if bing_text:
            return bing_text

        # 4) Fallback: MyMemory API (free, no key needed)
        mm_src = SUPPORTED_LANGUAGES[source_lang]["mymemory_code"]
        mm_tgt = SUPPORTED_LANGUAGES[target_lang]["mymemory_code"]
        try:
            client = await self._get_client(browser=False)
            resp = await client.get(
                "https://api.mymemory.translated.net/get",
                params={"q": text[:500], "langpair": f"{mm_src}|{mm_tgt}"},
                timeout=4.0,
            )
            resp.raise_for_status()
            data = resp.json()
            translated = str(data.get("responseData", {}).get("translatedText") or "").strip()
            if translated and translated.upper() != "QUERY LENGTH LIMIT EXCEEDED. MAX ALLOWED QUERY : 500 CHARS":
                return translated
        except Exception as exc:
            logger.warning("MyMemory fallback failed for %s -> %s: %s", source_lang, target_lang, exc)

        # 5) Fallback: deep-translator GoogleTranslator (skip if GTX already failed in AI mode to save latency)
        if not (allow_ai_fallback and self._settings.has_ai_provider()):
            try:
                translated = await asyncio.wait_for(
                    asyncio.to_thread(
                        lambda: GoogleTranslator(source=src_code, target=tgt_code).translate(text)
                    ),
                    timeout=4.0,
                )
                if translated:
                    return translated
            except Exception as exc:
                logger.debug("Fallback GoogleTranslator failed for %s -> %s: %s", source_lang, target_lang, exc)

        # 6) Final fallback: AI literal translation when free endpoints are rate-limited on Cloud
        if allow_ai_fallback and self._settings.has_ai_provider():
            ai_literal = await self._translate_literal_with_ai(text, source_lang, target_lang)
            if ai_literal:
                return ai_literal

        return text

    @staticmethod
    def _extract_clients5_text(data: object) -> str:
        if isinstance(data, list) and data:
            if isinstance(data[0], str):
                return "".join(str(x) for x in data if isinstance(x, str)).strip()
            if isinstance(data[0], list):
                return "".join(
                    str(seg[0]) for seg in data[0] if isinstance(seg, list) and seg and seg[0]
                ).strip()
        if isinstance(data, dict) and data.get("sentences"):
            return "".join(
                str(s.get("trans", "")) for s in data["sentences"] if isinstance(s, dict)
            ).strip()
        return ""

    async def _get_bing_creds(self, client: httpx.AsyncClient, force_refresh: bool = False) -> tuple[str, str, str] | None:
        now = time.monotonic()
        if not force_refresh and self._bing_creds and (now - self._bing_creds[3]) < 600:
            ig, key, token, _ = self._bing_creds
            return ig, key, token

        async with self._bing_lock:
            now = time.monotonic()
            if not force_refresh and self._bing_creds and (now - self._bing_creds[3]) < 600:
                ig, key, token, _ = self._bing_creds
                return ig, key, token

            resp = await client.get("https://www.bing.com/translator")
            resp.raise_for_status()
            ig_match = re.search(r'IG:"([^"]+)"', resp.text)
            tok_match = re.search(r'params_AbusePreventionHelper\s*=\s*\[(\d+),"([^"]+)"', resp.text)
            if not ig_match or not tok_match:
                return None
            ig, key, token = ig_match.group(1), tok_match.group(1), tok_match.group(2)
            self._bing_creds = (ig, key, token, time.monotonic())
            return ig, key, token

    async def _bing_translate(self, text: str, source_lang: str, target_lang: str) -> str | None:
        src = self._BING_LANG_MAP.get(source_lang, source_lang)
        tgt = self._BING_LANG_MAP.get(target_lang, target_lang)
        try:
            client = await self._get_client(browser=True)
            creds = await self._get_bing_creds(client)
            if not creds:
                return None
            ig, key, token = creds
            resp = await client.post(
                f"https://www.bing.com/ttranslatev3?isVertical=1&&IG={ig}&IID=translator.5023.1",
                headers={"Origin": "https://www.bing.com", "Referer": "https://www.bing.com/translator"},
                data={"fromLang": src, "to": tgt, "text": text, "token": token, "key": key},
                timeout=10.0,
            )
            if resp.status_code in {401, 403}:
                creds = await self._get_bing_creds(client, force_refresh=True)
                if not creds:
                    return None
                ig, key, token = creds
                resp = await client.post(
                    f"https://www.bing.com/ttranslatev3?isVertical=1&&IG={ig}&IID=translator.5023.1",
                    headers={"Origin": "https://www.bing.com", "Referer": "https://www.bing.com/translator"},
                    data={"fromLang": src, "to": tgt, "text": text, "token": token, "key": key},
                    timeout=10.0,
                )
            resp.raise_for_status()
            payload = resp.json()
            if isinstance(payload, list) and payload:
                translations = payload[0].get("translations") or []
                if translations and translations[0].get("text"):
                    return str(translations[0]["text"]).strip()
        except Exception as exc:
            logger.warning("Bing translate fallback failed for %s -> %s: %s", source_lang, target_lang, exc)
        return None

    async def _call_ai_raw(self, prompt: str) -> str | None:
        provider = self._settings.translation_provider
        if provider in {"free", "none"}:
            return None

        has_gemini = self._settings.has_real_gemini_key()
        has_openai = self._settings.has_real_openai_key()

        if provider == "openai":
            if has_openai:
                out = await self._call_openai(prompt)
                if out:
                    return out
            if has_gemini:
                return await self._call_gemini(prompt)
            return None

        if has_gemini:
            out = await self._call_gemini(prompt)
            if out:
                return out
        if has_openai:
            return await self._call_openai(prompt)
        return None

    @staticmethod
    def _parse_json_dict(raw: str) -> dict | None:
        cleaned = _CODE_FENCE_RE.sub("", raw.strip()).strip()
        for candidate in (cleaned,):
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
        return None

    async def _translate_literal_with_ai(
        self,
        text: str,
        source_lang: str,
        target_lang: str,
    ) -> str | None:
        src_name = SUPPORTED_LANGUAGES[source_lang]["name"]
        tgt_name = SUPPORTED_LANGUAGES[target_lang]["name"]
        prompt = (
            f"Translate the following text directly and literally from {src_name} ({source_lang}) "
            f"to {tgt_name} ({target_lang}) without changing its tone or adding explanations. "
            'Return ONLY valid JSON: {"translation": "..."}\n\n'
            f"Text:\n{text}"
        )
        raw = await self._call_ai_raw(prompt)
        if not raw:
            return None
        parsed = self._parse_json_dict(raw)
        if parsed and parsed.get("translation"):
            return str(parsed["translation"]).strip()
        return None

    async def _translate_with_ai(
        self,
        text: str,
        source_lang: str,
        target_langs: list[str],
    ) -> dict | None:
        prompt = self._build_ai_prompt(text, source_lang, target_langs)
        raw_json = await self._call_ai_raw(prompt)
        if not raw_json:
            return None

        return self._parse_ai_json(raw_json, text, target_langs)

    def _build_ai_prompt(self, text: str, source_lang: str, target_langs: list[str]) -> str:
        src_name = SUPPORTED_LANGUAGES[source_lang]["name"]
        target_desc = ", ".join(
            f'"{code}" ({SUPPORTED_LANGUAGES[code]["name"]})' for code in target_langs
        )
        return (
            "Bạn là trợ lý dịch thuật chuyên nghiệp tên 'Milo Dịch Thuật' chuyên 3 ngôn ngữ: "
            "Tiếng Việt (vi), Tiếng Anh (en), Tiếng Trung Giản thể (zh-CN).\n"
            f"Ngôn ngữ gốc của văn bản: {src_name} ({source_lang}).\n"
            f"Các ngôn ngữ đích cần dịch: {target_desc}.\n\n"
            "Nhiệm vụ:\n"
            "1. Kiểm tra và sửa lỗi chính tả, dấu câu, thì/ngữ pháp của văn bản gốc để câu gốc chuẩn ngữ pháp nhất "
            "(giữ nguyên ý nghĩa ban đầu).\n"
            "2. Dịch văn bản đã chuẩn hóa sang từng ngôn ngữ đích với ngữ pháp chuẩn xác, câu văn tự nhiên như người bản xứ.\n"
            "3. Nếu ngôn ngữ đích là 'zh-CN', cung cấp thêm phiên âm Pinyin chính xác.\n"
            "4. Viết ghi chú ngắn gọn bằng Tiếng Việt giải thích điểm ngữ pháp đã sửa (nếu có).\n\n"
            "Trả về DUY NHẤT JSON hợp lệ theo đúng cấu trúc:\n"
            "{\n"
            '  "corrected_source": "câu gốc sau khi sửa chuẩn ngữ pháp",\n'
            '  "source_grammar_note": "giải thích ngắn bằng Tiếng Việt (hoặc \\"Câu gốc đã chuẩn ngữ pháp.\\")",\n'
            '  "targets": {\n'
            '    "<target_code>": {\n'
            '      "normal_text": "bản dịch thông thường sát nghĩa gốc",\n'
            '      "text": "bản dịch chuẩn ngữ pháp",\n'
            '      "pinyin": "chỉ điền nếu target_code là zh-CN, còn lại null",\n'
            '      "note": "ghi chú ngắn về ngữ pháp/cách dùng tự nhiên bằng Tiếng Việt (hoặc null)"\n'
            "    }\n"
            "  }\n"
            "}\n\n"
            f"Văn bản gốc:\n{text}"
        )

    def _gemini_candidate_models(self, *, multimodal: bool = False) -> list[str]:
        pool = (
            self._settings.gemini_model,
            "gemini-3.1-flash-lite-preview",
            "gemini-3-flash-preview",
            "gemini-2.5-flash" if multimodal else "gemini-3.5-flash-lite",
            "gemini-flash-latest" if multimodal else "gemini-flash-lite-latest",
        )
        candidate_models: list[str] = []
        for m in pool:
            if m and m not in candidate_models:
                candidate_models.append(m)
        return candidate_models

    async def _call_gemini(self, prompt: str) -> str | None:
        return await self._call_gemini_parts([{"text": prompt}], multimodal=False)

    async def _call_gemini_parts(self, parts: list[dict], *, multimodal: bool = False) -> str | None:
        if not self._settings.has_real_gemini_key():
            return None
        api_key = self._settings.gemini_api_key

        candidate_models = self._gemini_candidate_models(multimodal=multimodal)
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
            },
        }

        client = await self._get_client(browser=False)
        timeout = 20.0 if multimodal else 12.0
        for model in candidate_models:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/models/"
                f"{model}:generateContent"
            )
            try:
                resp = await client.post(url, headers=headers, json=payload, timeout=timeout)
                if resp.status_code in {400, 401, 403}:
                    logger.warning("Gemini API auth/request error (%s, HTTP %s) — skipping fallback models.", model, resp.status_code)
                    break
                resp.raise_for_status()
                data = resp.json()
                candidates = data.get("candidates") or []
                if not candidates:
                    continue
                resp_parts = candidates[0].get("content", {}).get("parts", [])
                text = "".join(part.get("text", "") for part in resp_parts).strip()
                if text:
                    return text
            except Exception as exc:
                logger.warning("Gemini API error (%s): %s", model, exc)
        return None

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        mime_type: str = "audio/ogg",
    ) -> dict[str, str] | None:
        """Transcribe a voice note / audio clip in vi/en/zh-CN using Gemini multimodal."""
        if not audio_bytes or not self._settings.has_real_gemini_key():
            return None

        encoded = base64.b64encode(audio_bytes).decode("ascii")
        prompt = (
            "Listen carefully to this audio recording and transcribe the exact spoken words verbatim "
            "in their original language (Vietnamese 'vi', English 'en', or Simplified Chinese 'zh-CN'). "
            "Do NOT translate it yet. Return ONLY valid JSON:\n"
            '{"transcript": "...", "language": "vi" | "en" | "zh-CN"}'
        )
        raw = await self._call_gemini_parts(
            [
                {"text": prompt},
                {"inlineData": {"mimeType": mime_type, "data": encoded}},
            ],
            multimodal=True,
        )
        if not raw:
            return None

        parsed = self._parse_json_dict(raw)
        if not parsed:
            return None
        transcript = str(parsed.get("transcript") or "").strip()
        if not transcript:
            return None

        lang = str(parsed.get("language") or "").strip()
        if lang not in SUPPORTED_LANGUAGES:
            lang = detect_language(transcript)
        return {"transcript": transcript, "language": lang}

    async def _call_openai(self, prompt: str) -> str | None:
        api_key = self._settings.openai_api_key
        if not api_key:
            return None
        url = f"{self._settings.openai_base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self._settings.openai_model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "Always respond with valid JSON only."},
                {"role": "user", "content": prompt},
            ],
        }
        try:
            client = await self._get_client(browser=False)
            resp = await client.post(url, headers=headers, json=payload, timeout=25.0)
            resp.raise_for_status()
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                return None
            return str(choices[0].get("message", {}).get("content", "")).strip()
        except Exception as exc:
            logger.warning("OpenAI-compatible API error: %s", exc)
            return None

    def _parse_ai_json(
        self,
        raw_json: str,
        original_text: str,
        target_langs: list[str],
    ) -> dict | None:
        parsed = self._parse_json_dict(raw_json)
        if not parsed:
            logger.warning("Failed to parse AI JSON response: %s", raw_json.strip()[:200])
            return None

        targets_raw = parsed.get("targets")
        if not isinstance(targets_raw, dict):
            return None

        canonical_targets_raw: dict[str, object] = {}
        for raw_key, val in targets_raw.items():
            if raw_key in target_langs:
                canonical_targets_raw[raw_key] = val
            else:
                norm_key = normalize_lang_code(str(raw_key))
                if norm_key and norm_key not in canonical_targets_raw:
                    canonical_targets_raw[norm_key] = val

        normalized_targets: dict[str, dict[str, str | None]] = {}
        for lang in target_langs:
            item = canonical_targets_raw.get(lang)
            if isinstance(item, dict) and item.get("text"):
                normalized_targets[lang] = {
                    "normal_text": str(item["normal_text"]).strip() if item.get("normal_text") else None,
                    "text": str(item["text"]).strip(),
                    "pinyin": str(item["pinyin"]).strip() if item.get("pinyin") else None,
                    "note": str(item["note"]).strip() if item.get("note") else None,
                }

        if not normalized_targets:
            return None

        corrected_src = str(parsed.get("corrected_source") or original_text).strip()
        src_note = str(parsed.get("source_grammar_note") or "").strip() or None
        return {
            "corrected_source": corrected_src,
            "source_grammar_note": src_note,
            "targets": normalized_targets,
        }

    async def _translate_grammar_free(
        self,
        text: str,
        source_lang: str,
        target_langs: list[str],
    ) -> dict:
        """Free grammar-polish fallback using punctuation normalization + LanguageTool (for EN)."""
        corrected_source = _basic_polish(text, source_lang)
        source_fixes: list[str] = []

        client = await self._get_client(browser=False)

        if source_lang == "en":
            lt_fixed, lt_notes = await _languagetool_fix_english(corrected_source, client=client)
            if lt_fixed and lt_fixed != corrected_source:
                corrected_source = lt_fixed
                source_fixes.extend(lt_notes)

        if corrected_source != text and not source_fixes:
            source_fixes.append("Đã chuẩn hóa viết hoa và dấu câu.")

        source_note = (
            " ".join(source_fixes)
            if source_fixes
            else "Chế độ miễn phí (chưa gắn AI key): giữ nguyên ý chính."
        )

        targets: dict[str, dict[str, str | None]] = {}
        for lang in target_langs:
            translated = await self._google_translate(corrected_source, source_lang, lang)
            note: str | None = None
            polished = _basic_polish(translated, lang)

            if lang == "en":
                lt_out, lt_out_notes = await _languagetool_fix_english(polished, client=client)
                if lt_out and lt_out != polished:
                    polished = lt_out
                    note = "Đã rà soát lại ngữ pháp Tiếng Anh."
                elif lt_out_notes:
                    note = None

            targets[lang] = {
                "text": polished,
                "pinyin": None,
                "note": note,
            }

        return {
            "corrected_source": corrected_source,
            "source_grammar_note": source_note,
            "targets": targets,
        }


def _basic_polish(text: str, lang: str) -> str:
    """Normalize whitespace, capitalization, and terminal punctuation."""
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return cleaned

    if lang in {"vi", "en"} and cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]

    if lang == "zh-CN":
        if cleaned[-1] not in {"。", "！", "？", ".", "!", "?"}:
            cleaned += "。"
    else:
        if cleaned[-1] not in {".", "!", "?", "…"}:
            cleaned += "."

    return cleaned


async def _languagetool_fix_english(
    text: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> tuple[str, list[str]]:
    """Use public LanguageTool API to fix common English grammar/spelling issues."""
    if len(text) > 1500:
        return text, []

    try:
        if client is not None:
            resp = await client.post(
                "https://api.languagetool.org/v2/check",
                data={"text": text, "language": "en-US"},
                timeout=6.0,
            )
        else:
            async with httpx.AsyncClient(timeout=6.0) as local_client:
                resp = await local_client.post(
                    "https://api.languagetool.org/v2/check",
                    data={"text": text, "language": "en-US"},
                )
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        logger.debug("LanguageTool check skipped: %s", exc)
        return text, []

    matches = data.get("matches") or []
    if not matches:
        return text, []

    # Apply replacements from right to left so offsets stay valid
    edits: list[tuple[int, int, str, str]] = []
    for match in matches:
        replacements = match.get("replacements") or []
        if not replacements:
            continue
        offset = match.get("offset")
        length = match.get("length")
        replacement = replacements[0].get("value")
        msg = str(match.get("shortMessage") or match.get("message") or "").strip()
        if isinstance(offset, int) and isinstance(length, int) and replacement:
            edits.append((offset, length, replacement, msg))

    if not edits:
        return text, []

    edits.sort(key=lambda item: item[0], reverse=True)
    updated = text
    notes: list[str] = []
    last_start = len(updated) + 1
    for offset, length, replacement, msg in edits:
        end = offset + length
        if end > last_start:
            continue  # Skip overlapping suggestion
        updated = updated[:offset] + replacement + updated[end:]
        last_start = offset
        if msg and len(notes) < 2:
            notes.append(msg)

    return updated, notes
