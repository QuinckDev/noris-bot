# Noris Bots — Этап 2 (Основной бот `bots/noris_main/` — все 40 команд)

## Что входит в архив
Полная реализация основного бота `bots/noris_main/` поверх ядра из Этапа 1:

1. **`bots/noris_main/db.py` (`noris_main.db`)** — таблицы настроек, розыгрышей, аукционов, браков, личных ролей, личных комнат, наборов и заявок на активности.
2. **`bots/noris_main/cogs/economy.py`** — `/balance`, `/balance-manage`, `/give`, `/timely`, `/transactions`, `/commission-set`, `/economy-settings`, `/shop`, `/online` + фоновый трекер онлайна и автоначислений.
3. **`bots/noris_main/cogs/games.py`** — `/coinflip` (против сервера или PvP), `/duel` (PvP дуэль с комиссией).
4. **`bots/noris_main/cogs/auctions.py`** — `/auc-manage`, persistent-ставки (`AuctionBidButton`), эскроу с автовозвратом перебитой ставки и фоновое завершение.
5. **`bots/noris_main/cogs/giveaways.py`** — `/giveaway-create`, persistent-участие (`GiveawayJoinButton`), 4 контекстных меню (`Завершить розыгрыш`, `Перевыбрать победителей`, `Продлить розыгрыш`, `Удалить розыгрыш`) и автоподведение итогов.
6. **`bots/noris_main/cogs/marry.py`** — `/marry`, `/love-profile`, `/marry-create`, `/marry-delete`, `/marry-manage`, семейный банк, любовные комнаты и учёт совместного онлайна.
7. **`bots/noris_main/cogs/roles.py`** — `/role-create`, `/role-info`, `/role-manage` + автоудаление просроченных ролей.
8. **`bots/noris_main/cogs/rooms.py`** — `/room-create`, `/room-delete`, `/room-info`, `/room-manage` + автоудаление просроченных комнат.
9. **`bots/noris_main/cogs/recruitments.py`** — `/recruitments-settings`, `/recruitments-message`, `/staff-settings`, `/closes-requests`, `/events-requests`, `/mafia-requests` с persistent-анкетами и рассмотрением.
10. **`bots/noris_main/cogs/utilities.py`** — `/emojis`, `/say`, `/verify-many` и контекстное меню `Спарсить сообщение`.
11. **`bots/noris_main/main.py`** — точка входа с `/permissions`, инициализацией БД и регистрацией 5 persistent `DynamicItem`-классов.

## Установка
1. Убедитесь, что Этап 1 (`noris_bots_stage1.zip`) уже распакован в корень проекта.
2. Распакуйте `noris_bots_stage2.zip` в корень папки `noris-bots` с заменой файлов в `bots/noris_main/`.
3. Запустите `python run.py` (или `python bots/noris_main/main.py`).
