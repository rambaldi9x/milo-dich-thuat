"""Entry point for Milo Dịch Thuật (TeleWeb Chatbot & Telegram Bot)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
import webbrowser
from contextlib import suppress

from aiohttp import web

from src.bot import MiloTranslatorBot
from src.config import Settings
from src.state import UserStateStore
from src.translator import TranslatorService
from src.tts import TTSService
from src.web import TeleWebApp

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("milo-dich-thuat")


def _has_real_telegram_token(settings: Settings) -> bool:
    return settings.has_real_telegram_token()


async def _run_async(
    settings: Settings,
    *,
    mode: str,
    host: str,
    port: int,
    open_browser: bool,
) -> None:
    has_token = settings.has_real_telegram_token()
    if mode == "bot" and not has_token:
        logger.error(
            "Thiếu TELEGRAM_BOT_TOKEN trong file .env hoặc biến môi trường Cloud. "
            "Hãy điền token từ @BotFather."
        )
        raise SystemExit(1)

    is_cloud_env = bool(os.getenv("PORT"))
    run_web = (mode in {"auto", "web", "all"}) or (mode == "bot" and is_cloud_env)
    run_bot = (mode in {"bot", "all"}) or (mode == "auto" and has_token)

    if mode in {"auto", "all"} and not has_token:
        logger.info(
            "Chưa cấu hình TELEGRAM_BOT_TOKEN -> khởi chạy chế độ TeleWeb độc lập."
        )

    state = UserStateStore(settings)
    translator = TranslatorService(settings)
    tts = TTSService()

    use_webhook = run_bot and run_web and settings.should_use_webhook()
    bot_transport_mode = "webhook" if use_webhook else ("polling" if run_bot else "disabled")

    runner: web.AppRunner | None = None
    tg_app = None
    bot: MiloTranslatorBot | None = None

    try:
        if run_bot:
            bot = MiloTranslatorBot(settings)
            bot.state = state
            bot.translator = translator
            bot.tts = tts
            tg_app = bot.build_application()

        if run_web:
            teleweb = TeleWebApp(
                settings,
                state=state,
                translator=translator,
                tts=tts,
                bot_transport_mode=bot_transport_mode,
            )
            aio_app = teleweb.build_aiohttp_app()
            if tg_app is not None:
                teleweb.attach_telegram_app(tg_app)
            if use_webhook and tg_app is not None:
                teleweb.attach_telegram_webhook(
                    aio_app,
                    tg_app,
                    path=settings.telegram_webhook_path,
                    secret_token=settings.effective_webhook_secret(),
                )
            runner = web.AppRunner(aio_app)
            await runner.setup()
            site = web.TCPSite(runner, host=host, port=port)
            await site.start()
            url = f"http://{host}:{port}"
            logger.info("Milo Dịch Thuật HTTP/TeleWeb đang lắng nghe tại: %s", url)
            if open_browser and not is_cloud_env and host != "0.0.0.0":
                webbrowser.open(url)

        if run_bot and tg_app is not None and bot is not None:
            await tg_app.initialize()
            await tg_app.start()
            await bot.register_commands(tg_app)
            if use_webhook:
                full_webhook_url = settings.full_webhook_url()
                secret = settings.effective_webhook_secret()
                await tg_app.bot.set_webhook(
                    url=full_webhook_url,
                    secret_token=secret or None,
                    drop_pending_updates=True,
                )
                logger.info("Telegram Bot đã kết nối Webhook tại: %s", full_webhook_url)
            else:
                await tg_app.bot.delete_webhook(drop_pending_updates=True)
                if tg_app.updater is not None:
                    await tg_app.updater.start_polling(drop_pending_updates=True)
                logger.info("Telegram Bot Milo Dịch Thuật đã kết nối (Polling) và đang lắng nghe tin nhắn!")

        logger.info(
            "Bộ máy ngữ pháp: %s | Bot mode: %s (Nhấn Ctrl+C để dừng)",
            settings.translation_provider if settings.has_ai_provider() else "free-fallback",
            bot_transport_mode,
        )

        # Keep running until interrupted
        stop_event = asyncio.Event()
        await stop_event.wait()
    finally:
        if tg_app is not None:
            with suppress(Exception):
                if tg_app.updater is not None and tg_app.updater.running:
                    await tg_app.updater.stop()
                await tg_app.stop()
                await tg_app.shutdown()
        if runner is not None:
            with suppress(Exception):
                await runner.cleanup()
        with suppress(Exception):
            await translator.aclose()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Milo Dịch Thuật — TeleWeb Chatbot & Telegram Bot")
    parser.add_argument(
        "--mode",
        choices=["auto", "web", "bot", "all"],
        default="auto",
        help="Chế độ chạy: auto (TeleWeb + Telegram nếu có token), web (chỉ TeleWeb), bot (chỉ Telegram).",
    )
    parser.add_argument("--host", default=None, help="Host máy chủ TeleWeb (mặc định từ .env hoặc 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Cổng máy chủ TeleWeb (mặc định từ .env hoặc 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Không tự động mở trình duyệt khi khởi động TeleWeb")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    settings = Settings.from_env()
    host = args.host or settings.web_host
    port = args.port or settings.web_port

    try:
        asyncio.run(
            _run_async(
                settings,
                mode=args.mode,
                host=host,
                port=port,
                open_browser=not args.no_browser,
            )
        )
    except KeyboardInterrupt:
        logger.info("Đã dừng Milo Dịch Thuật.")


if __name__ == "__main__":
    main()
