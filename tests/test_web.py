"""Tests for the TeleWeb HTTP server, API endpoints, and audio caching."""

from pathlib import Path
import hashlib
import hmac
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

import pytest
from aiohttp.test_utils import TestClient, TestServer

from src.config import Settings
from src.telegram_webapp import verify_telegram_init_data
from src.translator import TargetTranslation, TranslationResult
from src.web import TeleWebApp


def build_signed_init_data(
    bot_token: str,
    user_payload: dict,
    *,
    auth_date: int | None = None,
) -> str:
    ts = int(time.time()) if auth_date is None else int(auth_date)
    pairs = [
        ("auth_date", str(ts)),
        ("query_id", "AAHdF6IQAAAAAN0XohDhrOrc"),
        ("user", json.dumps(user_payload, separators=(",", ":"), ensure_ascii=False)),
    ]
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs))
    secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    signature = hmac.new(secret, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    return urlencode(pairs + [("hash", signature)])


def make_web_settings(tmp_path: Path) -> Settings:
    return Settings(
        telegram_bot_token="",
        translation_provider="gemini",
        gemini_api_key="",
        gemini_model="gemini-2.5-flash",
        openai_api_key="",
        openai_base_url="https://api.openai.com/v1",
        openai_model="gpt-4o-mini",
        default_target_lang="auto",
        default_mode="both",
        default_auto_audio=False,
        data_dir=tmp_path / "data",
        web_host="127.0.0.1",
        web_port=8765,
    )


@pytest.mark.asyncio
async def test_teleweb_index_health_and_prefs(tmp_path: Path):
    teleweb = TeleWebApp(make_web_settings(tmp_path))
    app = teleweb.build_aiohttp_app()

    async with TestClient(TestServer(app)) as client:
        resp_index = await client.get("/")
        assert resp_index.status == 200
        html_body = await resp_index.text()
        assert "Milo Dịch Thuật" in html_body
        assert "TeleWeb" in html_body
        assert "targetLangPills" in html_body
        assert "audioAutoLangBtn" in html_body
        assert "telegram-web-app.js" in html_body
        assert "botChatList" in html_body
        assert "headerEngineSwitch" in html_body

        resp_health = await client.get("/api/health")
        assert resp_health.status == 200
        assert (await resp_health.json())["ok"] is True

        resp_status = await client.get("/api/status?session_id=abc123")
        assert resp_status.status == 200
        status_data = await resp_status.json()
        assert status_data["prefs"]["target_lang"] == "auto"
        assert status_data["prefs"]["target_langs"] == ["vi", "en", "zh-CN"]
        assert status_data["prefs"]["mode"] == "both"
        assert status_data["prefs"]["auto_audio"] is False
        assert status_data["prefs"]["audio_lang_mode"] == "auto"
        assert status_data["prefs"]["audio_langs"] == ["vi", "en", "zh-CN"]
        assert status_data["prefs"]["audio_voice"] == "female"
        assert status_data["prefs"]["audio_rate"] == "normal"
        assert status_data["prefs"]["bot_engine"] == "ai"

        resp_prefs = await client.post(
            "/api/prefs",
            json={
                "session_id": "abc123",
                "target_langs": ["vi", "en"],
                "mode": "grammar",
                "auto_audio": True,
                "show_notes": False,
                "audio_langs": ["en", "zh"],
                "audio_voice": "male",
                "audio_rate": "slow",
            },
        )
        assert resp_prefs.status == 200
        updated = await resp_prefs.json()
        assert updated["prefs"] == {
            "target_lang": "custom",
            "target_langs": ["vi", "en"],
            "mode": "grammar",
            "auto_audio": True,
            "show_notes": False,
            "audio_lang_mode": "custom",
            "audio_langs": ["en", "zh-CN"],
            "audio_voice": "male",
            "audio_rate": "slow",
            "bot_engine": "ai",
        }

        resp_engine = await client.post("/api/prefs", json={"session_id": "abc123", "bot_engine": "basic"})
        assert resp_engine.status == 200
        assert (await resp_engine.json())["prefs"]["bot_engine"] == "basic"

        resp_bad_engine = await client.post("/api/prefs", json={"bot_engine": "turbo"})
        assert resp_bad_engine.status == 400

        resp_bad = await client.post("/api/prefs", json={"target_lang": "invalid"})
        assert resp_bad.status == 400
        resp_bad_targets = await client.post("/api/prefs", json={"target_langs": []})
        assert resp_bad_targets.status == 400
        resp_bad_audio = await client.post("/api/prefs", json={"audio_langs": []})
        assert resp_bad_audio.status == 400
        resp_bad_audio_mode = await client.post("/api/prefs", json={"audio_lang_mode": "invalid"})
        assert resp_bad_audio_mode.status == 400
        resp_bad_voice = await client.post("/api/prefs", json={"audio_voice": "robot"})
        assert resp_bad_voice.status == 400


@pytest.mark.asyncio
async def test_teleweb_chat_commands_translation_and_cached_audio(tmp_path: Path):
    teleweb = TeleWebApp(make_web_settings(tmp_path))
    app = teleweb.build_aiohttp_app()

    fake_result = TranslationResult(
        source_lang="en",
        original_text="he go home",
        corrected_source="He goes home.",
        source_grammar_note="Sửa thì hiện tại đơn.",
        translations=[
            TargetTranslation(
                target_lang="vi",
                normal_text="anh ấy về nhà",
                grammar_text="Anh ấy về nhà.",
                pinyin=None,
                grammar_note="Viết hoa đầu câu.",
            )
        ],
        used_ai=False,
    )

    async with TestClient(TestServer(app)) as client:
        # Command /start
        r_start = await client.post("/api/chat", json={"message": "/start", "session_id": "u1"})
        assert r_start.status == 200
        d_start = await r_start.json()
        assert d_start["type"] == "command"
        assert d_start["command"] == "start"

        # Command /lang vi,en -> flexible multi-target selection
        r_lang = await client.post("/api/chat", json={"message": "/lang vi,en", "session_id": "u1"})
        assert r_lang.status == 200
        d_lang = await r_lang.json()
        assert d_lang["prefs"]["target_lang"] == "custom"
        assert d_lang["prefs"]["target_langs"] == ["vi", "en"]

        # Empty message rejected
        r_empty = await client.post("/api/chat", json={"message": "   ", "session_id": "u1"})
        assert r_empty.status == 400

        # Translation with default auto_audio=False -> auto_audio_urls=[] while on-demand /api/audio/{token} works & caches
        with (
            patch.object(teleweb.translator, "translate", new=AsyncMock(return_value=fake_result)),
            patch.object(teleweb.tts, "synthesize", new=AsyncMock(return_value=b"ID3FAKE_MP3")) as mock_tts,
        ):
            r_chat = await client.post("/api/chat", json={"message": "he go home", "session_id": "u1"})
            assert r_chat.status == 200
            d_chat = await r_chat.json()
            assert d_chat["type"] == "translation"
            assert d_chat["corrected_source"] == "He goes home."
            assert len(d_chat["translations"]) == 1
            audio_url = d_chat["translations"][0]["audio_url"]
            assert audio_url and audio_url.startswith("/api/audio/")
            assert d_chat["auto_audio_urls"] == []
            assert d_chat["corrected_source_audio_url"].startswith("/api/audio/")

            r_audio_1 = await client.get(audio_url)
            assert r_audio_1.status == 200
            assert r_audio_1.content_type == "audio/mpeg"
            assert await r_audio_1.read() == b"ID3FAKE_MP3"

            # Second request uses LRU bytes cache without calling TTS again
            r_audio_2 = await client.get(audio_url)
            assert r_audio_2.status == 200
            assert await r_audio_2.read() == b"ID3FAKE_MP3"
            mock_tts.assert_awaited_once_with("Anh ấy về nhà.", "vi")

        r_missing_audio = await client.get("/api/audio/notfound123")
        assert r_missing_audio.status == 404

        # TeleWeb /dich, /fix, /notes commands & diff HTML + show_notes=False
        with (
            patch.object(teleweb.translator, "translate", new=AsyncMock(return_value=fake_result)) as mock_tr,
            patch.object(teleweb.tts, "synthesize", new=AsyncMock(return_value=b"ID3FAKE_MP3")),
        ):
            r_fix = await client.post("/api/chat", json={"message": "/fix he go home", "session_id": "u2"})
            assert r_fix.status == 200
            d_fix = await r_fix.json()
            assert d_fix["type"] == "translation"
            assert d_fix["mode"] == "grammar"
            assert "<s>he</s>" in d_fix["corrected_diff_html"]
            assert d_fix["translations"][0]["normal_text"] is None
            assert d_fix["translations"][0]["grammar_text"] == "Anh ấy về nhà."
            mock_tr.assert_awaited_once_with("he go home", "en", ["vi"], "grammar")

            r_notes_off = await client.post("/api/chat", json={"message": "/notes off", "session_id": "u2"})
            assert r_notes_off.status == 200
            d_notes = await r_notes_off.json()
            assert d_notes["command"] == "notes"
            assert d_notes["prefs"]["show_notes"] is False

            r_dich = await client.post("/api/chat", json={"message": "/dich zh he go home", "session_id": "u2"})
            assert r_dich.status == 200
            d_dich = await r_dich.json()
            assert d_dich["source_grammar_note"] is None
            assert d_dich["translations"][0]["grammar_note"] is None


def test_cloud_env_settings_resolution(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("PORT", "10000")
    monkeypatch.delenv("WEB_HOST", raising=False)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:CLOUD_TOKEN")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://milo-bot.onrender.com/")
    monkeypatch.setenv("TELEGRAM_MODE", "auto")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "cloud_data"))
    monkeypatch.delenv("DEFAULT_AUTO_AUDIO", raising=False)

    settings = Settings.from_env()
    assert settings.web_host == "0.0.0.0"
    assert settings.web_port == 10000
    assert settings.data_dir == tmp_path / "cloud_data"
    assert settings.default_auto_audio is False
    assert settings.default_audio_lang_mode == "auto"
    assert settings.should_use_webhook() is True
    assert settings.full_webhook_url() == "https://milo-bot.onrender.com/telegram/webhook"
    assert len(settings.effective_webhook_secret()) == 32

    monkeypatch.setenv("TELEGRAM_MODE", "polling")
    settings_polling = Settings.from_env()
    assert settings_polling.should_use_webhook() is False


@pytest.mark.asyncio
async def test_telegram_webhook_endpoint_security_and_dispatch(tmp_path: Path):
    settings = make_web_settings(tmp_path)
    teleweb = TeleWebApp(settings, bot_transport_mode="webhook")
    app = teleweb.build_aiohttp_app()

    class DummyBot:
        pass

    fake_tg_app = type("FakeTgApp", (), {"bot": DummyBot(), "process_update": AsyncMock()})()
    teleweb.attach_telegram_webhook(app, fake_tg_app, path="/telegram/webhook", secret_token="my-secret")

    async with TestClient(TestServer(app)) as client:
        r_health = await client.get("/api/health")
        assert r_health.status == 200
        assert (await r_health.json())["bot_mode"] == "webhook"

        r_forbidden = await client.post("/telegram/webhook", json={"update_id": 1})
        assert r_forbidden.status == 403

        r_bad_json = await client.post(
            "/telegram/webhook",
            data="not-json",
            headers={"X-Telegram-Bot-Api-Secret-Token": "my-secret"},
        )
        assert r_bad_json.status == 400

        with patch("src.web.Update.de_json", return_value="FAKE_UPDATE") as mock_de_json:
            r_ok = await client.post(
                "/telegram/webhook",
                json={"update_id": 42},
                headers={"X-Telegram-Bot-Api-Secret-Token": "my-secret"},
            )
            assert r_ok.status == 200
            mock_de_json.assert_called_once()
            fake_tg_app.process_update.assert_awaited_once_with("FAKE_UPDATE")


@pytest.mark.asyncio
async def test_teleweb_audio_lang_selection_speak_and_tts_variants(tmp_path: Path):
    teleweb = TeleWebApp(make_web_settings(tmp_path))
    app = teleweb.build_aiohttp_app()

    multi_result = TranslationResult(
        source_lang="vi",
        original_text="Xin chào",
        translations=[
            TargetTranslation(target_lang="en", normal_text="Hello", grammar_text="Hello."),
            TargetTranslation(target_lang="zh-CN", normal_text="你好", grammar_text="你好。"),
        ],
    )

    async with TestClient(TestServer(app)) as client:
        # /audio en male slow updates session audio prefs via chat command
        r_cmd = await client.post("/api/chat", json={"message": "/audio en male slow", "session_id": "aud1"})
        assert r_cmd.status == 200
        d_cmd = await r_cmd.json()
        assert d_cmd["type"] == "command"
        assert d_cmd["prefs"]["audio_lang_mode"] == "custom"
        assert d_cmd["prefs"]["audio_langs"] == ["en"]
        assert d_cmd["prefs"]["audio_voice"] == "male"
        assert d_cmd["prefs"]["audio_rate"] == "slow"
        assert d_cmd["prefs"]["auto_audio"] is False

        # Translation with audio_langs=['en'] and default auto_audio=False:
        # auto_audio_urls is [], EN button has audio_url, ZH button is omitted (audio_url=None)
        with patch.object(teleweb.translator, "translate", new=AsyncMock(return_value=multi_result)):
            r_tr = await client.post("/api/chat", json={"message": "Xin chào", "session_id": "aud1"})
            assert r_tr.status == 200
            d_tr = await r_tr.json()
            assert len(d_tr["translations"]) == 2
            en_url = d_tr["translations"][0]["audio_url"]
            assert en_url and "voice=male" in en_url and "rate=slow" in en_url
            assert d_tr["translations"][1]["audio_url"] is None
            assert d_tr["auto_audio_urls"] == []

        # Turning on auto_audio includes ONLY EN in auto_audio_urls
        await client.post("/api/prefs", json={"session_id": "aud1", "auto_audio": True})
        with patch.object(teleweb.translator, "translate", new=AsyncMock(return_value=multi_result)):
            r_tr_on = await client.post("/api/chat", json={"message": "Xin chào", "session_id": "aud1"})
            assert r_tr_on.status == 200
            d_tr_on = await r_tr_on.json()
            assert d_tr_on["auto_audio_urls"] == [en_url]

        # /audio auto restores audio_lang_mode='auto'
        r_auto = await client.post("/api/chat", json={"message": "/audio auto", "session_id": "aud1"})
        assert r_auto.status == 200
        assert (await r_auto.json())["prefs"]["audio_lang_mode"] == "auto"

        # /api/audio/{token}?voice=male&rate=slow forwards voice & rate and caches separately
        with patch.object(teleweb.tts, "synthesize", new=AsyncMock(return_value=b"ID3_MALE_SLOW")) as mock_tts:
            r_aud = await client.get(en_url)
            assert r_aud.status == 200
            assert await r_aud.read() == b"ID3_MALE_SLOW"
            r_aud_cached = await client.get(en_url)
            assert r_aud_cached.status == 200
            mock_tts.assert_awaited_once_with("Hello.", "en", voice_gender="male", rate="slow")

        # /speak zh command returns speak bubble payload
        r_spk = await client.post("/api/chat", json={"message": "/speak zh 你好世界", "session_id": "aud1"})
        assert r_spk.status == 200
        d_spk = await r_spk.json()
        assert d_spk["type"] == "speak"
        assert d_spk["lang"] == "zh-CN"
        assert d_spk["text"] == "你好世界"
        assert "voice=male" in d_spk["audio_url"]

        # /api/tts with explicit voice & rate
        with patch.object(teleweb.tts, "synthesize", new=AsyncMock(return_value=b"ID3_DIRECT")) as mock_direct:
            r_direct = await client.post(
                "/api/tts",
                json={"text": "Good morning", "lang": "en", "voice": "male", "rate": "fast"},
            )
            assert r_direct.status == 200
            assert await r_direct.read() == b"ID3_DIRECT"
            mock_direct.assert_awaited_once_with("Good morning", "en", voice_gender="male", rate="fast")


def test_verify_telegram_init_data_validation():
    bot_token = "123456:MINIAPP_TEST_TOKEN"
    init_data = build_signed_init_data(
        bot_token,
        {"id": 987654, "first_name": "Milo", "username": "milo_user"},
    )
    user = verify_telegram_init_data(init_data, bot_token)
    assert user is not None
    assert user.id == 987654
    assert user.username == "milo_user"
    assert user.display_name == "Milo"

    # Tampered signature fails
    assert verify_telegram_init_data(init_data + "tamper", bot_token) is None
    # Wrong bot token fails
    assert verify_telegram_init_data(init_data, "999999:OTHER_TOKEN") is None
    # Expired auth_date fails
    expired_data = build_signed_init_data(
        bot_token,
        {"id": 987654, "first_name": "Milo"},
        auth_date=int(time.time()) - 86400 * 10,
    )
    assert verify_telegram_init_data(expired_data, bot_token, max_age_seconds=86400) is None


@pytest.mark.asyncio
async def test_miniapp_auth_sync_bot_engine_switch_and_send_to_chat(tmp_path: Path):
    bot_token = "123456:MINIAPP_TEST_TOKEN"
    settings = Settings(
        telegram_bot_token=bot_token,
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
    teleweb = TeleWebApp(settings)
    fake_bot = SimpleNamespace(send_message=AsyncMock())
    teleweb.attach_telegram_app(SimpleNamespace(bot=fake_bot))  # type: ignore[arg-type]
    app = teleweb.build_aiohttp_app()

    init_data = build_signed_init_data(
        bot_token,
        {"id": 778899, "first_name": "An", "username": "an_tester"},
    )

    fake_basic_res = TranslationResult(
        source_lang="en",
        original_text="hello",
        translations=[TargetTranslation(target_lang="vi", normal_text="xin chào", grammar_text="Xin chào.")],
        used_ai=False,
    )

    async with TestClient(TestServer(app)) as client:
        # Mini App status binds session to Telegram user ID 778899
        r_status = await client.get("/api/status", headers={"X-Telegram-Init-Data": init_data})
        assert r_status.status == 200
        d_status = await r_status.json()
        assert d_status["telegram_user"]["id"] == 778899
        assert d_status["web_app_url"] == "https://milo-dich-thuat-bot.onrender.com"
        assert d_status["bot_engines"]["basic"]

        # Switch engine via Mini App prefs -> reflected directly in Telegram user state
        r_prefs = await client.post(
            "/api/prefs",
            headers={"X-Telegram-Init-Data": init_data},
            json={"bot_engine": "basic"},
        )
        assert r_prefs.status == 200
        assert teleweb.state.get_prefs(778899).bot_engine == "basic"

        # Chat in Basic engine mode passes use_ai=False
        with patch.object(teleweb.translator, "translate", new=AsyncMock(return_value=fake_basic_res)) as mock_tr:
            r_chat = await client.post(
                "/api/chat",
                headers={"X-Telegram-Init-Data": init_data},
                json={"message": "hello"},
            )
            assert r_chat.status == 200
            d_chat = await r_chat.json()
            assert d_chat["bot_engine"] == "basic"
            mock_tr.assert_awaited_once_with("hello", "en", ["vi"], "both", use_ai=False)

        # /engine ai command switches back to AI
        r_eng_cmd = await client.post(
            "/api/chat",
            headers={"X-Telegram-Init-Data": init_data},
            json={"message": "/engine ai"},
        )
        assert r_eng_cmd.status == 200
        assert (await r_eng_cmd.json())["prefs"]["bot_engine"] == "ai"

        # Mini App send-to-chat requires valid initData
        r_unauth = await client.post("/api/miniapp/send-to-chat", json={"text": "hello"})
        assert r_unauth.status == 401

        r_send = await client.post(
            "/api/miniapp/send-to-chat",
            headers={"X-Telegram-Init-Data": init_data},
            json={
                "original_text": "hello",
                "source_lang": "en",
                "translations": [{"target_lang": "vi", "grammar_text": "Xin chào."}],
            },
        )
        assert r_send.status == 200
        fake_bot.send_message.assert_awaited_once()
        assert fake_bot.send_message.call_args.kwargs["chat_id"] == 778899
        assert "Xin chào." in fake_bot.send_message.call_args.kwargs["text"]
