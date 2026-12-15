"""Tests for state store, formatting, translator logic/caching, TTS, and Telegram bot handlers."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.constants import ChatType
from telegram.error import BadRequest

from src.bot import (
    MiloTranslatorBot,
    _format_strike_diff,
    _split_html_chunks,
    format_translation_message,
)
from src.config import Settings
from src.state import UserStateStore
from src.translator import (
    TargetTranslation,
    TranslationResult,
    TranslatorService,
    _languagetool_fix_english,
)
from src.tts import TTSService, is_audio_lang_enabled, resolve_auto_audio_items


def make_settings(tmp_path: Path, *, gemini_api_key: str = "", default_auto_audio: bool = False) -> Settings:
    return Settings(
        telegram_bot_token="123456:TEST_TOKEN",
        translation_provider="gemini",
        gemini_api_key=gemini_api_key,
        gemini_model="gemini-3.1-flash-lite-preview",
        openai_api_key="",
        openai_base_url="https://api.openai.com/v1",
        openai_model="gpt-4o-mini",
        default_target_lang="auto",
        default_mode="both",
        default_auto_audio=default_auto_audio,
        data_dir=tmp_path / "data",
    )


def make_bot_update(
    text: str = "",
    *,
    user_id: int = 4242,
    callback_data: str | None = None,
    chat_type: str = ChatType.PRIVATE,
    reply_to_text: str | None = None,
    reply_from_user_id: int | None = None,
    voice_bytes: bytes | None = None,
    voice_mime: str = "audio/ogg",
    caption: str | None = None,
):
    placeholder = SimpleNamespace(edit_text=AsyncMock())
    chat = SimpleNamespace(type=chat_type, send_action=AsyncMock())
    replied = (
        SimpleNamespace(
            text=reply_to_text,
            caption=None,
            from_user=SimpleNamespace(id=reply_from_user_id) if reply_from_user_id is not None else None,
        )
        if (reply_to_text is not None or reply_from_user_id is not None)
        else None
    )
    voice = None
    if voice_bytes is not None:
        tg_file = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(voice_bytes)))
        voice = SimpleNamespace(
            file_size=len(voice_bytes),
            mime_type=voice_mime,
            get_file=AsyncMock(return_value=tg_file),
        )

    message = SimpleNamespace(
        text=text,
        caption=caption,
        chat=chat,
        reply_to_message=replied,
        voice=voice,
        audio=None,
        reply_text=AsyncMock(return_value=placeholder),
        reply_audio=AsyncMock(),
    )
    user = SimpleNamespace(id=user_id)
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
    return (
        SimpleNamespace(
            effective_user=user,
            message=message,
            callback_query=query,
            inline_query=None,
        ),
        placeholder,
    )


def test_user_state_persistence_and_deterministic_caches(tmp_path: Path):
    settings = make_settings(tmp_path)
    store = UserStateStore(settings)

    prefs = store.get_prefs(1001)
    assert prefs.target_lang == "auto"
    assert prefs.target_langs == ["vi", "en", "zh-CN"]
    assert prefs.mode == "both"
    assert prefs.auto_audio is False
    assert prefs.show_notes is True

    assert prefs.audio_lang_mode == "auto"
    assert prefs.audio_langs == ["vi", "en", "zh-CN"]
    assert prefs.audio_voice == "female"
    assert prefs.audio_rate == "normal"

    # Toggle target languages flexibly from 'auto' -> ['vi'] -> ['vi', 'en'] -> ['en']
    p_t1, ch_t1 = store.toggle_target_lang(1001, "vi")
    assert ch_t1 is True
    assert p_t1.target_lang == "vi"
    assert p_t1.target_langs == ["vi"]

    p_t2, ch_t2 = store.toggle_target_lang(1001, "en")
    assert ch_t2 is True
    assert p_t2.target_lang == "custom"
    assert p_t2.target_langs == ["vi", "en"]

    p_t3, ch_t3 = store.toggle_target_lang(1001, "vi")
    assert ch_t3 is True
    assert p_t3.target_lang == "en"
    assert p_t3.target_langs == ["en"]

    p_t4, ch_t4 = store.toggle_target_lang(1001, "en")
    assert ch_t4 is False
    assert p_t4.target_langs == ["en"]

    store.update_prefs(
        1001,
        target_lang="zh-CN",
        mode="grammar",
        auto_audio=True,
        show_notes=False,
        audio_langs=["en", "zh-CN"],
        audio_voice="male",
        audio_rate="slow",
    )
    assert store.get_prefs(1001).audio_lang_mode == "custom"
    pref_toggled, changed = store.toggle_audio_lang(1001, "zh-CN")
    assert changed is True
    assert pref_toggled.audio_langs == ["en"]
    # Cannot disable the last remaining audio language
    pref_blocked, changed_last = store.toggle_audio_lang(1001, "en")
    assert changed_last is False
    assert pref_blocked.audio_langs == ["en"]
    token_1 = store.register_audio_clip("en", "Hello world")
    token_2 = store.register_audio_clip("en", "Hello world")
    assert token_1 == token_2

    msg_token = store.register_message_context(
        text="he go home",
        source_lang="en",
        target_langs=["vi"],
        mode="both",
        show_notes=True,
    )

    reloaded = UserStateStore(settings)
    prefs2 = reloaded.get_prefs(1001)
    assert prefs2.target_lang == "zh-CN"
    assert prefs2.target_langs == ["zh-CN"]
    assert prefs2.mode == "grammar"
    assert prefs2.auto_audio is True
    assert prefs2.show_notes is False
    assert prefs2.audio_lang_mode == "custom"
    assert prefs2.audio_langs == ["en"]
    assert prefs2.audio_voice == "male"
    assert prefs2.audio_rate == "slow"
    assert list((tmp_path / "data").glob("*.tmp")) == []
    assert reloaded.get_audio_clip(token_1) == ("en", "Hello world")

    reloaded_ctx = reloaded.get_message_context(msg_token)
    assert reloaded_ctx is not None
    assert reloaded_ctx["text"] == "he go home"

    updated_ctx = reloaded.update_message_context(msg_token, mode="normal", show_notes=False)
    assert updated_ctx is not None
    assert updated_ctx["mode"] == "normal"
    assert updated_ctx["show_notes"] is False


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
async def test_languagetool_fix_english_handles_empty_errors_and_edits():
    # Over-length text should safely return unchanged without NameError
    long_text = "a " * 800
    assert await _languagetool_fix_english(long_text) == (long_text, [])

    # Empty matches response
    ok_empty_resp = MagicMock()
    ok_empty_resp.raise_for_status = MagicMock()
    ok_empty_resp.json.return_value = {"matches": []}
    mock_client_empty = SimpleNamespace(post=AsyncMock(return_value=ok_empty_resp))
    assert await _languagetool_fix_english("Hello world.", client=mock_client_empty) == ("Hello world.", [])

    # Match replacement from right to left
    ok_edit_resp = MagicMock()
    ok_edit_resp.raise_for_status = MagicMock()
    ok_edit_resp.json.return_value = {
        "matches": [
            {
                "offset": 3,
                "length": 2,
                "replacements": [{"value": "goes"}],
                "shortMessage": "Agreement error",
            }
        ]
    }
    mock_client_edit = SimpleNamespace(post=AsyncMock(return_value=ok_edit_resp))
    fixed, notes = await _languagetool_fix_english("He go home.", client=mock_client_edit)
    assert fixed == "He goes home."
    assert notes == ["Agreement error"]

    # Network error fallback
    mock_client_err = SimpleNamespace(post=AsyncMock(side_effect=RuntimeError("network down")))
    assert await _languagetool_fix_english("He go home.", client=mock_client_err) == ("He go home.", [])


@pytest.mark.asyncio
async def test_translator_free_grammar_fallback_runs_without_ai(tmp_path: Path):
    service = TranslatorService(make_settings(tmp_path, gemini_api_key=""))
    with (
        patch.object(service, "_google_translate", new=AsyncMock(return_value="hôm qua anh ấy đi học")),
        patch("src.translator._languagetool_fix_english", new=AsyncMock(return_value=("He went to school yesterday.", ["Past tense"]))),
    ):
        result = await service.translate("he go to school yesterday", "en", ["vi"], "both")

    assert result.used_ai is False
    assert result.corrected_source == "He went to school yesterday."
    assert result.translations[0].normal_text == "hôm qua anh ấy đi học"
    assert result.translations[0].grammar_text == "Hôm qua anh ấy đi học."


@pytest.mark.asyncio
async def test_translator_both_mode_and_result_cache(tmp_path: Path):
    service = TranslatorService(make_settings(tmp_path, gemini_api_key="fake-key"))

    ai_payload = {
        "corrected_source": "Hôm nay tôi đi làm.",
        "source_grammar_note": "Câu gốc đã chuẩn ngữ pháp.",
        "targets": {
            "en": {
                "normal_text": "Today I go work",
                "text": "I am going to work today.",
                "pinyin": None,
                "note": "Câu tự nhiên trong ngữ cảnh giao tiếp.",
            },
            "zh-CN": {
                "normal_text": "今天我去工作",
                "text": "今天我去上班。",
                "pinyin": "Jīntiān wǒ qù shàngbān.",
                "note": None,
            },
        },
    }

    mock_google = AsyncMock(side_effect=["Today I go work", "今天我去工作"])
    mock_ai = AsyncMock(return_value=ai_payload)
    with (
        patch.object(service, "_google_translate", new=mock_google),
        patch.object(service, "_translate_with_ai", new=mock_ai),
    ):
        result = await service.translate("Hôm nay tôi đi làm", "vi", ["en", "zh-CN"], "both")
        # Second call with mode='both' and derived 'normal'/'grammar' must hit LRU cache
        cached_both = await service.translate("Hôm nay tôi đi làm", "vi", ["en", "zh-CN"], "both")
        cached_normal = await service.translate("Hôm nay tôi đi làm", "vi", ["en", "zh-CN"], "normal")
        cached_grammar = await service.translate("Hôm nay tôi đi làm", "vi", ["en", "zh-CN"], "grammar")

    assert mock_ai.await_count == 1
    assert mock_google.await_count == 2
    assert result.used_ai is True
    assert cached_both.translations[0].grammar_text == "I am going to work today."
    assert cached_normal.translations[0].normal_text == "Today I go work"
    assert cached_normal.translations[0].grammar_text is None
    assert cached_grammar.translations[1].pinyin == "Jīntiān wǒ qù shàngbān."
    assert cached_grammar.translations[1].normal_text is None

    html_msg = format_translation_message(result, "both")
    assert "Thông thường" in html_msg
    assert "Chuẩn ngữ pháp" in html_msg
    assert "<code>I am going to work today.</code>" in html_msg
    assert "Jīntiān wǒ qù shàngbān." in html_msg


@pytest.mark.asyncio
async def test_transcribe_audio_parses_gemini_multimodal(tmp_path: Path):
    service = TranslatorService(make_settings(tmp_path, gemini_api_key="fake-key"))
    with patch.object(
        service,
        "_call_gemini_parts",
        new=AsyncMock(return_value='{"transcript": "Hello Milo", "language": "en"}'),
    ):
        stt = await service.transcribe_audio(b"OGG_AUDIO_BYTES", mime_type="audio/ogg")
    assert stt == {"transcript": "Hello Milo", "language": "en"}


@pytest.mark.asyncio
async def test_tts_falls_back_to_gtts_and_caches_bytes():
    tts = TTSService()
    with (
        patch.object(tts, "_synthesize_edge_tts", new=AsyncMock(return_value=None)),
        patch.object(tts, "_synthesize_gtts", new=AsyncMock(return_value=b"MP3_BYTES")) as mock_gtts,
    ):
        audio1 = await tts.synthesize("Xin chào", "vi")
        audio2 = await tts.synthesize("Xin chào", "vi")

    assert audio1 == b"MP3_BYTES"
    assert audio2 == b"MP3_BYTES"
    mock_gtts.assert_awaited_once_with("Xin chào", "vi", slow=False)


def test_bot_application_builds_cleanly(tmp_path: Path):
    settings = make_settings(tmp_path)
    bot = MiloTranslatorBot(settings)
    app = bot.build_application()
    assert app is not None
    assert len(app.handlers[0]) >= 11


def test_format_diff_escaping_notes_toggle_and_chunking():
    diff = _format_strike_diff("he go <home>", "He goes <home>.", "en")
    assert "<s>he</s>" in diff
    assert "<s>go</s>" in diff
    assert "&lt;home&gt;" in diff

    res = TranslationResult(
        source_lang="en",
        original_text="he go <home>",
        corrected_source="He goes <home>.",
        source_grammar_note="Note <1>",
        translations=[
            TargetTranslation(
                target_lang="vi",
                normal_text="anh ấy về <nhà>",
                grammar_text="Anh ấy về <nhà>.",
                grammar_note="Giải thích <vi>",
            )
        ],
    )
    msg_with_notes = format_translation_message(res, "both", show_notes=True)
    assert "<s>he</s>" in msg_with_notes
    assert "<code>Anh ấy về &lt;nhà&gt;.</code>" in msg_with_notes
    assert "Note &lt;1&gt;" in msg_with_notes
    assert "Giải thích &lt;vi&gt;" in msg_with_notes

    msg_no_notes = format_translation_message(res, "both", show_notes=False)
    assert "Note &lt;1&gt;" not in msg_no_notes
    assert "Giải thích &lt;vi&gt;" not in msg_no_notes

    lines = [f"<b>Line {i}</b>" for i in range(10)]
    chunks = _split_html_chunks("\n".join(lines), max_len=40)
    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk) <= 40
        assert chunk.count("<b>") == chunk.count("</b>")

    giant_line = "<b>" + ("x" * 100) + "</b>"
    giant_chunks = _split_html_chunks(giant_line, max_len=40)
    assert len(giant_chunks) == 3
    assert all(len(c) <= 40 for c in giant_chunks)


@pytest.mark.asyncio
async def test_bot_commands_callbacks_placeholder_and_inline_mode_switch(tmp_path: Path):
    settings = make_settings(tmp_path)
    bot = MiloTranslatorBot(settings)
    ctx = SimpleNamespace(args=[], bot=SimpleNamespace(id=999, username="milo_bot"))

    # /start
    upd_start, _ = make_bot_update("/start")
    await bot.cmd_start(upd_start, ctx)
    upd_start.message.reply_text.assert_awaited_once()
    assert "Milo Dịch Thuật" in upd_start.message.reply_text.call_args.args[0]

    # Change target language via callback -> zh-CN, and handle "Message is not modified" safely
    upd_cb, _ = make_bot_update(callback_data="set_lang:zh-CN")
    await bot.handle_callback(upd_cb, ctx)
    assert bot.state.get_prefs(4242).target_lang == "zh-CN"

    upd_cb_dup, _ = make_bot_update(callback_data="set_lang:zh-CN")
    upd_cb_dup.callback_query.edit_message_text = AsyncMock(
        side_effect=BadRequest("Message is not modified")
    )
    await bot.handle_callback(upd_cb_dup, ctx)  # Should not raise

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
        patch.object(bot.translator, "translate", new=AsyncMock(return_value=fake_result)) as mock_tr,
        patch.object(bot.tts, "synthesize", new=AsyncMock(return_value=b"FAKE_MP3")) as mock_tts,
    ):
        upd_txt, placeholder = make_bot_update("he go home")
        await bot.handle_text(upd_txt, ctx)

        # Placeholder sent then edited in place with final translation + inline buttons
        upd_txt.message.reply_text.assert_awaited_once()
        placeholder.edit_text.assert_awaited_once()
        final_html = placeholder.edit_text.call_args.args[0]
        assert "<code>他回家了。</code>" in final_html
        reply_markup = placeholder.edit_text.call_args.kwargs["reply_markup"]
        assert reply_markup is not None

        all_callbacks = [btn.callback_data for row in reply_markup.inline_keyboard for btn in row]
        tts_callback = next(c for c in all_callbacks if c.startswith("tts:"))
        mode_callback = next(c for c in all_callbacks if c.startswith("msg_mode:") and c.endswith(":normal"))
        notes_callback = next(c for c in all_callbacks if c.startswith("msg_notes:"))

        # Default auto_audio=False -> NO automatic MP3 after translation
        upd_txt.message.reply_audio.assert_not_awaited()
        mock_tts.assert_not_awaited()

        # Click inline TTS button -> generates and sends MP3 on demand
        upd_tts_cb, _ = make_bot_update(callback_data=tts_callback)
        await bot.handle_callback(upd_tts_cb, ctx)
        upd_tts_cb.message.reply_audio.assert_awaited_once()
        mock_tts.assert_awaited_once_with("他回家了。", "zh-CN")

        # Click inline mode switch -> normal
        upd_mode_cb, _ = make_bot_update(callback_data=mode_callback)
        await bot.handle_callback(upd_mode_cb, ctx)
        upd_mode_cb.callback_query.edit_message_text.assert_awaited_once()
        assert "Thông thường" in upd_mode_cb.callback_query.edit_message_text.call_args.args[0]
        assert "Chuẩn ngữ pháp" not in upd_mode_cb.callback_query.edit_message_text.call_args.args[0]

        # Click inline notes toggle
        upd_notes_cb, _ = make_bot_update(callback_data=notes_callback)
        await bot.handle_callback(upd_notes_cb, ctx)
        assert mock_tr.await_count == 3


@pytest.mark.asyncio
async def test_bot_group_behavior_commands_inline_and_voice(tmp_path: Path):
    settings = make_settings(tmp_path, gemini_api_key="fake-key")
    bot = MiloTranslatorBot(settings)
    ctx = SimpleNamespace(args=[], bot=SimpleNamespace(id=999, username="milo_bot"))

    # Group chatter without mention/reply is ignored
    upd_group_noise, _ = make_bot_update("hello everyone", chat_type=ChatType.GROUP)
    with patch.object(bot.translator, "translate", new=AsyncMock()) as mock_tr:
        await bot.handle_text(upd_group_noise, ctx)
        mock_tr.assert_not_awaited()

    # /fix replying to a message translates the replied text in grammar mode
    fake_fix_res = TranslationResult(
        source_lang="en",
        original_text="he go school",
        corrected_source="He goes to school.",
        source_grammar_note="Fixed verb & preposition.",
        translations=[
            TargetTranslation(
                target_lang="vi",
                grammar_text="Anh ấy đi học.",
            )
        ],
    )
    upd_fix, fix_placeholder = make_bot_update(
        "/fix",
        reply_to_text="he go school",
        reply_from_user_id=123,
    )
    bot.state.update_prefs(4242, auto_audio=False)
    with patch.object(bot.translator, "translate", new=AsyncMock(return_value=fake_fix_res)) as mock_tr:
        await bot.cmd_fix(upd_fix, ctx)
        mock_tr.assert_awaited_once_with("he go school", "en", ["vi"], "grammar")
        fix_placeholder.edit_text.assert_awaited_once()

    # Inline query empty & non-empty
    iq_empty = SimpleNamespace(query="", answer=AsyncMock())
    await bot.handle_inline_query(
        SimpleNamespace(inline_query=iq_empty, effective_user=SimpleNamespace(id=4242)),
        ctx,
    )
    iq_empty.answer.assert_awaited_once()
    assert iq_empty.answer.call_args.args[0][0].id == "milo_guide"

    iq_filled = SimpleNamespace(query="hello", answer=AsyncMock())
    fake_iq_res = TranslationResult(
        source_lang="en",
        original_text="hello",
        translations=[TargetTranslation(target_lang="vi", normal_text="xin chào", grammar_text="Xin chào.")],
    )
    with patch.object(bot.translator, "translate", new=AsyncMock(return_value=fake_iq_res)):
        await bot.handle_inline_query(
            SimpleNamespace(inline_query=iq_filled, effective_user=SimpleNamespace(id=4242)),
            ctx,
        )
    iq_filled.answer.assert_awaited_once()
    articles = iq_filled.answer.call_args.args[0]
    assert len(articles) == 3

    # Voice note handling
    upd_voice, voice_placeholder = make_bot_update(voice_bytes=b"OGG_VOICE_BYTES")
    with (
        patch.object(
            bot.translator,
            "transcribe_audio",
            new=AsyncMock(return_value={"transcript": "he go school", "language": "en"}),
        ),
        patch.object(bot.translator, "translate", new=AsyncMock(return_value=fake_fix_res)),
    ):
        await bot.handle_voice(upd_voice, ctx)
    voice_placeholder.edit_text.assert_awaited()
    assert "Nhận diện giọng nói" in voice_placeholder.edit_text.call_args.args[0]


def test_extract_clients5_text_variants():
    assert TranslatorService._extract_clients5_text(["Xin chào"]) == "Xin chào"
    assert TranslatorService._extract_clients5_text([[["Hello", "Xin chào"]]]) == "Hello"
    assert TranslatorService._extract_clients5_text({"sentences": [{"trans": "你好"}]}) == "你好"
    assert TranslatorService._extract_clients5_text({}) == ""


@pytest.mark.asyncio
async def test_translate_literal_with_ai_parses_json(tmp_path: Path):
    service = TranslatorService(make_settings(tmp_path, gemini_api_key="fake-key"))
    with patch.object(service, "_call_ai_raw", new=AsyncMock(return_value='{"translation": "Hôm qua anh ấy đi học."}')):
        out = await service._translate_literal_with_ai("he go to school yesterday", "en", "vi")
    assert out == "Hôm qua anh ấy đi học."


@pytest.mark.asyncio
async def test_both_mode_uses_ai_normal_text_when_free_returns_original(tmp_path: Path):
    service = TranslatorService(make_settings(tmp_path, gemini_api_key="fake-key"))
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


def test_settings_ignores_placeholder_keys(tmp_path: Path):
    s_placeholder = make_settings(tmp_path, gemini_api_key="your_gemini_api_key_here_for_ai")
    assert s_placeholder.has_real_gemini_key() is False
    assert s_placeholder.has_ai_provider() is False

    s_real = make_settings(tmp_path, gemini_api_key="AIzaFakeRealKey123")
    assert s_real.has_real_gemini_key() is True
    assert s_real.has_ai_provider() is True


@pytest.mark.asyncio
async def test_voice_mime_normalization_group_guard_and_header_preservation(tmp_path: Path):
    settings = make_settings(tmp_path, gemini_api_key="AIzaFakeRealKey123")
    bot = MiloTranslatorBot(settings)
    ctx = SimpleNamespace(args=[], bot=SimpleNamespace(id=999, username="milo_bot"))

    # Group voice without mention/reply is ignored
    upd_group_voice, _ = make_bot_update(voice_bytes=b"OGG", chat_type=ChatType.GROUP)
    with patch.object(bot.translator, "transcribe_audio", new=AsyncMock()) as mock_stt:
        await bot.handle_voice(upd_group_voice, ctx)
        mock_stt.assert_not_awaited()

    # Private voice with "audio/ogg; codecs=opus" normalizes mime and keeps transcript header on mode switch
    fake_res = TranslationResult(
        source_lang="en",
        original_text="he go home",
        corrected_source="He goes home.",
        translations=[
            TargetTranslation(target_lang="vi", normal_text="anh ấy về nhà", grammar_text="Anh ấy về nhà.")
        ],
        used_ai=True,
    )
    upd_voice, voice_placeholder = make_bot_update(
        voice_bytes=b"OGG_OPUS",
        voice_mime="audio/ogg; codecs=opus",
    )
    bot.state.update_prefs(4242, auto_audio=False)
    with (
        patch.object(
            bot.translator,
            "transcribe_audio",
            new=AsyncMock(return_value={"transcript": "he go home", "language": "en"}),
        ) as mock_stt,
        patch.object(bot.translator, "translate", new=AsyncMock(return_value=fake_res)),
    ):
        await bot.handle_voice(upd_voice, ctx)
        mock_stt.assert_awaited_once_with(b"OGG_OPUS", mime_type="audio/ogg")

        markup = voice_placeholder.edit_text.call_args.kwargs["reply_markup"]
        mode_cb = next(
            btn.callback_data
            for row in markup.inline_keyboard
            for btn in row
            if btn.callback_data.startswith("msg_mode:") and btn.callback_data.endswith(":normal")
        )
        upd_cb, _ = make_bot_update(callback_data=mode_cb)
        await bot.handle_callback(upd_cb, ctx)
        edited_html = upd_cb.callback_query.edit_message_text.call_args.args[0]
        assert "Nhận diện giọng nói" in edited_html
        assert "Thông thường" in edited_html


@pytest.mark.asyncio
async def test_user_scoped_message_context_and_parallel_auto_audio(tmp_path: Path):
    settings = make_settings(tmp_path, gemini_api_key="AIzaFakeRealKey123")
    bot = MiloTranslatorBot(settings)
    ctx = SimpleNamespace(args=[], bot=SimpleNamespace(id=999, username="milo_bot"))

    tok_a = bot.state.register_message_context(
        text="Xin chào",
        source_lang="vi",
        target_langs=["en", "zh-CN"],
        mode="both",
        show_notes=True,
        user_id=101,
    )
    tok_b = bot.state.register_message_context(
        text="Xin chào",
        source_lang="vi",
        target_langs=["en", "zh-CN"],
        mode="both",
        show_notes=True,
        user_id=202,
    )
    assert tok_a != tok_b

    multi_res = TranslationResult(
        source_lang="vi",
        original_text="Xin chào",
        translations=[
            TargetTranslation(target_lang="en", normal_text="Hello", grammar_text="Hello."),
            TargetTranslation(target_lang="zh-CN", normal_text="你好", grammar_text="你好。"),
        ],
    )
    # By default auto_audio=False -> 0 MP3 sent automatically; when user enables auto_audio=True -> parallel synthesis
    upd_multi_default, _ = make_bot_update("Xin chào", user_id=304)
    with (
        patch.object(bot.translator, "translate", new=AsyncMock(return_value=multi_res)),
        patch.object(bot.tts, "synthesize", new=AsyncMock()) as mock_tts_default,
    ):
        await bot.handle_text(upd_multi_default, ctx)
    mock_tts_default.assert_not_awaited()
    upd_multi_default.message.reply_audio.assert_not_awaited()

    bot.state.update_prefs(303, auto_audio=True)
    upd_multi, _ = make_bot_update("Xin chào", user_id=303)
    with (
        patch.object(bot.translator, "translate", new=AsyncMock(return_value=multi_res)),
        patch.object(bot.tts, "synthesize", new=AsyncMock(side_effect=[b"MP3_EN", b"MP3_ZH"])) as mock_tts,
    ):
        await bot.handle_text(upd_multi, ctx)
    assert mock_tts.await_count == 2
    assert upd_multi.message.reply_audio.await_count == 2


def test_parse_ai_json_normalizes_language_keys_and_surrounding_prose(tmp_path: Path):
    service = TranslatorService(make_settings(tmp_path))
    raw = (
        'Đây là kết quả:\n'
        '{"corrected_source": "Xin chào.", "source_grammar_note": "Chuẩn.", '
        '"targets": {"zh": {"text": "你好。", "pinyin": "Nǐ hǎo."}}}\n'
        'Cảm ơn!'
    )
    parsed = service._parse_ai_json(raw, "xin chao", ["zh-CN"])
    assert parsed is not None
    assert parsed["targets"]["zh-CN"]["text"] == "你好。"
    assert parsed["targets"]["zh-CN"]["pinyin"] == "Nǐ hǎo."


@pytest.mark.asyncio
async def test_gemini_stops_fast_on_auth_error_and_falls_back_to_openai(tmp_path: Path):
    settings = Settings(
        telegram_bot_token="123:TEST",
        translation_provider="gemini",
        gemini_api_key="AIzaInvalidKey",
        gemini_model="gemini-3.1-flash-lite-preview",
        openai_api_key="sk-real-test-key",
        openai_base_url="https://api.openai.com/v1",
        openai_model="gpt-4o-mini",
        default_target_lang="auto",
        default_mode="both",
        default_auto_audio=True,
        data_dir=tmp_path / "data",
    )
    service = TranslatorService(settings)

    bad_resp = SimpleNamespace(status_code=400)
    mock_client = SimpleNamespace(post=AsyncMock(return_value=bad_resp))
    with (
        patch.object(service, "_get_client", new=AsyncMock(return_value=mock_client)),
        patch.object(service, "_call_openai", new=AsyncMock(return_value='{"ok": 1}')) as mock_openai,
    ):
        raw = await service._call_ai_raw("hello")

    # Stops after first 400 response instead of trying all candidate models, then falls back to OpenAI
    assert mock_client.post.await_count == 1
    mock_openai.assert_awaited_once()
    assert raw == '{"ok": 1}'


@pytest.mark.asyncio
async def test_tts_voice_gender_rate_and_audio_lang_filter():
    tts = TTSService()
    created_calls: list[tuple[str, str, str]] = []

    class FakeCommunicate:
        def __init__(self, *, text: str, voice: str, rate: str = "+0%") -> None:
            created_calls.append((text, voice, rate))

        async def stream(self):
            yield {"type": "audio", "data": b"ID3_DATA"}

    with patch("src.tts.edge_tts.Communicate", side_effect=FakeCommunicate):
        a_female = await tts.synthesize("Hello", "en", voice_gender="female", rate="normal")
        a_male_slow = await tts.synthesize("Hello", "en", voice_gender="male", rate="slow")
        a_male_slow_cached = await tts.synthesize("Hello", "en", voice_gender="male", rate="slow")

    assert a_female == b"ID3_DATA"
    assert a_male_slow == b"ID3_DATA"
    assert a_male_slow_cached == b"ID3_DATA"
    assert created_calls == [
        ("Hello", "en-US-JennyNeural", "+0%"),
        ("Hello", "en-US-GuyNeural", "-20%"),
    ]

    # gTTS fallback receives slow=True when rate == 'slow'
    with (
        patch.object(tts, "_synthesize_edge_tts", new=AsyncMock(return_value=None)),
        patch.object(tts, "_synthesize_gtts", new=AsyncMock(return_value=b"GTTS_SLOW")) as mock_gtts,
    ):
        res_slow = await tts.synthesize("Chậm lại", "vi", rate="slow")
    assert res_slow == b"GTTS_SLOW"
    mock_gtts.assert_awaited_once_with("Chậm lại", "vi", slow=True)

    assert is_audio_lang_enabled("zh-CN", audio_lang_mode="auto", audio_langs=["en"]) is True
    assert is_audio_lang_enabled("zh-CN", audio_lang_mode="custom", audio_langs=["en"]) is False
    assert is_audio_lang_enabled("en", audio_lang_mode="custom", audio_langs=["en"]) is True

    # resolve_auto_audio_items respects audio_lang_mode ('auto' vs 'custom')
    assert resolve_auto_audio_items(
        auto_audio=True,
        audio_langs=["en"],
        source_lang="vi",
        original_text="Xin chào",
        corrected_source=None,
        mode="both",
        target_spoken_items=[("en", "Hello."), ("zh-CN", "你好。")],
        audio_lang_mode="auto",
    ) == [("en", "Hello."), ("zh-CN", "你好。")]

    assert resolve_auto_audio_items(
        auto_audio=True,
        audio_langs=["en"],
        source_lang="vi",
        original_text="Xin chào",
        corrected_source=None,
        mode="both",
        target_spoken_items=[("en", "Hello."), ("zh-CN", "你好。")],
    ) == [("en", "Hello.")]

    assert resolve_auto_audio_items(
        auto_audio=True,
        audio_langs=["en"],
        source_lang="en",
        original_text="he go home",
        corrected_source="He goes home.",
        mode="both",
        target_spoken_items=[("vi", "Anh ấy về nhà.")],
    ) == [("en", "He goes home.")]


@pytest.mark.asyncio
async def test_bot_audio_lang_selection_callbacks_and_speak_command(tmp_path: Path):
    settings = make_settings(tmp_path)
    bot = MiloTranslatorBot(settings)
    ctx = SimpleNamespace(args=[], bot=SimpleNamespace(id=999, username="milo_bot"))

    # /lang flexible selection via CLI and inline callbacks
    ctx_lang_args = SimpleNamespace(args=["vi,en"], bot=ctx.bot)
    upd_lang, _ = make_bot_update("/lang vi,en", user_id=505)
    await bot.cmd_lang(upd_lang, ctx_lang_args)
    assert bot.state.get_prefs(505).target_lang == "custom"
    assert bot.state.get_prefs(505).target_langs == ["vi", "en"]

    await bot.handle_callback(make_bot_update(callback_data="toggle_target_lang:zh-CN", user_id=505)[0], ctx)
    assert bot.state.get_prefs(505).target_lang == "all"
    assert bot.state.get_prefs(505).target_langs == ["vi", "en", "zh-CN"]

    await bot.handle_callback(make_bot_update(callback_data="set_lang:auto", user_id=505)[0], ctx)
    assert bot.state.get_prefs(505).target_lang == "auto"

    # /audio with CLI args updates audio_lang_mode, audio_langs, voice, and rate
    ctx_args = SimpleNamespace(args=["en", "male", "slow"], bot=ctx.bot)
    upd_audio, _ = make_bot_update("/audio en male slow", user_id=505)
    await bot.cmd_audio(upd_audio, ctx_args)
    prefs = bot.state.get_prefs(505)
    assert prefs.audio_lang_mode == "custom"
    assert prefs.audio_langs == ["en"]
    assert prefs.audio_voice == "male"
    assert prefs.audio_rate == "slow"
    assert "Tiếng Anh" in upd_audio.message.reply_text.call_args.args[0]

    # Toggle zh-CN on via inline callback -> ["en", "zh-CN"]
    upd_toggle_zh, _ = make_bot_update(callback_data="toggle_audio_lang:zh-CN", user_id=505)
    await bot.handle_callback(upd_toggle_zh, ctx)
    assert bot.state.get_prefs(505).audio_langs == ["en", "zh-CN"]

    # Toggle en off -> ["zh-CN"], then trying to toggle zh-CN off is blocked
    upd_toggle_en, _ = make_bot_update(callback_data="toggle_audio_lang:en", user_id=505)
    await bot.handle_callback(upd_toggle_en, ctx)
    assert bot.state.get_prefs(505).audio_langs == ["zh-CN"]

    upd_toggle_last, _ = make_bot_update(callback_data="toggle_audio_lang:zh-CN", user_id=505)
    await bot.handle_callback(upd_toggle_last, ctx)
    upd_toggle_last.callback_query.answer.assert_awaited_once()
    assert upd_toggle_last.callback_query.answer.call_args.kwargs.get("show_alert") is True
    assert bot.state.get_prefs(505).audio_langs == ["zh-CN"]

    # Auto pronunciation mode & explicit all mode
    await bot.handle_callback(make_bot_update(callback_data="set_audio_langs:auto", user_id=505)[0], ctx)
    assert bot.state.get_prefs(505).audio_lang_mode == "auto"

    await bot.handle_callback(make_bot_update(callback_data="set_audio_voice:female", user_id=505)[0], ctx)
    await bot.handle_callback(make_bot_update(callback_data="set_audio_rate:fast", user_id=505)[0], ctx)
    await bot.handle_callback(make_bot_update(callback_data="set_audio_langs:all", user_id=505)[0], ctx)
    assert bot.state.get_prefs(505).audio_lang_mode == "custom"
    assert bot.state.get_prefs(505).audio_langs == ["vi", "en", "zh-CN"]

    # With auto_audio=False (default) and audio_langs=['en']:
    # 1) No MP3 auto-sent after translation
    # 2) Inline keyboard shows ONLY 🔊 EN button (not ZH)
    bot.state.update_prefs(505, auto_audio=False, audio_lang_mode="custom", audio_langs=["en"], audio_voice="male", audio_rate="slow")
    multi_res = TranslationResult(
        source_lang="vi",
        original_text="Xin chào",
        translations=[
            TargetTranslation(target_lang="en", normal_text="Hello", grammar_text="Hello."),
            TargetTranslation(target_lang="zh-CN", normal_text="你好", grammar_text="你好。"),
        ],
    )
    upd_txt, ph_txt = make_bot_update("Xin chào", user_id=505)
    with (
        patch.object(bot.translator, "translate", new=AsyncMock(return_value=multi_res)),
        patch.object(bot.tts, "synthesize", new=AsyncMock(return_value=b"MP3_EN_ONLY")) as mock_tts_off,
    ):
        await bot.handle_text(upd_txt, ctx)
    mock_tts_off.assert_not_awaited()
    upd_txt.message.reply_audio.assert_not_awaited()
    markup = ph_txt.edit_text.call_args.kwargs["reply_markup"]
    tts_buttons = [btn.text for row in markup.inline_keyboard for btn in row if btn.callback_data.startswith("tts:")]
    assert len(tts_buttons) == 1
    assert "Tiếng Anh" in tts_buttons[0]

    # When auto_audio=True is explicitly enabled, only EN MP3 is auto-sent
    bot.state.update_prefs(505, auto_audio=True)
    upd_txt_on, _ = make_bot_update("Xin chào", user_id=505)
    with (
        patch.object(bot.translator, "translate", new=AsyncMock(return_value=multi_res)),
        patch.object(bot.tts, "synthesize", new=AsyncMock(return_value=b"MP3_EN_ONLY")) as mock_tts_on,
    ):
        await bot.handle_text(upd_txt_on, ctx)
    mock_tts_on.assert_awaited_once_with("Hello.", "en", voice_gender="male", rate="slow")
    assert upd_txt_on.message.reply_audio.await_count == 1

    # /speak command pronounces explicit language on demand even when auto_audio=False
    bot.state.update_prefs(505, auto_audio=False)
    upd_speak, _ = make_bot_update("/speak zh 你好世界", user_id=505)
    ctx_speak = SimpleNamespace(args=["zh", "你好世界"], bot=ctx.bot)
    with patch.object(bot.tts, "synthesize", new=AsyncMock(return_value=b"MP3_ZH_SPEAK")) as mock_speak_tts:
        await bot.cmd_speak(upd_speak, ctx_speak)
    mock_speak_tts.assert_awaited_once_with("你好世界", "zh-CN", voice_gender="male", rate="slow")
    upd_speak.message.reply_audio.assert_awaited_once()


@pytest.mark.asyncio
async def test_translator_use_ai_override_separates_ai_and_basic(tmp_path: Path):
    service = TranslatorService(make_settings(tmp_path, gemini_api_key="AIzaFakeKey123"))

    ai_payload = {
        "corrected_source": "He went home.",
        "source_grammar_note": "Sửa thì quá khứ.",
        "targets": {
            "vi": {"normal_text": "anh ấy về nhà", "text": "Anh ấy đã về nhà.", "pinyin": None, "note": "AI"}
        },
    }
    with (
        patch.object(service, "_google_translate", new=AsyncMock(return_value="anh ấy về nhà")) as mock_google,
        patch.object(service, "_translate_with_ai", new=AsyncMock(return_value=ai_payload)) as mock_ai,
        patch("src.translator._languagetool_fix_english", new=AsyncMock(return_value=("He goes home.", ["LT"]))) as mock_lt,
    ):
        res_ai = await service.translate("he go home", "en", ["vi"], "both", use_ai=True)
        res_basic = await service.translate("he go home", "en", ["vi"], "both", use_ai=False)

    assert res_ai.used_ai is True
    assert res_ai.translations[0].grammar_text == "Anh ấy đã về nhà."
    assert res_basic.used_ai is False
    assert res_basic.corrected_source == "He goes home."
    assert mock_ai.await_count == 1
    assert mock_lt.await_count == 1
    assert mock_google.await_count >= 2


@pytest.mark.asyncio
async def test_bot_miniapp_menu_button_cmd_app_engine_switch_and_webapp_data(tmp_path: Path):
    settings = Settings(
        telegram_bot_token="123456:TEST_TOKEN",
        translation_provider="gemini",
        gemini_api_key="AIzaFakeKey123",
        gemini_model="gemini-3.1-flash-lite-preview",
        openai_api_key="",
        openai_base_url="https://api.openai.com/v1",
        openai_model="gpt-4o-mini",
        default_target_lang="auto",
        default_mode="both",
        default_auto_audio=False,
        data_dir=tmp_path / "data",
        telegram_webapp_url="https://milo-dich-thuat-bot.onrender.com",
    )
    bot = MiloTranslatorBot(settings)
    fake_bot_api = SimpleNamespace(
        id=999,
        username="milo_bot",
        set_my_commands=AsyncMock(),
        set_chat_menu_button=AsyncMock(),
    )
    fake_app = SimpleNamespace(bot=fake_bot_api)
    await bot.register_commands(fake_app)  # type: ignore[arg-type]
    fake_bot_api.set_my_commands.assert_awaited_once()
    fake_bot_api.set_chat_menu_button.assert_awaited_once()
    menu_btn = fake_bot_api.set_chat_menu_button.call_args.kwargs["menu_button"]
    assert menu_btn.web_app.url == "https://milo-dich-thuat-bot.onrender.com"

    ctx = SimpleNamespace(args=[], bot=fake_bot_api)

    # /app replies with inline WebApp button when HTTPS URL is configured
    upd_app, _ = make_bot_update("/app", user_id=808)
    await bot.cmd_app(upd_app, ctx)
    upd_app.message.reply_text.assert_awaited_once()
    app_markup = upd_app.message.reply_text.call_args.kwargs["reply_markup"]
    assert app_markup.inline_keyboard[0][0].web_app.url == "https://milo-dich-thuat-bot.onrender.com"

    # /engine basic switches user to Milo Basic and sends use_ai=False on translation
    upd_eng, _ = make_bot_update("/engine basic", user_id=808)
    await bot.cmd_engine(upd_eng, SimpleNamespace(args=["basic"], bot=fake_bot_api))
    assert bot.state.get_prefs(808).bot_engine == "basic"

    basic_res = TranslationResult(
        source_lang="en",
        original_text="hello",
        translations=[TargetTranslation(target_lang="vi", normal_text="xin chào", grammar_text="Xin chào.")],
        used_ai=False,
    )
    upd_txt, _ = make_bot_update("hello", user_id=808)
    with patch.object(bot.translator, "translate", new=AsyncMock(return_value=basic_res)) as mock_tr:
        await bot.handle_text(upd_txt, ctx)
        mock_tr.assert_awaited_once_with("hello", "en", ["vi"], "both", use_ai=False)

    # Callback set_engine:ai switches back to Milo AI
    upd_cb_ai, _ = make_bot_update(callback_data="set_engine:ai", user_id=808)
    await bot.handle_callback(upd_cb_ai, ctx)
    assert bot.state.get_prefs(808).bot_engine == "ai"

    # WebAppData handler processes Mini App payload
    upd_wad, _ = make_bot_update("", user_id=808)
    upd_wad.message.web_app_data = SimpleNamespace(data='{"action": "translate", "text": "hello", "mode": "normal"}')
    with patch.object(bot.translator, "translate", new=AsyncMock(return_value=basic_res)) as mock_tr_wad:
        await bot.handle_web_app_data(upd_wad, ctx)
        mock_tr_wad.assert_awaited_once_with("hello", "en", ["vi"], "normal")
