"""Language detection and target language routing for Vietnamese, English, and Chinese."""

from __future__ import annotations

import difflib
import html
import re

LANG_ALIAS_MAP: dict[str, str] = {
    "vi": "vi",
    "vn": "vi",
    "viet": "vi",
    "en": "en",
    "eng": "en",
    "anh": "en",
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "cn": "zh-CN",
    "trung": "zh-CN",
    "all": "all",
    "auto": "auto",
}

# Vietnamese-specific Unicode diacritics (vowels with tone marks / horn / breve / circumflex / đ)
_VI_CHAR_RE = re.compile(
    r"[ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ]",
    re.IGNORECASE,
)

# CJK Unified Ideographs (Simplified & Traditional Chinese)
_ZH_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")

# Unambiguously Vietnamese unaccented words (avoiding English homographs like "an", "on", "ban", "hay", "can", "may")
_UNACCENTED_VI_WORDS = {
    "toi", "khong", "duoc", "nhieu", "cam", "xin", "chao",
    "nguoi", "nay", "kia", "nhu", "the", "nao", "dich",
    "tieng", "viet", "trung", "muon", "biet", "cho", "hom",
    "ngay", "uong", "phe", "roi", "chua", "giup", "viec",
    "thuong", "truong", "nhung", "thich", "nghe", "chuan",
    "ngu", "phap", "xong", "chac", "cung", "minh", "chung",
    "nhau", "luon", "nhe", "nua", "vay", "sao", "dau",
    "qua", "rat", "dep", "vui", "buon", "nho", "yeu",
    "gia", "dinh", "thoi", "tiet", "khoe", "tien", "mua",
    "thue", "phong", "duong", "nuoc", "chay", "voi", "cua",
    "trong", "ngoai", "tren", "duoi", "truoc", "di", "ve",
    "anh", "chi", "em", "lam", "gi", "hoc",
}


def detect_language(text: str) -> str:
    """Detect whether text is primarily Vietnamese ('vi'), Chinese ('zh-CN'), or English ('en')."""
    cleaned = text.strip()
    if not cleaned:
        return "vi"

    zh_count = len(_ZH_CHAR_RE.findall(cleaned))
    vi_count = len(_VI_CHAR_RE.findall(cleaned))
    latin_letters = len(re.findall(r"[a-zA-Z]", cleaned))

    if zh_count > 0 and zh_count >= max(1, latin_letters // 3) and zh_count >= vi_count:
        return "zh-CN"

    if vi_count > 0:
        return "vi"

    # Check unaccented Vietnamese only when multiple clear Vietnamese tokens appear
    words = re.findall(r"[a-zA-Z]+", cleaned.lower())
    if words:
        vi_hits = sum(1 for w in words if w in _UNACCENTED_VI_WORDS)
        if vi_hits >= 2 and vi_hits / len(words) >= 0.4:
            return "vi"

    return "en"


def resolve_target_languages(source_lang: str, target_option: str) -> list[str]:
    """Return ordered list of target language codes based on source language and user preference."""
    if target_option in {"vi", "en", "zh-CN"}:
        if target_option == source_lang:
            # Avoid translating into the exact same language when user sends text in that language
            return [lang for lang in ("vi", "en", "zh-CN") if lang != source_lang]
        return [target_option]

    if target_option == "all":
        return [lang for lang in ("vi", "en", "zh-CN") if lang != source_lang]

    # "auto" mode:
    # - Vietnamese -> English & Chinese
    # - English -> Vietnamese
    # - Chinese -> Vietnamese
    if source_lang == "vi":
        return ["en", "zh-CN"]
    return ["vi"]


def parse_translation_command_args(raw_args: str) -> tuple[str | None, str]:
    """Extract optional target language alias prefix and remaining text from /dich or /fix args."""
    cleaned = raw_args.strip()
    if not cleaned:
        return None, ""
    parts = cleaned.split(maxsplit=1)
    alias = LANG_ALIAS_MAP.get(parts[0].lower())
    if alias:
        return alias, (parts[1].strip() if len(parts) > 1 else "")
    return None, cleaned


def format_strike_diff_html(original: str, corrected: str, lang: str) -> str:
    """Highlight removed/changed segments in original text with safe <s>...</s> HTML tags."""
    if lang == "zh-CN":
        orig_tokens = list(original)
        corr_tokens = list(corrected)
    else:
        orig_tokens = re.findall(r"\w+|[^\w\s]|\s+", original, re.UNICODE)
        corr_tokens = re.findall(r"\w+|[^\w\s]|\s+", corrected, re.UNICODE)

    matcher = difflib.SequenceMatcher(None, orig_tokens, corr_tokens)
    parts: list[str] = []
    for tag, i1, i2, _j1, _j2 in matcher.get_opcodes():
        segment = "".join(orig_tokens[i1:i2])
        if not segment:
            continue
        if tag == "equal" or not segment.strip():
            parts.append(html.escape(segment, quote=False))
        elif tag in {"replace", "delete"}:
            parts.append(f"<s>{html.escape(segment, quote=False)}</s>")
    return "".join(parts) if parts else html.escape(original, quote=False)
