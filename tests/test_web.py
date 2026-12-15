"""Tests for the TeleWeb HTTP server, API endpoints, and audio caching."""

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp.test_utils import TestClient, TestServer

from src.config import Settings
from src.translator import TargetTranslation, TranslationResult
from src.web import TeleWebApp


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
        default_auto_audio=True,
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

        resp_health = await client.get("/api/health")
        assert resp_health.status == 200
        assert (await resp_health.json())["ok"] is True

        resp_status = await client.get("/api/status?session_id=abc123")
        assert resp_status.status == 200
        status_data = await resp_status.json()
        assert status_data["prefs"]["target_lang"] == "auto"
        assert status_data["prefs"]["mode"] == "both"
        assert status_data["prefs"]["auto_audio"] is True

        resp_prefs = await client.post(
            "/api/prefs",
            json={
                "session_id": "abc123",
                "target_lang": "zh-CN",
                "mode": "grammar",
                "auto_audio": False,
                "show_notes": False,
            },
        )
        assert resp_prefs.status == 200
        updated = await resp_prefs.json()
        assert updated["prefs"] == {
            "target_lang": "zh-CN",
            "mode": "grammar",
            "auto_audio": False,
            "show_notes": False,
        }

        resp_bad = await client.post("/api/prefs", json={"target_lang": "invalid"})
        assert resp_bad.status == 400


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

        # Command /lang vi
        r_lang = await client.post("/api/chat", json={"message": "/lang vi", "session_id": "u1"})
        assert r_lang.status == 200
        d_lang = await r_lang.json()
        assert d_lang["prefs"]["target_lang"] == "vi"

        # Empty message rejected
        r_empty = await client.post("/api/chat", json={"message": "   ", "session_id": "u1"})
        assert r_empty.status == 400

        # Translation + auto_audio_urls + cached /api/audio/{token}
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
            assert d_chat["auto_audio_urls"] == [audio_url]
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

    settings = Settings.from_env()
    assert settings.web_host == "0.0.0.0"
    assert settings.web_port == 10000
    assert settings.data_dir == tmp_path / "cloud_data"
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
