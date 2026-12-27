import json
import time
from collections.abc import Sequence
from core.database import db_session

DB_NAME = "antinuke.db"
DEFAULT_GROUP_NAME = "everyone"
MAX_ACTION_LOG_RETENTION = 7 * 86400  # глобальная очистка записей старше 7 дней


async def init_antinuke_db():
    async with db_session(DB_NAME) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS guild_config (
                guild_id INTEGER PRIMARY KEY,
                log_channel_id INTEGER,
                quarantine_role_id INTEGER,
                ping_targets TEXT DEFAULT '[]'
            );

            CREATE TABLE IF NOT EXISTS groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                window_seconds INTEGER NOT NULL DEFAULT 3600,
                UNIQUE(guild_id, name)
            );

            CREATE TABLE IF NOT EXISTS group_members (
                guild_id INTEGER NOT NULL,
                group_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS group_roles (
                guild_id INTEGER NOT NULL,
                group_id INTEGER NOT NULL,
                role_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, role_id)
            );

            CREATE TABLE IF NOT EXISTS group_rules (
                group_id INTEGER NOT NULL,
                action_type TEXT NOT NULL,
                mode TEXT NOT NULL DEFAULT 'deny', -- 'limit', 'deny', 'allow'
                limit_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (group_id, action_type)
            );

            CREATE TABLE IF NOT EXISTS protected_roles (
                guild_id INTEGER NOT NULL,
                role_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, role_id)
            );

            CREATE TABLE IF NOT EXISTS action_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                action_type TEXT NOT NULL,
                created_at REAL NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_an_action_logs
            ON action_logs (guild_id, user_id, action_type, created_at);

            CREATE TABLE IF NOT EXISTS quarantines (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                saved_roles TEXT NOT NULL DEFAULT '[]',
                action_type TEXT NOT NULL,
                group_name TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                quarantined_at INTEGER,
                PRIMARY KEY (guild_id, user_id)
            );
        """)

        async with db.execute("PRAGMA table_info(quarantines)") as cur:
            q_cols = {row["name"] for row in await cur.fetchall()}
        if "quarantined_at" not in q_cols:
            await db.execute("ALTER TABLE quarantines ADD COLUMN quarantined_at INTEGER")

        await db.commit()


async def is_quarantined(guild_id: int, user_id: int) -> bool:
    async with db_session(DB_NAME) as db:
        async with db.execute(
            "SELECT 1 FROM quarantines WHERE guild_id = ? AND user_id = ? AND active = 1",
            (guild_id, user_id),
        ) as cur:
            row = await cur.fetchone()
    return row is not None


async def get_active_quarantined_user_ids(guild_id: int) -> list[int]:
    async with db_session(DB_NAME) as db:
        async with db.execute(
            "SELECT user_id FROM quarantines WHERE guild_id = ? AND active = 1",
            (guild_id,),
        ) as cur:
            rows = await cur.fetchall()
    return [r["user_id"] for r in rows]


async def get_active_quarantines(guild_id: int) -> list[dict]:
    async with db_session(DB_NAME) as db:
        async with db.execute(
            """
            SELECT guild_id, user_id, saved_roles, action_type, group_name, quarantined_at
            FROM quarantines
            WHERE guild_id = ? AND active = 1
            ORDER BY COALESCE(quarantined_at, 0) DESC, user_id ASC
            """,
            (guild_id,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_group_member_ids(guild_id: int) -> list[int]:
    async with db_session(DB_NAME) as db:
        async with db.execute(
            "SELECT user_id FROM group_members WHERE guild_id = ?",
            (guild_id,),
        ) as cur:
            return [r["user_id"] for r in await cur.fetchall()]


async def remove_members_from_groups(guild_id: int, user_ids: Sequence[int]):
    if not user_ids:
        return
    async with db_session(DB_NAME) as db:
        placeholders = ",".join("?" for _ in user_ids)
        await db.execute(
            f"DELETE FROM group_members WHERE guild_id = ? AND user_id IN ({placeholders})",
            (guild_id, *user_ids),
        )
        await db.commit()


async def ensure_everyone_group(guild_id: int) -> int:
    async with db_session(DB_NAME) as db:
        await db.execute(
            "INSERT OR IGNORE INTO groups (guild_id, name, window_seconds) VALUES (?, ?, 3600)",
            (guild_id, DEFAULT_GROUP_NAME),
        )
        await db.commit()
        async with db.execute(
            "SELECT id FROM groups WHERE guild_id = ? AND name = ?",
            (guild_id, DEFAULT_GROUP_NAME),
        ) as cur:
            row = await cur.fetchone()
    return int(row["id"])


async def get_config(guild_id: int) -> dict:
    async with db_session(DB_NAME) as db:
        await db.execute("INSERT OR IGNORE INTO guild_config (guild_id) VALUES (?)", (guild_id,))
        await db.commit()
        async with db.execute("SELECT * FROM guild_config WHERE guild_id = ?", (guild_id,)) as cur:
            row = await cur.fetchone()
    return {
        "guild_id": row["guild_id"],
        "log_channel_id": row["log_channel_id"],
        "quarantine_role_id": row["quarantine_role_id"],
        "ping_targets": json.loads(row["ping_targets"] or "[]"),
    }


async def update_config(guild_id: int, **kwargs):
    allowed = {"log_channel_id", "quarantine_role_id", "ping_targets"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return
    async with db_session(DB_NAME) as db:
        await db.execute("INSERT OR IGNORE INTO guild_config (guild_id) VALUES (?)", (guild_id,))
        for k, v in updates.items():
            if isinstance(v, list):
                v = json.dumps(v)
            await db.execute(f"UPDATE guild_config SET {k} = ? WHERE guild_id = ?", (v, guild_id))
        await db.commit()


async def get_protected_roles(guild_id: int) -> set[int]:
    async with db_session(DB_NAME) as db:
        async with db.execute("SELECT role_id FROM protected_roles WHERE guild_id = ?", (guild_id,)) as cur:
            rows = await cur.fetchall()
    return {r["role_id"] for r in rows}


async def get_user_rule(
    guild_id: int,
    user_id: int,
    action_type: str,
    role_ids: Sequence[int] | None = None,
) -> dict:
    await ensure_everyone_group(guild_id)
    async with db_session(DB_NAME) as db:
        async with db.execute(
            """
            SELECT g.id AS group_id, g.name AS group_name, g.window_seconds
            FROM group_members gm
            JOIN groups g ON g.id = gm.group_id
            WHERE gm.guild_id = ? AND gm.user_id = ?
            """,
            (guild_id, user_id),
        ) as cur:
            group = await cur.fetchone()

        if not group and role_ids:
            async with db.execute(
                """
                SELECT gr.role_id, g.id AS group_id, g.name AS group_name, g.window_seconds
                FROM group_roles gr
                JOIN groups g ON g.id = gr.group_id
                WHERE gr.guild_id = ?
                """,
                (guild_id,),
            ) as cur:
                role_groups = {row["role_id"]: row for row in await cur.fetchall()}

            for rid in role_ids:
                if rid in role_groups:
                    group = role_groups[rid]
                    break

        if not group:
            async with db.execute(
                "SELECT id AS group_id, name AS group_name, window_seconds FROM groups WHERE guild_id = ? AND name = ?",
                (guild_id, DEFAULT_GROUP_NAME),
            ) as cur:
                group = await cur.fetchone()

        async with db.execute(
            "SELECT mode, limit_count FROM group_rules WHERE group_id = ? AND action_type = ?",
            (group["group_id"], action_type),
        ) as cur:
            rule = await cur.fetchone()

    if not rule:
        return {
            "group_name": group["group_name"],
            "mode": "deny",
            "limit": 0,
            "window": group["window_seconds"],
        }

    return {
        "group_name": group["group_name"],
        "mode": rule["mode"],
        "limit": rule["limit_count"],
        "window": group["window_seconds"],
    }


async def record_and_count_action(guild_id: int, user_id: int, action_type: str, window: int) -> int:
    """
    Фиксирует действие и считает количество в окне конкретного пользователя/типа.
    ИСПРАВЛЕНО: очищает устаревшие записи только для текущего (guild_id, user_id, action_type),
    не затрагивая логи других групп с более длинным окном сброса.
    """
    now = time.time()
    cutoff = now - window
    global_cutoff = now - max(MAX_ACTION_LOG_RETENTION, window)

    async with db_session(DB_NAME) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            """
            DELETE FROM action_logs
            WHERE guild_id = ? AND user_id = ? AND action_type = ? AND created_at < ?
            """,
            (guild_id, user_id, action_type, cutoff),
        )
        await db.execute("DELETE FROM action_logs WHERE created_at < ?", (global_cutoff,))
        await db.execute(
            "INSERT INTO action_logs (guild_id, user_id, action_type, created_at) VALUES (?, ?, ?, ?)",
            (guild_id, user_id, action_type, now),
        )
        async with db.execute(
            """
            SELECT COUNT(*) AS cnt FROM action_logs
            WHERE guild_id = ? AND user_id = ? AND action_type = ? AND created_at >= ?
            """,
            (guild_id, user_id, action_type, cutoff),
        ) as cur:
            row = await cur.fetchone()
        await db.commit()
    return int(row["cnt"])
