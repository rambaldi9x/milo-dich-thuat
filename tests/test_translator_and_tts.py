"""Tests for state store, message formatting, translator parsing, and TTS mocking."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from src.bot import MiloTranslatorBot, _split_html_chunks, format_translation_message
from src.config import Settings
from src.state import UserStateStore
from src.translator import TargetTranslation, TranslationResult, TranslatorService
from src.tts import TTSService


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        telegram_bot_token="123456:TEST_TOKEN",
        translation_provider="gemini",
        gemini_api_key="",
        gemini_model="gemini-2.5-flash",
        openai_api_key="",
        openai_base_url="https://api.openai.com/v1",
        openai_model="gpt-4o-mini",
        default_target_lang="auto",
        default_mode="both",
        default_auto_audio=True,
        data_dir=tmp_path / "data",
    )


def test_user_state_persistence_and_audio_cache(tmp_path: Path):
    settings = make_settings(tmp_path)
    store = UserStateStore(settings)

    prefs = store.get_prefs(1001)
    assert prefs.target_lang == "auto"
    assert prefs.mode == "both"
    assert prefs.auto_audio is True

    store.update_prefs(1001, target_lang="zh-CN", mode="grammar", auto_audio=False)

    reloaded = UserStateStore(settings)
    prefs2 = reloaded.get_prefs(1001)
    assert prefs2.target_lang == "zh-CN"
    assert prefs2.mode == "grammar"
    assert prefs2.auto_audio is False

    token = store.register_audio_clip("en", "Hello world")
    assert store.get_audio_clip(token) == ("en", "Hello world")


def test_parse_ai_json_handles_code_fence(tmp_path: Path):
    service = TranslatorService(make_settings(tmp_path))
    raw = """```json
    {
      "corrected_source": "He went to school yesterday.",
      "source_grammar_note": "Sửa thì quá khứ: go -> went.",
      "targets": {
        "vi": {
          "text": "Hôm qua anh ấy đã đi học.",
          "pinyin": null,
          "note": "Dùng 'đã' để diễn tả quá khứ tự nhiên."
        }
      }
    }
    ```"""
    parsed = service._parse_ai_json(raw, "he go to school yesterday", ["vi"])
    assert parsed is not None
    assert parsed["corrected_source"] == "He went to school yesterday."
    assert parsed["targets"]["vi"]["text"] == "Hôm qua anh ấy đã đi học."


@pytest.mark.asyncio
async def test_translator_both_mode_with_mocked_backends(tmp_path: Path):
    settings = Settings(
        telegram_bot_token="123456:TEST_TOKEN",
        translation_provider="gemini",
        gemini_api_key="fake-key",
        gemini_model="gemini-2.5-flash",
        openai_api_key="",
        openai_base_url="https://api.openai.com/v1",
        openai_model="gpt-4o-mini",
        default_target_lang="auto",
        default_mode="both",
        default_auto_audio=True,
        data_dir=tmp_path / "data",
    )
    service = TranslatorService(settings)

    ai_payload = {
        "corrected_source": "Hôm nay tôi đi làm.",
        "source_grammar_note": "Câu gốc đã chuẩn ngữ pháp.",
        "targets": {
            "en": {
                "text": "I am going to work today.",
                "pinyin": None,
                "note": "Câu tự nhiên trong ngữ cảnh giao tiếp.",
            },
            "zh-CN": {
                "text": "今天我去上班。",
                "pinyin": "Jīntiān wǒ qù shàngbān.",
                "note": None,
            },
        },
    }

    with (
        patch.object(service, "_google_translate", new=AsyncMock(side_effect=["Today I go work", "今天我去工作"])),
        patch.object(service, "_translate_with_ai", new=AsyncMock(return_value=ai_payload)),
    ):
        result = await service.translate("Hôm nay tôi đi làm", "vi", ["en", "zh-CN"], "both")

    assert result.used_ai is True
    assert result.corrected_source == "Hôm nay tôi đi làm."
    assert len(result.translations) == 2
    assert result.translations[0].normal_text == "Today I go work"
    assert result.translations[0].grammar_text == "I am going to work today."
    assert result.translations[1].pinyin == "Jīntiān wǒ qù shàngbān."

    html_msg = format_translation_message(result, "both")
    assert "Thông thường" in html_msg
    assert "Chuẩn ngữ pháp" in html_msg
    assert "Jīntiān wǒ qù shàngbān." in html_msg


@pytest.mark.asyncio
async def test_tts_falls_back_to_gtts():
    tts = TTSService()
    with (
        patch.object(tts, "_synthesize_edge_tts", new=AsyncMock(return_value=None)),
        patch.object(tts, "_synthesize_gtts", new=AsyncMock(return_value=b"MP3_BYTES")) as mock_gtts,
    ):
        audio = await tts.synthesize("Xin chào", "vi")

    assert audio == b"MP3_BYTES"
    mock_gtts.assert_awaited_once_with("Xin chào", "vi")


def test_bot_application_builds_cleanly(tmp_path: Path):
    settings = make_settings(tmp_path)
    bot = MiloTranslatorBot(settings)
    app = bot.build_application()
    assert app is not None
    assert len(app.handlers[0]) >= 7


def test_split_html_chunks_preserves_lines():
    lines = [f"<b>Line {i}</b>" for i in range(10)]
    text = "\n".join(lines)
    chunks = _split_html_chunks(text, max_len=40)
    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk) <= 40
        assert chunk.count("<b>") == chunk.count("</b>")


@pytest.mark.asyncio
async def test_bot_commands_callbacks_and_text_with_audio(tmp_path: Path):
    settings = make_settings(tmp_path)
    bot = MiloTranslatorBot(settings)

    def make_update(text: str = "", callback_data: str | None = None):
        chat = SimpleNamespace(send_action=AsyncMock())
        message = SimpleNamespace(
            text=text,
            chat=chat,
            reply_text=AsyncMock(),
            reply_audio=AsyncMock(),
        )
        user = SimpleNamespace(id=4242)
        query = (
            SimpleNamespace(
                data=callback_data,
                message=message,
                answer=AsyncMock(),
                edit_message_text=AsyncMock(),
            )
            if callback_data is not None
            else None
        )
        return SimpleNamespace(effective_user=user, message=message, callback_query=query)

    ctx = SimpleNamespace()

    # /start
    upd_start = make_update("/start")
    await bot.cmd_start(upd_start, ctx)
    upd_start.message.reply_text.assert_awaited_once()
    assert "Milo Dịch Thuật" in upd_start.message.reply_text.call_args.args[0]

    # Change target language via callback -> zh-CN, mode -> both, audio -> on
    upd_cb = make_update(callback_data="set_lang:zh-CN")
    await bot.handle_callback(upd_cb, ctx)
    assert bot.state.get_prefs(4242).target_lang == "zh-CN"

    # Translate text and verify reply + auto TTS audio + inline TTS callback
    fake_result = TranslationResult(
        source_lang="en",
        original_text="he go home",
        corrected_source="He goes home.",
        source_grammar_note="Đã chia động từ.",
        translations=[
            TargetTranslation(
                target_lang="zh-CN",
                normal_text="他回家。",
                grammar_text="他回家了。",
                pinyin="Tā huí jiā le.",
                grammar_note="Thêm 了 diễn tả hoàn thành.",
            )
        ],
        used_ai=True,
    )
    with (
        patch.object(bot.translator, "translate", new=AsyncMock(return_value=fake_result)),
        patch.object(bot.tts, "synthesize", new=AsyncMock(return_value=b"FAKE_MP3")) as mock_tts,
    ):
        upd_txt = make_update("he go home")
        await bot.handle_text(upd_txt, ctx)

        upd_txt.message.reply_text.assert_awaited_once()
        reply_markup = upd_txt.message.reply_text.call_args.kwargs["reply_markup"]
        assert reply_markup is not None
        tts_callback = reply_markup.inline_keyboard[0][0].callback_data
        assert tts_callback.startswith("tts:")

        upd_txt.message.reply_audio.assert_awaited_once()
        mock_tts.assert_awaited_once_with("他回家了。", "zh-CN")

        # Click inline TTS button
        upd_tts_cb = make_update(callback_data=tts_callback)
        await bot.handle_callback(upd_tts_cb, ctx)
        upd_tts_cb.message.reply_audio.assert_awaited_once()


def test_extract_clients5_text_variants():
    assert TranslatorService._extract_clients5_text(["Xin chào"]) == "Xin chào"
    assert TranslatorService._extract_clients5_text([[["Hello", "Xin chào"]]]) == "Hello"
    assert TranslatorService._extract_clients5_text({"sentences": [{"trans": "你好"}]}) == "你好"
    assert TranslatorService._extract_clients5_text({}) == ""


@pytest.mark.asyncio
async def test_translate_literal_with_ai_parses_json(tmp_path: Path):
    settings = Settings(
        telegram_bot_token="123456:TEST_TOKEN",
        translation_provider="gemini",
        gemini_api_key="fake-key",
        gemini_model="gemini-3.1-flash-lite-preview",
        openai_api_key="",
        openai_base_url="https://api.openai.com/v1",
        openai_model="gpt-4o-mini",
        default_target_lang="auto",
        default_mode="both",
        default_auto_audio=True,
        data_dir=tmp_path / "data",
    )
    service = TranslatorService(settings)
    with patch.object(service, "_call_ai_raw", new=AsyncMock(return_value='{"translation": "Hôm qua anh ấy đi học."}')):
        out = await service._translate_literal_with_ai("he go to school yesterday", "en", "vi")
    assert out == "Hôm qua anh ấy đi học."


@pytest.mark.asyncio
async def test_both_mode_uses_ai_normal_text_when_free_returns_original(tmp_path: Path):
    settings = Settings(
        telegram_bot_token="123456:TEST_TOKEN",
        translation_provider="gemini",
        gemini_api_key="fake-key",
        gemini_model="gemini-3.1-flash-lite-preview",
        openai_api_key="",
        openai_base_url="https://api.openai.com/v1",
        openai_model="gpt-4o-mini",
        default_target_lang="auto",
        default_mode="both",
        default_auto_audio=True,
        data_dir=tmp_path / "data",
    )
    service = TranslatorService(settings)
    ai_payload = {
        "corrected_source": "He went to school yesterday.",
        "source_grammar_note": "Sửa thì quá khứ: go -> went.",
        "targets": {
            "vi": {
                "normal_text": "anh ấy đi học hôm qua",
                "text": "Hôm qua anh ấy đã đi học.",
                "pinyin": None,
                "note": "Quá khứ tự nhiên.",
            }
        },
    }
    with (
        patch.object(service, "_google_translate", new=AsyncMock(return_value="he go to school yesterday")),
        patch.object(service, "_translate_with_ai", new=AsyncMock(return_value=ai_payload)),
    ):
        result = await service.translate("he go to school yesterday", "en", ["vi"], "both")

    assert result.translations[0].normal_text == "anh ấy đi học hôm qua"
    assert result.translations[0].grammar_text == "Hôm qua anh ấy đã đi học."





