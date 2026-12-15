"""TeleWeb server (Telegram-Web style chatbot UI + REST API) for Milo Dịch Thuật."""

from __future__ import annotations

import hmac
import html
import logging
import re
from collections import OrderedDict
from dataclasses import asdict
from pathlib import Path
from typing import Any

from urllib.parse import urlencode

from aiohttp import web
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application

from src.config import (
    AUDIO_LANG_MODES,
    AUDIO_LANG_ORDER,
    AUDIO_RATE_OPTIONS,
    AUDIO_VOICE_OPTIONS,
    BOT_ENGINES,
    SUPPORTED_LANGUAGES,
    TARGET_OPTIONS,
    TRANSLATION_MODES,
    Settings,
)
from src.language import (
    detect_language,
    format_audio_langs_label,
    format_strike_diff_html,
    format_target_langs_label,
    normalize_audio_langs,
    parse_audio_command_args,
    parse_lang_command_args,
    parse_translation_command_args,
    resolve_target_languages,
)
from src.state import UserPreferences, UserStateStore
from src.telegram_webapp import TelegramWebAppUser, verify_telegram_init_data
from src.translator import TranslatorService
from src.tts import TTSService, is_audio_lang_enabled, resolve_auto_audio_items

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
_SESSION_RE = re.compile(r"[^a-zA-Z0-9_-]")


def _normalize_session_id(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        return "web_default"
    cleaned = _SESSION_RE.sub("", raw.strip())[:48]
    return f"web_{cleaned}" if cleaned else "web_default"


class TeleWebApp:
    """Provides a Telegram-Web style chat interface and REST endpoints."""

    def __init__(
        self,
        settings: Settings,
        *,
        state: UserStateStore | None = None,
        translator: TranslatorService | None = None,
        tts: TTSService | None = None,
        max_audio_bytes_cache: int = 200,
        bot_transport_mode: str = "disabled",
    ) -> None:
        self.settings = settings
        self.state = state or UserStateStore(settings)
        self.translator = translator or TranslatorService(settings)
        self.tts = tts or TTSService()
        self._audio_bytes_cache: OrderedDict[str, bytes] = OrderedDict()
        self._max_audio_bytes_cache = max_audio_bytes_cache
        self.bot_transport_mode = bot_transport_mode
        self.tg_app: Application | None = None

    def attach_telegram_app(self, tg_app: Application) -> None:
        """Store Telegram Application reference for Mini App send-to-chat integration."""
        self.tg_app = tg_app

    def _has_telegram_token(self) -> bool:
        return self.settings.has_real_telegram_token()

    def _resolve_session_context(
        self,
        request: web.Request,
        body: dict[str, Any] | None = None,
    ) -> tuple[str, TelegramWebAppUser | None]:
        init_data = (
            request.headers.get("X-Telegram-Init-Data")
            or request.query.get("init_data")
            or (str(body.get("init_data") or "") if isinstance(body, dict) else "")
        ).strip()
        if init_data and self._has_telegram_token():
            tg_user = verify_telegram_init_data(init_data, self.settings.telegram_bot_token)
            if tg_user is not None:
                return str(tg_user.id), tg_user
        raw_session = body.get("session_id") if isinstance(body, dict) else request.query.get("session_id")
        return _normalize_session_id(raw_session), None

    def _serialize_status(
        self,
        prefs: UserPreferences,
        tg_user: TelegramWebAppUser | None = None,
    ) -> dict[str, Any]:
        has_ai = self.settings.has_ai_provider()
        return {
            "prefs": asdict(prefs),
            "languages": {
                code: {"name": info["name"], "flag": info["flag"]}
                for code, info in SUPPORTED_LANGUAGES.items()
            },
            "audio_lang_order": list(AUDIO_LANG_ORDER),
            "audio_voice_options": AUDIO_VOICE_OPTIONS,
            "audio_rate_options": AUDIO_RATE_OPTIONS,
            "bot_engines": BOT_ENGINES,
            "target_options": TARGET_OPTIONS,
            "modes": TRANSLATION_MODES,
            "has_ai": has_ai,
            "provider": self.settings.translation_provider if has_ai else "free-fallback",
            "telegram_configured": self._has_telegram_token(),
            "bot_mode": self.bot_transport_mode,
            "web_app_url": self.settings.effective_web_app_url(),
            "telegram_user": (
                {
                    "id": tg_user.id,
                    "first_name": tg_user.first_name,
                    "username": tg_user.username,
                    "display_name": tg_user.display_name,
                }
                if tg_user is not None
                else None
            ),
        }

    @staticmethod
    def _build_audio_url(token: str, prefs: UserPreferences) -> str:
        if prefs.audio_voice == "female" and prefs.audio_rate == "normal":
            return f"/api/audio/{token}"
        qs = urlencode({"voice": prefs.audio_voice, "rate": prefs.audio_rate})
        return f"/api/audio/{token}?{qs}"

    def attach_telegram_webhook(
        self,
        app: web.Application,
        tg_app: Application,
        path: str = "/telegram/webhook",
        secret_token: str = "",
    ) -> None:
        """Attach a Telegram Bot Webhook POST endpoint to the aiohttp app."""
        self.attach_telegram_app(tg_app)
        normalized_path = path if path.startswith("/") else f"/{path}"

        async def handle_telegram_webhook(request: web.Request) -> web.Response:
            if secret_token:
                header_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
                if not hmac.compare_digest(header_secret, secret_token):
                    return web.Response(status=403, text="Forbidden")

            try:
                payload = await request.json()
            except Exception:
                return web.Response(status=400, text="Invalid JSON")

            if isinstance(payload, dict):
                try:
                    update = Update.de_json(payload, tg_app.bot)
                    if update is not None:
                        await tg_app.process_update(update)
                except Exception as exc:
                    logger.exception("Error processing Telegram webhook update: %s", exc)
            return web.Response(status=200, text="ok")

        app.router.add_post(normalized_path, handle_telegram_webhook)

    def build_aiohttp_app(self) -> web.Application:
        @web.middleware
        async def _static_no_cache(request: web.Request, handler):
            resp = await handler(request)
            if request.path == "/" or request.path.startswith("/static/"):
                resp.headers.setdefault("Cache-Control", "no-cache, must-revalidate")
            return resp

        app = web.Application(middlewares=[_static_no_cache])
        app.router.add_get("/", self.handle_index)
        app.router.add_get("/api/health", self.handle_health)
        app.router.add_get("/api/status", self.handle_status)
        app.router.add_post("/api/prefs", self.handle_prefs)
        app.router.add_post("/api/chat", self.handle_chat)
        app.router.add_get("/api/audio/{token}", self.handle_audio)
        app.router.add_post("/api/tts", self.handle_tts)
        app.router.add_post("/api/miniapp/send-to-chat", self.handle_miniapp_send_to_chat)
        if STATIC_DIR.exists():
            app.router.add_static("/static/", STATIC_DIR, show_index=False)
        return app

    async def handle_index(self, request: web.Request) -> web.StreamResponse:
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            return web.Response(text="TeleWeb UI chưa sẵn sàng.", status=500)
        return web.FileResponse(index_file)

    async def handle_health(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "app": "Milo Dịch Thuật",
                "telegram_configured": self._has_telegram_token(),
                "bot_mode": self.bot_transport_mode,
            }
        )

    async def handle_status(self, request: web.Request) -> web.Response:
        session_id, tg_user = self._resolve_session_context(request)
        prefs = self.state.get_prefs(session_id)
        return web.json_response(self._serialize_status(prefs, tg_user))

    async def handle_prefs(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Dữ liệu JSON không hợp lệ."}, status=400)

        if not isinstance(body, dict):
            return web.json_response({"error": "Body phải là JSON object."}, status=400)

        session_id, tg_user = self._resolve_session_context(request, body)
        target_lang = body.get("target_lang")
        raw_target_langs = body.get("target_langs")
        mode = body.get("mode")
        auto_audio = body.get("auto_audio")
        show_notes = body.get("show_notes")
        audio_lang_mode = body.get("audio_lang_mode")
        raw_audio_langs = body.get("audio_langs")
        audio_voice = body.get("audio_voice")
        audio_rate = body.get("audio_rate")
        bot_engine = body.get("bot_engine")

        if target_lang is not None and target_lang not in TARGET_OPTIONS:
            return web.json_response({"error": "Ngôn ngữ đích không hợp lệ."}, status=400)

        parsed_target_langs: list[str] | None = None
        if raw_target_langs is not None:
            if not isinstance(raw_target_langs, (list, str)):
                return web.json_response({"error": "target_langs phải là danh sách mã ngôn ngữ."}, status=400)
            parsed_target_langs = normalize_audio_langs(raw_target_langs)
            if not parsed_target_langs:
                return web.json_response({"error": "Cần chọn ít nhất 1 ngôn ngữ đích hợp lệ (vi, en, zh-CN)."}, status=400)

        if mode is not None and mode not in TRANSLATION_MODES:
            return web.json_response({"error": "Chế độ dịch không hợp lệ."}, status=400)
        if auto_audio is not None and not isinstance(auto_audio, bool):
            return web.json_response({"error": "auto_audio phải là boolean."}, status=400)
        if show_notes is not None and not isinstance(show_notes, bool):
            return web.json_response({"error": "show_notes phải là boolean."}, status=400)
        if audio_lang_mode is not None and audio_lang_mode not in AUDIO_LANG_MODES:
            return web.json_response({"error": "Chế độ ngôn ngữ phát âm không hợp lệ (auto, custom)."}, status=400)

        parsed_audio_langs: list[str] | None = None
        if raw_audio_langs is not None:
            if not isinstance(raw_audio_langs, (list, str)):
                return web.json_response({"error": "audio_langs phải là danh sách mã ngôn ngữ."}, status=400)
            parsed_audio_langs = normalize_audio_langs(raw_audio_langs)
            if not parsed_audio_langs:
                return web.json_response({"error": "Cần chọn ít nhất 1 ngôn ngữ phát âm hợp lệ (vi, en, zh-CN)."}, status=400)

        if audio_voice is not None and audio_voice not in AUDIO_VOICE_OPTIONS:
            return web.json_response({"error": "Giọng đọc không hợp lệ (female, male)."}, status=400)
        if audio_rate is not None and audio_rate not in AUDIO_RATE_OPTIONS:
            return web.json_response({"error": "Tốc độ phát âm không hợp lệ (slow, normal, fast)."}, status=400)
        if bot_engine is not None and bot_engine not in BOT_ENGINES:
            return web.json_response({"error": "Bộ máy bot không hợp lệ (ai, basic)."}, status=400)

        prefs = self.state.update_prefs(
            session_id,
            target_lang=target_lang,
            target_langs=parsed_target_langs,
            mode=mode,
            auto_audio=auto_audio,
            show_notes=show_notes,
            audio_lang_mode=audio_lang_mode,
            audio_langs=parsed_audio_langs,
            audio_voice=audio_voice,
            audio_rate=audio_rate,
            bot_engine=bot_engine,
        )
        return web.json_response(self._serialize_status(prefs, tg_user))

    async def handle_chat(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Dữ liệu JSON không hợp lệ."}, status=400)

        if not isinstance(body, dict):
            return web.json_response({"error": "Body phải là JSON object."}, status=400)

        raw_message = body.get("message")
        if not isinstance(raw_message, str) or not raw_message.strip():
            return web.json_response({"error": "Vui lòng nhập nội dung cần dịch."}, status=400)

        text = raw_message.strip()
        session_id, _ = self._resolve_session_context(request, body)
        prefs = self.state.get_prefs(session_id)

        effective_mode = prefs.mode
        effective_engine = prefs.bot_engine
        effective_target_option = prefs.target_lang
        effective_target_langs: list[str] | None = prefs.target_langs
        translate_text = text

        if text.startswith("/"):
            parts = text.split(maxsplit=1)
            cmd = parts[0].lower().split("@")[0]
            arg = parts[1].strip() if len(parts) > 1 else ""
            if cmd in {"/speak", "/doc"}:
                lang_override, speak_text = parse_translation_command_args(arg)
                if not speak_text:
                    return web.json_response(
                        {
                            "type": "command",
                            "command": "speak",
                            "title": "👉 Cách dùng lệnh /speak",
                            "lines": [
                                "Nhập văn bản sau /speak (ví dụ: /speak en Good morning hoặc /speak zh 你好).",
                            ],
                            "prefs": asdict(prefs),
                            "inline_actions": [],
                        }
                    )
                speak_lang = lang_override if lang_override in SUPPORTED_LANGUAGES else detect_language(speak_text)
                speak_token = self.state.register_audio_clip(speak_lang, speak_text)
                speak_url = self._build_audio_url(speak_token, prefs)
                lang_info = SUPPORTED_LANGUAGES[speak_lang]
                return web.json_response(
                    {
                        "type": "speak",
                        "lang": speak_lang,
                        "lang_info": {"name": lang_info["name"], "flag": lang_info["flag"]},
                        "text": speak_text,
                        "audio_token": speak_token,
                        "audio_url": speak_url,
                        "auto_audio_urls": [speak_url],
                        "prefs": asdict(prefs),
                    }
                )

            if cmd in {"/dich", "/translate", "/fix", "/grammar"}:
                target_override, parsed_text = parse_translation_command_args(arg)
                if not parsed_text:
                    cmd_label = "/fix" if cmd in {"/fix", "/grammar"} else "/dich"
                    return web.json_response(
                        {
                            "type": "command",
                            "command": cmd.lstrip("/"),
                            "title": f"👉 Cách dùng lệnh {cmd_label}",
                            "lines": [
                                f"Hãy nhập nội dung sau {cmd_label} (ví dụ: {cmd_label} he go school hoặc {cmd_label} zh Xin chào).",
                            ],
                            "prefs": asdict(prefs),
                            "inline_actions": [],
                        }
                    )
                translate_text = parsed_text
                if target_override:
                    effective_target_option = target_override
                    effective_target_langs = None
                if cmd in {"/fix", "/grammar"}:
                    effective_mode = "grammar"
            else:
                return web.json_response(self._handle_command(text, session_id, prefs))

        mode_override = body.get("mode")
        if isinstance(mode_override, str) and mode_override in TRANSLATION_MODES:
            effective_mode = mode_override

        engine_override = body.get("bot_engine")
        if isinstance(engine_override, str) and engine_override in BOT_ENGINES:
            effective_engine = engine_override

        source_lang = detect_language(translate_text)
        target_langs = resolve_target_languages(
            source_lang,
            effective_target_option,
            effective_target_langs,
        )

        translate_kwargs: dict[str, Any] = {}
        if effective_engine == "basic":
            translate_kwargs["use_ai"] = False

        try:
            result = await self.translator.translate(
                translate_text,
                source_lang,
                target_langs,
                effective_mode,
                **translate_kwargs,
            )
        except Exception as exc:
            logger.exception("TeleWeb translation error: %s", exc)
            return web.json_response(
                {"error": "Rất tiếc, Milo gặp sự cố khi dịch câu này. Vui lòng thử lại nhé!"},
                status=500,
            )

        suppress_auto_audio = bool(body.get("suppress_auto_audio", False))
        translations_payload: list[dict[str, Any]] = []
        target_spoken_items: list[tuple[str, str]] = []
        url_by_clip_key: dict[tuple[str, str], str] = {}
        has_target_audio = False

        for item in result.translations:
            spoken = (item.normal_text if effective_mode == "normal" else None) or item.grammar_text or item.normal_text
            audio_token: str | None = None
            audio_url: str | None = None
            if spoken:
                target_spoken_items.append((item.target_lang, spoken))
                if is_audio_lang_enabled(
                    item.target_lang,
                    audio_lang_mode=prefs.audio_lang_mode,
                    audio_langs=prefs.audio_langs,
                ):
                    audio_token = self.state.register_audio_clip(item.target_lang, spoken)
                    audio_url = self._build_audio_url(audio_token, prefs)
                    url_by_clip_key[(item.target_lang, spoken)] = audio_url
                    has_target_audio = True

            tgt_info = SUPPORTED_LANGUAGES[item.target_lang]
            translations_payload.append(
                {
                    "target_lang": item.target_lang,
                    "target_info": {"name": tgt_info["name"], "flag": tgt_info["flag"]},
                    "normal_text": item.normal_text if effective_mode in {"normal", "both"} else None,
                    "grammar_text": item.grammar_text if effective_mode in {"grammar", "both"} else None,
                    "pinyin": item.pinyin if effective_mode in {"grammar", "both"} else None,
                    "grammar_note": item.grammar_note if (prefs.show_notes and effective_mode in {"grammar", "both"}) else None,
                    "spoken_text": spoken,
                    "audio_token": audio_token,
                    "audio_url": audio_url,
                }
            )

        corrected_diff_html: str | None = None
        corrected_audio_url: str | None = None
        src_audio_enabled = is_audio_lang_enabled(
            result.source_lang,
            audio_lang_mode=prefs.audio_lang_mode,
            audio_langs=prefs.audio_langs,
        )
        if effective_mode in {"grammar", "both"} and result.corrected_source and result.corrected_source != result.original_text:
            corrected_diff_html = format_strike_diff_html(
                result.original_text,
                result.corrected_source,
                result.source_lang,
            )
            if src_audio_enabled:
                src_token = self.state.register_audio_clip(result.source_lang, result.corrected_source)
                corrected_audio_url = self._build_audio_url(src_token, prefs)
                url_by_clip_key[(result.source_lang, result.corrected_source)] = corrected_audio_url
        elif src_audio_enabled and prefs.audio_lang_mode == "custom" and not has_target_audio:
            src_spoken = (
                result.corrected_source
                if (effective_mode in {"grammar", "both"} and result.corrected_source)
                else result.original_text
            )
            if src_spoken:
                src_token = self.state.register_audio_clip(result.source_lang, src_spoken)
                corrected_audio_url = self._build_audio_url(src_token, prefs)
                url_by_clip_key[(result.source_lang, src_spoken)] = corrected_audio_url

        auto_audio_urls: list[str] = []
        if not suppress_auto_audio:
            selected_audio = resolve_auto_audio_items(
                auto_audio=prefs.auto_audio,
                audio_langs=prefs.audio_langs,
                source_lang=result.source_lang,
                original_text=result.original_text,
                corrected_source=result.corrected_source,
                mode=effective_mode,
                target_spoken_items=target_spoken_items,
                audio_lang_mode=prefs.audio_lang_mode,
            )
            for lang_code, spoken_txt in selected_audio:
                mapped_url = url_by_clip_key.get((lang_code, spoken_txt))
                if not mapped_url:
                    tok = self.state.register_audio_clip(lang_code, spoken_txt)
                    mapped_url = self._build_audio_url(tok, prefs)
                auto_audio_urls.append(mapped_url)

        src_info = SUPPORTED_LANGUAGES[result.source_lang]
        return web.json_response(
            {
                "type": "translation",
                "source_lang": result.source_lang,
                "source_info": {"name": src_info["name"], "flag": src_info["flag"]},
                "original_text": result.original_text,
                "corrected_source": result.corrected_source if effective_mode in {"grammar", "both"} else None,
                "corrected_diff_html": corrected_diff_html,
                "source_grammar_note": (
                    result.source_grammar_note
                    if (prefs.show_notes and effective_mode in {"grammar", "both"})
                    else None
                ),
                "corrected_source_audio_url": corrected_audio_url,
                "used_ai": result.used_ai,
                "bot_engine": effective_engine,
                "mode": effective_mode,
                "show_notes": prefs.show_notes,
                "prefs": asdict(prefs),
                "translations": translations_payload,
                "auto_audio_urls": auto_audio_urls,
            }
        )

    def _handle_command(
        self,
        text: str,
        session_id: str,
        prefs: UserPreferences,
    ) -> dict[str, Any]:
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower().split("@")[0]
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "/start":
            return {
                "type": "command",
                "command": "start",
                "title": "👋 Chào mừng đến với Milo Dịch Thuật (TeleWeb)",
                "lines": [
                    "Hỗ trợ 3 ngôn ngữ: 🇻🇳 Tiếng Việt • 🇺🇸 Tiếng Anh • 🇨🇳 Tiếng Trung.",
                    "1️⃣ Dịch thông thường — nhanh, sát nghĩa gốc.",
                    "2️⃣ Dịch chuẩn ngữ pháp — sửa lỗi câu gốc & dịch tự nhiên.",
                    "3️⃣ Âm thanh theo yêu cầu — chọn linh hoạt ngôn ngữ phát âm, chỉ phát khi bấm nút 🔊 hoặc /speak.",
                    "👉 Hãy gõ câu Tiếng Việt, Tiếng Anh hoặc Tiếng Trung vào ô chat bên dưới!",
                ],
                "prefs": asdict(prefs),
                "inline_actions": [],
            }

        if cmd == "/help":
            return {
                "type": "command",
                "command": "help",
                "title": "📖 Hướng dẫn sử dụng Milo Dịch Thuật",
                "lines": [
                    "• Nhắn văn bản bất kỳ (Việt / Anh / Trung) để dịch tự động.",
                    "• /dich [vi|en|zh] <câu> — Dịch nhanh sang ngôn ngữ chỉ định.",
                    "• /fix <câu> — Sửa lỗi ngữ pháp & dịch chuẩn.",
                    "• /speak [vi|en|zh] <câu> — Phát âm trực tiếp câu theo ngôn ngữ chọn.",
                    "• /lang [auto|all|vi,en|...] — Bật/tắt linh hoạt từng ngôn ngữ đích (Việt / Anh / Trung).",
                    "• /mode — Chọn chế độ (Thông thường, Chuẩn ngữ pháp, Cả hai).",
                    "• /engine [ai|basic] — Chuyển đổi giữa 🤖 Milo AI và ⚡ Milo Basic.",
                    "• /audio [auto|all|vi,zh|male|slow|on|off] — Chọn ngôn ngữ phát âm, giọng đọc & tốc độ.",
                    "• /notes — Bật/tắt giải thích ngữ pháp.",
                    "• /status — Xem trạng thái cài đặt hiện tại.",
                ],
                "prefs": asdict(prefs),
                "inline_actions": [],
            }

        if cmd == "/lang":
            if arg:
                parsed_lang = parse_lang_command_args(arg)
                if parsed_lang is None:
                    return {
                        "type": "command",
                        "command": "lang",
                        "title": "⚠️ Tham số /lang chưa hợp lệ",
                        "lines": [
                            "Ví dụ hợp lệ: /lang auto, /lang en, /lang vi,en hoặc /lang all.",
                        ],
                        "prefs": asdict(prefs),
                        "inline_actions": self._build_lang_actions(prefs),
                    }
                if parsed_lang:
                    prefs = self.state.update_prefs(
                        session_id,
                        target_lang=parsed_lang.get("target_lang"),  # type: ignore[arg-type]
                        target_langs=parsed_lang.get("target_langs"),  # type: ignore[arg-type]
                    )
            return {
                "type": "command",
                "command": "lang",
                "title": f"🌐 Ngôn ngữ đích: {format_target_langs_label(prefs.target_lang, prefs.target_langs)}",
                "lines": ["Bấm từng ngôn ngữ bên dưới để bật/tắt linh hoạt hoặc chọn 🌐 Tự động."],
                "prefs": asdict(prefs),
                "inline_actions": self._build_lang_actions(prefs),
            }

        if cmd == "/mode":
            if arg.lower() in TRANSLATION_MODES:
                prefs = self.state.update_prefs(session_id, mode=arg.lower())
                return {
                    "type": "command",
                    "command": "mode",
                    "title": f"⚙️ Đã chọn chế độ: {TRANSLATION_MODES[prefs.mode]}",
                    "lines": ["Chế độ dịch đã được cập nhật."],
                    "prefs": asdict(prefs),
                    "inline_actions": self._build_mode_actions(prefs.mode),
                }
            return {
                "type": "command",
                "command": "mode",
                "title": "⚙️ Chọn chế độ dịch:",
                "lines": [f"Hiện tại: {TRANSLATION_MODES[prefs.mode]}"],
                "prefs": asdict(prefs),
                "inline_actions": self._build_mode_actions(prefs.mode),
            }

        if cmd == "/audio":
            if arg:
                parsed = parse_audio_command_args(arg)
                if parsed is None:
                    return {
                        "type": "command",
                        "command": "audio",
                        "title": "⚠️ Tham số /audio chưa hợp lệ",
                        "lines": [
                            "Ví dụ hợp lệ: /audio auto, /audio en, /audio vi,zh, /audio male slow, /audio all, /audio on, /audio off.",
                        ],
                        "prefs": asdict(prefs),
                        "inline_actions": self._build_audio_actions(prefs),
                    }
                if parsed:
                    prefs = self.state.update_prefs(
                        session_id,
                        auto_audio=parsed.get("auto_audio"),  # type: ignore[arg-type]
                        audio_lang_mode=parsed.get("audio_lang_mode"),  # type: ignore[arg-type]
                        audio_langs=parsed.get("audio_langs"),  # type: ignore[arg-type]
                        audio_voice=parsed.get("audio_voice"),  # type: ignore[arg-type]
                        audio_rate=parsed.get("audio_rate"),  # type: ignore[arg-type]
                    )
            return {
                "type": "command",
                "command": "audio",
                "title": "🔊 Cài đặt âm thanh phát âm:",
                "lines": [
                    f"• Ngôn ngữ phát âm: {format_audio_langs_label(prefs.audio_langs, prefs.audio_lang_mode)}",
                    f"• Giọng đọc: {AUDIO_VOICE_OPTIONS[prefs.audio_voice]}",
                    f"• Tốc độ: {AUDIO_RATE_OPTIONS[prefs.audio_rate]}",
                    "• Tự động phát sau dịch: "
                    + ("🔊 Bật" if prefs.auto_audio else "🔇 Tắt (chỉ phát khi bấm nút 🔊 hoặc /speak)"),
                ],
                "prefs": asdict(prefs),
                "inline_actions": self._build_audio_actions(prefs),
            }

        if cmd == "/notes":
            if arg.lower() in {"on", "off", "true", "false"}:
                enabled = arg.lower() in {"on", "true"}
                prefs = self.state.update_prefs(session_id, show_notes=enabled)
            elif not arg:
                prefs = self.state.update_prefs(session_id, show_notes=not prefs.show_notes)
            return {
                "type": "command",
                "command": "notes",
                "title": "📝 Giải thích ngữ pháp:",
                "lines": [
                    "Trạng thái: "
                    + ("📝 Đang hiện giải thích ngữ pháp" if prefs.show_notes else "🙈 Đang ẩn giải thích ngữ pháp")
                ],
                "prefs": asdict(prefs),
                "inline_actions": [
                    {
                        "kind": "show_notes",
                        "value": True,
                        "label": ("✅ " if prefs.show_notes else "") + "📝 Hiện giải thích",
                        "active": prefs.show_notes,
                    },
                    {
                        "kind": "show_notes",
                        "value": False,
                        "label": ("✅ " if not prefs.show_notes else "") + "🙈 Ẩn giải thích",
                        "active": not prefs.show_notes,
                    },
                ],
            }

        if cmd in {"/engine", "/ai", "/basic"}:
            requested = "ai" if cmd == "/ai" else ("basic" if cmd == "/basic" else arg.lower())
            if requested and requested not in BOT_ENGINES:
                return {
                    "type": "command",
                    "command": "engine",
                    "title": "⚠️ Tham số /engine chưa hợp lệ",
                    "lines": ["Chọn /engine ai hoặc /engine basic."],
                    "prefs": asdict(prefs),
                    "inline_actions": self._build_engine_actions(prefs.bot_engine),
                }
            if requested in BOT_ENGINES:
                prefs = self.state.update_prefs(session_id, bot_engine=requested)
            return {
                "type": "command",
                "command": "engine",
                "title": f"🤖 Bộ máy hiện tại: {BOT_ENGINES[prefs.bot_engine]}",
                "lines": [
                    "• Milo AI: Dùng Gemini/OpenAI chuẩn ngữ pháp, giải thích chi tiết & Pinyin.",
                    "• Milo Basic: Dùng Google/Bing + LanguageTool EN miễn phí, tốc độ nhanh.",
                ],
                "prefs": asdict(prefs),
                "inline_actions": self._build_engine_actions(prefs.bot_engine),
            }

        if cmd == "/status":
            if prefs.bot_engine == "basic":
                engine = "⚡ Milo Basic (Miễn phí nhanh: Google + LanguageTool EN)"
            elif self.settings.has_ai_provider():
                engine = f"🤖 Milo AI ({self.settings.translation_provider})"
            else:
                engine = "🤖 Milo AI (chưa có AI key -> tự dùng Basic fallback)"
            return {
                "type": "command",
                "command": "status",
                "title": "📊 Trạng thái Milo Dịch Thuật",
                "lines": [
                    f"• Bot xử lý: {engine}",
                    f"• Ngôn ngữ đích: {format_target_langs_label(prefs.target_lang, prefs.target_langs)}",
                    f"• Chế độ dịch: {TRANSLATION_MODES[prefs.mode]}",
                    f"• Ngôn ngữ phát âm: {format_audio_langs_label(prefs.audio_langs, prefs.audio_lang_mode)}",
                    "• Tự động phát MP3 sau dịch: " + ("🔊 Bật" if prefs.auto_audio else "🔇 Tắt (chỉ phát khi bấm 🔊 / /speak)"),
                    f"• Giọng & tốc độ đọc: {AUDIO_VOICE_OPTIONS[prefs.audio_voice]} • {AUDIO_RATE_OPTIONS[prefs.audio_rate]}",
                    "• Giải thích ngữ pháp: " + ("📝 Hiện" if prefs.show_notes else "🙈 Ẩn"),
                ],
                "prefs": asdict(prefs),
                "inline_actions": [],
            }

        return {
            "type": "command",
            "command": "unknown",
            "title": "❓ Lệnh chưa được hỗ trợ",
            "lines": [
                f"Không nhận ra lệnh `{cmd}`.",
                "Gõ /help để xem danh sách lệnh hỗ trợ.",
            ],
            "prefs": asdict(prefs),
            "inline_actions": [],
        }

    def _build_lang_actions(self, prefs: UserPreferences) -> list[dict[str, Any]]:
        is_auto = prefs.target_lang == "auto"
        is_all = (not is_auto) and (len(prefs.target_langs) == len(AUDIO_LANG_ORDER))
        actions: list[dict[str, Any]] = [
            {
                "kind": "target_lang",
                "value": "auto",
                "label": ("✅ " if is_auto else "") + "🌐 Tự động (Việt ↔ Anh & Trung)",
                "active": is_auto,
            }
        ]
        for code in AUDIO_LANG_ORDER:
            info = SUPPORTED_LANGUAGES[code]
            selected = (not is_auto) and (code in prefs.target_langs)
            actions.append(
                {
                    "kind": "target_lang_toggle",
                    "value": code,
                    "label": ("✅ " if selected else "⬜ ") + f"{info['flag']} {info['name']}",
                    "active": selected,
                }
            )
        actions.append(
            {
                "kind": "target_lang",
                "value": "all",
                "label": ("✅ " if is_all else "") + "🌍 Tất cả",
                "active": is_all,
            }
        )
        return actions

    def _build_mode_actions(self, current: str) -> list[dict[str, Any]]:
        return [
            {
                "kind": "mode",
                "value": code,
                "label": ("✅ " if code == current else "") + label,
                "active": code == current,
            }
            for code, label in TRANSLATION_MODES.items()
        ]

    def _build_engine_actions(self, current: str) -> list[dict[str, Any]]:
        return [
            {
                "kind": "bot_engine",
                "value": code,
                "label": ("✅ " if code == current else "") + label,
                "active": code == current,
            }
            for code, label in BOT_ENGINES.items()
        ]

    def _build_audio_actions(self, prefs: UserPreferences) -> list[dict[str, Any]]:
        is_auto_lang = prefs.audio_lang_mode == "auto"
        all_selected = (not is_auto_lang) and (len(prefs.audio_langs) == len(AUDIO_LANG_ORDER))
        actions: list[dict[str, Any]] = [
            {
                "kind": "audio_lang_mode",
                "value": "auto",
                "label": ("✅ " if is_auto_lang else "") + "🌐 Tự động (theo bản dịch)",
                "active": is_auto_lang,
            }
        ]
        for code in AUDIO_LANG_ORDER:
            info = SUPPORTED_LANGUAGES[code]
            selected = (not is_auto_lang) and (code in prefs.audio_langs)
            actions.append(
                {
                    "kind": "audio_lang_toggle",
                    "value": code,
                    "label": ("✅ " if selected else "⬜ ") + f"{info['flag']} {info['name']}",
                    "active": selected,
                }
            )
        actions.append(
            {
                "kind": "audio_langs",
                "value": list(AUDIO_LANG_ORDER),
                "label": ("✅ " if all_selected else "") + "🌍 Tất cả",
                "active": all_selected,
            }
        )
        for v_code, v_label in AUDIO_VOICE_OPTIONS.items():
            actions.append(
                {
                    "kind": "audio_voice",
                    "value": v_code,
                    "label": ("✅ " if prefs.audio_voice == v_code else "") + v_label,
                    "active": prefs.audio_voice == v_code,
                }
            )
        for r_code, r_label in (("slow", "🐢 Chậm"), ("normal", "▶️ Chuẩn"), ("fast", "🐇 Nhanh")):
            actions.append(
                {
                    "kind": "audio_rate",
                    "value": r_code,
                    "label": ("✅ " if prefs.audio_rate == r_code else "") + r_label,
                    "active": prefs.audio_rate == r_code,
                }
            )
        actions.extend(
            [
                {
                    "kind": "auto_audio",
                    "value": False,
                    "label": ("✅ " if not prefs.auto_audio else "") + "🔇 Chỉ phát khi bấm 🔊",
                    "active": not prefs.auto_audio,
                },
                {
                    "kind": "auto_audio",
                    "value": True,
                    "label": ("✅ " if prefs.auto_audio else "") + "🔊 Tự gửi MP3",
                    "active": prefs.auto_audio,
                },
            ]
        )
        return actions

    async def _synthesize_cached(
        self,
        cache_key: str,
        lang_code: str,
        text: str,
        *,
        voice_gender: str = "female",
        rate: str = "normal",
    ) -> bytes | None:
        if cache_key in self._audio_bytes_cache:
            self._audio_bytes_cache.move_to_end(cache_key)
            return self._audio_bytes_cache[cache_key]

        if voice_gender == "female" and rate == "normal":
            audio_bytes = await self.tts.synthesize(text, lang_code)
        else:
            audio_bytes = await self.tts.synthesize(
                text,
                lang_code,
                voice_gender=voice_gender,
                rate=rate,
            )
        if not audio_bytes:
            return None

        self._audio_bytes_cache[cache_key] = audio_bytes
        self._audio_bytes_cache.move_to_end(cache_key)
        while len(self._audio_bytes_cache) > self._max_audio_bytes_cache:
            self._audio_bytes_cache.popitem(last=False)
        return audio_bytes

    async def handle_audio(self, request: web.Request) -> web.Response:
        token = request.match_info.get("token", "").strip()
        clip = self.state.get_audio_clip(token)
        if not clip:
            return web.json_response(
                {"error": "Âm thanh không tồn tại hoặc đã hết hạn."},
                status=404,
            )

        voice = request.query.get("voice", "female").strip().lower()
        if voice not in AUDIO_VOICE_OPTIONS:
            voice = "female"
        rate = request.query.get("rate", "normal").strip().lower()
        if rate not in AUDIO_RATE_OPTIONS:
            rate = "normal"

        lang_code, text_to_speak = clip
        cache_key = f"{token}:{voice}:{rate}"
        audio_bytes = await self._synthesize_cached(
            cache_key,
            lang_code,
            text_to_speak,
            voice_gender=voice,
            rate=rate,
        )
        if not audio_bytes:
            return web.json_response(
                {"error": "Không thể tạo âm thanh TTS lúc này."},
                status=502,
            )

        return web.Response(
            body=audio_bytes,
            content_type="audio/mpeg",
            headers={
                "Cache-Control": "public, max-age=3600",
                "Content-Disposition": f'inline; filename="milo_{lang_code}.mp3"',
            },
        )

    async def handle_tts(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Dữ liệu JSON không hợp lệ."}, status=400)

        if not isinstance(body, dict):
            return web.json_response({"error": "Body phải là JSON object."}, status=400)

        text = str(body.get("text") or "").strip()
        lang = str(body.get("lang") or "").strip()
        voice = str(body.get("voice") or "female").strip().lower()
        rate = str(body.get("rate") or "normal").strip().lower()
        if not text or lang not in SUPPORTED_LANGUAGES:
            return web.json_response(
                {"error": "Thiếu văn bản hoặc mã ngôn ngữ không hợp lệ (vi, en, zh-CN)."},
                status=400,
            )
        if voice not in AUDIO_VOICE_OPTIONS:
            voice = "female"
        if rate not in AUDIO_RATE_OPTIONS:
            rate = "normal"

        if voice == "female" and rate == "normal":
            audio_bytes = await self.tts.synthesize(text, lang)
        else:
            audio_bytes = await self.tts.synthesize(text, lang, voice_gender=voice, rate=rate)
        if not audio_bytes:
            return web.json_response({"error": "Tạo âm thanh thất bại."}, status=502)

        return web.Response(body=audio_bytes, content_type="audio/mpeg")

    async def handle_miniapp_send_to_chat(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Dữ liệu JSON không hợp lệ."}, status=400)

        if not isinstance(body, dict):
            return web.json_response({"error": "Body phải là JSON object."}, status=400)

        _, tg_user = self._resolve_session_context(request, body)
        if tg_user is None:
            return web.json_response(
                {"error": "Cần mở từ Telegram Mini App hợp lệ để gửi vào chat."},
                status=401,
            )
        if self.tg_app is None:
            return web.json_response(
                {"error": "Telegram Bot chưa được gắn với máy chủ TeleWeb này."},
                status=503,
            )

        raw_text = str(body.get("text") or "").strip()
        original_text = str(body.get("original_text") or "").strip()
        translations = body.get("translations")

        if isinstance(translations, list) and original_text:
            src_code = str(body.get("source_lang") or "")
            src_info = SUPPORTED_LANGUAGES.get(src_code, {"flag": "🌐", "name": src_code or "Nguồn"})
            lines = [
                "📱 <b>Gửi từ TeleWeb Mini App</b>",
                f"<b>{src_info['flag']} Nguồn ({html.escape(src_info['name'])})</b>",
                f"<code>{html.escape(original_text)}</code>",
            ]
            corrected = str(body.get("corrected_source") or "").strip()
            if corrected and corrected != original_text:
                lines.append(f"✍️ <b>Chuẩn ngữ pháp:</b> <code>{html.escape(corrected)}</code>")

            for item in translations:
                if not isinstance(item, dict):
                    continue
                tgt_code = str(item.get("target_lang") or "")
                tgt_info = SUPPORTED_LANGUAGES.get(tgt_code, {"flag": "🌐", "name": tgt_code})
                lines.append("")
                lines.append(f"<b>{tgt_info['flag']} {html.escape(tgt_info['name'])}</b>")
                if item.get("normal_text"):
                    lines.append(f"⚡ <b>Thông thường:</b>\n<code>{html.escape(str(item['normal_text']))}</code>")
                if item.get("grammar_text"):
                    lines.append(f"✨ <b>Chuẩn ngữ pháp:</b>\n<code>{html.escape(str(item['grammar_text']))}</code>")
                if item.get("pinyin"):
                    lines.append(f"🔤 <b>Pinyin:</b> <code>{html.escape(str(item['pinyin']))}</code>")
            msg_html = "\n".join(lines)[:3900]
        elif raw_text:
            msg_html = f"📱 <b>Gửi từ TeleWeb Mini App:</b>\n<code>{html.escape(raw_text[:3500])}</code>"
        else:
            return web.json_response({"error": "Không có nội dung để gửi vào chat."}, status=400)

        try:
            await self.tg_app.bot.send_message(
                chat_id=tg_user.id,
                text=msg_html,
                parse_mode=ParseMode.HTML,
            )
        except Exception as exc:
            logger.warning("Mini App send-to-chat failed for user %s: %s", tg_user.id, exc)
            return web.json_response({"error": "Không thể gửi tin nhắn vào chat Telegram lúc này."}, status=502)

        return web.json_response({"ok": True, "chat_id": tg_user.id})
