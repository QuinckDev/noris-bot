import json
import time
from core.database import db_session

MAIN_DB = "noris_main.db"

GUILD_SETTINGS_COLUMNS = {
    "marry_role_id",
    "marry_category_id",
    "marry_trigger_channel_id",
    "marry_room_paid",
    "marry_log_channel_id",
    "personal_role_anchor_id",
    "personal_role_max_holders",
    "personal_room_category_id",
    "personal_room_default_limit",
    "verify_male_role_id",
    "verify_female_role_id",
    "verify_unverify_role_id",
    "closes_requests_channel_id",
    "events_requests_channel_id",
    "mafia_requests_channel_id",
    "recruitment_log_channel_id",
    "recruitment_ping_role_id",
}


async def init_main_db():
    async with db_session(MAIN_DB) as db:
        await db.executescript('''
            CREATE TABLE IF NOT EXISTS main_guild_settings (
                guild_id INTEGER PRIMARY KEY,
                marry_role_id INTEGER,
                marry_category_id INTEGER,
                marry_trigger_channel_id INTEGER,
                marry_room_paid INTEGER NOT NULL DEFAULT 0,
                marry_log_channel_id INTEGER,
                personal_role_anchor_id INTEGER,
                personal_role_max_holders INTEGER NOT NULL DEFAULT 5,
                personal_room_category_id INTEGER,
                personal_room_default_limit INTEGER NOT NULL DEFAULT 5,
                verify_male_role_id INTEGER,
                verify_female_role_id INTEGER,
                verify_unverify_role_id INTEGER,
                closes_requests_channel_id INTEGER,
                events_requests_channel_id INTEGER,
                mafia_requests_channel_id INTEGER,
                recruitment_log_channel_id INTEGER,
                recruitment_ping_role_id INTEGER
            );

            CREATE TABLE IF NOT EXISTS giveaways (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                message_id INTEGER,
                host_id INTEGER NOT NULL,
                prize TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                winners_count INTEGER NOT NULL DEFAULT 1,
                required_role_id INTEGER,
                ends_at INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                winner_ids TEXT NOT NULL DEFAULT '[]',
                created_at INTEGER NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_gw_msg
            ON giveaways (guild_id, message_id);

            CREATE INDEX IF NOT EXISTS idx_gw_active
            ON giveaways (status, ends_at);

            CREATE TABLE IF NOT EXISTS giveaway_entries (
                giveaway_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                joined_at INTEGER NOT NULL,
                PRIMARY KEY (giveaway_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS auctions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                message_id INTEGER,
                host_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                role_id INTEGER,
                start_price INTEGER NOT NULL,
                min_step INTEGER NOT NULL DEFAULT 100,
                current_bid INTEGER NOT NULL DEFAULT 0,
                highest_bidder_id INTEGER,
                ends_at INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at INTEGER NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_auc_active
            ON auctions (status, ends_at);

            CREATE TABLE IF NOT EXISTS auction_bids (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                auction_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                amount INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS marriages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user1_id INTEGER NOT NULL,
                user2_id INTEGER NOT NULL,
                married_at INTEGER NOT NULL,
                love_balance INTEGER NOT NULL DEFAULT 0,
                love_voice_seconds INTEGER NOT NULL DEFAULT 0,
                bio TEXT NOT NULL DEFAULT '',
                love_room_id INTEGER,
                love_room_name TEXT NOT NULL DEFAULT '',
                love_room_expires_at INTEGER,
                active INTEGER NOT NULL DEFAULT 1
            );

            CREATE INDEX IF NOT EXISTS idx_marry_users
            ON marriages (guild_id, active, user1_id, user2_id);

            CREATE TABLE IF NOT EXISTS personal_roles (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                owner_id INTEGER NOT NULL,
                role_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                color_hex TEXT NOT NULL DEFAULT '#99aab5',
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                UNIQUE(guild_id, role_id)
            );

            CREATE INDEX IF NOT EXISTS idx_proles_expiry
            ON personal_roles (active, expires_at);

            CREATE TABLE IF NOT EXISTS personal_role_holders (
                guild_id INTEGER NOT NULL,
                role_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                added_at INTEGER NOT NULL,
                PRIMARY KEY (guild_id, role_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS personal_rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                owner_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                user_limit INTEGER NOT NULL DEFAULT 5,
                is_locked INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                UNIQUE(guild_id, channel_id)
            );

            CREATE INDEX IF NOT EXISTS idx_prooms_expiry
            ON personal_rooms (active, expires_at);

            CREATE TABLE IF NOT EXISTS personal_room_members (
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, channel_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS recruitment_branches (
                guild_id INTEGER NOT NULL,
                branch_key TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                is_open INTEGER NOT NULL DEFAULT 1,
                log_channel_id INTEGER,
                ping_role_id INTEGER,
                questions TEXT NOT NULL DEFAULT '[]',
                PRIMARY KEY (guild_id, branch_key)
            );

            CREATE TABLE IF NOT EXISTS recruitment_applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                branch_key TEXT NOT NULL,
                answers TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'pending',
                reviewer_id INTEGER,
                reviewer_note TEXT,
                created_at INTEGER NOT NULL,
                reviewed_at INTEGER,
                channel_id INTEGER,
                message_id INTEGER
            );

            CREATE TABLE IF NOT EXISTS activity_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                details TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                reviewer_id INTEGER,
                created_at INTEGER NOT NULL,
                reviewed_at INTEGER,
                channel_id INTEGER,
                message_id INTEGER
            );
        ''')
        # Миграции для существующей базы noris_main.db
        async with db.execute("PRAGMA table_info(main_guild_settings)") as cur:
            mgs_cols = {r["name"] for r in await cur.fetchall()}
        if "marry_trigger_channel_id" not in mgs_cols:
            await db.execute("ALTER TABLE main_guild_settings ADD COLUMN marry_trigger_channel_id INTEGER")
        if "marry_room_paid" not in mgs_cols:
            await db.execute("ALTER TABLE main_guild_settings ADD COLUMN marry_room_paid INTEGER NOT NULL DEFAULT 0")

        async with db.execute("PRAGMA table_info(marriages)") as cur:
            mar_cols = {r["name"] for r in await cur.fetchall()}
        if "love_room_name" not in mar_cols:
            await db.execute("ALTER TABLE marriages ADD COLUMN love_room_name TEXT NOT NULL DEFAULT ''")

        await db.commit()


async def get_main_settings(guild_id: int) -> dict:
    async with db_session(MAIN_DB) as db:
        await db.execute("INSERT OR IGNORE INTO main_guild_settings (guild_id) VALUES (?)", (guild_id,))
        await db.commit()
        async with db.execute("SELECT * FROM main_guild_settings WHERE guild_id = ?", (guild_id,)) as cur:
            row = await cur.fetchone()
    return dict(row)


async def update_main_settings(guild_id: int, **kwargs) -> dict:
    updates = {k: v for k, v in kwargs.items() if k in GUILD_SETTINGS_COLUMNS}
    if not updates:
        return await get_main_settings(guild_id)
    async with db_session(MAIN_DB) as db:
        await db.execute("INSERT OR IGNORE INTO main_guild_settings (guild_id) VALUES (?)", (guild_id,))
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(
            f"UPDATE main_guild_settings SET {set_clause} WHERE guild_id = ?",
            (*updates.values(), guild_id),
        )
        await db.commit()
        async with db.execute("SELECT * FROM main_guild_settings WHERE guild_id = ?", (guild_id,)) as cur:
            row = await cur.fetchone()
    return dict(row)


# ==============================================================================
# Giveaways CRUD
# ==============================================================================

async def create_giveaway(
    guild_id: int,
    channel_id: int,
    host_id: int,
    *,
    prize: str,
    description: str,
    winners_count: int,
    ends_at: int,
    required_role_id: int | None = None,
) -> dict:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        cur = await db.execute(
            '''
            INSERT INTO giveaways (
                guild_id, channel_id, host_id, prize, description,
                winners_count, required_role_id, ends_at, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
            ''',
            (guild_id, channel_id, host_id, prize.strip(), description.strip(), max(1, winners_count), required_role_id, ends_at, now),
        )
        gw_id = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM giveaways WHERE id = ?", (gw_id,)) as cur2:
            return dict(await cur2.fetchone())


async def set_giveaway_message(gw_id: int, message_id: int):
    async with db_session(MAIN_DB) as db:
        await db.execute("UPDATE giveaways SET message_id = ? WHERE id = ?", (message_id, gw_id))
        await db.commit()


async def get_giveaway(gw_id: int) -> dict | None:
    async with db_session(MAIN_DB) as db:
        async with db.execute("SELECT * FROM giveaways WHERE id = ?", (gw_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_giveaway_by_message(guild_id: int, message_id: int) -> dict | None:
    async with db_session(MAIN_DB) as db:
        async with db.execute(
            "SELECT * FROM giveaways WHERE guild_id = ? AND message_id = ?",
            (guild_id, message_id),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def toggle_giveaway_entry(gw_id: int, user_id: int) -> tuple[bool, int]:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT 1 FROM giveaway_entries WHERE giveaway_id = ? AND user_id = ?",
            (gw_id, user_id),
        ) as cur:
            exists = await cur.fetchone()
        if exists:
            await db.execute("DELETE FROM giveaway_entries WHERE giveaway_id = ? AND user_id = ?", (gw_id, user_id))
            joined = False
        else:
            await db.execute(
                "INSERT INTO giveaway_entries (giveaway_id, user_id, joined_at) VALUES (?, ?, ?)",
                (gw_id, user_id, now),
            )
            joined = True
        async with db.execute("SELECT COUNT(*) AS cnt FROM giveaway_entries WHERE giveaway_id = ?", (gw_id,)) as cur:
            cnt = int((await cur.fetchone())["cnt"])
        await db.commit()
    return joined, cnt


async def get_giveaway_entries(gw_id: int) -> list[int]:
    async with db_session(MAIN_DB) as db:
        async with db.execute("SELECT user_id FROM giveaway_entries WHERE giveaway_id = ?", (gw_id,)) as cur:
            return [int(r["user_id"]) for r in await cur.fetchall()]


async def count_giveaway_entries(gw_id: int) -> int:
    async with db_session(MAIN_DB) as db:
        async with db.execute("SELECT COUNT(*) AS cnt FROM giveaway_entries WHERE giveaway_id = ?", (gw_id,)) as cur:
            return int((await cur.fetchone())["cnt"])


async def update_giveaway(gw_id: int, **kwargs) -> dict | None:
    allowed = {"ends_at", "status", "winner_ids", "winners_count", "prize", "description"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return await get_giveaway(gw_id)
    if "winner_ids" in updates and isinstance(updates["winner_ids"], list):
        updates["winner_ids"] = json.dumps(updates["winner_ids"])
    async with db_session(MAIN_DB) as db:
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(f"UPDATE giveaways SET {set_clause} WHERE id = ?", (*updates.values(), gw_id))
        await db.commit()
        async with db.execute("SELECT * FROM giveaways WHERE id = ?", (gw_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def list_expired_giveaways() -> list[dict]:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        async with db.execute(
            "SELECT * FROM giveaways WHERE status = 'active' AND ends_at <= ?",
            (now,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


# ==============================================================================
# Auctions CRUD
# ==============================================================================

async def create_auction(
    guild_id: int,
    channel_id: int,
    host_id: int,
    *,
    title: str,
    description: str,
    start_price: int,
    min_step: int,
    ends_at: int,
    role_id: int | None = None,
) -> dict:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        cur = await db.execute(
            '''
            INSERT INTO auctions (
                guild_id, channel_id, host_id, title, description, role_id,
                start_price, min_step, current_bid, ends_at, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 'active', ?)
            ''',
            (guild_id, channel_id, host_id, title.strip(), description.strip(), role_id, max(1, start_price), max(1, min_step), ends_at, now),
        )
        auc_id = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM auctions WHERE id = ?", (auc_id,)) as cur2:
            return dict(await cur2.fetchone())


async def set_auction_message(auc_id: int, message_id: int):
    async with db_session(MAIN_DB) as db:
        await db.execute("UPDATE auctions SET message_id = ? WHERE id = ?", (message_id, auc_id))
        await db.commit()


async def get_auction(auc_id: int) -> dict | None:
    async with db_session(MAIN_DB) as db:
        async with db.execute("SELECT * FROM auctions WHERE id = ?", (auc_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def list_guild_auctions(guild_id: int, *, active_only: bool = True) -> list[dict]:
    async with db_session(MAIN_DB) as db:
        q = "SELECT * FROM auctions WHERE guild_id = ?"
        if active_only:
            q += " AND status = 'active'"
        q += " ORDER BY id DESC LIMIT 25"
        async with db.execute(q, (guild_id,)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def list_expired_auctions() -> list[dict]:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        async with db.execute("SELECT * FROM auctions WHERE status = 'active' AND ends_at <= ?", (now,)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def place_auction_bid_record(auc_id: int, user_id: int, amount: int) -> tuple[dict | None, int | None, int]:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute("SELECT * FROM auctions WHERE id = ? AND status = 'active'", (auc_id,)) as cur:
            row = await cur.fetchone()
        if not row or now >= int(row["ends_at"]):
            await db.commit()
            return None, None, 0

        prev_bidder = row["highest_bidder_id"]
        prev_bid = int(row["current_bid"])
        min_required = int(row["start_price"]) if prev_bid == 0 else (prev_bid + int(row["min_step"]))
        if amount < min_required:
            await db.commit()
            return None, None, 0

        await db.execute(
            "UPDATE auctions SET current_bid = ?, highest_bidder_id = ? WHERE id = ?",
            (amount, user_id, auc_id),
        )
        await db.execute(
            "INSERT INTO auction_bids (auction_id, user_id, amount, created_at) VALUES (?, ?, ?, ?)",
            (auc_id, user_id, amount, now),
        )
        await db.commit()
        async with db.execute("SELECT * FROM auctions WHERE id = ?", (auc_id,)) as cur2:
            updated = dict(await cur2.fetchone())
    return updated, (int(prev_bidder) if prev_bidder else None), prev_bid


async def set_auction_status(auc_id: int, status: str) -> dict | None:
    async with db_session(MAIN_DB) as db:
        await db.execute("UPDATE auctions SET status = ? WHERE id = ?", (status, auc_id))
        await db.commit()
        async with db.execute("SELECT * FROM auctions WHERE id = ?", (auc_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


# ==============================================================================
# Marriages CRUD
# ==============================================================================

async def get_user_marriage(guild_id: int, user_id: int) -> dict | None:
    async with db_session(MAIN_DB) as db:
        async with db.execute(
            '''
            SELECT * FROM marriages
            WHERE guild_id = ? AND active = 1 AND (user1_id = ? OR user2_id = ?)
            LIMIT 1
            ''',
            (guild_id, user_id, user_id),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def list_active_marriages(guild_id: int) -> list[dict]:
    async with db_session(MAIN_DB) as db:
        async with db.execute(
            "SELECT * FROM marriages WHERE guild_id = ? AND active = 1 ORDER BY married_at ASC",
            (guild_id,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def create_marriage(guild_id: int, user1_id: int, user2_id: int) -> dict:
    now = int(time.time())
    u1, u2 = sorted((user1_id, user2_id))
    async with db_session(MAIN_DB) as db:
        cur = await db.execute(
            "INSERT INTO marriages (guild_id, user1_id, user2_id, married_at, active) VALUES (?, ?, ?, ?, 1)",
            (guild_id, u1, u2, now),
        )
        mid = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM marriages WHERE id = ?", (mid,)) as cur2:
            return dict(await cur2.fetchone())


async def delete_marriage(marriage_id: int) -> dict | None:
    async with db_session(MAIN_DB) as db:
        async with db.execute("SELECT * FROM marriages WHERE id = ?", (marriage_id,)) as cur:
            row = await cur.fetchone()
        if not row:
            return None
        await db.execute("UPDATE marriages SET active = 0 WHERE id = ?", (marriage_id,))
        await db.commit()
    return dict(row)


async def update_marriage(marriage_id: int, **kwargs) -> dict | None:
    allowed = {"love_balance", "love_voice_seconds", "bio", "love_room_id", "love_room_name", "love_room_expires_at"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return None
    async with db_session(MAIN_DB) as db:
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(f"UPDATE marriages SET {set_clause} WHERE id = ?", (*updates.values(), marriage_id))
        await db.commit()
        async with db.execute("SELECT * FROM marriages WHERE id = ?", (marriage_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_marriage_by_room_id(guild_id: int, channel_id: int) -> dict | None:
    async with db_session(MAIN_DB) as db:
        async with db.execute(
            "SELECT * FROM marriages WHERE guild_id = ? AND love_room_id = ? AND active = 1 LIMIT 1",
            (guild_id, channel_id),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def add_marriage_voice(marriage_id: int, seconds: int):
    if seconds <= 0:
        return
    async with db_session(MAIN_DB) as db:
        await db.execute(
            "UPDATE marriages SET love_voice_seconds = love_voice_seconds + ? WHERE id = ? AND active = 1",
            (seconds, marriage_id),
        )
        await db.commit()


# ==============================================================================
# Personal Roles CRUD
# ==============================================================================

async def create_personal_role(
    guild_id: int,
    owner_id: int,
    role_id: int,
    name: str,
    color_hex: str,
    expires_at: int,
) -> dict:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        cur = await db.execute(
            '''
            INSERT INTO personal_roles (guild_id, owner_id, role_id, name, color_hex, created_at, expires_at, active)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            ''',
            (guild_id, owner_id, role_id, name, color_hex, now, expires_at),
        )
        rid = int(cur.lastrowid)
        await db.execute(
            "INSERT OR IGNORE INTO personal_role_holders (guild_id, role_id, user_id, added_at) VALUES (?, ?, ?, ?)",
            (guild_id, role_id, owner_id, now),
        )
        await db.commit()
        async with db.execute("SELECT * FROM personal_roles WHERE id = ?", (rid,)) as cur2:
            return dict(await cur2.fetchone())


async def get_personal_role_by_owner(guild_id: int, owner_id: int) -> dict | None:
    async with db_session(MAIN_DB) as db:
        async with db.execute(
            "SELECT * FROM personal_roles WHERE guild_id = ? AND owner_id = ? AND active = 1 ORDER BY id DESC LIMIT 1",
            (guild_id, owner_id),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_personal_role_by_role_id(guild_id: int, role_id: int) -> dict | None:
    async with db_session(MAIN_DB) as db:
        async with db.execute(
            "SELECT * FROM personal_roles WHERE guild_id = ? AND role_id = ? AND active = 1",
            (guild_id, role_id),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def update_personal_role(guild_id: int, role_id: int, **kwargs):
    allowed = {"name", "color_hex", "expires_at", "active"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return
    async with db_session(MAIN_DB) as db:
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(
            f"UPDATE personal_roles SET {set_clause} WHERE guild_id = ? AND role_id = ?",
            (*updates.values(), guild_id, role_id),
        )
        await db.commit()


async def get_role_holders(guild_id: int, role_id: int) -> list[int]:
    async with db_session(MAIN_DB) as db:
        async with db.execute(
            "SELECT user_id FROM personal_role_holders WHERE guild_id = ? AND role_id = ?",
            (guild_id, role_id),
        ) as cur:
            return [int(r["user_id"]) for r in await cur.fetchall()]


async def set_role_holder(guild_id: int, role_id: int, user_id: int, present: bool):
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        if present:
            await db.execute(
                "INSERT OR IGNORE INTO personal_role_holders (guild_id, role_id, user_id, added_at) VALUES (?, ?, ?, ?)",
                (guild_id, role_id, user_id, now),
            )
        else:
            await db.execute(
                "DELETE FROM personal_role_holders WHERE guild_id = ? AND role_id = ? AND user_id = ?",
                (guild_id, role_id, user_id),
            )
        await db.commit()


async def list_expired_personal_roles() -> list[dict]:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        async with db.execute("SELECT * FROM personal_roles WHERE active = 1 AND expires_at <= ?", (now,)) as cur:
            return [dict(r) for r in await cur.fetchall()]


# ==============================================================================
# Personal Rooms CRUD
# ==============================================================================

async def create_personal_room(
    guild_id: int,
    owner_id: int,
    channel_id: int,
    name: str,
    user_limit: int,
    expires_at: int,
) -> dict:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        cur = await db.execute(
            '''
            INSERT INTO personal_rooms (guild_id, owner_id, channel_id, name, user_limit, is_locked, created_at, expires_at, active)
            VALUES (?, ?, ?, ?, ?, 0, ?, ?, 1)
            ''',
            (guild_id, owner_id, channel_id, name, user_limit, now, expires_at),
        )
        rid = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM personal_rooms WHERE id = ?", (rid,)) as cur2:
            return dict(await cur2.fetchone())


async def get_personal_room_by_owner(guild_id: int, owner_id: int) -> dict | None:
    async with db_session(MAIN_DB) as db:
        async with db.execute(
            "SELECT * FROM personal_rooms WHERE guild_id = ? AND owner_id = ? AND active = 1 ORDER BY id DESC LIMIT 1",
            (guild_id, owner_id),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_personal_room_by_channel(guild_id: int, channel_id: int) -> dict | None:
    async with db_session(MAIN_DB) as db:
        async with db.execute(
            "SELECT * FROM personal_rooms WHERE guild_id = ? AND channel_id = ? AND active = 1",
            (guild_id, channel_id),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def update_personal_room(guild_id: int, channel_id: int, **kwargs):
    allowed = {"name", "user_limit", "is_locked", "expires_at", "active"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return
    async with db_session(MAIN_DB) as db:
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(
            f"UPDATE personal_rooms SET {set_clause} WHERE guild_id = ? AND channel_id = ?",
            (*updates.values(), guild_id, channel_id),
        )
        await db.commit()


async def get_room_members(guild_id: int, channel_id: int) -> list[int]:
    async with db_session(MAIN_DB) as db:
        async with db.execute(
            "SELECT user_id FROM personal_room_members WHERE guild_id = ? AND channel_id = ?",
            (guild_id, channel_id),
        ) as cur:
            return [int(r["user_id"]) for r in await cur.fetchall()]


async def toggle_room_member(guild_id: int, channel_id: int, user_id: int) -> bool:
    async with db_session(MAIN_DB) as db:
        async with db.execute(
            "SELECT 1 FROM personal_room_members WHERE guild_id = ? AND channel_id = ? AND user_id = ?",
            (guild_id, channel_id, user_id),
        ) as cur:
            exists = await cur.fetchone()
        if exists:
            await db.execute(
                "DELETE FROM personal_room_members WHERE guild_id = ? AND channel_id = ? AND user_id = ?",
                (guild_id, channel_id, user_id),
            )
            added = False
        else:
            await db.execute(
                "INSERT INTO personal_room_members (guild_id, channel_id, user_id) VALUES (?, ?, ?)",
                (guild_id, channel_id, user_id),
            )
            added = True
        await db.commit()
    return added


async def list_expired_personal_rooms() -> list[dict]:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        async with db.execute("SELECT * FROM personal_rooms WHERE active = 1 AND expires_at <= ?", (now,)) as cur:
            return [dict(r) for r in await cur.fetchall()]


# ==============================================================================
# Recruitments & Activity Requests CRUD
# ==============================================================================

DEFAULT_RECRUITMENT_BRANCHES = [
    ("moderator", "Moderator", "Поддержание порядка в чатах и голосовых каналах сервера."),
    ("support", "Support", "Верификация новых участников и помощь пользователям."),
    ("creative", "Creative", "Афиши, оформление и творческая активность сервера."),
    ("closemod", "Closemod", "Организация и проведение клозов по играм."),
    ("eventsmod", "Eventsmod", "Проведение развлекательных ивентов и мини-игр."),
    ("mafiamod", "Mafiamod", "Ведение игр в Мафию и судейство столов."),
]


async def ensure_recruitment_branches(guild_id: int) -> list[dict]:
    async with db_session(MAIN_DB) as db:
        for key, title, desc in DEFAULT_RECRUITMENT_BRANCHES:
            await db.execute(
                '''
                INSERT OR IGNORE INTO recruitment_branches (guild_id, branch_key, title, description, is_open)
                VALUES (?, ?, ?, ?, 1)
                ''',
                (guild_id, key, title, desc),
            )
        await db.commit()
        async with db.execute(
            "SELECT * FROM recruitment_branches WHERE guild_id = ? ORDER BY branch_key ASC",
            (guild_id,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_recruitment_branch(guild_id: int, branch_key: str) -> dict | None:
    await ensure_recruitment_branches(guild_id)
    async with db_session(MAIN_DB) as db:
        async with db.execute(
            "SELECT * FROM recruitment_branches WHERE guild_id = ? AND branch_key = ?",
            (guild_id, branch_key),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def update_recruitment_branch(guild_id: int, branch_key: str, **kwargs):
    allowed = {"title", "description", "is_open", "log_channel_id", "ping_role_id", "questions"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return
    if "questions" in updates and isinstance(updates["questions"], list):
        updates["questions"] = json.dumps(updates["questions"], ensure_ascii=False)
    await ensure_recruitment_branches(guild_id)
    async with db_session(MAIN_DB) as db:
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(
            f"UPDATE recruitment_branches SET {set_clause} WHERE guild_id = ? AND branch_key = ?",
            (*updates.values(), guild_id, branch_key),
        )
        await db.commit()


async def create_recruitment_application(
    guild_id: int,
    user_id: int,
    branch_key: str,
    answers: list[tuple[str, str]],
) -> dict:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        cur = await db.execute(
            '''
            INSERT INTO recruitment_applications (guild_id, user_id, branch_key, answers, status, created_at)
            VALUES (?, ?, ?, ?, 'pending', ?)
            ''',
            (guild_id, user_id, branch_key, json.dumps(answers, ensure_ascii=False), now),
        )
        app_id = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM recruitment_applications WHERE id = ?", (app_id,)) as cur2:
            return dict(await cur2.fetchone())


async def set_application_message(app_id: int, channel_id: int, message_id: int):
    async with db_session(MAIN_DB) as db:
        await db.execute(
            "UPDATE recruitment_applications SET channel_id = ?, message_id = ? WHERE id = ?",
            (channel_id, message_id, app_id),
        )
        await db.commit()


async def get_application(app_id: int) -> dict | None:
    async with db_session(MAIN_DB) as db:
        async with db.execute("SELECT * FROM recruitment_applications WHERE id = ?", (app_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def decide_application(app_id: int, *, approve: bool, reviewer_id: int) -> dict | None:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM recruitment_applications WHERE id = ? AND status = 'pending'",
            (app_id,),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            await db.commit()
            return None
        new_status = "approved" if approve else "rejected"
        await db.execute(
            "UPDATE recruitment_applications SET status = ?, reviewer_id = ?, reviewed_at = ? WHERE id = ?",
            (new_status, reviewer_id, now, app_id),
        )
        await db.commit()
        async with db.execute("SELECT * FROM recruitment_applications WHERE id = ?", (app_id,)) as cur2:
            return dict(await cur2.fetchone())


async def create_activity_request(
    guild_id: int,
    user_id: int,
    category: str,
    title: str,
    details: str,
) -> dict:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        cur = await db.execute(
            '''
            INSERT INTO activity_requests (guild_id, user_id, category, title, details, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'pending', ?)
            ''',
            (guild_id, user_id, category, title.strip(), details.strip(), now),
        )
        req_id = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM activity_requests WHERE id = ?", (req_id,)) as cur2:
            return dict(await cur2.fetchone())


async def set_activity_request_message(req_id: int, channel_id: int, message_id: int):
    async with db_session(MAIN_DB) as db:
        await db.execute(
            "UPDATE activity_requests SET channel_id = ?, message_id = ? WHERE id = ?",
            (channel_id, message_id, req_id),
        )
        await db.commit()


async def get_activity_request(req_id: int) -> dict | None:
    async with db_session(MAIN_DB) as db:
        async with db.execute("SELECT * FROM activity_requests WHERE id = ?", (req_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def list_activity_requests(guild_id: int, category: str, *, pending_only: bool = False) -> list[dict]:
    async with db_session(MAIN_DB) as db:
        q = "SELECT * FROM activity_requests WHERE guild_id = ? AND category = ?"
        if pending_only:
            q += " AND status = 'pending'"
        q += " ORDER BY id DESC LIMIT 20"
        async with db.execute(q, (guild_id, category)) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def decide_activity_request(req_id: int, *, approve: bool, reviewer_id: int) -> dict | None:
    now = int(time.time())
    async with db_session(MAIN_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM activity_requests WHERE id = ? AND status = 'pending'",
            (req_id,),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            await db.commit()
            return None
        new_status = "approved" if approve else "rejected"
        await db.execute(
            "UPDATE activity_requests SET status = ?, reviewer_id = ?, reviewed_at = ? WHERE id = ?",
            (new_status, reviewer_id, now, req_id),
        )
        await db.commit()
        async with db.execute("SELECT * FROM activity_requests WHERE id = ?", (req_id,)) as cur2:
            return dict(await cur2.fetchone())
