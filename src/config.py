"""Configuration and constants for Milo Dịch Thuật."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

SUPPORTED_LANGUAGES: dict[str, dict[str, str]] = {
    "vi": {
        "name": "Tiếng Việt",
        "flag": "🇻🇳",
        "google_code": "vi",
        "mymemory_code": "vi-VN",
        "gtts_code": "vi",
        "edge_voice": "vi-VN-HoaiMyNeural",
        "edge_voice_alt": "vi-VN-NamMinhNeural",
    },
    "en": {
        "name": "Tiếng Anh",
        "flag": "🇺🇸",
        "google_code": "en",
        "mymemory_code": "en-GB",
        "gtts_code": "en",
        "edge_voice": "en-US-JennyNeural",
        "edge_voice_alt": "en-US-GuyNeural",
    },
    "zh-CN": {
        "name": "Tiếng Trung",
        "flag": "🇨🇳",
        "google_code": "zh-CN",
        "mymemory_code": "zh-CN",
        "gtts_code": "zh-CN",
        "edge_voice": "zh-CN-XiaoxiaoNeural",
        "edge_voice_alt": "zh-CN-YunxiNeural",
    },
}

TARGET_OPTIONS: dict[str, str] = {
    "auto": "🌐 Tự động (Việt ↔ Anh & Trung)",
    "vi": "🇻🇳 Tiếng Việt",
    "en": "🇺🇸 Tiếng Anh",
    "zh-CN": "🇨🇳 Tiếng Trung",
    "all": "🌍 Tất cả (Việt + Anh + Trung)",
    "custom": "🎯 Ngôn ngữ tự chọn",
}

TRANSLATION_MODES: dict[str, str] = {
    "normal": "⚡ Dịch thông thường",
    "grammar": "✨ Dịch chuẩn ngữ pháp",
    "both": "🔄 Cả hai chế độ",
}

BOT_ENGINES: dict[str, str] = {
    "ai": "🤖 Milo AI (Chuẩn ngữ pháp)",
    "basic": "⚡ Milo Basic (Nhanh miễn phí)",
}

LANG_ORDER: tuple[str, ...] = ("vi", "en", "zh-CN")
AUDIO_LANG_ORDER: tuple[str, ...] = LANG_ORDER
AUDIO_LANG_MODES: tuple[str, ...] = ("auto", "custom")

AUDIO_VOICE_OPTIONS: dict[str, str] = {
    "female": "👩 Giọng nữ",
    "male": "👨 Giọng nam",
}

AUDIO_RATE_OPTIONS: dict[str, str] = {
    "slow": "🐢 Chậm (0.8x)",
    "normal": "▶️ Bình thường",
    "fast": "🐇 Nhanh (1.15x)",
}


def parse_audio_langs_env(raw: str) -> tuple[str, ...]:
    cleaned = raw.strip()
    if not cleaned or cleaned.lower() == "all":
        return AUDIO_LANG_ORDER
    alias_map = {
        "vi": "vi",
        "vn": "vi",
        "en": "en",
        "eng": "en",
        "zh": "zh-CN",
        "zh-cn": "zh-CN",
        "cn": "zh-CN",
    }
    selected: list[str] = []
    for part in cleaned.split(","):
        mapped = alias_map.get(part.strip().lower())
        if mapped and mapped in SUPPORTED_LANGUAGES and mapped not in selected:
            selected.append(mapped)
    return tuple(selected) if selected else AUDIO_LANG_ORDER


def _resolve_webhook_url() -> str:
    explicit = os.getenv("TELEGRAM_WEBHOOK_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")

    render_url = os.getenv("RENDER_EXTERNAL_URL", "").strip()
    if render_url:
        return render_url.rstrip("/")

    for domain_var in ("RAILWAY_PUBLIC_DOMAIN", "KOYEB_PUBLIC_DOMAIN"):
        domain = os.getenv(domain_var, "").strip()
        if domain:
            if not domain.startswith(("http://", "https://")):
                domain = f"https://{domain}"
            return domain.rstrip("/")
    return ""


def _is_real_secret(value: str) -> bool:
    cleaned = value.strip()
    return bool(cleaned and not cleaned.lower().startswith("your_"))


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    translation_provider: str
    gemini_api_key: str
    gemini_model: str
    openai_api_key: str
    openai_base_url: str
    openai_model: str
    default_target_lang: str
    default_mode: str
    default_auto_audio: bool
    data_dir: Path
    default_audio_langs: tuple[str, ...] = AUDIO_LANG_ORDER
    default_audio_lang_mode: str = "auto"
    default_audio_voice: str = "female"
    default_audio_rate: str = "normal"
    default_bot_engine: str = "ai"
    web_host: str = "127.0.0.1"
    web_port: int = 8765
    telegram_mode: str = "auto"
    telegram_webhook_url: str = ""
    telegram_webhook_path: str = "/telegram/webhook"
    telegram_webhook_secret: str = ""
    telegram_webapp_url: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        default_target = os.getenv("DEFAULT_TARGET_LANG", "auto").strip()
        if default_target not in {"auto", "vi", "en", "zh-CN", "all"}:
            default_target = "auto"

        default_mode = os.getenv("DEFAULT_MODE", "both").strip().lower()
        if default_mode not in TRANSLATION_MODES:
            default_mode = "both"

        auto_audio_raw = os.getenv("DEFAULT_AUTO_AUDIO", "false").strip().lower()
        default_auto_audio = auto_audio_raw in {"1", "true", "yes", "on"}

        default_audio_langs = parse_audio_langs_env(os.getenv("DEFAULT_AUDIO_LANGS", "all"))
        default_audio_lang_mode = os.getenv("DEFAULT_AUDIO_LANG_MODE", "auto").strip().lower()
        if default_audio_lang_mode not in AUDIO_LANG_MODES:
            default_audio_lang_mode = "auto"
        default_audio_voice = os.getenv("DEFAULT_AUDIO_VOICE", "female").strip().lower()
        if default_audio_voice not in AUDIO_VOICE_OPTIONS:
            default_audio_voice = "female"
        default_audio_rate = os.getenv("DEFAULT_AUDIO_RATE", "normal").strip().lower()
        if default_audio_rate not in AUDIO_RATE_OPTIONS:
            default_audio_rate = "normal"
        default_bot_engine = os.getenv("DEFAULT_BOT_ENGINE", "ai").strip().lower()
        if default_bot_engine not in BOT_ENGINES:
            default_bot_engine = "ai"

        explicit_host = os.getenv("WEB_HOST", "").strip()
        if explicit_host:
            web_host = explicit_host
        elif os.getenv("PORT"):
            web_host = "0.0.0.0"
        else:
            web_host = "127.0.0.1"

        port_raw = (os.getenv("PORT") or os.getenv("WEB_PORT") or "8765").strip()
        try:
            web_port = int(port_raw)
        except ValueError:
            web_port = 8765

        data_dir_raw = os.getenv("DATA_DIR", "").strip()
        data_dir = Path(data_dir_raw) if data_dir_raw else (BASE_DIR / "data")

        telegram_mode = os.getenv("TELEGRAM_MODE", "auto").strip().lower()
        if telegram_mode not in {"auto", "webhook", "polling"}:
            telegram_mode = "auto"

        webhook_path = os.getenv("TELEGRAM_WEBHOOK_PATH", "/telegram/webhook").strip() or "/telegram/webhook"
        if not webhook_path.startswith("/"):
            webhook_path = f"/{webhook_path}"

        webhook_url = _resolve_webhook_url()
        webapp_url = (
            os.getenv("TELEGRAM_WEBAPP_URL", "").strip()
            or os.getenv("WEB_APP_URL", "").strip()
            or webhook_url
        ).rstrip("/")

        return cls(
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            translation_provider=os.getenv("TRANSLATION_PROVIDER", "gemini").strip().lower(),
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite-preview").strip(),
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/"),
            openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip(),
            default_target_lang=default_target,
            default_mode=default_mode,
            default_auto_audio=default_auto_audio,
            data_dir=data_dir,
            default_audio_langs=default_audio_langs,
            default_audio_lang_mode=default_audio_lang_mode,
            default_audio_voice=default_audio_voice,
            default_audio_rate=default_audio_rate,
            default_bot_engine=default_bot_engine,
            web_host=web_host,
            web_port=web_port,
            telegram_mode=telegram_mode,
            telegram_webhook_url=webhook_url,
            telegram_webhook_path=webhook_path,
            telegram_webhook_secret=os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip(),
            telegram_webapp_url=webapp_url,
        )

    def has_real_telegram_token(self) -> bool:
        return _is_real_secret(self.telegram_bot_token)

    def has_real_gemini_key(self) -> bool:
        return _is_real_secret(self.gemini_api_key)

    def has_real_openai_key(self) -> bool:
        return _is_real_secret(self.openai_api_key)

    def should_use_webhook(self) -> bool:
        if self.telegram_mode == "polling":
            return False
        if self.telegram_mode == "webhook":
            return bool(self.telegram_webhook_url)
        return bool(self.telegram_webhook_url and self.telegram_webhook_url.startswith("https://"))

    def effective_webhook_secret(self) -> str:
        if self.telegram_webhook_secret:
            return self.telegram_webhook_secret
        if self.has_real_telegram_token():
            return hashlib.sha256(f"milo:{self.telegram_bot_token}".encode("utf-8")).hexdigest()[:32]
        return ""

    def full_webhook_url(self) -> str:
        if not self.telegram_webhook_url:
            return ""
        return f"{self.telegram_webhook_url.rstrip('/')}{self.telegram_webhook_path}"

    def effective_web_app_url(self) -> str:
        candidate = (self.telegram_webapp_url or self.telegram_webhook_url or "").strip().rstrip("/")
        if candidate.startswith("https://"):
            return candidate
        return ""

    def has_ai_provider(self) -> bool:
        has_gemini = self.has_real_gemini_key()
        has_openai = self.has_real_openai_key()
        if self.translation_provider == "gemini" and has_gemini:
            return True
        if self.translation_provider == "openai" and has_openai:
            return True
        if self.translation_provider not in {"free", "none"}:
            return has_gemini or has_openai
        return False
