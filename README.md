# Kufar Monitor Bot

Telegram-бот для отслеживания новых объявлений на Kufar.by.

## Быстрый старт

### 1. Получить токен бота
Создай бота через [@BotFather](https://t.me/BotFather) → `/newbot` → скопируй токен.

### 2. Установить зависимости
```bash
pip install -r requirements.txt
```
Python 3.11+.

### 3. Задать токен
**Вариант A — переменная окружения (рекомендуется):**
```bash
export BOT_TOKEN="1234567890:AAE..."
python bot.py
```

**Вариант B — прямо в config.py:**
```python
BOT_TOKEN = "1234567890:AAE..."
```

### 4. Запустить
```bash
python bot.py
```

База данных `kufar_bot.db` создаётся автоматически в текущей папке.

---

## Команды бота

| Команда | Описание |
|---------|----------|
| `/start` | Приветствие и список команд |
| `/add` | Добавить подписку (диалог) |
| `/list` | Мои активные подписки |
| `/delete N` | Удалить подписку №N |
| `/stopall` | Удалить все свои подписки |
| `/cancel` | Прервать диалог `/add` |

---

## Параметры (config.py)

| Параметр | Переменная окружения | По умолчанию | Описание |
|----------|----------------------|--------------|----------|
| `BOT_TOKEN` | `BOT_TOKEN` | — | Токен бота (обязательно) |
| `CHECK_INTERVAL_SECONDS` | `CHECK_INTERVAL` | `60` | Как часто проверять объявления |
| `KUFAR_PAGE_SIZE` | — | `30` | Объявлений на запрос |
| `SEEN_IDS_LIMIT` | — | `300` | Сколько ID хранить на подписку |

---

## Запуск как systemd-сервис (Linux)

```ini
# /etc/systemd/system/kufar-bot.service
[Unit]
Description=Kufar Monitor Telegram Bot
After=network.target

[Service]
WorkingDirectory=/opt/kufar_bot
ExecStart=/usr/bin/python3 bot.py
Environment=BOT_TOKEN=1234567890:AAE...
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

```bash
systemctl enable --now kufar-bot
```

---

## Структура проекта

```
kufar_bot/
├── bot.py          # точка входа, Application + ConversationHandler
├── config.py       # настройки, регионы
├── db.py           # SQLite: подписки + seen_ads
├── monitor.py      # Kufar API клиент + APScheduler
├── handlers.py     # Telegram команды и диалог /add
├── requirements.txt
└── README.md
```

---

## Заметки по Kufar API

- URL: `https://api.kufar.by/search-api/v2/search/rendered-paginated`
- Параметр цены: `prc=r:MIN_KOPECKS,MAX_KOPECKS` (BYN-копейки)
- Сортировка новых: `sort=lst.d`
- Официальной документации нет — структура ответа наблюдалась через DevTools.
  Если Kufar изменит схему ответа, правь функцию `_parse_ad()` в `monitor.py`.
