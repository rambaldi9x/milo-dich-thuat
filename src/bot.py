"""Telegram bot handlers, keyboards, inline mode, voice STT, and formatting for Milo Dịch Thuật."""

from __future__ import annotations

import asyncio
import hashlib
import html
import io
import json
import logging
import re
from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InputTextMessageContent,
    KeyboardButton,
    MenuButtonWebApp,
    ReplyKeyboardMarkup,
    Update,
    WebAppInfo,
)
from telegram.constants import ChatAction, ChatType, ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    filters,
)

from src.config import (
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
    parse_audio_command_args,
    parse_lang_command_args,
    parse_translation_command_args,
    resolve_target_languages,
)
from src.state import UserPreferences, UserStateStore
from src.translator import TranslationResult, TranslatorService
from src.tts import TTSService, is_audio_lang_enabled, resolve_auto_audio_items

logger = logging.getLogger(__name__)

BTN_LANG = "🌐 Đổi ngôn ngữ"
BTN_MODE = "⚙️ Chế độ dịch"
BTN_AUDIO = "🔊 Âm thanh"
BTN_HELP = "❓ Hướng dẫn"

BOT_COMMANDS = [
    BotCommand("start", "Bắt đầu & xem cài đặt"),
    BotCommand("app", "Mở giao diện TeleWeb Mini App"),
    BotCommand("dich", "Dịch nhanh câu hoặc tin nhắn trả lời"),
    BotCommand("fix", "Sửa lỗi ngữ pháp & dịch chuẩn"),
    BotCommand("speak", "Phát âm trực tiếp câu hoặc tin nhắn trả lời"),
    BotCommand("lang", "Chọn ngôn ngữ đích (Việt / Anh / Trung)"),
    BotCommand("mode", "Chọn chế độ (Thông thường / Chuẩn ngữ pháp / Cả hai)"),
    BotCommand("engine", "Chuyển đổi Bot AI / Bot Basic"),
    BotCommand("audio", "Chọn ngôn ngữ phát âm, giọng đọc & tốc độ"),
    BotCommand("status", "Xem cấu hình hiện tại"),
    BotCommand("help", "Hướng dẫn sử dụng"),
]


def build_main_reply_keyboard(web_app_url: str = "") -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(BTN_LANG), KeyboardButton(BTN_MODE)],
        [KeyboardButton(BTN_AUDIO), KeyboardButton(BTN_HELP)],
    ]
    cleaned = (web_app_url or "").strip()
    if cleaned.startswith("https://"):
        rows.append([KeyboardButton("🌐 Mở TeleWeb Mini App", web_app=WebAppInfo(url=cleaned))])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


MAIN_REPLY_KEYBOARD = build_main_reply_keyboard()

_MAX_VOICE_BYTES = 10 * 1024 * 1024
_DEFAULT_BOT_USERNAME = "milo_dich_thuat_2026_bot"


def _escape(text: str) -> str:
    return html.escape(text, quote=False)


_format_strike_diff = format_strike_diff_html


def _bot_username(context: ContextTypes.DEFAULT_TYPE | None) -> str:
    bot_obj = getattr(context, "bot", None) if context is not None else None
    username = (getattr(bot_obj, "username", None) or "").strip()
    return username or _DEFAULT_BOT_USERNAME


def _normalize_audio_mime(raw_mime: str | None) -> str:
    cleaned = (raw_mime or "audio/ogg").split(";", 1)[0].strip().lower()
    if cleaned == "audio/oga":
        return "audio/ogg"
    return cleaned or "audio/ogg"


def _split_html_chunks(text: str, max_len: int = 3800) -> list[str]:
    """Split HTML message along newline boundaries without breaking inline tags."""
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for line in text.split("\n"):
        if len(line) > max_len:
            if current:
                chunks.append("\n".join(current))
                current = []
                current_len = 0
            plain = re.sub(r"</?(?:b|i|s|code)>", "", line)
            for idx in range(0, len(plain), max_len):
                chunks.append(plain[idx : idx + max_len])
            continue

        line_len = len(line) + 1
        if current and current_len + line_len > max_len:
            chunks.append("\n".join(current))
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += line_len

    if current:
        chunks.append("\n".join(current))
    return chunks


def build_lang_keyboard(current: UserPreferences | str) -> InlineKeyboardMarkup:
    if isinstance(current, str):
        target_lang = current
        target_langs = [current] if current in SUPPORTED_LANGUAGES else list(AUDIO_LANG_ORDER)
    else:
        target_lang = current.target_lang
        target_langs = current.target_langs

    is_auto = target_lang == "auto"
    is_all = (not is_auto) and (len(target_langs) == len(AUDIO_LANG_ORDER))

    lang_buttons = [
        InlineKeyboardButton(
            f"{'✅ ' if (not is_auto and code in target_langs) else '⬜ '}{SUPPORTED_LANGUAGES[code]['flag']} {SUPPORTED_LANGUAGES[code]['name']}",
            callback_data=f"toggle_target_lang:{code}",
        )
        for code in AUDIO_LANG_ORDER
    ]
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    ("✅ " if is_auto else "") + "🌐 Tự động (Việt ↔ Anh & Trung)",
                    callback_data="set_lang:auto",
                )
            ],
            lang_buttons,
            [
                InlineKeyboardButton(
                    ("✅ " if is_all else "") + "🌍 Chọn tất cả (Việt + Anh + Trung)",
                    callback_data="set_lang:all",
                )
            ],
        ]
    )


def format_lang_settings_message(prefs: UserPreferences) -> str:
    selected_label = format_target_langs_label(prefs.target_lang, prefs.target_langs)
    return (
        "🌐 <b>Cài đặt ngôn ngữ đích muốn dịch sang:</b>\n"
        f"• <b>Đang chọn:</b> {_escape(selected_label)}\n\n"
        "<i>Bấm từng ngôn ngữ để bật/tắt linh hoạt (Việt / Anh / Trung), hoặc chọn 🌐 Tự động.</i>"
    )


def build_mode_keyboard(current: str) -> InlineKeyboardMarkup:
    rows = []
    for code, label in TRANSLATION_MODES.items():
        prefix = "✅ " if code == current else ""
        rows.append([InlineKeyboardButton(f"{prefix}{label}", callback_data=f"set_mode:{code}")])
    return InlineKeyboardMarkup(rows)


def build_engine_keyboard(current: str) -> InlineKeyboardMarkup:
    rows = []
    for code, label in BOT_ENGINES.items():
        prefix = "✅ " if code == current else ""
        rows.append([InlineKeyboardButton(f"{prefix}{label}", callback_data=f"set_engine:{code}")])
    return InlineKeyboardMarkup(rows)


def build_audio_keyboard(prefs: UserPreferences | bool) -> InlineKeyboardMarkup:
    if isinstance(prefs, bool):
        auto_audio = prefs
        audio_lang_mode = "auto"
        audio_langs = list(AUDIO_LANG_ORDER)
        audio_voice = "female"
        audio_rate = "normal"
    else:
        auto_audio = prefs.auto_audio
        audio_lang_mode = prefs.audio_lang_mode
        audio_langs = prefs.audio_langs
        audio_voice = prefs.audio_voice
        audio_rate = prefs.audio_rate

    is_auto_lang = audio_lang_mode == "auto"
    all_selected = (not is_auto_lang) and (len(audio_langs) == len(AUDIO_LANG_ORDER))
    on_prefix = "✅ " if auto_audio else ""
    off_prefix = "✅ " if not auto_audio else ""

    lang_buttons = [
        InlineKeyboardButton(
            f"{'✅ ' if (not is_auto_lang and code in audio_langs) else '⬜ '}{SUPPORTED_LANGUAGES[code]['flag']} {SUPPORTED_LANGUAGES[code]['name']}",
            callback_data=f"toggle_audio_lang:{code}",
        )
        for code in AUDIO_LANG_ORDER
    ]
    voice_buttons = [
        InlineKeyboardButton(
            ("✅ " if audio_voice == code else "") + label,
            callback_data=f"set_audio_voice:{code}",
        )
        for code, label in AUDIO_VOICE_OPTIONS.items()
    ]
    rate_buttons = [
        InlineKeyboardButton(
            ("✅ " if audio_rate == code else "") + short_label,
            callback_data=f"set_audio_rate:{code}",
        )
        for code, short_label in (("slow", "🐢 Chậm"), ("normal", "▶️ Chuẩn"), ("fast", "🐇 Nhanh"))
    ]

    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    ("✅ " if is_auto_lang else "") + "🌐 Tự động (theo bản dịch)",
                    callback_data="set_audio_langs:auto",
                )
            ],
            lang_buttons,
            [
                InlineKeyboardButton(
                    ("✅ " if all_selected else "") + "🌍 Phát âm tất cả 3 ngôn ngữ",
                    callback_data="set_audio_langs:all",
                )
            ],
            voice_buttons,
            rate_buttons,
            [
                InlineKeyboardButton(f"{off_prefix}🔇 Chỉ phát khi bấm 🔊", callback_data="set_audio:off"),
                InlineKeyboardButton(f"{on_prefix}🔊 Tự gửi MP3", callback_data="set_audio:on"),
            ],
        ]
    )


def format_audio_settings_message(prefs: UserPreferences) -> str:
    auto_txt = (
        "🔊 Tự động gửi MP3 sau mỗi tin nhắn dịch"
        if prefs.auto_audio
        else "🔇 Tắt tự động (chỉ gửi MP3 khi bấm nút 🔊 hoặc /speak)"
    )
    langs_txt = format_audio_langs_label(prefs.audio_langs, prefs.audio_lang_mode)
    voice_txt = AUDIO_VOICE_OPTIONS.get(prefs.audio_voice, prefs.audio_voice)
    rate_txt = AUDIO_RATE_OPTIONS.get(prefs.audio_rate, prefs.audio_rate)
    return (
        "🔊 <b>Cài đặt phát âm thanh:</b>\n"
        f"• <b>Ngôn ngữ phát âm:</b> {_escape(langs_txt)}\n"
        f"• <b>Giọng đọc:</b> {_escape(voice_txt)}\n"
        f"• <b>Tốc độ:</b> {_escape(rate_txt)}\n"
        f"• <b>Tự động gửi MP3:</b> {_escape(auto_txt)}\n\n"
        "<i>Bấm từng ngôn ngữ để bật/tắt phát âm (hoặc chọn 🌐 Tự động). Mặc định bot không tự gửi file MP3 sau mỗi tin nhắn.</i>"
    )


def format_status_summary(prefs: UserPreferences, has_ai: bool) -> str:
    lang_label = format_target_langs_label(prefs.target_lang, prefs.target_langs)
    mode_label = TRANSLATION_MODES.get(prefs.mode, prefs.mode)
    audio_label = "🔊 Bật (tự động gửi MP3)" if prefs.auto_audio else "🔇 Tắt (chỉ gửi khi bấm 🔊 hoặc /speak)"
    audio_langs_label = format_audio_langs_label(prefs.audio_langs, prefs.audio_lang_mode)
    voice_label = AUDIO_VOICE_OPTIONS.get(prefs.audio_voice, prefs.audio_voice)
    rate_label = AUDIO_RATE_OPTIONS.get(prefs.audio_rate, prefs.audio_rate)
    notes_label = "📝 Hiện giải thích ngữ pháp" if prefs.show_notes else "🙈 Ẩn giải thích ngữ pháp"
    if prefs.bot_engine == "basic":
        engine_label = "⚡ Milo Basic (Miễn phí nhanh — Google + LanguageTool EN)"
    elif has_ai:
        engine_label = "🤖 Milo AI (AI chuẩn ngữ pháp)"
    else:
        engine_label = "🤖 Milo AI (chưa có AI key -> tự dùng Basic fallback)"
    return (
        f"• <b>Bot xử lý:</b> {_escape(engine_label)}\n"
        f"• <b>Ngôn ngữ đích:</b> {_escape(lang_label)}\n"
        f"• <b>Chế độ dịch:</b> {_escape(mode_label)}\n"
        f"• <b>Ngôn ngữ phát âm:</b> {_escape(audio_langs_label)}\n"
        f"• <b>Tự động gửi MP3:</b> {_escape(audio_label)}\n"
        f"• <b>Giọng &amp; tốc độ đọc:</b> {_escape(voice_label)} • {_escape(rate_label)}\n"
        f"• <b>Giải thích:</b> {_escape(notes_label)}"
    )


def format_translation_message(
    result: TranslationResult,
    mode: str,
    *,
    show_notes: bool = True,
) -> str:
    src_info = SUPPORTED_LANGUAGES[result.source_lang]
    lines: list[str] = [
        f"<b>{src_info['flag']} Nguồn ({_escape(src_info['name'])})</b>",
        f"<code>{_escape(result.original_text)}</code>",
    ]

    if mode in {"grammar", "both"} and result.corrected_source:
        if result.corrected_source != result.original_text:
            diff_html = _format_strike_diff(
                result.original_text,
                result.corrected_source,
                result.source_lang,
            )
            lines.append(f"❌ <i>Lỗi gốc:</i> {diff_html}")
            lines.append(f"✍️ <b>Câu gốc chuẩn ngữ pháp:</b>\n<code>{_escape(result.corrected_source)}</code>")
        if show_notes and result.source_grammar_note:
            lines.append(f"<i>💡 {_escape(result.source_grammar_note)}</i>")

    for item in result.translations:
        tgt_info = SUPPORTED_LANGUAGES[item.target_lang]
        lines.append("")
        lines.append(f"<b>{tgt_info['flag']} {_escape(tgt_info['name'])}</b>")
        if mode in {"normal", "both"} and item.normal_text:
            lines.append(f"⚡ <b>Thông thường:</b>\n<code>{_escape(item.normal_text)}</code>")
        if mode in {"grammar", "both"} and item.grammar_text:
            lines.append(f"✨ <b>Chuẩn ngữ pháp:</b>\n<code>{_escape(item.grammar_text)}</code>")
        if item.pinyin:
            lines.append(f"🔤 <b>Pinyin:</b> <code>{_escape(item.pinyin)}</code>")
        if show_notes and mode in {"grammar", "both"} and item.grammar_note:
            lines.append(f"<i>📌 {_escape(item.grammar_note)}</i>")

    return "\n".join(lines)


class MiloTranslatorBot:
    """Orchestrates Telegram updates for Milo Dịch Thuật."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.state = UserStateStore(settings)
        self.translator = TranslatorService(settings)
        self.tts = TTSService()

    def build_application(self) -> Application:
        app = Application.builder().token(self.settings.telegram_bot_token).build()

        app.add_handler(CommandHandler("start", self.cmd_start))
        app.add_handler(CommandHandler(["app", "web", "miniapp"], self.cmd_app))
        app.add_handler(CommandHandler("help", self.cmd_help))
        app.add_handler(CommandHandler("lang", self.cmd_lang))
        app.add_handler(CommandHandler("mode", self.cmd_mode))
        app.add_handler(CommandHandler("engine", self.cmd_engine))
        app.add_handler(CommandHandler("audio", self.cmd_audio))
        app.add_handler(CommandHandler("status", self.cmd_status))
        app.add_handler(CommandHandler(["dich", "translate"], self.cmd_dich))
        app.add_handler(CommandHandler(["fix", "grammar"], self.cmd_fix))
        app.add_handler(CommandHandler(["speak", "doc"], self.cmd_speak))

        app.add_handler(CallbackQueryHandler(self.handle_callback))
        app.add_handler(InlineQueryHandler(self.handle_inline_query))
        app.add_handler(MessageHandler(filters.StatusUpdate.WEB_APP_DATA, self.handle_web_app_data))
        app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, self.handle_voice))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_text))
        app.add_error_handler(self.handle_error)
        return app

    def _main_reply_keyboard(self) -> ReplyKeyboardMarkup:
        return build_main_reply_keyboard(self.settings.effective_web_app_url())

    async def handle_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        logger.exception("Unhandled Telegram update error: %s", getattr(context, "error", None))

    async def register_commands(self, app: Application) -> None:
        """Register slash command menu and optional Mini App menu button for Telegram clients."""
        try:
            await app.bot.set_my_commands(BOT_COMMANDS)
        except Exception as exc:
            logger.warning("Could not register Telegram bot commands: %s", exc)

        web_app_url = self.settings.effective_web_app_url()
        if web_app_url:
            try:
                await app.bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(
                        text="🌐 TeleWeb",
                        web_app=WebAppInfo(url=web_app_url),
                    )
                )
            except Exception as exc:
                logger.warning("Could not register Telegram Mini App menu button: %s", exc)

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_user or not update.message:
            return
        prefs = self.state.get_prefs(update.effective_user.id)
        bot_uname = _escape(_bot_username(context))
        web_app_url = self.settings.effective_web_app_url()
        miniapp_line = (
            "5️⃣ <b>TeleWeb Mini App:</b> Bấm nút <b>🌐 TeleWeb</b> ở góc ô chat hoặc dùng <code>/app</code> để mở giao diện TeleWeb ngay trong Telegram!\n\n"
            if web_app_url
            else "\n"
        )
        welcome = (
            "👋 Xin chào! Tôi là <b>Milo Dịch Thuật</b>.\n"
            "Tôi hỗ trợ dịch 3 ngôn ngữ: 🇻🇳 <b>Tiếng Việt</b> • 🇺🇸 <b>Tiếng Anh</b> • 🇨🇳 <b>Tiếng Trung</b>\n\n"
            "<b>Các tính năng chính:</b>\n"
            "1️⃣ <b>Dịch thông thường:</b> Nhanh, sát nghĩa gốc.\n"
            "2️⃣ <b>Dịch chuẩn ngữ pháp:</b> Sửa lỗi câu gốc (gạch lỗi sai & chuẩn hóa) + dịch tự nhiên.\n"
            "3️⃣ <b>Âm thanh theo yêu cầu:</b> Chọn linh hoạt ngôn ngữ phát âm, giọng nam/nữ, tốc độ đọc. Chỉ gửi file MP3 khi bạn bấm nút 🔊 hoặc dùng <code>/speak</code> (không spam file sau mỗi câu).\n"
            f"4️⃣ <b>Dùng mọi nơi (Inline):</b> Gõ <code>@{bot_uname} câu cần dịch</code> ngay trong chat khác.\n"
            f"{miniapp_line}"
            "<b>Cài đặt hiện tại của bạn:</b>\n"
            f"{format_status_summary(prefs, self.settings.has_ai_provider())}\n\n"
            "👉 Hãy gửi văn bản hoặc tin nhắn thoại bất kỳ để bắt đầu (chạm vào bản dịch để copy nhanh)!"
        )
        await update.message.reply_text(
            welcome,
            parse_mode=ParseMode.HTML,
            reply_markup=self._main_reply_keyboard(),
        )

    async def cmd_app(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return
        web_app_url = self.settings.effective_web_app_url()
        if web_app_url:
            markup = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "🌐 Mở TeleWeb Mini App",
                            web_app=WebAppInfo(url=web_app_url),
                        )
                    ]
                ]
            )
            await update.message.reply_text(
                "📱 <b>Milo Dịch Thuật — TeleWeb Mini App</b>\n"
                "Mở giao diện TeleWeb đầy đủ ngay trong Telegram (chuyển đổi 🤖 Milo AI / ⚡ Milo Basic, "
                "bảng cấu hình nhanh, câu mẫu, Dark/Light mode, đồng bộ cài đặt 1:1 với bot):",
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
            return

        local_url = f"http://{self.settings.web_host}:{self.settings.web_port}"
        await update.message.reply_text(
            "🌐 <b>TeleWeb đang chạy ở chế độ Local:</b>\n"
            f"• Địa chỉ trình duyệt: <code>{_escape(local_url)}</code>\n"
            "• Để nhúng làm <b>Telegram Mini App</b> trực tiếp trên <code>web.telegram.org</code>, "
            "cần URL HTTPS công khai (Render hoặc <code>TELEGRAM_WEBAPP_URL=https://...</code>).",
            parse_mode=ParseMode.HTML,
        )

    async def cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return
        bot_uname = _escape(_bot_username(context))
        help_text = (
            "📖 <b>Hướng dẫn sử dụng Milo Dịch Thuật</b>\n\n"
            "• Nhắn văn bản hoặc gửi <b>tin nhắn thoại (Voice)</b> (Việt / Anh / Trung) để dịch tự động.\n"
            "• <code>/dich [vi|en|zh] &lt;câu&gt;</code> — Dịch nhanh (hoặc Reply vào 1 tin nhắn rồi gõ <code>/dich</code>).\n"
            "• <code>/fix &lt;câu&gt;</code> — Sửa lỗi ngữ pháp & dịch chuẩn (hoặc Reply rồi gõ <code>/fix</code>).\n"
            "• <code>/speak [vi|en|zh] &lt;câu&gt;</code> — Phát âm trực tiếp bằng Việt / Anh / Trung (hoặc Reply rồi gõ <code>/speak</code>).\n"
            "• <code>/lang [auto|all|vi,en|...]</code> — Bật/tắt linh hoạt từng ngôn ngữ đích (Việt / Anh / Trung) hoặc chọn Tự động.\n"
            "• <code>/mode</code> — Chọn chế độ: ⚡ Thông thường / ✨ Chuẩn ngữ pháp / 🔄 Cả hai.\n"
            "• <code>/engine [ai|basic]</code> — Chuyển đổi giữa 🤖 Milo AI và ⚡ Milo Basic.\n"
            "• <code>/audio [auto|all|vi,zh|male|slow|on|off]</code> — Chọn ngôn ngữ phát âm, giọng đọc, tốc độ (mặc định chỉ gửi MP3 khi bấm 🔊).\n"
            "• <code>/app</code> — Mở giao diện TeleWeb Mini App ngay trong Telegram.\n"
            "• <code>/status</code> — Xem cài đặt hiện tại.\n"
            f"• <b>Inline Mode:</b> Gõ <code>@{bot_uname} nội dung</code> ở bất kỳ cuộc trò chuyện nào.\n\n"
            "💡 Chạm vào khung <code>code</code> để sao chép nhanh bản dịch, hoặc dùng các nút bên dưới tin nhắn để đổi chế độ & nghe phát âm."
        )
        await update.message.reply_text(
            help_text,
            parse_mode=ParseMode.HTML,
            reply_markup=self._main_reply_keyboard(),
        )

    async def cmd_lang(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_user or not update.message:
            return
        user_id = update.effective_user.id
        args = list(getattr(context, "args", None) or [])
        if args:
            parsed = parse_lang_command_args(" ".join(args))
            if parsed is None:
                await update.message.reply_text(
                    "⚠️ Tham số <code>/lang</code> chưa hợp lệ. Ví dụ: "
                    "<code>/lang auto</code>, <code>/lang en</code>, <code>/lang vi,en</code> hoặc <code>/lang all</code>.",
                    parse_mode=ParseMode.HTML,
                )
                return
            if parsed:
                self.state.update_prefs(
                    user_id,
                    target_lang=parsed.get("target_lang"),  # type: ignore[arg-type]
                    target_langs=parsed.get("target_langs"),  # type: ignore[arg-type]
                )

        prefs = self.state.get_prefs(user_id)
        await update.message.reply_text(
            format_lang_settings_message(prefs),
            parse_mode=ParseMode.HTML,
            reply_markup=build_lang_keyboard(prefs),
        )

    async def cmd_mode(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_user or not update.message:
            return
        prefs = self.state.get_prefs(update.effective_user.id)
        await update.message.reply_text(
            "⚙️ <b>Chọn chế độ dịch:</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=build_mode_keyboard(prefs.mode),
        )

    async def cmd_engine(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_user or not update.message:
            return
        user_id = update.effective_user.id
        args = [str(a).strip().lower() for a in (getattr(context, "args", None) or []) if str(a).strip()]
        if args:
            chosen = args[0]
            if chosen not in BOT_ENGINES:
                await update.message.reply_text(
                    "⚠️ Tham số <code>/engine</code> chưa hợp lệ. Chọn <code>/engine ai</code> hoặc <code>/engine basic</code>.",
                    parse_mode=ParseMode.HTML,
                )
                return
            self.state.update_prefs(user_id, bot_engine=chosen)

        prefs = self.state.get_prefs(user_id)
        await update.message.reply_text(
            "🤖 <b>Chọn bộ máy xử lý (Bot AI / Bot Basic):</b>\n"
            f"• <b>Đang dùng:</b> {_escape(BOT_ENGINES[prefs.bot_engine])}",
            parse_mode=ParseMode.HTML,
            reply_markup=build_engine_keyboard(prefs.bot_engine),
        )

    async def cmd_audio(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_user or not update.message:
            return
        user_id = update.effective_user.id
        args = list(getattr(context, "args", None) or [])
        if args:
            parsed = parse_audio_command_args(" ".join(args))
            if parsed is None:
                await update.message.reply_text(
                    "⚠️ Tham số <code>/audio</code> chưa hợp lệ. Ví dụ: "
                    "<code>/audio en</code>, <code>/audio vi,zh</code>, <code>/audio male slow</code>, "
                    "<code>/audio all</code>, <code>/audio on</code> hoặc <code>/audio off</code>.",
                    parse_mode=ParseMode.HTML,
                )
                return
            if parsed:
                self.state.update_prefs(
                    user_id,
                    auto_audio=parsed.get("auto_audio"),  # type: ignore[arg-type]
                    audio_lang_mode=parsed.get("audio_lang_mode"),  # type: ignore[arg-type]
                    audio_langs=parsed.get("audio_langs"),  # type: ignore[arg-type]
                    audio_voice=parsed.get("audio_voice"),  # type: ignore[arg-type]
                    audio_rate=parsed.get("audio_rate"),  # type: ignore[arg-type]
                )

        prefs = self.state.get_prefs(user_id)
        await update.message.reply_text(
            format_audio_settings_message(prefs),
            parse_mode=ParseMode.HTML,
            reply_markup=build_audio_keyboard(prefs),
        )

    async def cmd_speak(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_user or not update.message:
            return
        args = list(getattr(context, "args", None) or [])
        target_override, text = parse_translation_command_args(" ".join(args))
        if not text:
            replied = getattr(update.message, "reply_to_message", None)
            if replied:
                text = str(getattr(replied, "text", None) or getattr(replied, "caption", None) or "").strip()

        if not text:
            await update.message.reply_text(
                "👉 Hãy nhập nội dung sau <code>/speak</code> (ví dụ: <code>/speak en Good morning</code> "
                "hoặc <code>/speak zh 你好</code>) hoặc Reply vào một tin nhắn rồi gõ <code>/speak</code>.",
                parse_mode=ParseMode.HTML,
            )
            return

        lang_code = target_override if target_override in SUPPORTED_LANGUAGES else detect_language(text)
        prefs = self.state.get_prefs(update.effective_user.id)
        sent = await self._send_tts_audio(
            update.message,
            lang_code,
            text,
            prefs=prefs,
        )
        if not sent:
            await update.message.reply_text("⚠️ Không thể tạo âm thanh phát âm lúc này. Vui lòng thử lại sau!")

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_user or not update.message:
            return
        prefs = self.state.get_prefs(update.effective_user.id)
        await update.message.reply_text(
            "📊 <b>Trạng thái cài đặt của bạn:</b>\n"
            + format_status_summary(prefs, self.settings.has_ai_provider()),
            parse_mode=ParseMode.HTML,
            reply_markup=self._main_reply_keyboard(),
        )

    async def cmd_dich(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._handle_explicit_command(update, context, forced_mode=None)

    async def cmd_fix(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._handle_explicit_command(update, context, forced_mode="grammar")

    async def _handle_explicit_command(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        *,
        forced_mode: str | None,
    ) -> None:
        if not update.effective_user or not update.message:
            return

        args = list(getattr(context, "args", None) or [])
        target_override, text = parse_translation_command_args(" ".join(args))
        if not text:
            replied = getattr(update.message, "reply_to_message", None)
            if replied:
                text = str(getattr(replied, "text", None) or getattr(replied, "caption", None) or "").strip()

        if not text:
            cmd_name = "/fix" if forced_mode == "grammar" else "/dich"
            await update.message.reply_text(
                f"👉 Hãy nhập nội dung sau <code>{cmd_name}</code> (ví dụ: <code>{cmd_name} he go school</code>) "
                "hoặc Reply vào một tin nhắn rồi gõ lệnh này.",
                parse_mode=ParseMode.HTML,
            )
            return

        await self._process_translation_request(
            update.message,
            update.effective_user.id,
            text,
            forced_mode=forced_mode,
            forced_target_option=target_override,
        )

    async def _safe_edit_query_message(
        self,
        query,
        text: str,
        *,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        try:
            await query.edit_message_text(
                text,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
        except BadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return
            raise

    async def handle_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if not query or not query.data or not update.effective_user:
            return

        user_id = update.effective_user.id
        data = query.data

        if data.startswith("set_lang:"):
            lang_code = data.split(":", 1)[1]
            prefs = self.state.update_prefs(user_id, target_lang=lang_code)
            await query.answer("Đã cập nhật ngôn ngữ đích!")
            await self._safe_edit_query_message(
                query,
                format_lang_settings_message(prefs),
                reply_markup=build_lang_keyboard(prefs),
            )
            return

        if data.startswith("toggle_target_lang:"):
            lang_code = data.split(":", 1)[1]
            prefs, changed = self.state.toggle_target_lang(user_id, lang_code)
            if not changed:
                await query.answer("⚠️ Cần chọn ít nhất 1 ngôn ngữ hoặc bấm 🌐 Tự động!", show_alert=True)
                return
            info = SUPPORTED_LANGUAGES[lang_code]
            state_txt = "Bật" if lang_code in prefs.target_langs else "Tắt"
            await query.answer(f"{state_txt} dịch sang {info['name']}")
            await self._safe_edit_query_message(
                query,
                format_lang_settings_message(prefs),
                reply_markup=build_lang_keyboard(prefs),
            )
            return

        if data.startswith("set_mode:"):
            mode_code = data.split(":", 1)[1]
            prefs = self.state.update_prefs(user_id, mode=mode_code)
            await query.answer("Đã cập nhật chế độ dịch!")
            await self._safe_edit_query_message(
                query,
                f"⚙️ <b>Đã chọn chế độ:</b> {_escape(TRANSLATION_MODES[prefs.mode])}",
                reply_markup=build_mode_keyboard(prefs.mode),
            )
            return

        if data.startswith("set_engine:"):
            engine_code = data.split(":", 1)[1]
            if engine_code not in BOT_ENGINES:
                await query.answer("Bộ máy không hợp lệ.", show_alert=True)
                return
            prefs = self.state.update_prefs(user_id, bot_engine=engine_code)
            await query.answer(f"Đã chuyển sang {BOT_ENGINES[prefs.bot_engine]}")
            await self._safe_edit_query_message(
                query,
                "🤖 <b>Chọn bộ máy xử lý (Bot AI / Bot Basic):</b>\n"
                f"• <b>Đang dùng:</b> {_escape(BOT_ENGINES[prefs.bot_engine])}",
                reply_markup=build_engine_keyboard(prefs.bot_engine),
            )
            return

        if data.startswith("set_audio:"):
            enable = data.split(":", 1)[1] == "on"
            prefs = self.state.update_prefs(user_id, auto_audio=enable)
            status_txt = "Bật tự động phát âm" if prefs.auto_audio else "Tắt tự động phát âm"
            await query.answer(status_txt)
            await self._safe_edit_query_message(
                query,
                format_audio_settings_message(prefs),
                reply_markup=build_audio_keyboard(prefs),
            )
            return

        if data.startswith("toggle_audio_lang:"):
            lang_code = data.split(":", 1)[1]
            prefs, changed = self.state.toggle_audio_lang(user_id, lang_code)
            if not changed:
                await query.answer("⚠️ Cần giữ ít nhất 1 ngôn ngữ phát âm!", show_alert=True)
                return
            info = SUPPORTED_LANGUAGES[lang_code]
            state_txt = "Bật" if lang_code in prefs.audio_langs else "Tắt"
            await query.answer(f"{state_txt} phát âm {info['name']}")
            await self._safe_edit_query_message(
                query,
                format_audio_settings_message(prefs),
                reply_markup=build_audio_keyboard(prefs),
            )
            return

        if data == "set_audio_langs:auto":
            prefs = self.state.update_prefs(
                user_id,
                audio_lang_mode="auto",
                audio_langs=list(AUDIO_LANG_ORDER),
            )
            await query.answer("🌐 Phát âm tự động theo ngôn ngữ bản dịch!")
            await self._safe_edit_query_message(
                query,
                format_audio_settings_message(prefs),
                reply_markup=build_audio_keyboard(prefs),
            )
            return

        if data == "set_audio_langs:all":
            prefs = self.state.update_prefs(
                user_id,
                audio_lang_mode="custom",
                audio_langs=list(AUDIO_LANG_ORDER),
            )
            await query.answer("🌍 Đã chọn phát âm tất cả 3 ngôn ngữ!")
            await self._safe_edit_query_message(
                query,
                format_audio_settings_message(prefs),
                reply_markup=build_audio_keyboard(prefs),
            )
            return

        if data.startswith("set_audio_voice:"):
            voice_code = data.split(":", 1)[1]
            if voice_code not in AUDIO_VOICE_OPTIONS:
                await query.answer("Giọng đọc không hợp lệ.", show_alert=True)
                return
            prefs = self.state.update_prefs(user_id, audio_voice=voice_code)
            await query.answer(f"Đã chọn {AUDIO_VOICE_OPTIONS[prefs.audio_voice]}")
            await self._safe_edit_query_message(
                query,
                format_audio_settings_message(prefs),
                reply_markup=build_audio_keyboard(prefs),
            )
            return

        if data.startswith("set_audio_rate:"):
            rate_code = data.split(":", 1)[1]
            if rate_code not in AUDIO_RATE_OPTIONS:
                await query.answer("Tốc độ không hợp lệ.", show_alert=True)
                return
            prefs = self.state.update_prefs(user_id, audio_rate=rate_code)
            await query.answer(f"Đã chọn tốc độ: {AUDIO_RATE_OPTIONS[prefs.audio_rate]}")
            await self._safe_edit_query_message(
                query,
                format_audio_settings_message(prefs),
                reply_markup=build_audio_keyboard(prefs),
            )
            return

        if data.startswith("tts:"):
            token = data.split(":", 1)[1]
            clip = self.state.get_audio_clip(token)
            if not clip:
                await query.answer("Âm thanh này đã hết hạn, hãy gửi lại câu cần dịch nhé!", show_alert=True)
                return

            lang_code, text_to_speak = clip
            prefs = self.state.get_prefs(user_id)
            await query.answer("🔊 Đang tạo âm thanh...")
            if query.message:
                await self._send_tts_audio(query.message, lang_code, text_to_speak, prefs=prefs)
            return

        if data.startswith("msg_mode:") or data.startswith("msg_notes:"):
            if data.startswith("msg_mode:"):
                _, msg_token, new_mode = data.split(":", 2)
                if new_mode not in TRANSLATION_MODES:
                    await query.answer("Chế độ không hợp lệ.", show_alert=True)
                    return
                msg_ctx = self.state.update_message_context(msg_token, mode=new_mode)
                toast = f"Đã chuyển sang: {TRANSLATION_MODES[new_mode]}"
            else:
                msg_token = data.split(":", 1)[1]
                existing = self.state.get_message_context(msg_token)
                if not existing:
                    await query.answer("Phiên dịch này đã hết hạn, hãy gửi lại câu mới nhé!", show_alert=True)
                    return
                toggled = not bool(existing.get("show_notes", True))
                msg_ctx = self.state.update_message_context(msg_token, show_notes=toggled)
                self.state.update_prefs(user_id, show_notes=toggled)
                toast = "Đã hiện giải thích ngữ pháp" if toggled else "Đã ẩn giải thích ngữ pháp"

            if not msg_ctx:
                await query.answer("Phiên dịch này đã hết hạn, hãy gửi lại câu mới nhé!", show_alert=True)
                return

            mode = str(msg_ctx.get("mode", "both"))
            show_notes = bool(msg_ctx.get("show_notes", True))
            current_prefs = self.state.get_prefs(user_id)
            translate_kwargs: dict[str, object] = {}
            if current_prefs.bot_engine == "basic":
                translate_kwargs["use_ai"] = False
            try:
                result = await self.translator.translate(
                    str(msg_ctx["text"]),
                    str(msg_ctx["source_lang"]),
                    list(msg_ctx["target_langs"]),
                    mode,
                    **translate_kwargs,
                )
            except Exception as exc:
                logger.warning("Failed to refresh translation message: %s", exc)
                await query.answer("⚠️ Không thể cập nhật bản dịch lúc này.", show_alert=True)
                return

            header_prefix = str(msg_ctx.get("header_prefix") or "")
            formatted = header_prefix + format_translation_message(result, mode, show_notes=show_notes)
            chunks = _split_html_chunks(formatted, max_len=3800)
            reply_markup, _ = self._build_translation_markup(
                result,
                mode=mode,
                show_notes=show_notes,
                msg_token=msg_token,
                prefs=current_prefs,
            )
            await query.answer(toast)
            await self._safe_edit_query_message(query, chunks[0], reply_markup=reply_markup)

    async def handle_inline_query(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        inline_query = getattr(update, "inline_query", None)
        if not inline_query or not update.effective_user:
            return

        query_text = (inline_query.query or "").strip()
        if not query_text:
            bot_uname = _escape(_bot_username(context))
            guide = InlineQueryResultArticle(
                id="milo_guide",
                title="🌐 Milo Dịch Thuật (Việt • Anh • Trung)",
                description="Nhập câu Tiếng Việt, Tiếng Anh hoặc Tiếng Trung để dịch & sửa ngữ pháp ngay...",
                input_message_content=InputTextMessageContent(
                    f"👋 Hãy nhập văn bản sau <code>@{bot_uname}</code> để dịch nhanh!",
                    parse_mode=ParseMode.HTML,
                ),
            )
            await inline_query.answer([guide], cache_time=30, is_personal=True)
            return

        clipped = query_text[:500]
        user_id = update.effective_user.id
        prefs = self.state.get_prefs(user_id)
        source_lang = detect_language(clipped)
        target_langs = resolve_target_languages(source_lang, prefs.target_lang, prefs.target_langs)

        inline_kwargs: dict[str, object] = {}
        if prefs.bot_engine == "basic":
            inline_kwargs["use_ai"] = False
        try:
            result = await self.translator.translate(clipped, source_lang, target_langs, "both", **inline_kwargs)
        except Exception as exc:
            logger.warning("Inline query translation error: %s", exc)
            await inline_query.answer([], cache_time=2)
            return

        digest = hashlib.sha1(f"{source_lang}|{','.join(target_langs)}|{clipped}".encode("utf-8")).hexdigest()[:16]
        results: list[InlineQueryResultArticle] = []

        # 1) Full comparative message (normal + grammar)
        both_html = format_translation_message(result, "both", show_notes=prefs.show_notes)
        if len(both_html) > 3900:
            both_html = _split_html_chunks(both_html, max_len=3800)[0]

        preview_parts = []
        for item in result.translations:
            flag = SUPPORTED_LANGUAGES[item.target_lang]["flag"]
            best = item.grammar_text or item.normal_text or ""
            if best:
                preview_parts.append(f"{flag} {best}")
        preview_desc = " | ".join(preview_parts)[:160] or clipped

        results.append(
            InlineQueryResultArticle(
                id=f"both_{digest}",
                title="🔄 Dịch đầy đủ (Thông thường + Chuẩn ngữ pháp)",
                description=preview_desc,
                input_message_content=InputTextMessageContent(both_html, parse_mode=ParseMode.HTML),
            )
        )

        # 2) Clean grammar-corrected translation ready to send directly in a chat
        grammar_lines = [
            f"{SUPPORTED_LANGUAGES[item.target_lang]['flag']} {item.grammar_text or item.normal_text}"
            + (f"\n🔤 {item.pinyin}" if item.pinyin else "")
            for item in result.translations
            if (item.grammar_text or item.normal_text)
        ]
        if grammar_lines:
            clean_grammar = "\n".join(grammar_lines)
            if len(result.translations) == 1 and not result.translations[0].pinyin:
                clean_grammar = result.translations[0].grammar_text or result.translations[0].normal_text or clean_grammar
            results.append(
                InlineQueryResultArticle(
                    id=f"grammar_{digest}",
                    title="✨ Gửi ngay bản chuẩn ngữ pháp",
                    description=clean_grammar[:160],
                    input_message_content=InputTextMessageContent(clean_grammar),
                )
            )

        # 3) Clean normal/literal translation
        normal_lines = [
            f"{SUPPORTED_LANGUAGES[item.target_lang]['flag']} {item.normal_text or item.grammar_text}"
            for item in result.translations
            if (item.normal_text or item.grammar_text)
        ]
        if normal_lines:
            clean_normal = "\n".join(normal_lines)
            if len(result.translations) == 1:
                clean_normal = result.translations[0].normal_text or result.translations[0].grammar_text or clean_normal
            results.append(
                InlineQueryResultArticle(
                    id=f"normal_{digest}",
                    title="⚡ Gửi ngay bản dịch thông thường",
                    description=clean_normal[:160],
                    input_message_content=InputTextMessageContent(clean_normal),
                )
            )

        await inline_query.answer(results, cache_time=10, is_personal=True)

    async def handle_web_app_data(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Handle payloads sent from TeleWeb Mini App via Telegram.WebApp.sendData()."""
        if not update.effective_user or not update.message:
            return
        web_app_data = getattr(update.message, "web_app_data", None)
        raw = str(getattr(web_app_data, "data", "") or "").strip()
        if not raw:
            return

        user_id = update.effective_user.id
        try:
            payload = json.loads(raw)
        except ValueError:
            await self._process_translation_request(update.message, user_id, raw)
            return

        if not isinstance(payload, dict):
            await self._process_translation_request(update.message, user_id, str(payload))
            return

        action = str(payload.get("action") or "translate").strip().lower()
        if action == "translate":
            text = str(payload.get("text") or "").strip()
            if text:
                forced_mode = payload.get("mode") if payload.get("mode") in TRANSLATION_MODES else None
                await self._process_translation_request(
                    update.message,
                    user_id,
                    text,
                    forced_mode=forced_mode,
                )
            return

        if action == "status":
            prefs = self.state.get_prefs(user_id)
            await update.message.reply_text(
                "📊 <b>Trạng thái từ TeleWeb Mini App:</b>\n"
                + format_status_summary(prefs, self.settings.has_ai_provider()),
                parse_mode=ParseMode.HTML,
                reply_markup=self._main_reply_keyboard(),
            )

    def _should_handle_group_voice(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
    ) -> bool:
        chat = getattr(update.message, "chat", None)
        chat_type = getattr(chat, "type", None)
        if chat_type not in {ChatType.GROUP, ChatType.SUPERGROUP, "group", "supergroup"}:
            return True

        bot_obj = getattr(context, "bot", None)
        bot_username = (getattr(bot_obj, "username", None) or "").strip()
        bot_id = getattr(bot_obj, "id", None)

        caption = str(getattr(update.message, "caption", None) or "")
        if bot_username and f"@{bot_username.lower()}" in caption.lower():
            return True

        replied = getattr(update.message, "reply_to_message", None)
        replied_from = getattr(replied, "from_user", None)
        return bool(replied_from and bot_id is not None and getattr(replied_from, "id", None) == bot_id)

    async def handle_voice(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_user or not update.message:
            return

        media = getattr(update.message, "voice", None) or getattr(update.message, "audio", None)
        if not media:
            return

        if not self._should_handle_group_voice(update, context):
            return

        file_size = getattr(media, "file_size", None) or 0
        if file_size > _MAX_VOICE_BYTES:
            await update.message.reply_text("⚠️ File âm thanh quá lớn (tối đa 10 MB). Vui lòng gửi đoạn ngắn hơn nhé!")
            return

        if not self.settings.has_real_gemini_key():
            await update.message.reply_text(
                "⚠️ Tính năng dịch tin nhắn thoại cần cấu hình <code>GEMINI_API_KEY</code>.",
                parse_mode=ParseMode.HTML,
            )
            return

        await update.message.chat.send_action(ChatAction.TYPING)
        placeholder = await self._send_placeholder(
            update.message,
            "🎙️ <i>Đang nghe và chuyển giọng nói thành văn bản...</i>",
        )

        try:
            tg_file = await media.get_file()
            audio_bytes = bytes(await tg_file.download_as_bytearray())
        except Exception as exc:
            logger.warning("Failed to download Telegram voice file: %s", exc)
            await self._deliver_final_chunks(
                update.message,
                placeholder,
                ["⚠️ Không thể tải file âm thanh từ Telegram. Vui lòng thử lại nhé!"],
                reply_markup=None,
            )
            return

        mime_type = _normalize_audio_mime(getattr(media, "mime_type", None))
        stt = await self.translator.transcribe_audio(audio_bytes, mime_type=mime_type)
        if not stt or not stt.get("transcript"):
            await self._deliver_final_chunks(
                update.message,
                placeholder,
                ["⚠️ Milo chưa nghe rõ nội dung giọng nói. Bạn thử nói rõ hơn hoặc nhắn văn bản nhé!"],
                reply_markup=None,
            )
            return

        transcript = stt["transcript"]
        detected_lang = stt["language"]
        await self._process_translation_request(
            update.message,
            update.effective_user.id,
            transcript,
            forced_source_lang=detected_lang,
            header_prefix=f"🎙️ <b>Nhận diện giọng nói:</b> <code>{_escape(transcript)}</code>\n\n",
            existing_placeholder=placeholder,
        )

    def _should_handle_group_text(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        text: str,
    ) -> tuple[bool, str]:
        chat = getattr(update.message, "chat", None)
        chat_type = getattr(chat, "type", None)
        if chat_type not in {ChatType.GROUP, ChatType.SUPERGROUP, "group", "supergroup"}:
            return True, text

        bot_obj = getattr(context, "bot", None)
        bot_username = (getattr(bot_obj, "username", None) or "").strip()
        bot_id = getattr(bot_obj, "id", None)

        if bot_username and f"@{bot_username.lower()}" in text.lower():
            cleaned = re.sub(rf"@{re.escape(bot_username)}\b", "", text, flags=re.IGNORECASE).strip()
            return bool(cleaned), cleaned

        replied = getattr(update.message, "reply_to_message", None)
        replied_from = getattr(replied, "from_user", None)
        if replied_from and bot_id is not None and getattr(replied_from, "id", None) == bot_id:
            return True, text

        return False, text

    async def handle_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_user or not update.message or not update.message.text:
            return

        text = update.message.text.strip()
        if not text:
            return

        # Handle quick reply-keyboard buttons
        if text == BTN_LANG:
            await self.cmd_lang(update, context)
            return
        if text == BTN_MODE:
            await self.cmd_mode(update, context)
            return
        if text == BTN_AUDIO:
            await self.cmd_audio(update, context)
            return
        if text == BTN_HELP:
            await self.cmd_help(update, context)
            return

        should_reply, cleaned_text = self._should_handle_group_text(update, context, text)
        if not should_reply or not cleaned_text:
            return

        await self._process_translation_request(
            update.message,
            update.effective_user.id,
            cleaned_text,
        )

    def _build_translation_markup(
        self,
        result: TranslationResult,
        *,
        mode: str,
        show_notes: bool,
        msg_token: str | None = None,
        prefs: UserPreferences | None = None,
    ) -> tuple[InlineKeyboardMarkup | None, list[tuple[str, str]]]:
        audio_buttons: list[InlineKeyboardButton] = []
        audio_items: list[tuple[str, str]] = []
        audio_lang_mode = prefs.audio_lang_mode if prefs else "auto"
        audio_langs = prefs.audio_langs if prefs else list(AUDIO_LANG_ORDER)
        has_target_audio_button = False

        for item in result.translations:
            spoken = (item.normal_text if mode == "normal" else None) or item.grammar_text or item.normal_text
            if spoken:
                audio_items.append((item.target_lang, spoken))
                if is_audio_lang_enabled(
                    item.target_lang,
                    audio_lang_mode=audio_lang_mode,
                    audio_langs=audio_langs,
                ):
                    token = self.state.register_audio_clip(item.target_lang, spoken)
                    info = SUPPORTED_LANGUAGES[item.target_lang]
                    audio_buttons.append(
                        InlineKeyboardButton(
                            f"🔊 {info['flag']} {info['name']}",
                            callback_data=f"tts:{token}",
                        )
                    )
                    has_target_audio_button = True

        if is_audio_lang_enabled(
            result.source_lang,
            audio_lang_mode=audio_lang_mode,
            audio_langs=audio_langs,
        ):
            src_info = SUPPORTED_LANGUAGES[result.source_lang]
            if mode in {"grammar", "both"} and result.corrected_source and result.corrected_source != result.original_text:
                src_token = self.state.register_audio_clip(result.source_lang, result.corrected_source)
                audio_buttons.append(
                    InlineKeyboardButton(
                        f"🔊 {src_info['flag']} Câu gốc đã sửa",
                        callback_data=f"tts:{src_token}",
                    )
                )
            elif audio_lang_mode == "custom" and not has_target_audio_button:
                src_spoken = (
                    result.corrected_source
                    if (mode in {"grammar", "both"} and result.corrected_source)
                    else result.original_text
                )
                if src_spoken:
                    src_token = self.state.register_audio_clip(result.source_lang, src_spoken)
                    audio_buttons.append(
                        InlineKeyboardButton(
                            f"🔊 {src_info['flag']} {src_info['name']}",
                            callback_data=f"tts:{src_token}",
                        )
                    )

        keyboard_rows: list[list[InlineKeyboardButton]] = [
            audio_buttons[i : i + 2] for i in range(0, len(audio_buttons), 2)
        ]

        if msg_token:
            mode_row = [
                InlineKeyboardButton(
                    ("✅ " if mode == code else "") + short_label,
                    callback_data=f"msg_mode:{msg_token}:{code}",
                )
                for code, short_label in (("normal", "⚡ Thường"), ("grammar", "✨ Chuẩn"), ("both", "🔄 Cả hai"))
            ]
            keyboard_rows.append(mode_row)
            if mode in {"grammar", "both"}:
                note_label = "🙈 Ẩn ghi chú" if show_notes else "📝 Hiện ghi chú"
                keyboard_rows.append(
                    [InlineKeyboardButton(note_label, callback_data=f"msg_notes:{msg_token}")]
                )

        reply_markup = InlineKeyboardMarkup(keyboard_rows) if keyboard_rows else None
        return reply_markup, audio_items

    async def _send_placeholder(self, message, html_text: str):
        try:
            return await message.reply_text(html_text, parse_mode=ParseMode.HTML)
        except Exception as exc:
            logger.debug("Placeholder reply failed: %s", exc)
            return None

    async def _deliver_final_chunks(
        self,
        message,
        placeholder,
        chunks: list[str],
        *,
        reply_markup: InlineKeyboardMarkup | None,
    ) -> None:
        if not chunks:
            return

        edited_first = False
        if placeholder is not None and hasattr(placeholder, "edit_text"):
            try:
                await placeholder.edit_text(
                    chunks[0],
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup if len(chunks) == 1 else None,
                )
                edited_first = True
            except Exception as exc:
                logger.debug("Placeholder edit failed, falling back to reply_text: %s", exc)

        start_idx = 1 if edited_first else 0
        for idx in range(start_idx, len(chunks)):
            is_last = idx == len(chunks) - 1
            await message.reply_text(
                chunks[idx],
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup if is_last else None,
            )

    async def _process_translation_request(
        self,
        message,
        user_id: int,
        text: str,
        *,
        forced_mode: str | None = None,
        forced_target_option: str | None = None,
        forced_source_lang: str | None = None,
        header_prefix: str = "",
        existing_placeholder=None,
    ) -> None:
        prefs = self.state.get_prefs(user_id)
        effective_mode = forced_mode or prefs.mode
        effective_target = forced_target_option or prefs.target_lang

        await message.chat.send_action(ChatAction.TYPING)
        placeholder = existing_placeholder or await self._send_placeholder(
            message,
            "⏳ <i>Đang dịch &amp; phân tích ngữ pháp...</i>",
        )

        source_lang = forced_source_lang or detect_language(text)
        target_langs = resolve_target_languages(
            source_lang,
            effective_target,
            None if forced_target_option else prefs.target_langs,
        )

        translate_kwargs: dict[str, object] = {}
        if prefs.bot_engine == "basic":
            translate_kwargs["use_ai"] = False

        try:
            result = await self.translator.translate(
                text,
                source_lang,
                target_langs,
                effective_mode,
                **translate_kwargs,
            )
        except Exception as exc:
            logger.exception("Translation error: %s", exc)
            await self._deliver_final_chunks(
                message,
                placeholder,
                ["⚠️ Rất tiếc, Milo gặp sự cố khi dịch câu này. Vui lòng thử lại sau ít giây nhé!"],
                reply_markup=None,
            )
            return

        msg_token = self.state.register_message_context(
            text=text,
            source_lang=source_lang,
            target_langs=target_langs,
            mode=effective_mode,
            show_notes=prefs.show_notes,
            user_id=user_id,
            header_prefix=header_prefix,
        )
        formatted = header_prefix + format_translation_message(
            result,
            effective_mode,
            show_notes=prefs.show_notes,
        )
        reply_markup, audio_items = self._build_translation_markup(
            result,
            mode=effective_mode,
            show_notes=prefs.show_notes,
            msg_token=msg_token,
            prefs=prefs,
        )

        chunks = _split_html_chunks(formatted, max_len=3800)
        await self._deliver_final_chunks(
            message,
            placeholder,
            chunks,
            reply_markup=reply_markup,
        )

        auto_audio_items = resolve_auto_audio_items(
            auto_audio=prefs.auto_audio,
            audio_langs=prefs.audio_langs,
            source_lang=result.source_lang,
            original_text=result.original_text,
            corrected_source=result.corrected_source,
            mode=effective_mode,
            target_spoken_items=audio_items,
            audio_lang_mode=prefs.audio_lang_mode,
        )
        if auto_audio_items:
            if len(auto_audio_items) > 1:
                synthesized = await asyncio.gather(
                    *(
                        self._synthesize_for_prefs(spoken, lang_code, prefs)
                        for lang_code, spoken in auto_audio_items
                    ),
                    return_exceptions=True,
                )
                for (lang_code, spoken), audio_data in zip(auto_audio_items, synthesized):
                    precomputed = audio_data if isinstance(audio_data, bytes) else None
                    await self._send_tts_audio(
                        message,
                        lang_code,
                        spoken,
                        prefs=prefs,
                        precomputed_audio=precomputed,
                    )
            else:
                lang_code, spoken = auto_audio_items[0]
                await self._send_tts_audio(message, lang_code, spoken, prefs=prefs)

    async def _synthesize_for_prefs(
        self,
        text: str,
        lang_code: str,
        prefs: UserPreferences | None,
    ) -> bytes | None:
        if prefs and (prefs.audio_voice != "female" or prefs.audio_rate != "normal"):
            return await self.tts.synthesize(
                text,
                lang_code,
                voice_gender=prefs.audio_voice,
                rate=prefs.audio_rate,
            )
        return await self.tts.synthesize(text, lang_code)

    async def _send_tts_audio(
        self,
        message,
        lang_code: str,
        text: str,
        *,
        prefs: UserPreferences | None = None,
        precomputed_audio: bytes | None = None,
    ) -> bool:
        try:
            await message.chat.send_action(ChatAction.RECORD_VOICE)
            audio_bytes = (
                precomputed_audio
                if precomputed_audio is not None
                else await self._synthesize_for_prefs(text, lang_code, prefs)
            )
            if not audio_bytes:
                return False
            info = SUPPORTED_LANGUAGES[lang_code]
            bio = io.BytesIO(audio_bytes)
            bio.name = f"milo_{lang_code}.mp3"
            await message.reply_audio(
                audio=bio,
                title=f"Phát âm {info['name']}",
                performer="Milo Dịch Thuật",
                caption=f"🔊 {info['flag']} {info['name']}",
            )
            return True
        except Exception as exc:
            logger.warning("Failed to send TTS audio for %s: %s", lang_code, exc)
            return False
