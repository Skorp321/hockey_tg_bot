import asyncio
import logging

from hypercorn.asyncio import serve
from hypercorn.config import Config as HyperConfig
from telegram.error import InvalidToken

from app import create_app
from app.bot.handlers import check_payment_reminders, ensure_polling, start_bot, stop_bot
from app.database import init_models

logger = logging.getLogger(__name__)


async def run_telegram(app):
    """Подключаем Telegram независимо от запуска веб-сервера."""
    while True:
        try:
            bot_app = await start_bot()
            break
        except InvalidToken:
            logger.error("Telegram отклонил токен бота")
            return
        except Exception as error:
            logger.warning("Подключение к Telegram: %s. Повтор через 5 секунд", type(error).__name__)
            await asyncio.sleep(5)

    app.state.bot_app = bot_app
    app.state.bot = bot_app.bot
    try:
        while True:
            try:
                await ensure_polling(bot_app)
            except Exception as error:
                logger.warning("Ошибка восстановления опроса Telegram: %s", type(error).__name__)
            try:
                await check_payment_reminders(bot_app.bot)
            except Exception:
                logger.exception("Ошибка проверки напоминаний об оплате")
            await asyncio.sleep(30)
    finally:
        await stop_bot(bot_app)


async def main():
    app = create_app()
    await init_models()
    config = HyperConfig()
    config.bind = ["0.0.0.0:5000"]
    telegram_task = asyncio.create_task(run_telegram(app))
    try:
        await serve(app, config)
    finally:
        telegram_task.cancel()
        await asyncio.gather(telegram_task, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
