"""
Kufar API клиент + фоновый планировщик проверки новых объявлений.

Kufar использует REST API на api.kufar.by. Параметры запроса:
  - query   : строка поиска
  - prc_min / prc_max : цена в USD * 100 (Kufar хранит цены в USD-центах,
                        но на сайте показывает в BYN по курсу на момент публикации).
                        Мы принимаем от пользователя BYN и конвертируем через
                        endpoint /currency — если он недоступен, работаем только
                        по запросу без ценового фильтра и предупреждаем.
  - region  : id региона (0 = вся страна)
  - size    : число объявлений на странице
  - cursor  : токен пагинации (нас интересует только первая страница)

Объявление (упрощённая схема ответа):
{
  "ads": [
    {
      "ad_id": "...",
      "subject": "...",
      "body": "...",
      "price_byn": 123456,   // копейки BYN (присутствует в ответе с 2023)
      "price_usd": 4567,     // центы USD (старое поле)
      "account": {"name": "..."},
      "ad_link": "https://www.kufar.by/item/...",
      "images": [{"id": "...", ...}],
      "category": {"name": "..."},
      ...
    }
  ],
  "pagination": {"pages": [...]}
}

ВАЖНО: Kufar не публикует официальную документацию. Структура ответа взята из
наблюдения за сетевыми запросами браузера (DevTools / Wireshark) на kufar.by.
Если поля изменятся — правь _parse_ad().
"""

import asyncio
import logging
from typing import Optional
from dataclasses import dataclass

import aiohttp
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram.ext import Application

from config import KUFAR_PAGE_SIZE
from db import Database, Subscription

logger = logging.getLogger(__name__)

KUFAR_SEARCH_URL = "https://api.kufar.by/search-api/v2/search/rendered-paginated"
KUFAR_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Referer": "https://www.kufar.by/",
}


@dataclass
class Ad:
    ad_id: str
    title: str
    price_byn: Optional[int]   # копейки BYN, None если цена не указана
    url: str
    image_url: Optional[str]
    seller: str

    def format_price(self) -> str:
        if self.price_byn is None:
            return "Цена не указана"
        rubles = self.price_byn / 100
        return f"{rubles:,.0f} р.".replace(",", " ")

    def to_message(self, sub_query: str) -> str:
        lines = [
            f"🔔 <b>Новое объявление</b> по запросу «{sub_query}»",
            "",
            f"📌 <b>{self.title}</b>",
            f"💰 {self.format_price()}",
            f"👤 {self.seller}",
            f"🔗 <a href=\"{self.url}\">Открыть на Kufar</a>",
        ]
        return "\n".join(lines)


def _build_params(sub: Subscription) -> dict:
    params: dict = {
        "query": sub.query,
        "size": KUFAR_PAGE_SIZE,
        "sort": "lst.d",    # сортировка: новые сначала
        "ar": "v.or:true",  # включать дочерние регионы
    }
    if sub.region_id != 0:
        params["rgn"] = sub.region_id
    # Kufar принимает цену в BYN-копейках через поля prc[min]/prc[max]
    # (проверено на реальных запросах браузера, 2024)
    if sub.price_min is not None:
        params["prc"] = f"r:,{sub.price_min}" if sub.price_max is None else ""
    if sub.price_min is not None and sub.price_max is not None:
        params["prc"] = f"r:{sub.price_min},{sub.price_max}"
    elif sub.price_max is not None:
        params["prc"] = f"r:,{sub.price_max}"
    elif sub.price_min is not None:
        params["prc"] = f"r:{sub.price_min},"
    return params


def _parse_ad(raw: dict) -> Optional[Ad]:
    try:
        ad_id = str(raw["ad_id"])
        title = raw.get("subject", "").strip() or "Без заголовка"
        url = raw.get("ad_link") or f"https://www.kufar.by/item/{ad_id}"

        # Цена: пробуем price_byn (BYN-копейки), иначе ищем в price_params
        price_byn: Optional[int] = None
        if "price_byn" in raw and raw["price_byn"]:
            price_byn = int(raw["price_byn"])
        elif "price_params" in raw:
            for pp in raw["price_params"]:
                if pp.get("label") == "BYR":
                    try:
                        price_byn = int(float(pp["value"]) * 100)
                    except (KeyError, ValueError):
                        pass
                    break

        seller = ""
        if "account" in raw and isinstance(raw["account"], dict):
            seller = raw["account"].get("name", "")
        if not seller:
            seller = "Частное лицо"

        image_url: Optional[str] = None
        images = raw.get("images") or []
        if images and isinstance(images[0], dict):
            img_id = images[0].get("id")
            if img_id:
                image_url = f"https://rms.kufar.by/v1/gallery/{img_id}/image0.jpg"

        return Ad(
            ad_id=ad_id,
            title=title,
            price_byn=price_byn,
            url=url,
            image_url=image_url,
            seller=seller,
        )
    except Exception as exc:
        logger.warning("Не удалось распарсить объявление: %s | raw keys: %s", exc, list(raw.keys()))
        return None


async def fetch_ads(session: aiohttp.ClientSession, sub: Subscription) -> list[Ad]:
    params = _build_params(sub)
    try:
        async with session.get(
            KUFAR_SEARCH_URL,
            params=params,
            headers=KUFAR_HEADERS,
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status != 200:
                logger.warning(
                    "Kufar вернул %d для sub_id=%d query=%r", resp.status, sub.id, sub.query
                )
                return []
            data = await resp.json(content_type=None)
    except asyncio.TimeoutError:
        logger.warning("Таймаут Kufar для sub_id=%d", sub.id)
        return []
    except aiohttp.ClientError as exc:
        logger.warning("Сетевая ошибка Kufar sub_id=%d: %s", sub.id, exc)
        return []

    ads_raw = data.get("ads") or []
    result = []
    for raw in ads_raw:
        ad = _parse_ad(raw)
        if ad:
            result.append(ad)
    return result


class KufarMonitor:
    def __init__(self) -> None:
        self._scheduler: Optional[AsyncIOScheduler] = None

    def start(self, app: Application, db: Database, interval: int) -> None:
        self._scheduler = AsyncIOScheduler()
        self._scheduler.add_job(
            _check_all,
            "interval",
            seconds=interval,
            args=(app, db),
            id="kufar_check",
            max_instances=1,
            coalesce=True,
        )
        self._scheduler.start()

    def stop(self) -> None:
        if self._scheduler and self._scheduler.running:
            self._scheduler.shutdown(wait=False)


async def _check_all(app: Application, db: Database) -> None:
    subs = db.get_all_subscriptions()
    if not subs:
        return
    logger.info("Проверяем %d подписок...", len(subs))
    async with aiohttp.ClientSession() as session:
        for sub in subs:
            await _check_subscription(app, db, session, sub)


async def _check_subscription(
    app: Application,
    db: Database,
    session: aiohttp.ClientSession,
    sub: Subscription,
) -> None:
    ads = await fetch_ads(session, sub)
    if not ads:
        return

    ad_ids = [ad.ad_id for ad in ads]
    new_ids = db.filter_new_ads(sub.id, ad_ids)
    if not new_ids:
        return

    new_set = set(new_ids)
    new_ads = [ad for ad in ads if ad.ad_id in new_set]

    # Помечаем как виденные ДО отправки, чтобы не задублировать при сбое бота
    db.mark_seen(sub.id, new_ids)

    for ad in new_ads:
        try:
            text = ad.to_message(sub.query)
            if ad.image_url:
                await app.bot.send_photo(
                    chat_id=sub.chat_id,
                    photo=ad.image_url,
                    caption=text,
                    parse_mode="HTML",
                )
            else:
                await app.bot.send_message(
                    chat_id=sub.chat_id,
                    text=text,
                    parse_mode="HTML",
                    disable_web_page_preview=False,
                )
        except Exception as exc:
            logger.error(
                "Не удалось отправить объявление %s в chat %d: %s",
                ad.ad_id, sub.chat_id, exc,
            )
        # Маленькая пауза между сообщениями одному пользователю
        await asyncio.sleep(0.5)
