"""Language detection and target language routing for Vietnamese, English, and Chinese."""

from __future__ import annotations

import re

# Vietnamese-specific Unicode diacritics (vowels with tone marks / horn / breve / circumflex / đ)
_VI_CHAR_RE = re.compile(
    r"[ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ]",
    re.IGNORECASE,
)

# CJK Unified Ideographs (Simplified & Traditional Chinese)
_ZH_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")

# Common unaccented Vietnamese words to help if someone types Vietnamese without tone marks
_UNACCENTED_VI_WORDS = {
    "toi", "ban", "khong", "duoc", "nhieu", "cam", "xin", "chao",
    "lam", "gi", "nguoi", "nay", "kia", "nhu", "the", "nao",
    "dich", "tieng", "viet", "trung", "anh", "muon", "biet", "cho",
}


def detect_language(text: str) -> str:
    """Detect whether text is primarily Vietnamese ('vi'), Chinese ('zh-CN'), or English ('en')."""
    cleaned = text.strip()
    if not cleaned:
        return "vi"

    zh_count = len(_ZH_CHAR_RE.findall(cleaned))
    vi_count = len(_VI_CHAR_RE.findall(cleaned))
    latin_letters = len(re.findall(r"[a-zA-Z]", cleaned))

    if zh_count > 0 and zh_count >= max(1, latin_letters // 3):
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
