import time
from core.database import db_session

CREATIVE_DB = "creative.db"

CREATIVE_CONFIG_COLUMNS = {
    "afisha_channel_id",
    "afisha_category_id",
    "afisha_ping_role_id",
    "creative_ban_role_id",
    "creative_reward_role_id",
    "log_channel_id",
    "max_coin_reward",
    "default_afisha_limit",
}

DEFAULT_MAILER_OPTIONS = [
    ("afisha", "Афиши и кино", "🎭", "Уведомления о кинопоказах, концертах и творческих вечерах"),
    ("events", "Ивенты", "🎉", "Уведомления о развлекательных ивентах и мини-играх"),
    ("closes", "Клозы", "🎮", "Уведомления о наборе на клозы по играм"),
    ("mafia", "Мафия", "🕵️", "Уведомления о запуске столов Мафии"),
    ("giveaways", "Розыгрыши", "🎁", "Уведомления о новых розыгрышах на сервере"),
    ("news", "Новости сервера", "📢", "Важные объявления и обновления сообщества"),
]


async def init_creative_db():
    async with db_session(CREATIVE_DB) as db:
        await db.executescript('''
            CREATE TABLE IF NOT EXISTS creative_config (
                guild_id INTEGER PRIMARY KEY,
                afisha_channel_id INTEGER,
                afisha_category_id INTEGER,
                afisha_ping_role_id INTEGER,
                creative_ban_role_id INTEGER,
                creative_reward_role_id INTEGER,
                log_channel_id INTEGER,
                max_coin_reward INTEGER NOT NULL DEFAULT 2500,
                default_afisha_limit INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS afishas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                host_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                category_tag TEXT NOT NULL DEFAULT 'Кинопоказ',
                banner_url TEXT NOT NULL DEFAULT '',
                starts_at INTEGER NOT NULL,
                voice_channel_id INTEGER,
                channel_id INTEGER NOT NULL,
                message_id INTEGER,
                status TEXT NOT NULL DEFAULT 'scheduled', -- 'scheduled' | 'live' | 'ended' | 'cancelled'
                reminded INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                ended_at INTEGER
            );

            CREATE INDEX IF NOT EXISTS idx_afisha_guild_status
            ON afishas (guild_id, status, starts_at ASC);

            CREATE TABLE IF NOT EXISTS afisha_participants (
                afisha_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                joined_at INTEGER NOT NULL,
                PRIMARY KEY (afisha_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS creative_restrictions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                moderator_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                issued_at INTEGER NOT NULL,
                expires_at INTEGER,
                active INTEGER NOT NULL DEFAULT 1
            );

            CREATE INDEX IF NOT EXISTS idx_cr_restr_active
            ON creative_restrictions (guild_id, user_id, active);

            CREATE INDEX IF NOT EXISTS idx_cr_restr_expiry
            ON creative_restrictions (active, expires_at);

            CREATE TABLE IF NOT EXISTS mailer_options (
                guild_id INTEGER NOT NULL,
                opt_key TEXT NOT NULL,
                label TEXT NOT NULL,
                emoji TEXT NOT NULL DEFAULT '🔔',
                description TEXT NOT NULL DEFAULT '',
                role_id INTEGER,
                enabled INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (guild_id, opt_key)
            );
        ''')
        await db.commit()


async def get_creative_config(guild_id: int) -> dict:
    async with db_session(CREATIVE_DB) as db:
        await db.execute("INSERT OR IGNORE INTO creative_config (guild_id) VALUES (?)", (guild_id,))
        await db.commit()
        async with db.execute("SELECT * FROM creative_config WHERE guild_id = ?", (guild_id,)) as cur:
            return dict(await cur.fetchone())


async def update_creative_config(guild_id: int, **kwargs) -> dict:
    updates = {k: v for k, v in kwargs.items() if k in CREATIVE_CONFIG_COLUMNS}
    if not updates:
        return await get_creative_config(guild_id)
    async with db_session(CREATIVE_DB) as db:
        await db.execute("INSERT OR IGNORE INTO creative_config (guild_id) VALUES (?)", (guild_id,))
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(
            f"UPDATE creative_config SET {set_clause} WHERE guild_id = ?",
            (*updates.values(), guild_id),
        )
        await db.commit()
        async with db.execute("SELECT * FROM creative_config WHERE guild_id = ?", (guild_id,)) as cur:
            return dict(await cur.fetchone())


# ==============================================================================
# Afishas CRUD
# ==============================================================================

async def create_afisha(
    guild_id: int,
    host_id: int,
    channel_id: int,
    *,
    title: str,
    description: str,
    category_tag: str,
    banner_url: str,
    starts_at: int,
    voice_channel_id: int | None = None,
) -> dict:
    now = int(time.time())
    async with db_session(CREATIVE_DB) as db:
        cur = await db.execute(
            '''
            INSERT INTO afishas (
                guild_id, host_id, title, description, category_tag,
                banner_url, starts_at, voice_channel_id, channel_id, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?)
            ''',
            (
                guild_id,
                host_id,
                title.strip(),
                description.strip(),
                category_tag.strip(),
                banner_url.strip(),
                starts_at,
                voice_channel_id,
                channel_id,
                now,
            ),
        )
        aid = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM afishas WHERE id = ?", (aid,)) as cur2:
            return dict(await cur2.fetchone())


async def get_afisha(afisha_id: int) -> dict | None:
    async with db_session(CREATIVE_DB) as db:
        async with db.execute("SELECT * FROM afishas WHERE id = ?", (afisha_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def update_afisha(afisha_id: int, **kwargs) -> dict | None:
    allowed = {
        "title", "description", "category_tag", "banner_url",
        "starts_at", "voice_channel_id", "message_id", "status", "reminded", "ended_at",
    }
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return await get_afisha(afisha_id)
    async with db_session(CREATIVE_DB) as db:
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(f"UPDATE afishas SET {set_clause} WHERE id = ?", (*updates.values(), afisha_id))
        await db.commit()
        async with db.execute("SELECT * FROM afishas WHERE id = ?", (afisha_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def list_active_afishas(guild_id: int) -> list[dict]:
    async with db_session(CREATIVE_DB) as db:
        async with db.execute(
            '''
            SELECT * FROM afishas
            WHERE guild_id = ? AND status IN ('scheduled', 'live')
            ORDER BY starts_at ASC, id DESC
            LIMIT 25
            ''',
            (guild_id,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def list_due_afisha_reminders(lead_seconds: int = 300) -> list[dict]:
    cutoff = int(time.time()) + lead_seconds
    async with db_session(CREATIVE_DB) as db:
        async with db.execute(
            '''
            SELECT * FROM afishas
            WHERE status = 'scheduled' AND reminded = 0 AND starts_at <= ?
            ''',
            (cutoff,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def toggle_afisha_participant(afisha_id: int, user_id: int) -> tuple[bool, int]:
    now = int(time.time())
    async with db_session(CREATIVE_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT 1 FROM afisha_participants WHERE afisha_id = ? AND user_id = ?",
            (afisha_id, user_id),
        ) as cur:
            exists = await cur.fetchone()
        if exists:
            await db.execute("DELETE FROM afisha_participants WHERE afisha_id = ? AND user_id = ?", (afisha_id, user_id))
            joined = False
        else:
            await db.execute(
                "INSERT INTO afisha_participants (afisha_id, user_id, joined_at) VALUES (?, ?, ?)",
                (afisha_id, user_id, now),
            )
            joined = True
        async with db.execute("SELECT COUNT(*) AS cnt FROM afisha_participants WHERE afisha_id = ?", (afisha_id,)) as cur:
            cnt = int((await cur.fetchone())["cnt"])
        await db.commit()
    return joined, cnt


async def get_afisha_participants(afisha_id: int) -> list[int]:
    async with db_session(CREATIVE_DB) as db:
        async with db.execute(
            "SELECT user_id FROM afisha_participants WHERE afisha_id = ? ORDER BY joined_at ASC",
            (afisha_id,),
        ) as cur:
            return [int(r["user_id"]) for r in await cur.fetchall()]


# ==============================================================================
# Creative Restrictions CRUD (/creative-action)
# ==============================================================================

async def create_creative_restriction(
    guild_id: int,
    user_id: int,
    moderator_id: int,
    reason: str,
    expires_at: int | None,
) -> int:
    now = int(time.time())
    async with db_session(CREATIVE_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "UPDATE creative_restrictions SET active = 0 WHERE guild_id = ? AND user_id = ? AND active = 1",
            (guild_id, user_id),
        )
        cur = await db.execute(
            '''
            INSERT INTO creative_restrictions (guild_id, user_id, moderator_id, reason, issued_at, expires_at, active)
            VALUES (?, ?, ?, ?, ?, ?, 1)
            ''',
            (guild_id, user_id, moderator_id, reason.strip(), now, expires_at),
        )
        rid = int(cur.lastrowid)
        await db.commit()
    return rid


async def get_active_creative_restriction(guild_id: int, user_id: int) -> dict | None:
    async with db_session(CREATIVE_DB) as db:
        async with db.execute(
            "SELECT * FROM creative_restrictions WHERE guild_id = ? AND user_id = ? AND active = 1 ORDER BY id DESC LIMIT 1",
            (guild_id, user_id),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def remove_creative_restriction(guild_id: int, user_id: int) -> bool:
    async with db_session(CREATIVE_DB) as db:
        cur = await db.execute(
            "UPDATE creative_restrictions SET active = 0 WHERE guild_id = ? AND user_id = ? AND active = 1",
            (guild_id, user_id),
        )
        await db.commit()
        return (cur.rowcount or 0) > 0


async def pop_expired_creative_restrictions() -> list[dict]:
    now = int(time.time())
    async with db_session(CREATIVE_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM creative_restrictions WHERE active = 1 AND expires_at IS NOT NULL AND expires_at <= ?",
            (now,),
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
        for r in rows:
            await db.execute("UPDATE creative_restrictions SET active = 0 WHERE id = ?", (r["id"],))
        await db.commit()
    return rows


# ==============================================================================
# Mailer Subscriptions CRUD (/spawn-mailer)
# ==============================================================================

async def ensure_mailer_options(guild_id: int) -> list[dict]:
    async with db_session(CREATIVE_DB) as db:
        for key, label, emoji, desc in DEFAULT_MAILER_OPTIONS:
            await db.execute(
                '''
                INSERT OR IGNORE INTO mailer_options (guild_id, opt_key, label, emoji, description, enabled)
                VALUES (?, ?, ?, ?, ?, 1)
                ''',
                (guild_id, key, label, emoji, desc),
            )
        await db.commit()
        async with db.execute(
            "SELECT * FROM mailer_options WHERE guild_id = ? ORDER BY opt_key ASC",
            (guild_id,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_mailer_option(guild_id: int, opt_key: str) -> dict | None:
    await ensure_mailer_options(guild_id)
    async with db_session(CREATIVE_DB) as db:
        async with db.execute(
            "SELECT * FROM mailer_options WHERE guild_id = ? AND opt_key = ?",
            (guild_id, opt_key),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def update_mailer_option(guild_id: int, opt_key: str, **kwargs):
    allowed = {"label", "emoji", "description", "role_id", "enabled"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return
    await ensure_mailer_options(guild_id)
    async with db_session(CREATIVE_DB) as db:
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(
            f"UPDATE mailer_options SET {set_clause} WHERE guild_id = ? AND opt_key = ?",
            (*updates.values(), guild_id, opt_key),
        )
        await db.commit()
