"""
SQLite-хранилище подписок и виденных объявлений.
Потокобезопасно: каждый вызов открывает соединение через check_same_thread=False
и явно коммитит. Для нагрузок выше ~100 пользователей замените на aiosqlite.
"""

import sqlite3
import json
import logging
from dataclasses import dataclass
from typing import Optional
from config import SEEN_IDS_LIMIT

logger = logging.getLogger(__name__)

CREATE_SUBSCRIPTIONS = """
CREATE TABLE IF NOT EXISTS subscriptions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id     INTEGER NOT NULL,
    query       TEXT    NOT NULL,       -- поисковый запрос (ключевые слова)
    price_min   INTEGER,                -- мин. цена в BYN * 100 (копейки), NULL = без ограничения
    price_max   INTEGER,                -- макс. цена в BYN * 100
    region_id   INTEGER NOT NULL DEFAULT 0,
    created_at  DATETIME DEFAULT CURRENT_TIMESTAMP
);
"""

CREATE_SEEN = """
CREATE TABLE IF NOT EXISTS seen_ads (
    sub_id  INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
    ad_id   TEXT    NOT NULL,
    seen_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (sub_id, ad_id)
);
"""

CREATE_INDEX_CHAT = "CREATE INDEX IF NOT EXISTS idx_sub_chat ON subscriptions(chat_id);"
CREATE_INDEX_SEEN = "CREATE INDEX IF NOT EXISTS idx_seen_sub ON seen_ads(sub_id);"


@dataclass
class Subscription:
    id: int
    chat_id: int
    query: str
    price_min: Optional[int]   # копейки
    price_max: Optional[int]
    region_id: int

    @property
    def price_min_byn(self) -> Optional[float]:
        return self.price_min / 100 if self.price_min is not None else None

    @property
    def price_max_byn(self) -> Optional[float]:
        return self.price_max / 100 if self.price_max is not None else None

    def describe(self) -> str:
        parts = [f"<b>{self.query}</b>"]
        if self.price_min is not None:
            parts.append(f"от {self.price_min / 100:.0f} р.")
        if self.price_max is not None:
            parts.append(f"до {self.price_max / 100:.0f} р.")
        from config import REGIONS
        region_name = next((k for k, v in REGIONS.items() if v == self.region_id), str(self.region_id))
        parts.append(f"регион: {region_name}")
        return "  •  ".join(parts)


class Database:
    def __init__(self, path: str) -> None:
        self._path = path
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.executescript(
            CREATE_SUBSCRIPTIONS + CREATE_SEEN + CREATE_INDEX_CHAT + CREATE_INDEX_SEEN
        )
        self._conn.commit()
        logger.info("БД открыта: %s", path)

    def close(self) -> None:
        self._conn.close()

    # ── Подписки ──────────────────────────────────────────────────────────────

    def add_subscription(
        self,
        chat_id: int,
        query: str,
        price_min: Optional[int],
        price_max: Optional[int],
        region_id: int,
    ) -> int:
        cur = self._conn.execute(
            "INSERT INTO subscriptions (chat_id, query, price_min, price_max, region_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (chat_id, query, price_min, price_max, region_id),
        )
        self._conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def get_subscriptions_for_chat(self, chat_id: int) -> list[Subscription]:
        rows = self._conn.execute(
            "SELECT id, chat_id, query, price_min, price_max, region_id "
            "FROM subscriptions WHERE chat_id = ? ORDER BY id",
            (chat_id,),
        ).fetchall()
        return [Subscription(*r) for r in rows]

    def get_all_subscriptions(self) -> list[Subscription]:
        rows = self._conn.execute(
            "SELECT id, chat_id, query, price_min, price_max, region_id FROM subscriptions"
        ).fetchall()
        return [Subscription(*r) for r in rows]

    def delete_subscription(self, sub_id: int, chat_id: int) -> bool:
        """Удаляет подписку только если она принадлежит chat_id."""
        cur = self._conn.execute(
            "DELETE FROM subscriptions WHERE id = ? AND chat_id = ?",
            (sub_id, chat_id),
        )
        self._conn.commit()
        return cur.rowcount > 0

    def delete_all_for_chat(self, chat_id: int) -> int:
        cur = self._conn.execute(
            "DELETE FROM subscriptions WHERE chat_id = ?", (chat_id,)
        )
        self._conn.commit()
        return cur.rowcount

    # ── Виденные объявления ───────────────────────────────────────────────────

    def filter_new_ads(self, sub_id: int, ad_ids: list[str]) -> list[str]:
        """Возвращает только те ad_id, которых ещё нет в seen_ads."""
        if not ad_ids:
            return []
        placeholders = ",".join("?" * len(ad_ids))
        seen = {
            row[0]
            for row in self._conn.execute(
                f"SELECT ad_id FROM seen_ads WHERE sub_id = ? AND ad_id IN ({placeholders})",
                (sub_id, *ad_ids),
            )
        }
        return [aid for aid in ad_ids if aid not in seen]

    def mark_seen(self, sub_id: int, ad_ids: list[str]) -> None:
        if not ad_ids:
            return
        self._conn.executemany(
            "INSERT OR IGNORE INTO seen_ads (sub_id, ad_id) VALUES (?, ?)",
            [(sub_id, aid) for aid in ad_ids],
        )
        # Обрезаем хвост чтобы не раздувать таблицу
        self._conn.execute(
            """
            DELETE FROM seen_ads
            WHERE sub_id = ? AND ad_id NOT IN (
                SELECT ad_id FROM seen_ads
                WHERE sub_id = ?
                ORDER BY seen_at DESC
                LIMIT ?
            )
            """,
            (sub_id, sub_id, SEEN_IDS_LIMIT),
        )
        self._conn.commit()
