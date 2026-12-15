"""Live feature verification script for Milo Dịch Thuật."""

from __future__ import annotations

import asyncio
import dataclasses
import shutil
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from aiohttp.test_utils import TestClient, TestServer

from src.bot import MiloTranslatorBot, format_translation_message
from src.config import SUPPORTED_LANGUAGES, Settings
from src.language import detect_language, resolve_target_languages
from src.translator import TranslatorService
from src.tts import TTSService
from src.web import TeleWebApp


def _configure_utf8_stdio() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _is_mp3_bytes(data: bytes) -> bool:
    if len(data) < 4:
        return False
    return data.startswith(b"ID3") or (data[0] == 0xFF and (data[1] & 0xE0) == 0xE0)


async def run_verification() -> int:
    _configure_utf8_stdio()
    settings = Settings.from_env()
    translator = TranslatorService(settings)
    tts = TTSService()

    print("=== MILO DỊCH THUẬT - KIỂM TRA TÍNH NĂNG THỰC TẾ ===")
    print(
        f"Provider cấu hình: {settings.translation_provider} "
        f"(AI key configured: {settings.has_ai_provider()})"
    )

    failures: list[str] = []

    # 1. Test translation across vi, en, zh-CN in normal, grammar, and both modes
    cases = [
        ("vi", "Hôm nay thời tiết rất đẹp, tôi muốn đi uống cà phê.", ["en", "zh-CN"], "normal"),
        ("en", "he go to school yesterday", ["vi", "zh-CN"], "both"),
        ("zh-CN", "我昨天去北京学习汉语。", ["vi", "en"], "grammar"),
    ]

    for expected_src, text, targets, mode in cases:
        detected = detect_language(text)
        routed = resolve_target_languages(detected, "all" if len(targets) == 2 else targets[0])
        print(f"\n[Dịch | mode={mode}] Nguồn phát hiện: {detected} (kỳ vọng: {expected_src})")
        print(f"  Văn bản gốc: {text}")
        if detected != expected_src:
            failures.append(f"Sai nhận diện ngôn ngữ cho '{text}': {detected} != {expected_src}")

        result = await translator.translate(text, detected, routed, mode)
        print(f"  Dùng AI sửa ngữ pháp: {'Có' if result.used_ai else 'Không (Free fallback)'}")
        if result.corrected_source:
            print(f"  Câu gốc đã chuẩn hóa: {result.corrected_source}")
        if result.source_grammar_note:
            print(f"  Ghi chú ngữ pháp gốc: {result.source_grammar_note}")

        for item in result.translations:
            lang_name = SUPPORTED_LANGUAGES[item.target_lang]["name"]
            print(f"  -> {lang_name} ({item.target_lang}):")
            if mode in {"normal", "both"}:
                print(f"     [Thông thường]    {item.normal_text}")
                if not item.normal_text:
                    failures.append(f"Thiếu bản dịch thường cho {item.target_lang}")
            if mode in {"grammar", "both"}:
                print(f"     [Chuẩn ngữ pháp]  {item.grammar_text}")
                if not item.grammar_text:
                    failures.append(f"Thiếu bản dịch chuẩn ngữ pháp cho {item.target_lang}")
            if item.pinyin:
                print(f"     [Pinyin]          {item.pinyin}")

        if mode == "both":
            html_preview = format_translation_message(result, mode)
            if "Thông thường" not in html_preview or "Chuẩn ngữ pháp" not in html_preview:
                failures.append("Định dạng tin nhắn Telegram thiếu mục Thông thường / Chuẩn ngữ pháp")

    # 1.5 Verify LanguageTool free fallback path works cleanly without errors
    from src.translator import _languagetool_fix_english
    lt_fixed, _ = await _languagetool_fix_english("he go to school yesterday")
    print(f"\n[LanguageTool check] 'he go to school yesterday' -> '{lt_fixed}'")

    # 2. Test TTS audio synthesis for all 3 supported languages
    print("\n[Âm thanh TTS] Kiểm tra tạo MP3 cho 3 ngôn ngữ:")
    tts_samples = {
        "vi": "Xin chào, tôi là Milo Dịch Thuật.",
        "en": "Hello, I am Milo Translator.",
        "zh-CN": "你好，我是米洛翻译机器人。",
    }
    for lang_code, sample_text in tts_samples.items():
        audio = await tts.synthesize(sample_text, lang_code)
        if not audio or not _is_mp3_bytes(audio):
            failures.append(f"Tạo audio TTS thất bại hoặc không phải MP3 hợp lệ cho {lang_code}")
            print(f"  -> {lang_code}: THẤT BẠI")
        else:
            print(f"  -> {lang_code}: OK ({len(audio)} bytes, MP3 hợp lệ)")

    audio_male_slow = await tts.synthesize(
        "Good morning, Milo.",
        "en",
        voice_gender="male",
        rate="slow",
    )
    if not audio_male_slow or not _is_mp3_bytes(audio_male_slow):
        failures.append("Tạo audio TTS giọng nam/chậm cho 'en' thất bại")
        print("  -> en (male, slow): THẤT BẠI")
    else:
        print(f"  -> en (male, slow): OK ({len(audio_male_slow)} bytes, MP3 hợp lệ)")

    # 3. Test Telegram Application builder wiring
    has_real_token = bool(
        settings.telegram_bot_token
        and settings.telegram_bot_token != "your_telegram_bot_token_here"
    )
    bot_settings = (
        settings
        if has_real_token
        else dataclasses.replace(settings, telegram_bot_token="123456:DUMMY_VERIFY_TOKEN")
    )
    bot = MiloTranslatorBot(bot_settings)
    app = bot.build_application()
    handler_count = len(app.handlers.get(0, []))
    print(
        f"\n[Telegram Bot] Build application OK (handlers={handler_count}, "
        f"token_configured={'Có' if has_real_token else 'Chưa - cần điền trong .env'})"
    )
    if handler_count < 7:
        failures.append(f"Số lượng Telegram handlers ít hơn dự kiến: {handler_count}")

    # 4. Test TeleWeb server endpoints end-to-end (flexible target & audio language selection, no auto MP3 by default, /speak)
    verify_data_dir = ROOT_DIR / ".cache" / "verify_teleweb_data"
    if verify_data_dir.exists():
        shutil.rmtree(verify_data_dir, ignore_errors=True)
    verify_settings = dataclasses.replace(settings, data_dir=verify_data_dir)
    teleweb = TeleWebApp(verify_settings, translator=translator, tts=tts)
    web_app = teleweb.build_aiohttp_app()
    try:
        async with TestClient(TestServer(web_app)) as client:
            r_idx = await client.get("/")
            r_health = await client.get("/api/health")
            r_status = await client.get("/api/status?session_id=verify")
            status_data = await r_status.json() if r_status.status == 200 else {}
            no_auto_mp3_default = status_data.get("prefs", {}).get("auto_audio") is False

            r_prefs = await client.post(
                "/api/prefs",
                json={
                    "session_id": "verify",
                    "target_langs": ["en", "zh-CN"],
                    "audio_langs": ["en"],
                    "audio_voice": "male",
                    "audio_rate": "slow",
                    "bot_engine": "basic",
                },
            )
            r_chat = await client.post("/api/chat", json={"message": "Xin chào bạn", "session_id": "verify"})
            chat_data = await r_chat.json() if r_chat.status == 200 else {}
            basic_engine_ok = chat_data.get("bot_engine") == "basic" and chat_data.get("used_ai") is False
            idx_html = await r_idx.text() if r_idx.status == 200 else ""
            miniapp_ui_ok = "telegram-web-app.js" in idx_html and "botChatList" in idx_html
            translations = chat_data.get("translations") or []
            audio_ok = False
            no_auto_mp3_chat = len(chat_data.get("auto_audio_urls") or []) == 0
            audio_filter_ok = (
                len(translations) == 2
                and bool(translations[0].get("audio_url"))
                and translations[1].get("audio_url") is None
            )
            audio_url = translations[0].get("audio_url") if translations else None
            if audio_url:
                r_aud = await client.get(audio_url)
                aud_bytes = await r_aud.read()
                audio_ok = r_aud.status == 200 and _is_mp3_bytes(aud_bytes)

            r_speak = await client.post("/api/chat", json={"message": "/speak zh 你好", "session_id": "verify"})
            speak_data = await r_speak.json() if r_speak.status == 200 else {}
            speak_ok = r_speak.status == 200 and speak_data.get("type") == "speak" and bool(speak_data.get("audio_url"))

            print(
                f"\n[TeleWeb] index={r_idx.status}, health={r_health.status}, prefs={r_prefs.status}, "
                f"chat={r_chat.status}, no_auto_mp3={'OK' if (no_auto_mp3_default and no_auto_mp3_chat) else 'THẤT BẠI'}, "
                f"audio_filter={'OK' if audio_filter_ok else 'THẤT BẠI'}, "
                f"audio_mp3={'OK' if audio_ok else 'THẤT BẠI'}, speak={'OK' if speak_ok else 'THẤT BẠI'}, "
                f"bot_basic={'OK' if basic_engine_ok else 'THẤT BẠI'}, miniapp_ui={'OK' if miniapp_ui_ok else 'THẤT BẠI'}"
            )
            if (
                r_idx.status != 200
                or r_health.status != 200
                or r_prefs.status != 200
                or r_chat.status != 200
                or not no_auto_mp3_default
                or not no_auto_mp3_chat
                or not audio_filter_ok
                or not audio_ok
                or not speak_ok
                or not basic_engine_ok
                or not miniapp_ui_ok
            ):
                failures.append("Kiểm tra endpoint TeleWeb thất bại")
    finally:
        shutil.rmtree(verify_data_dir, ignore_errors=True)

    if failures:
        print("\n[KẾT QUẢ] CÓ LỖI:")
        for err in failures:
            print(f"  - {err}")
        return 1

    print("\n[KẾT QUẢ] TẤT CẢ TÍNH NĂNG HOẠT ĐỘNG TỐT!")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_verification()))
