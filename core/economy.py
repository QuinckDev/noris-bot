import time
from core.database import db_session
from core.time_utils import format_number

ECONOMY_DB = "economy.db"

ECONOMY_CONFIG_COLUMNS = {
    "currency_name",
    "currency_emoji",
    "timely_amount",
    "timely_cooldown",
    "transfer_commission",
    "duel_commission",
    "coinflip_commission",
    "role_create_price",
    "role_prolong_price",
    "role_duration_days",
    "marry_price",
    "room_price",
    "room_prolong_price",
    "voice_reward_per_min",
    "msg_reward",
    "msg_cooldown",
    "log_channel_id",
}


async def init_economy_db():
    async with db_session(ECONOMY_DB) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS economy_config (
                guild_id INTEGER PRIMARY KEY,
                currency_name TEXT NOT NULL DEFAULT 'монет',
                currency_emoji TEXT NOT NULL DEFAULT '🪙',
                timely_amount INTEGER NOT NULL DEFAULT 250,
                timely_cooldown INTEGER NOT NULL DEFAULT 43200,
                transfer_commission INTEGER NOT NULL DEFAULT 5,
                duel_commission INTEGER NOT NULL DEFAULT 5,
                coinflip_commission INTEGER NOT NULL DEFAULT 5,
                role_create_price INTEGER NOT NULL DEFAULT 5000,
                role_prolong_price INTEGER NOT NULL DEFAULT 2500,
                role_duration_days INTEGER NOT NULL DEFAULT 30,
                marry_price INTEGER NOT NULL DEFAULT 3000,
                room_price INTEGER NOT NULL DEFAULT 5000,
                room_prolong_price INTEGER NOT NULL DEFAULT 2500,
                voice_reward_per_min INTEGER NOT NULL DEFAULT 2,
                msg_reward INTEGER NOT NULL DEFAULT 1,
                msg_cooldown INTEGER NOT NULL DEFAULT 60,
                log_channel_id INTEGER
            );

            CREATE TABLE IF NOT EXISTS user_balances (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                balance INTEGER NOT NULL DEFAULT 0,
                voice_seconds INTEGER NOT NULL DEFAULT 0,
                messages_count INTEGER NOT NULL DEFAULT 0,
                last_timely_at INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                counterparty_id INTEGER,
                amount INTEGER NOT NULL,
                tx_type TEXT NOT NULL,
                description TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_tx_user_lookup
            ON transactions (guild_id, user_id, created_at DESC, id DESC);

            CREATE TABLE IF NOT EXISTS shop_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                price INTEGER NOT NULL,
                role_id INTEGER,
                stock INTEGER,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at INTEGER NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_shop_guild
            ON shop_items (guild_id, enabled, id ASC);
        """)
        await db.commit()


async def get_economy_config(guild_id: int) -> dict:
    async with db_session(ECONOMY_DB) as db:
        await db.execute("INSERT OR IGNORE INTO economy_config (guild_id) VALUES (?)", (guild_id,))
        await db.commit()
        async with db.execute("SELECT * FROM economy_config WHERE guild_id = ?", (guild_id,)) as cur:
            row = await cur.fetchone()
    return dict(row)


async def update_economy_config(guild_id: int, **kwargs) -> dict:
    updates = {k: v for k, v in kwargs.items() if k in ECONOMY_CONFIG_COLUMNS}
    if not updates:
        return await get_economy_config(guild_id)
    async with db_session(ECONOMY_DB) as db:
        await db.execute("INSERT OR IGNORE INTO economy_config (guild_id) VALUES (?)", (guild_id,))
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(
            f"UPDATE economy_config SET {set_clause} WHERE guild_id = ?",
            (*updates.values(), guild_id),
        )
        await db.commit()
        async with db.execute("SELECT * FROM economy_config WHERE guild_id = ?", (guild_id,)) as cur:
            row = await cur.fetchone()
    return dict(row)


def format_currency(amount: int, cfg: dict | None = None) -> str:
    emoji = (cfg or {}).get("currency_emoji") or "🪙"
    name = (cfg or {}).get("currency_name") or "монет"
    return f"{format_number(amount)} {emoji} {name}".strip()


async def ensure_user_economy(guild_id: int, user_id: int) -> dict:
    now = int(time.time())
    async with db_session(ECONOMY_DB) as db:
        await db.execute(
            "INSERT OR IGNORE INTO user_balances (guild_id, user_id, created_at) VALUES (?, ?, ?)",
            (guild_id, user_id, now),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM user_balances WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            row = await cur.fetchone()
    return dict(row)


async def get_balance(guild_id: int, user_id: int) -> int:
    rec = await ensure_user_economy(guild_id, user_id)
    return int(rec["balance"])


async def add_balance(
    guild_id: int,
    user_id: int,
    amount: int,
    *,
    tx_type: str = "credit",
    description: str = "Начисление",
    counterparty_id: int | None = None,
) -> int:
    if amount <= 0:
        return await get_balance(guild_id, user_id)
    now = int(time.time())
    async with db_session(ECONOMY_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "INSERT OR IGNORE INTO user_balances (guild_id, user_id, created_at) VALUES (?, ?, ?)",
            (guild_id, user_id, now),
        )
        await db.execute(
            "UPDATE user_balances SET balance = balance + ? WHERE guild_id = ? AND user_id = ?",
            (amount, guild_id, user_id),
        )
        await db.execute(
            """
            INSERT INTO transactions (guild_id, user_id, counterparty_id, amount, tx_type, description, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (guild_id, user_id, counterparty_id, amount, tx_type, description, now),
        )
        await db.commit()
        async with db.execute(
            "SELECT balance FROM user_balances WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            row = await cur.fetchone()
    return int(row["balance"])


async def remove_balance(
    guild_id: int,
    user_id: int,
    amount: int,
    *,
    tx_type: str = "debit",
    description: str = "Списание",
    counterparty_id: int | None = None,
    allow_negative: bool = False,
) -> tuple[bool, int]:
    if amount <= 0:
        return True, await get_balance(guild_id, user_id)
    now = int(time.time())
    async with db_session(ECONOMY_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "INSERT OR IGNORE INTO user_balances (guild_id, user_id, created_at) VALUES (?, ?, ?)",
            (guild_id, user_id, now),
        )
        async with db.execute(
            "SELECT balance FROM user_balances WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            row = await cur.fetchone()
        current = int(row["balance"])

        if not allow_negative and current < amount:
            await db.commit()
            return False, current

        new_balance = current - amount if allow_negative else max(0, current - amount)
        await db.execute(
            "UPDATE user_balances SET balance = ? WHERE guild_id = ? AND user_id = ?",
            (new_balance, guild_id, user_id),
        )
        await db.execute(
            """
            INSERT INTO transactions (guild_id, user_id, counterparty_id, amount, tx_type, description, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (guild_id, user_id, counterparty_id, -amount, tx_type, description, now),
        )
        await db.commit()
        return True, new_balance


async def set_balance(
    guild_id: int,
    user_id: int,
    new_amount: int,
    *,
    actor_id: int | None = None,
    description: str = "Изменение баланса администратором",
) -> int:
    new_amount = max(0, int(new_amount))
    now = int(time.time())
    async with db_session(ECONOMY_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "INSERT OR IGNORE INTO user_balances (guild_id, user_id, created_at) VALUES (?, ?, ?)",
            (guild_id, user_id, now),
        )
        async with db.execute(
            "SELECT balance FROM user_balances WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            row = await cur.fetchone()
        delta = new_amount - int(row["balance"])
        await db.execute(
            "UPDATE user_balances SET balance = ? WHERE guild_id = ? AND user_id = ?",
            (new_amount, guild_id, user_id),
        )
        if delta != 0:
            await db.execute(
                """
                INSERT INTO transactions (guild_id, user_id, counterparty_id, amount, tx_type, description, created_at)
                VALUES (?, ?, ?, ?, 'admin_set', ?, ?)
                """,
                (guild_id, user_id, actor_id, delta, description, now),
            )
        await db.commit()
    return new_amount


async def transfer_balance(
    guild_id: int,
    sender_id: int,
    receiver_id: int,
    amount: int,
    *,
    commission_pct: int | None = None,
) -> dict:
    if amount <= 0:
        return {"ok": False, "error": "Сумма должна быть больше 0."}
    if sender_id == receiver_id:
        return {"ok": False, "error": "Нельзя переводить средства самому себе."}

    cfg = await get_economy_config(guild_id)
    pct = int(cfg["transfer_commission"]) if commission_pct is None else max(0, min(90, int(commission_pct)))
    fee = (amount * pct) // 100
    received = max(1, amount - fee) if amount > fee else 0
    if received <= 0:
        return {"ok": False, "error": "Сумма слишком мала с учётом комиссии."}

    now = int(time.time())
    async with db_session(ECONOMY_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "INSERT OR IGNORE INTO user_balances (guild_id, user_id, created_at) VALUES (?, ?, ?)",
            (guild_id, sender_id, now),
        )
        await db.execute(
            "INSERT OR IGNORE INTO user_balances (guild_id, user_id, created_at) VALUES (?, ?, ?)",
            (guild_id, receiver_id, now),
        )
        async with db.execute(
            "SELECT balance FROM user_balances WHERE guild_id = ? AND user_id = ?",
            (guild_id, sender_id),
        ) as cur:
            sender_bal = int((await cur.fetchone())["balance"])
        if sender_bal < amount:
            await db.commit()
            return {"ok": False, "error": "Недостаточно средств на балансе.", "balance": sender_bal}

        await db.execute(
            "UPDATE user_balances SET balance = balance - ? WHERE guild_id = ? AND user_id = ?",
            (amount, guild_id, sender_id),
        )
        await db.execute(
            "UPDATE user_balances SET balance = balance + ? WHERE guild_id = ? AND user_id = ?",
            (received, guild_id, receiver_id),
        )
        await db.execute(
            """
            INSERT INTO transactions (guild_id, user_id, counterparty_id, amount, tx_type, description, created_at)
            VALUES (?, ?, ?, ?, 'transfer_out', ?, ?)
            """,
            (guild_id, sender_id, receiver_id, -amount, f"Перевод пользователю (комиссия {pct}%)", now),
        )
        await db.execute(
            """
            INSERT INTO transactions (guild_id, user_id, counterparty_id, amount, tx_type, description, created_at)
            VALUES (?, ?, ?, ?, 'transfer_in', ?, ?)
            """,
            (guild_id, receiver_id, sender_id, received, f"Перевод от пользователя (после комиссии {pct}%)", now),
        )
        await db.commit()

    return {
        "ok": True,
        "sent": amount,
        "fee": fee,
        "commission_pct": pct,
        "received": received,
        "sender_balance": sender_bal - amount,
    }


async def claim_timely(guild_id: int, user_id: int) -> dict:
    cfg = await get_economy_config(guild_id)
    reward = int(cfg["timely_amount"])
    cooldown = int(cfg["timely_cooldown"])
    now = int(time.time())

    async with db_session(ECONOMY_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "INSERT OR IGNORE INTO user_balances (guild_id, user_id, created_at) VALUES (?, ?, ?)",
            (guild_id, user_id, now),
        )
        async with db.execute(
            "SELECT balance, last_timely_at FROM user_balances WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            row = await cur.fetchone()

        last_ts = int(row["last_timely_at"])
        next_at = last_ts + cooldown
        if now < next_at:
            await db.commit()
            return {"ok": False, "next_at": next_at, "remaining": next_at - now}

        new_bal = int(row["balance"]) + reward
        await db.execute(
            "UPDATE user_balances SET balance = ?, last_timely_at = ? WHERE guild_id = ? AND user_id = ?",
            (new_bal, now, guild_id, user_id),
        )
        await db.execute(
            """
            INSERT INTO transactions (guild_id, user_id, counterparty_id, amount, tx_type, description, created_at)
            VALUES (?, ?, NULL, ?, 'timely', 'Временная награда (/timely)', ?)
            """,
            (guild_id, user_id, reward, now),
        )
        await db.commit()

    return {"ok": True, "reward": reward, "balance": new_bal, "next_at": now + cooldown}


async def get_transactions(
    guild_id: int,
    user_id: int,
    *,
    limit: int = 5,
    offset: int = 0,
) -> tuple[list[dict], int]:
    async with db_session(ECONOMY_DB) as db:
        async with db.execute(
            "SELECT COUNT(*) AS cnt FROM transactions WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            total = int((await cur.fetchone())["cnt"])
        async with db.execute(
            """
            SELECT * FROM transactions
            WHERE guild_id = ? AND user_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            (guild_id, user_id, limit, offset),
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
    return rows, total


async def add_online_activity(
    guild_id: int,
    user_id: int,
    *,
    voice_delta: int = 0,
    msg_delta: int = 0,
    reward: int = 0,
):
    if voice_delta <= 0 and msg_delta <= 0 and reward <= 0:
        return
    now = int(time.time())
    async with db_session(ECONOMY_DB) as db:
        await db.execute(
            """
            INSERT INTO user_balances (guild_id, user_id, balance, voice_seconds, messages_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                balance = balance + excluded.balance,
                voice_seconds = voice_seconds + excluded.voice_seconds,
                messages_count = messages_count + excluded.messages_count
            """,
            (guild_id, user_id, max(0, reward), max(0, voice_delta), max(0, msg_delta), now),
        )
        await db.commit()


async def list_shop_items(guild_id: int, *, include_disabled: bool = False) -> list[dict]:
    async with db_session(ECONOMY_DB) as db:
        query = "SELECT * FROM shop_items WHERE guild_id = ?"
        if not include_disabled:
            query += " AND enabled = 1"
        query += " ORDER BY price ASC, id ASC"
        async with db.execute(query, (guild_id,)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def add_shop_item(
    guild_id: int,
    name: str,
    description: str,
    price: int,
    *,
    role_id: int | None = None,
    stock: int | None = None,
) -> int:
    now = int(time.time())
    async with db_session(ECONOMY_DB) as db:
        cur = await db.execute(
            """
            INSERT INTO shop_items (guild_id, name, description, price, role_id, stock, enabled, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (guild_id, name.strip(), description.strip(), max(1, int(price)), role_id, stock, now),
        )
        await db.commit()
        return int(cur.lastrowid)


async def delete_shop_item(guild_id: int, item_id: int) -> bool:
    async with db_session(ECONOMY_DB) as db:
        cur = await db.execute(
            "DELETE FROM shop_items WHERE guild_id = ? AND id = ?",
            (guild_id, item_id),
        )
        await db.commit()
        return (cur.rowcount or 0) > 0


async def purchase_shop_item(guild_id: int, user_id: int, item_id: int) -> dict:
    now = int(time.time())
    async with db_session(ECONOMY_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM shop_items WHERE guild_id = ? AND id = ? AND enabled = 1",
            (guild_id, item_id),
        ) as cur:
            item = await cur.fetchone()
        if not item:
            await db.commit()
            return {"ok": False, "error": "Товар не найден или снят с продажи."}
        item_dict = dict(item)
        if item_dict["stock"] is not None and int(item_dict["stock"]) <= 0:
            await db.commit()
            return {"ok": False, "error": "Товар закончился."}

        await db.execute(
            "INSERT OR IGNORE INTO user_balances (guild_id, user_id, created_at) VALUES (?, ?, ?)",
            (guild_id, user_id, now),
        )
        async with db.execute(
            "SELECT balance FROM user_balances WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            bal = int((await cur.fetchone())["balance"])

        price = int(item_dict["price"])
        if bal < price:
            await db.commit()
            return {"ok": False, "error": "Недостаточно средств для покупки.", "balance": bal, "price": price}

        await db.execute(
            "UPDATE user_balances SET balance = balance - ? WHERE guild_id = ? AND user_id = ?",
            (price, guild_id, user_id),
        )
        if item_dict["stock"] is not None:
            await db.execute(
                "UPDATE shop_items SET stock = stock - 1 WHERE id = ?",
                (item_id,),
            )
        await db.execute(
            """
            INSERT INTO transactions (guild_id, user_id, counterparty_id, amount, tx_type, description, created_at)
            VALUES (?, ?, NULL, ?, 'shop_buy', ?, ?)
            """,
            (guild_id, user_id, -price, f"Покупка в магазине: {item_dict['name']}", now),
        )
        await db.commit()
        return {"ok": True, "item": item_dict, "balance": bal - price}
