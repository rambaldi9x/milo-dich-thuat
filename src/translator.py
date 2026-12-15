"""Translation and grammar-correction services for Milo Dịch Thuật."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field

import httpx
from deep_translator import GoogleTranslator

from src.config import SUPPORTED_LANGUAGES, Settings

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

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._bing_creds: tuple[str, str, str, float] | None = None
        self._bing_lock = asyncio.Lock()

    async def translate(
        self,
        text: str,
        source_lang: str,
        target_langs: list[str],
        mode: str,
    ) -> TranslationResult:
        cleaned = text.strip()
        result = TranslationResult(
            source_lang=source_lang,
            original_text=cleaned,
        )

        # 1) Normal + Grammar execution (parallel when both & AI provider is active)
        normal_map: dict[str, str] = {}
        grammar_data: dict | None = None

        if mode == "both" and self._settings.has_ai_provider():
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
                normal_map = await self._translate_normal_batch(cleaned, source_lang, target_langs)

            if mode in {"grammar", "both"}:
                if self._settings.has_ai_provider():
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
                normal_txt = await self._google_translate(cleaned, source_lang, lang)

            result.translations.append(
                TargetTranslation(
                    target_lang=lang,
                    normal_text=normal_txt,
                    grammar_text=grammar_txt,
                    pinyin=g_item.get("pinyin"),
                    grammar_note=g_item.get("note"),
                )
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
            async with httpx.AsyncClient(timeout=4.0, headers=self._BROWSER_HEADERS) as client:
                resp = await client.get(
                    "https://translate.googleapis.com/translate_a/single",
                    params={
                        "client": "gtx",
                        "sl": src_code,
                        "tl": tgt_code,
                        "dt": "t",
                        "q": text,
                    },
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
            async with httpx.AsyncClient(timeout=4.0, headers=self._BROWSER_HEADERS) as client:
                resp = await client.get(
                    "https://clients5.google.com/translate_a/t",
                    params={
                        "client": "dict-chrome-ex",
                        "sl": src_code,
                        "tl": tgt_code,
                        "q": text,
                    },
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
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.get(
                    "https://api.mymemory.translated.net/get",
                    params={"q": text[:500], "langpair": f"{mm_src}|{mm_tgt}"},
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
            async with httpx.AsyncClient(timeout=10.0, headers=self._BROWSER_HEADERS, follow_redirects=True) as client:
                creds = await self._get_bing_creds(client)
                if not creds:
                    return None
                ig, key, token = creds
                resp = await client.post(
                    f"https://www.bing.com/ttranslatev3?isVertical=1&&IG={ig}&IID=translator.5023.1",
                    headers={"Origin": "https://www.bing.com", "Referer": "https://www.bing.com/translator"},
                    data={"fromLang": src, "to": tgt, "text": text, "token": token, "key": key},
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
        if provider == "gemini" or (provider not in {"openai", "free", "none"} and self._settings.gemini_api_key):
            return await self._call_gemini(prompt)
        if provider == "openai" or self._settings.openai_api_key:
            return await self._call_openai(prompt)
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
        cleaned = _CODE_FENCE_RE.sub("", raw.strip()).strip()
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, dict) and parsed.get("translation"):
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

    async def _call_gemini(self, prompt: str) -> str | None:
        api_key = self._settings.gemini_api_key
        if not api_key:
            return None

        candidate_models: list[str] = []
        for m in (
            self._settings.gemini_model,
            "gemini-3.1-flash-lite-preview",
            "gemini-3-flash-preview",
            "gemini-3.5-flash-lite",
            "gemini-flash-lite-latest",
        ):
            if m and m not in candidate_models:
                candidate_models.append(m)

        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
            },
        }

        async with httpx.AsyncClient(timeout=12.0) as client:
            for model in candidate_models:
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{model}:generateContent"
                )
                try:
                    resp = await client.post(url, headers=headers, json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                    candidates = data.get("candidates") or []
                    if not candidates:
                        continue
                    parts = candidates[0].get("content", {}).get("parts", [])
                    text = "".join(part.get("text", "") for part in parts).strip()
                    if text:
                        return text
                except Exception as exc:
                    logger.warning("Gemini API error (%s): %s", model, exc)
        return None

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
            async with httpx.AsyncClient(timeout=25.0) as client:
                resp = await client.post(url, headers=headers, json=payload)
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
        cleaned = _CODE_FENCE_RE.sub("", raw_json.strip()).strip()
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            logger.warning("Failed to parse AI JSON response: %s", cleaned[:200])
            return None

        if not isinstance(parsed, dict):
            return None

        targets_raw = parsed.get("targets")
        if not isinstance(targets_raw, dict):
            return None

        normalized_targets: dict[str, dict[str, str | None]] = {}
        for lang in target_langs:
            item = targets_raw.get(lang)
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

        if source_lang == "en":
            lt_fixed, lt_notes = await _languagetool_fix_english(corrected_source)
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
                lt_out, lt_out_notes = await _languagetool_fix_english(polished)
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


async def _languagetool_fix_english(text: str) -> tuple[str, list[str]]:
    """Use public LanguageTool API to fix common English grammar/spelling issues."""
    if len(text) > 1500:
        # 6) Final fallback: AI literal translation when free endpoints are rate-limited on Cloud
        if self._settings.has_ai_provider():
            ai_literal = await self._translate_literal_with_ai(text, source_lang, target_lang)
            if ai_literal:
                return ai_literal

        return text, []

    try:
        async with httpx.AsyncClient(timeout=6.0) as client:
            resp = await client.post(
                "https://api.languagetool.org/v2/check",
                data={"text": text, "language": "en-US"},
            )
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:
        logger.debug("LanguageTool check skipped: %s", exc)
        # 6) Final fallback: AI literal translation when free endpoints are rate-limited on Cloud
        if self._settings.has_ai_provider():
            ai_literal = await self._translate_literal_with_ai(text, source_lang, target_lang)
            if ai_literal:
                return ai_literal

        return text, []

    matches = data.get("matches") or []
    if not matches:
        # 6) Final fallback: AI literal translation when free endpoints are rate-limited on Cloud
        if self._settings.has_ai_provider():
            ai_literal = await self._translate_literal_with_ai(text, source_lang, target_lang)
            if ai_literal:
                return ai_literal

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
        # 6) Final fallback: AI literal translation when free endpoints are rate-limited on Cloud
        if self._settings.has_ai_provider():
            ai_literal = await self._translate_literal_with_ai(text, source_lang, target_lang)
            if ai_literal:
                return ai_literal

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
