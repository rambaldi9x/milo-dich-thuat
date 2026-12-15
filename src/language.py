"""Language detection and target language routing for Vietnamese, English, and Chinese."""

from __future__ import annotations

from collections.abc import Iterable
import difflib
import html
import re

from src.config import AUDIO_LANG_ORDER, SUPPORTED_LANGUAGES

LANG_ALIAS_MAP: dict[str, str] = {
    "vi": "vi",
    "vn": "vi",
    "viet": "vi",
    "vi-vn": "vi",
    "en": "en",
    "eng": "en",
    "anh": "en",
    "en-us": "en",
    "en-gb": "en",
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "zh_cn": "zh-CN",
    "zh-hans": "zh-CN",
    "cn": "zh-CN",
    "trung": "zh-CN",
    "all": "all",
    "auto": "auto",
}

_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)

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
    cleaned = _URL_RE.sub(" ", text).strip()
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


def normalize_lang_code(raw: str | None) -> str | None:
    """Map language alias (e.g. 'zh', 'vn', 'en-US') to canonical SUPPORTED_LANGUAGES key."""
    if not raw:
        return None
    mapped = LANG_ALIAS_MAP.get(raw.strip().lower())
    if mapped in SUPPORTED_LANGUAGES:
        return mapped
    return None


def normalize_audio_langs(raw: Iterable[str] | str | None) -> list[str]:
    """Validate and normalize a selection of pronunciation languages in canonical order."""
    if raw is None:
        return list(AUDIO_LANG_ORDER)

    tokens: list[str]
    if isinstance(raw, str):
        cleaned = raw.strip()
        if not cleaned:
            return []
        if cleaned.lower() in {"all", "tatca", "auto"}:
            return list(AUDIO_LANG_ORDER)
        tokens = [p.strip() for p in re.split(r"[\s,;+|]+", cleaned) if p.strip()]
    else:
        tokens = [str(item).strip() for item in raw if str(item).strip()]

    selected_set: set[str] = set()
    for token in tokens:
        if token.lower() in {"all", "tatca"}:
            return list(AUDIO_LANG_ORDER)
        code = normalize_lang_code(token)
        if code:
            selected_set.add(code)

    return [code for code in AUDIO_LANG_ORDER if code in selected_set]


def format_audio_langs_label(audio_langs: list[str], audio_lang_mode: str = "custom") -> str:
    """Format selected pronunciation languages as a readable Vietnamese label."""
    if audio_lang_mode == "auto":
        return "🌐 Tự động (theo ngôn ngữ bản dịch)"
    normalized = normalize_audio_langs(audio_langs) or list(AUDIO_LANG_ORDER)
    if len(normalized) == len(AUDIO_LANG_ORDER):
        return "🌍 Tất cả (Việt + Anh + Trung)"
    return " • ".join(
        f"{SUPPORTED_LANGUAGES[code]['flag']} {SUPPORTED_LANGUAGES[code]['name']}"
        for code in normalized
    )


def format_target_langs_label(target_lang: str, target_langs: Iterable[str] | None = None) -> str:
    """Format selected translation target languages as a readable Vietnamese label."""
    if target_lang == "auto":
        return "🌐 Tự động (Việt ↔ Anh & Trung)"
    if target_lang == "all":
        return "🌍 Tất cả (Việt + Anh + Trung)"
    if target_lang in SUPPORTED_LANGUAGES:
        info = SUPPORTED_LANGUAGES[target_lang]
        return f"{info['flag']} {info['name']}"
    normalized = normalize_audio_langs(target_langs)
    if not normalized:
        return "🌐 Tự động (Việt ↔ Anh & Trung)"
    if len(normalized) == len(AUDIO_LANG_ORDER):
        return "🌍 Tất cả (Việt + Anh + Trung)"
    return " • ".join(
        f"{SUPPORTED_LANGUAGES[code]['flag']} {SUPPORTED_LANGUAGES[code]['name']}"
        for code in normalized
    )


def parse_lang_command_args(raw_arg: str) -> dict[str, object] | None:
    """Parse /lang arguments like 'auto', 'all', 'en', or 'vi,en' into preference updates."""
    cleaned = raw_arg.strip()
    if not cleaned:
        return {}

    tokens = [tok.strip().lower() for tok in re.split(r"[\s,;+|]+", cleaned) if tok.strip()]
    if any(tok in {"auto", "tudong"} for tok in tokens):
        if len(tokens) > 1:
            return None
        return {"target_lang": "auto"}

    if any(tok in {"all", "tatca"} for tok in tokens):
        if len(tokens) > 1:
            return None
        return {"target_lang": "all", "target_langs": list(AUDIO_LANG_ORDER)}

    selected: list[str] = []
    for tok in tokens:
        code = normalize_lang_code(tok)
        if not code:
            return None
        if code not in selected:
            selected.append(code)

    ordered = [code for code in AUDIO_LANG_ORDER if code in selected]
    if not ordered:
        return None
    if len(ordered) == len(AUDIO_LANG_ORDER):
        return {"target_lang": "all", "target_langs": ordered}
    if len(ordered) == 1:
        return {"target_lang": ordered[0], "target_langs": ordered}
    return {"target_lang": "custom", "target_langs": ordered}


def parse_audio_command_args(raw_arg: str) -> dict[str, object] | None:
    """Parse /audio arguments like 'auto', 'on', 'off', 'en', 'vi,zh', 'male', 'slow' into preference updates."""
    cleaned = raw_arg.strip()
    if not cleaned:
        return {}

    updates: dict[str, object] = {}
    lang_tokens: list[str] = []
    saw_auto_lang = False
    tokens = [tok.strip().lower() for tok in re.split(r"[\s,;+|]+", cleaned) if tok.strip()]
    for tok in tokens:
        if tok in {"on", "true", "bat", "bật"}:
            updates["auto_audio"] = True
        elif tok in {"off", "false", "tat", "tắt"}:
            updates["auto_audio"] = False
        elif tok in {"auto", "tudong"}:
            saw_auto_lang = True
        elif tok in {"female", "nu", "nữ"}:
            updates["audio_voice"] = "female"
        elif tok in {"male", "nam"}:
            updates["audio_voice"] = "male"
        elif tok in {"slow", "cham", "chậm"}:
            updates["audio_rate"] = "slow"
        elif tok in {"normal", "chuan", "chuẩn"}:
            updates["audio_rate"] = "normal"
        elif tok in {"fast", "nhanh"}:
            updates["audio_rate"] = "fast"
        elif tok in {"all", "tatca"} or normalize_lang_code(tok):
            lang_tokens.append(tok)
        else:
            return None

    if saw_auto_lang and lang_tokens:
        return None
    if saw_auto_lang:
        updates["audio_lang_mode"] = "auto"
        updates["audio_langs"] = list(AUDIO_LANG_ORDER)
    elif lang_tokens:
        updates["audio_lang_mode"] = "custom"
        updates["audio_langs"] = normalize_audio_langs(lang_tokens)
    return updates


def resolve_target_languages(
    source_lang: str,
    target_option: str,
    target_langs: Iterable[str] | None = None,
) -> list[str]:
    """Return ordered list of target language codes based on source language and user preference."""
    if target_option == "all":
        return [lang for lang in AUDIO_LANG_ORDER if lang != source_lang]

    if target_option == "custom" or (target_option != "auto" and "," in target_option):
        raw_selection: Iterable[str] | str = (
            target_option if "," in target_option else (target_langs or AUDIO_LANG_ORDER)
        )
        normalized = normalize_audio_langs(raw_selection)
        filtered = [lang for lang in normalized if lang != source_lang]
        if filtered:
            return filtered
        return [lang for lang in AUDIO_LANG_ORDER if lang != source_lang]

    if target_option in {"vi", "en", "zh-CN"}:
        if target_option == source_lang:
            # Avoid translating into the exact same language when user sends text in that language
            return [lang for lang in AUDIO_LANG_ORDER if lang != source_lang]
        return [target_option]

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
    first = parts[0].lower()
    alias = LANG_ALIAS_MAP.get(first)
    if alias:
        return alias, (parts[1].strip() if len(parts) > 1 else "")
    if any(sep in first for sep in (",", "+")):
        sub_tokens = [tok.strip() for tok in re.split(r"[,+]", first) if tok.strip()]
        if sub_tokens and all(normalize_lang_code(tok) is not None for tok in sub_tokens):
            ordered = normalize_audio_langs(sub_tokens)
            return ",".join(ordered), (parts[1].strip() if len(parts) > 1 else "")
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
