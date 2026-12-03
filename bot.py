"""
Kufar Monitor Bot
Требования: python-telegram-bot==20.7, apscheduler==3.10.4, aiohttp==3.9.3
"""

import asyncio
import logging
from telegram.ext import Application, CommandHandler, MessageHandler, ConversationHandler, filters
from config import BOT_TOKEN, CHECK_INTERVAL_SECONDS
from db import Database
from monitor import KufarMonitor
from handlers import (
    cmd_start, cmd_help, cmd_list, cmd_delete, cmd_stop_all,
    conv_add_subscription,
    step_category, step_price_min, step_price_max, step_region, step_confirm,
    ADD_CATEGORY, ADD_PRICE_MIN, ADD_PRICE_MAX, ADD_REGION, ADD_CONFIRM,
)

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


async def post_init(application: Application) -> None:
    db: Database = application.bot_data["db"]
    monitor: KufarMonitor = application.bot_data["monitor"]
    monitor.start(application, db, CHECK_INTERVAL_SECONDS)
    logger.info("Мониторинг Kufar запущен, интервал %d сек.", CHECK_INTERVAL_SECONDS)


async def post_shutdown(application: Application) -> None:
    monitor: KufarMonitor = application.bot_data["monitor"]
    monitor.stop()
    db: Database = application.bot_data["db"]
    db.close()


async def cancel(update, context):
    from telegram import ReplyKeyboardRemove
    await update.message.reply_text("Отменено.", reply_markup=ReplyKeyboardRemove())
    return ConversationHandler.END


def main() -> None:
    db = Database("kufar_bot.db")
    monitor = KufarMonitor()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.bot_data["db"] = db
    app.bot_data["monitor"] = monitor

    text_only = filters.TEXT & ~filters.COMMAND

    conv = ConversationHandler(
        entry_points=[CommandHandler("add", conv_add_subscription)],
        states={
            ADD_CATEGORY:  [MessageHandler(text_only, step_category)],
            ADD_PRICE_MIN: [MessageHandler(text_only, step_price_min)],
            ADD_PRICE_MAX: [MessageHandler(text_only, step_price_max)],
            ADD_REGION:    [MessageHandler(text_only, step_region)],
            ADD_CONFIRM:   [MessageHandler(text_only, step_confirm)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
    )

    app.add_handler(conv)
    app.add_handler(CommandHandler("start",   cmd_start))
    app.add_handler(CommandHandler("help",    cmd_help))
    app.add_handler(CommandHandler("list",    cmd_list))
    app.add_handler(CommandHandler("delete",  cmd_delete))
    app.add_handler(CommandHandler("stopall", cmd_stop_all))

    logger.info("Бот запущен.")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
