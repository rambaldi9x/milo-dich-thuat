"""TeleWeb server (Telegram-Web style chatbot UI + REST API) for Milo Dịch Thuật."""

from __future__ import annotations

import hmac
import logging
import re
from collections import OrderedDict
from dataclasses import asdict
from pathlib import Path
from typing import Any

from aiohttp import web
from telegram import Update
from telegram.ext import Application

from src.config import SUPPORTED_LANGUAGES, TARGET_OPTIONS, TRANSLATION_MODES, Settings
from src.language import (
    detect_language,
    format_strike_diff_html,
    parse_translation_command_args,
    resolve_target_languages,
)
from src.state import UserPreferences, UserStateStore
from src.translator import TranslatorService
from src.tts import TTSService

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

    def _has_telegram_token(self) -> bool:
        return self.settings.has_real_telegram_token()

    def _serialize_status(self, prefs: UserPreferences) -> dict[str, Any]:
        has_ai = self.settings.has_ai_provider()
        return {
            "prefs": asdict(prefs),
            "languages": {
                code: {"name": info["name"], "flag": info["flag"]}
                for code, info in SUPPORTED_LANGUAGES.items()
            },
            "target_options": TARGET_OPTIONS,
            "modes": TRANSLATION_MODES,
            "has_ai": has_ai,
            "provider": self.settings.translation_provider if has_ai else "free-fallback",
            "telegram_configured": self._has_telegram_token(),
            "bot_mode": self.bot_transport_mode,
        }

    def attach_telegram_webhook(
        self,
        app: web.Application,
        tg_app: Application,
        path: str = "/telegram/webhook",
        secret_token: str = "",
    ) -> None:
        """Attach a Telegram Bot Webhook POST endpoint to the aiohttp app."""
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
        app = web.Application()
        app.router.add_get("/", self.handle_index)
        app.router.add_get("/api/health", self.handle_health)
        app.router.add_get("/api/status", self.handle_status)
        app.router.add_post("/api/prefs", self.handle_prefs)
        app.router.add_post("/api/chat", self.handle_chat)
        app.router.add_get("/api/audio/{token}", self.handle_audio)
        app.router.add_post("/api/tts", self.handle_tts)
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
        session_id = _normalize_session_id(request.query.get("session_id"))
        prefs = self.state.get_prefs(session_id)
        return web.json_response(self._serialize_status(prefs))

    async def handle_prefs(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Dữ liệu JSON không hợp lệ."}, status=400)

        if not isinstance(body, dict):
            return web.json_response({"error": "Body phải là JSON object."}, status=400)

        session_id = _normalize_session_id(body.get("session_id"))
        target_lang = body.get("target_lang")
        mode = body.get("mode")
        auto_audio = body.get("auto_audio")
        show_notes = body.get("show_notes")

        if target_lang is not None and target_lang not in TARGET_OPTIONS:
            return web.json_response({"error": "Ngôn ngữ đích không hợp lệ."}, status=400)
        if mode is not None and mode not in TRANSLATION_MODES:
            return web.json_response({"error": "Chế độ dịch không hợp lệ."}, status=400)
        if auto_audio is not None and not isinstance(auto_audio, bool):
            return web.json_response({"error": "auto_audio phải là boolean."}, status=400)
        if show_notes is not None and not isinstance(show_notes, bool):
            return web.json_response({"error": "show_notes phải là boolean."}, status=400)

        prefs = self.state.update_prefs(
            session_id,
            target_lang=target_lang,
            mode=mode,
            auto_audio=auto_audio,
            show_notes=show_notes,
        )
        return web.json_response(self._serialize_status(prefs))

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
        session_id = _normalize_session_id(body.get("session_id"))
        prefs = self.state.get_prefs(session_id)

        effective_mode = prefs.mode
        effective_target_option = prefs.target_lang
        translate_text = text

        if text.startswith("/"):
            parts = text.split(maxsplit=1)
            cmd = parts[0].lower().split("@")[0]
            arg = parts[1].strip() if len(parts) > 1 else ""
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
                if cmd in {"/fix", "/grammar"}:
                    effective_mode = "grammar"
            else:
                return web.json_response(self._handle_command(text, session_id, prefs))

        mode_override = body.get("mode")
        if isinstance(mode_override, str) and mode_override in TRANSLATION_MODES:
            effective_mode = mode_override

        source_lang = detect_language(translate_text)
        target_langs = resolve_target_languages(source_lang, effective_target_option)

        try:
            result = await self.translator.translate(translate_text, source_lang, target_langs, effective_mode)
        except Exception as exc:
            logger.exception("TeleWeb translation error: %s", exc)
            return web.json_response(
                {"error": "Rất tiếc, Milo gặp sự cố khi dịch câu này. Vui lòng thử lại nhé!"},
                status=500,
            )

        translations_payload: list[dict[str, Any]] = []
        auto_audio_urls: list[str] = []

        for item in result.translations:
            spoken = (item.normal_text if effective_mode == "normal" else None) or item.grammar_text or item.normal_text
            audio_token: str | None = None
            audio_url: str | None = None
            if spoken:
                audio_token = self.state.register_audio_clip(item.target_lang, spoken)
                audio_url = f"/api/audio/{audio_token}"
                if prefs.auto_audio:
                    auto_audio_urls.append(audio_url)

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
        if effective_mode in {"grammar", "both"} and result.corrected_source and result.corrected_source != result.original_text:
            corrected_diff_html = format_strike_diff_html(
                result.original_text,
                result.corrected_source,
                result.source_lang,
            )
            src_token = self.state.register_audio_clip(result.source_lang, result.corrected_source)
            corrected_audio_url = f"/api/audio/{src_token}"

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
                    "3️⃣ Âm thanh phát âm — tự động đọc & nghe lại bất kỳ lúc nào.",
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
                    "• /lang — Chọn ngôn ngữ đích (Tự động, Việt, Anh, Trung, Tất cả).",
                    "• /mode — Chọn chế độ (Thông thường, Chuẩn ngữ pháp, Cả hai).",
                    "• /audio — Bật/tắt tự động phát âm thanh.",
                    "• /notes — Bật/tắt giải thích ngữ pháp.",
                    "• /status — Xem trạng thái cài đặt hiện tại.",
                ],
                "prefs": asdict(prefs),
                "inline_actions": [],
            }

        if cmd == "/lang":
            if arg in TARGET_OPTIONS:
                prefs = self.state.update_prefs(session_id, target_lang=arg)
                return {
                    "type": "command",
                    "command": "lang",
                    "title": f"🌐 Đã chọn ngôn ngữ đích: {TARGET_OPTIONS[prefs.target_lang]}",
                    "lines": ["Các tin nhắn tiếp theo sẽ dịch theo cấu hình mới."],
                    "prefs": asdict(prefs),
                    "inline_actions": self._build_lang_actions(prefs.target_lang),
                }
            return {
                "type": "command",
                "command": "lang",
                "title": "🌐 Chọn ngôn ngữ đích muốn dịch sang:",
                "lines": [f"Hiện tại: {TARGET_OPTIONS[prefs.target_lang]}"],
                "prefs": asdict(prefs),
                "inline_actions": self._build_lang_actions(prefs.target_lang),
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
            if arg.lower() in {"on", "off", "true", "false"}:
                enabled = arg.lower() in {"on", "true"}
                prefs = self.state.update_prefs(session_id, auto_audio=enabled)
            return {
                "type": "command",
                "command": "audio",
                "title": "🔊 Cài đặt âm thanh phát âm:",
                "lines": [
                    "Trạng thái: "
                    + ("🔊 Bật (tự động phát âm)" if prefs.auto_audio else "🔇 Tắt (chỉ bấm nút nghe)")
                ],
                "prefs": asdict(prefs),
                "inline_actions": self._build_audio_actions(prefs.auto_audio),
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

        if cmd == "/status":
            engine = (
                f"🤖 AI ({self.settings.translation_provider})"
                if self.settings.has_ai_provider()
                else "🌐 Miễn phí (Google + LanguageTool EN)"
            )
            return {
                "type": "command",
                "command": "status",
                "title": "📊 Trạng thái Milo Dịch Thuật",
                "lines": [
                    f"• Ngôn ngữ đích: {TARGET_OPTIONS[prefs.target_lang]}",
                    f"• Chế độ dịch: {TRANSLATION_MODES[prefs.mode]}",
                    "• Tự động phát âm: " + ("🔊 Bật" if prefs.auto_audio else "🔇 Tắt"),
                    "• Giải thích ngữ pháp: " + ("📝 Hiện" if prefs.show_notes else "🙈 Ẩn"),
                    f"• Bộ máy ngữ pháp: {engine}",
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

    def _build_lang_actions(self, current: str) -> list[dict[str, Any]]:
        return [
            {
                "kind": "target_lang",
                "value": code,
                "label": ("✅ " if code == current else "") + label,
                "active": code == current,
            }
            for code, label in TARGET_OPTIONS.items()
        ]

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

    def _build_audio_actions(self, auto_audio: bool) -> list[dict[str, Any]]:
        return [
            {
                "kind": "auto_audio",
                "value": True,
                "label": ("✅ " if auto_audio else "") + "🔊 Bật tự động phát âm",
                "active": auto_audio,
            },
            {
                "kind": "auto_audio",
                "value": False,
                "label": ("✅ " if not auto_audio else "") + "🔇 Tắt (chỉ bấm nút)",
                "active": not auto_audio,
            },
        ]

    async def _synthesize_cached(self, cache_key: str, lang_code: str, text: str) -> bytes | None:
        if cache_key in self._audio_bytes_cache:
            self._audio_bytes_cache.move_to_end(cache_key)
            return self._audio_bytes_cache[cache_key]

        audio_bytes = await self.tts.synthesize(text, lang_code)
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

        lang_code, text_to_speak = clip
        audio_bytes = await self._synthesize_cached(token, lang_code, text_to_speak)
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
        if not text or lang not in SUPPORTED_LANGUAGES:
            return web.json_response(
                {"error": "Thiếu văn bản hoặc mã ngôn ngữ không hợp lệ (vi, en, zh-CN)."},
                status=400,
            )

        audio_bytes = await self.tts.synthesize(text, lang)
        if not audio_bytes:
            return web.json_response({"error": "Tạo âm thanh thất bại."}, status=502)

        return web.Response(body=audio_bytes, content_type="audio/mpeg")
