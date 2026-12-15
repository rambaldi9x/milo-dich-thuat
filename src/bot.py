"""Telegram bot handlers, keyboards, and formatting for Milo Dịch Thuật."""

from __future__ import annotations

import html
import io
import logging
from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ChatAction, ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from src.config import SUPPORTED_LANGUAGES, TARGET_OPTIONS, TRANSLATION_MODES, Settings
from src.language import detect_language, resolve_target_languages
from src.state import UserPreferences, UserStateStore
from src.translator import TranslationResult, TranslatorService
from src.tts import TTSService

logger = logging.getLogger(__name__)

BTN_LANG = "🌐 Đổi ngôn ngữ"
BTN_MODE = "⚙️ Chế độ dịch"
BTN_AUDIO = "🔊 Âm thanh"
BTN_HELP = "❓ Hướng dẫn"

BOT_COMMANDS = [
    BotCommand("start", "Bắt đầu & xem cài đặt"),
    BotCommand("lang", "Chọn ngôn ngữ đích (Việt / Anh / Trung)"),
    BotCommand("mode", "Chọn chế độ (Thông thường / Chuẩn ngữ pháp / Cả hai)"),
    BotCommand("audio", "Bật hoặc tắt tự động gửi âm thanh"),
    BotCommand("status", "Xem cấu hình hiện tại"),
    BotCommand("help", "Hướng dẫn sử dụng"),
]

MAIN_REPLY_KEYBOARD = ReplyKeyboardMarkup(
    [
        [KeyboardButton(BTN_LANG), KeyboardButton(BTN_MODE)],
        [KeyboardButton(BTN_AUDIO), KeyboardButton(BTN_HELP)],
    ],
    resize_keyboard=True,
)


def _escape(text: str) -> str:
    return html.escape(text, quote=False)


def _split_html_chunks(text: str, max_len: int = 3800) -> list[str]:
    """Split HTML message along newline boundaries without breaking inline tags."""
    if len(text) <= max_len:
        return [text]

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for line in text.split("\n"):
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


def build_lang_keyboard(current: str) -> InlineKeyboardMarkup:
    rows = []
    for code, label in TARGET_OPTIONS.items():
        prefix = "✅ " if code == current else ""
        rows.append([InlineKeyboardButton(f"{prefix}{label}", callback_data=f"set_lang:{code}")])
    return InlineKeyboardMarkup(rows)


def build_mode_keyboard(current: str) -> InlineKeyboardMarkup:
    rows = []
    for code, label in TRANSLATION_MODES.items():
        prefix = "✅ " if code == current else ""
        rows.append([InlineKeyboardButton(f"{prefix}{label}", callback_data=f"set_mode:{code}")])
    return InlineKeyboardMarkup(rows)


def build_audio_keyboard(auto_audio: bool) -> InlineKeyboardMarkup:
    on_prefix = "✅ " if auto_audio else ""
    off_prefix = "✅ " if not auto_audio else ""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"{on_prefix}🔊 Bật tự động phát âm", callback_data="set_audio:on"),
                InlineKeyboardButton(f"{off_prefix}🔇 Tắt (chỉ bấm nút)", callback_data="set_audio:off"),
            ]
        ]
    )


def format_status_summary(prefs: UserPreferences, has_ai: bool) -> str:
    lang_label = TARGET_OPTIONS.get(prefs.target_lang, prefs.target_lang)
    mode_label = TRANSLATION_MODES.get(prefs.mode, prefs.mode)
    audio_label = "🔊 Bật (tự động gửi audio)" if prefs.auto_audio else "🔇 Tắt (bấm nút để nghe)"
    engine_label = "🤖 AI chuẩn ngữ pháp" if has_ai else "🌐 Miễn phí (Google + LanguageTool EN)"
    return (
        f"• <b>Ngôn ngữ đích:</b> {_escape(lang_label)}\n"
        f"• <b>Chế độ dịch:</b> {_escape(mode_label)}\n"
        f"• <b>Âm thanh:</b> {_escape(audio_label)}\n"
        f"• <b>Bộ máy ngữ pháp:</b> {_escape(engine_label)}"
    )


def format_translation_message(result: TranslationResult, mode: str) -> str:
    src_info = SUPPORTED_LANGUAGES[result.source_lang]
    lines: list[str] = [
        f"<b>{src_info['flag']} Nguồn ({_escape(src_info['name'])})</b>",
        f"<code>{_escape(result.original_text)}</code>",
    ]

    if mode in {"grammar", "both"} and result.corrected_source:
        if result.corrected_source != result.original_text:
            lines.append(f"<b>✍️ Câu gốc chuẩn ngữ pháp:</b>\n{_escape(result.corrected_source)}")
        if result.source_grammar_note:
            lines.append(f"<i>💡 {_escape(result.source_grammar_note)}</i>")

    for item in result.translations:
        tgt_info = SUPPORTED_LANGUAGES[item.target_lang]
        lines.append("")
        lines.append(f"<b>{tgt_info['flag']} {_escape(tgt_info['name'])}</b>")
        if item.normal_text:
            lines.append(f"⚡ <b>Thông thường:</b> {_escape(item.normal_text)}")
        if item.grammar_text:
            lines.append(f"✨ <b>Chuẩn ngữ pháp:</b> {_escape(item.grammar_text)}")
        if item.pinyin:
            lines.append(f"🔤 <b>Pinyin:</b> <code>{_escape(item.pinyin)}</code>")
        if item.grammar_note:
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
        app.add_handler(CommandHandler("help", self.cmd_help))
        app.add_handler(CommandHandler("lang", self.cmd_lang))
        app.add_handler(CommandHandler("mode", self.cmd_mode))
        app.add_handler(CommandHandler("audio", self.cmd_audio))
        app.add_handler(CommandHandler("status", self.cmd_status))

        app.add_handler(CallbackQueryHandler(self.handle_callback))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_text))
        return app

    async def register_commands(self, app: Application) -> None:
        """Register slash command menu for Telegram clients (including web.telegram.org)."""
        try:
            await app.bot.set_my_commands(BOT_COMMANDS)
        except Exception as exc:
            logger.warning("Could not register Telegram bot commands: %s", exc)

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_user or not update.message:
            return
        prefs = self.state.get_prefs(update.effective_user.id)
        welcome = (
            "👋 Xin chào! Tôi là <b>Milo Dịch Thuật</b>.\n"
            "Tôi hỗ trợ dịch 3 ngôn ngữ: 🇻🇳 <b>Tiếng Việt</b> • 🇺🇸 <b>Tiếng Anh</b> • 🇨🇳 <b>Tiếng Trung</b>\n\n"
            "<b>Các tính năng chính:</b>\n"
            "1️⃣ <b>Dịch thông thường:</b> Nhanh, sát nghĩa gốc.\n"
            "2️⃣ <b>Dịch chuẩn ngữ pháp:</b> Sửa lỗi câu gốc (nếu có) & dịch tự nhiên, chuẩn ngữ pháp.\n"
            "3️⃣ <b>Có âm thanh:</b> Phát âm chuẩn từng bản dịch.\n\n"
            "<b>Cài đặt hiện tại của bạn:</b>\n"
            f"{format_status_summary(prefs, self.settings.has_ai_provider())}\n\n"
            "👉 Hãy gửi bất kỳ câu Tiếng Việt, Tiếng Anh hoặc Tiếng Trung nào để bắt đầu!"
        )
        await update.message.reply_text(
            welcome,
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_REPLY_KEYBOARD,
        )

    async def cmd_help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message:
            return
        help_text = (
            "📖 <b>Hướng dẫn sử dụng Milo Dịch Thuật</b>\n\n"
            "• Chỉ cần nhắn tin văn bản bất kỳ (Tiếng Việt / Anh / Trung), bot sẽ tự nhận diện ngôn ngữ và dịch ngay.\n"
            "• /lang — Chọn ngôn ngữ đích (Tự động, Tiếng Việt, Tiếng Anh, Tiếng Trung, hoặc Tất cả).\n"
            "• /mode — Chọn chế độ dịch:\n"
            "   ⚡ <i>Dịch thông thường</i>: Dịch trực tiếp sát nghĩa.\n"
            "   ✨ <i>Dịch chuẩn ngữ pháp</i>: Sửa ngữ pháp câu gốc & dịch chuẩn ngữ pháp.\n"
            "   🔄 <i>Cả hai chế độ</i>: Hiển thị song song để so sánh.\n"
            "• /audio — Bật/tắt tự động gửi file âm thanh phát âm.\n"
            "• /status — Xem cài đặt hiện tại.\n\n"
            "💡 Dưới mỗi kết quả dịch luôn có nút <b>🔊 Nghe phát âm</b> để bạn nghe lại bất kỳ lúc nào."
        )
        await update.message.reply_text(
            help_text,
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_REPLY_KEYBOARD,
        )

    async def cmd_lang(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_user or not update.message:
            return
        prefs = self.state.get_prefs(update.effective_user.id)
        await update.message.reply_text(
            "🌐 <b>Chọn ngôn ngữ đích muốn dịch sang:</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=build_lang_keyboard(prefs.target_lang),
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

    async def cmd_audio(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_user or not update.message:
            return
        prefs = self.state.get_prefs(update.effective_user.id)
        await update.message.reply_text(
            "🔊 <b>Cài đặt âm thanh phát âm:</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=build_audio_keyboard(prefs.auto_audio),
        )

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.effective_user or not update.message:
            return
        prefs = self.state.get_prefs(update.effective_user.id)
        await update.message.reply_text(
            "📊 <b>Trạng thái cài đặt của bạn:</b>\n"
            + format_status_summary(prefs, self.settings.has_ai_provider()),
            parse_mode=ParseMode.HTML,
            reply_markup=MAIN_REPLY_KEYBOARD,
        )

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
            await query.edit_message_text(
                f"🌐 <b>Đã chọn ngôn ngữ đích:</b> {_escape(TARGET_OPTIONS[prefs.target_lang])}",
                parse_mode=ParseMode.HTML,
                reply_markup=build_lang_keyboard(prefs.target_lang),
            )
            return

        if data.startswith("set_mode:"):
            mode_code = data.split(":", 1)[1]
            prefs = self.state.update_prefs(user_id, mode=mode_code)
            await query.answer("Đã cập nhật chế độ dịch!")
            await query.edit_message_text(
                f"⚙️ <b>Đã chọn chế độ:</b> {_escape(TRANSLATION_MODES[prefs.mode])}",
                parse_mode=ParseMode.HTML,
                reply_markup=build_mode_keyboard(prefs.mode),
            )
            return

        if data.startswith("set_audio:"):
            enable = data.split(":", 1)[1] == "on"
            prefs = self.state.update_prefs(user_id, auto_audio=enable)
            status_txt = "Bật tự động phát âm" if prefs.auto_audio else "Tắt tự động phát âm"
            await query.answer(status_txt)
            await query.edit_message_text(
                f"🔊 <b>Cài đặt âm thanh:</b> {_escape(status_txt)}",
                parse_mode=ParseMode.HTML,
                reply_markup=build_audio_keyboard(prefs.auto_audio),
            )
            return

        if data.startswith("tts:"):
            token = data.split(":", 1)[1]
            clip = self.state.get_audio_clip(token)
            if not clip:
                await query.answer("Âm thanh này đã hết hạn, hãy gửi lại câu cần dịch nhé!", show_alert=True)
                return

            lang_code, text_to_speak = clip
            await query.answer("🔊 Đang tạo âm thanh...")
            if query.message:
                await self._send_tts_audio(query.message, lang_code, text_to_speak)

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

        user_id = update.effective_user.id
        prefs = self.state.get_prefs(user_id)

        await update.message.chat.send_action(ChatAction.TYPING)

        source_lang = detect_language(text)
        target_langs = resolve_target_languages(source_lang, prefs.target_lang)

        try:
            result = await self.translator.translate(text, source_lang, target_langs, prefs.mode)
        except Exception as exc:
            logger.exception("Translation error: %s", exc)
            await update.message.reply_text(
                "⚠️ Rất tiếc, Milo gặp sự cố khi dịch câu này. Vui lòng thử lại sau ít giây nhé!",
                reply_markup=MAIN_REPLY_KEYBOARD,
            )
            return

        formatted = format_translation_message(result, prefs.mode)

        # Build inline TTS buttons for each target (and corrected source if modified)
        audio_buttons: list[InlineKeyboardButton] = []
        audio_items: list[tuple[str, str]] = []
        for item in result.translations:
            spoken = item.grammar_text or item.normal_text
            if spoken:
                token = self.state.register_audio_clip(item.target_lang, spoken)
                info = SUPPORTED_LANGUAGES[item.target_lang]
                audio_buttons.append(
                    InlineKeyboardButton(
                        f"🔊 {info['flag']} {info['name']}",
                        callback_data=f"tts:{token}",
                    )
                )
                audio_items.append((item.target_lang, spoken))

        if result.corrected_source and result.corrected_source != result.original_text:
            src_token = self.state.register_audio_clip(result.source_lang, result.corrected_source)
            src_info = SUPPORTED_LANGUAGES[result.source_lang]
            audio_buttons.append(
                InlineKeyboardButton(
                    f"🔊 {src_info['flag']} Câu gốc đã sửa",
                    callback_data=f"tts:{src_token}",
                )
            )

        keyboard_rows = [audio_buttons[i : i + 2] for i in range(0, len(audio_buttons), 2)]
        reply_markup = InlineKeyboardMarkup(keyboard_rows) if keyboard_rows else None

        # Telegram messages have a 4096-char limit; split on line boundaries to preserve HTML tags
        chunks = _split_html_chunks(formatted, max_len=3800)
        for idx, chunk in enumerate(chunks):
            is_last = idx == len(chunks) - 1
            await update.message.reply_text(
                chunk,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup if is_last else None,
            )

        if prefs.auto_audio and audio_items:
            for lang_code, spoken in audio_items:
                await self._send_tts_audio(update.message, lang_code, spoken)

    async def _send_tts_audio(self, message, lang_code: str, text: str) -> None:
        try:
            await message.chat.send_action(ChatAction.RECORD_VOICE)
            audio_bytes = await self.tts.synthesize(text, lang_code)
            if not audio_bytes:
                return
            info = SUPPORTED_LANGUAGES[lang_code]
            bio = io.BytesIO(audio_bytes)
            bio.name = f"milo_{lang_code}.mp3"
            await message.reply_audio(
                audio=bio,
                title=f"Phát âm {info['name']}",
                performer="Milo Dịch Thuật",
                caption=f"🔊 {info['flag']} {info['name']}",
            )
        except Exception as exc:
            logger.warning("Failed to send TTS audio for %s: %s", lang_code, exc)
