"""
Обработчики Telegram-команд.

Команды:
  /start    — приветствие
  /help     — справка
  /add      — диалог создания подписки (5 шагов)
  /list     — список своих подписок
  /delete N — удалить подписку №N
  /stopall  — удалить все подписки
  /cancel   — выйти из диалога /add
"""

import logging
from typing import Optional

from telegram import Update, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.ext import ContextTypes, ConversationHandler

from config import REGIONS
from db import Database

logger = logging.getLogger(__name__)

# ── Состояния диалога ConversationHandler ────────────────────────────────────
(
    ADD_CATEGORY,   # шаг 1: ключевые слова поиска
    ADD_PRICE_MIN,  # шаг 2: минимальная цена (или «без ограничения»)
    ADD_PRICE_MAX,  # шаг 3: максимальная цена
    ADD_REGION,     # шаг 4: регион
    ADD_CONFIRM,    # шаг 5: подтверждение
) = range(5)

# временные ключи в user_data
_K_QUERY     = "_add_query"
_K_PRICE_MIN = "_add_pmin"
_K_PRICE_MAX = "_add_pmax"
_K_REGION    = "_add_region"

SKIP_TEXT = "Без ограничения"
REGION_KEYBOARD = ReplyKeyboardMarkup(
    [[r] for r in REGIONS.keys()],
    one_time_keyboard=True,
    resize_keyboard=True,
)


# ── Вспомогательные ───────────────────────────────────────────────────────────

def _parse_price(text: str) -> Optional[int]:
    """Парсит строку с ценой в копейки BYN. Возвращает None при ошибке."""
    text = text.strip().replace(",", ".").replace(" ", "")
    # Удаляем возможные суффиксы "р", "руб", "byn" и т.п.
    for suffix in ("р.", "руб.", "руб", "р", "byn", "BYN"):
        if text.lower().endswith(suffix.lower()):
            text = text[: -len(suffix)].strip()
            break
    try:
        value = float(text)
        if value < 0:
            return None
        return round(value * 100)
    except ValueError:
        return None


def _db(context: ContextTypes.DEFAULT_TYPE) -> Database:
    return context.application.bot_data["db"]


# ── /start ────────────────────────────────────────────────────────────────────

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "👋 <b>Kufar Monitor</b>\n\n"
        "Я слежу за новыми объявлениями на Kufar.by и сразу сообщаю тебе.\n\n"
        "Команды:\n"
        "  /add — добавить подписку\n"
        "  /list — мои подписки\n"
        "  /delete &lt;номер&gt; — удалить подписку\n"
        "  /stopall — удалить все подписки\n"
        "  /help — справка"
    )
    await update.message.reply_text(text, parse_mode="HTML")


# ── /help ─────────────────────────────────────────────────────────────────────

async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "<b>Как пользоваться</b>\n\n"
        "1. Введи /add — я задам несколько вопросов:\n"
        "   • Что ищешь? (например: <i>iPhone 11</i>)\n"
        "   • Минимальная цена в рублях (или «Без ограничения»)\n"
        "   • Максимальная цена\n"
        "   • Регион\n\n"
        "2. После подтверждения я начну следить и пришлю уведомление, "
        "как только появится подходящее объявление.\n\n"
        "3. /list — посмотреть активные подписки.\n"
        "4. /delete 2 — удалить подписку №2.\n"
        "5. /stopall — удалить все свои подписки.\n\n"
        "Цены указываются в белорусских рублях (BYN)."
    )
    await update.message.reply_text(text, parse_mode="HTML")


# ── /list ─────────────────────────────────────────────────────────────────────

async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    subs = _db(context).get_subscriptions_for_chat(update.effective_chat.id)
    if not subs:
        await update.message.reply_text(
            "У тебя нет активных подписок. Добавь через /add"
        )
        return
    lines = ["<b>Твои подписки:</b>\n"]
    for sub in subs:
        lines.append(f"<b>#{sub.id}</b>  {sub.describe()}")
    lines.append("\nУдалить: /delete &lt;номер&gt;")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


# ── /delete ───────────────────────────────────────────────────────────────────

async def cmd_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = context.args
    if not args or not args[0].isdigit():
        await update.message.reply_text(
            "Укажи номер подписки: /delete 3\n"
            "Список подписок: /list"
        )
        return
    sub_id = int(args[0])
    removed = _db(context).delete_subscription(sub_id, update.effective_chat.id)
    if removed:
        await update.message.reply_text(f"✅ Подписка #{sub_id} удалена.")
    else:
        await update.message.reply_text(
            f"❌ Подписка #{sub_id} не найдена или не принадлежит тебе."
        )


# ── /stopall ──────────────────────────────────────────────────────────────────

async def cmd_stop_all(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    count = _db(context).delete_all_for_chat(update.effective_chat.id)
    if count:
        await update.message.reply_text(f"✅ Удалено {count} подписок.")
    else:
        await update.message.reply_text("У тебя не было активных подписок.")


# ── Диалог /add ───────────────────────────────────────────────────────────────

async def conv_add_subscription(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Точка входа: /add"""
    # Очищаем предыдущие временные данные
    for key in (_K_QUERY, _K_PRICE_MIN, _K_PRICE_MAX, _K_REGION):
        context.user_data.pop(key, None)

    await update.message.reply_text(
        "🔍 <b>Шаг 1 из 4.</b> Что ищем?\n\n"
        "Введи ключевые слова поиска, например:\n"
        "<i>iPhone 11</i>  или  <i>велосипед горный</i>\n\n"
        "/cancel — отмена",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardRemove(),
    )
    return ADD_CATEGORY


async def step_category(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.message.text.strip()
    if len(query) < 2:
        await update.message.reply_text("Запрос слишком короткий, введи ещё раз.")
        return ADD_CATEGORY
    context.user_data[_K_QUERY] = query

    await update.message.reply_text(
        f"💰 <b>Шаг 2 из 4.</b> Минимальная цена (BYN)?\n\n"
        f"Введи число, например <i>50</i>, или отправь «{SKIP_TEXT}».",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup(
            [[SKIP_TEXT]], one_time_keyboard=True, resize_keyboard=True
        ),
    )
    return ADD_PRICE_MIN


async def step_price_min(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    if text == SKIP_TEXT:
        context.user_data[_K_PRICE_MIN] = None
    else:
        val = _parse_price(text)
        if val is None:
            await update.message.reply_text(
                f'Не понял цену. Введи число (например "50") или «{SKIP_TEXT}».'
            )
            return ADD_PRICE_MIN
        context.user_data[_K_PRICE_MIN] = val

    await update.message.reply_text(
        f"💰 <b>Шаг 3 из 4.</b> Максимальная цена (BYN)?\n\n"
        f"Введи число или «{SKIP_TEXT}».",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup(
            [[SKIP_TEXT]], one_time_keyboard=True, resize_keyboard=True
        ),
    )
    return ADD_PRICE_MAX


async def step_price_max(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    if text == SKIP_TEXT:
        context.user_data[_K_PRICE_MAX] = None
    else:
        val = _parse_price(text)
        if val is None:
            await update.message.reply_text(
                f'Введи число или «{SKIP_TEXT}».'
            )
            return ADD_PRICE_MAX
        price_min = context.user_data.get(_K_PRICE_MIN)
        if price_min is not None and val < price_min:
            await update.message.reply_text(
                "Максимальная цена меньше минимальной — введи снова."
            )
            return ADD_PRICE_MAX
        context.user_data[_K_PRICE_MAX] = val

    await update.message.reply_text(
        "🗺 <b>Шаг 4 из 4.</b> Выбери регион:",
        parse_mode="HTML",
        reply_markup=REGION_KEYBOARD,
    )
    return ADD_REGION


async def step_region(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    if text not in REGIONS:
        await update.message.reply_text(
            "Выбери регион из списка ниже.",
            reply_markup=REGION_KEYBOARD,
        )
        return ADD_REGION
    context.user_data[_K_REGION] = REGIONS[text]

    # Формируем итоговую карточку для подтверждения
    query     = context.user_data[_K_QUERY]
    price_min = context.user_data.get(_K_PRICE_MIN)
    price_max = context.user_data.get(_K_PRICE_MAX)
    region_id = context.user_data[_K_REGION]
    region_name = text

    price_line = "Любая"
    if price_min is not None and price_max is not None:
        price_line = f"от {price_min/100:.0f} до {price_max/100:.0f} р."
    elif price_min is not None:
        price_line = f"от {price_min/100:.0f} р."
    elif price_max is not None:
        price_line = f"до {price_max/100:.0f} р."

    summary = (
        f"📋 <b>Проверь подписку:</b>\n\n"
        f"🔍 Запрос: <b>{query}</b>\n"
        f"💰 Цена: <b>{price_line}</b>\n"
        f"🗺 Регион: <b>{region_name}</b>\n\n"
        f"Подтвердить? (Да / Нет)"
    )
    await update.message.reply_text(
        summary,
        parse_mode="HTML",
        reply_markup=ReplyKeyboardMarkup(
            [["Да", "Нет"]], one_time_keyboard=True, resize_keyboard=True
        ),
    )
    return ADD_CONFIRM


async def step_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip().lower()
    if text not in ("да", "yes", "д", "y"):
        await update.message.reply_text(
            "Отменено. Введи /add чтобы начать заново.",
            reply_markup=ReplyKeyboardRemove(),
        )
        return ConversationHandler.END

    db = _db(context)
    sub_id = db.add_subscription(
        chat_id=update.effective_chat.id,
        query=context.user_data[_K_QUERY],
        price_min=context.user_data.get(_K_PRICE_MIN),
        price_max=context.user_data.get(_K_PRICE_MAX),
        region_id=context.user_data[_K_REGION],
    )
    await update.message.reply_text(
        f"✅ Подписка <b>#{sub_id}</b> создана!\n"
        "Я пришлю уведомление, как только появится новое объявление.",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardRemove(),
    )
    return ConversationHandler.END


# ── Привязка состояний к функциям (используется в bot.py) ────────────────────
# ConversationHandler в bot.py ожидает callable в states, но мы передаём
# int-константы. Вместо этого передаём сами функции напрямую:
# states = {
#     ADD_CATEGORY: [MessageHandler(..., step_category)],
#     ...
# }
# Переопределяем константы как callable-объекты, совместимые с ConversationHandler.
# Проще: bot.py использует свою карту states явно.
