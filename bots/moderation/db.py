import time
from core.database import db_session

MOD_DB = "moderation.db"

DEFAULT_REMARK_DURATION = 86400   # 1 день
DEFAULT_WARN_DURATION = 604800    # 7 дней

CONFIG_COLUMNS = {
    "unverify_role_id",
    "male_role_id",
    "female_role_id",
    "denial_role_id",
    "support_role_id",
    "moderator_role_id",
    "ban_role_id",
    "cmute_role_id",
    "vmute_role_id",
    "remark_role_id",
    "log_ban_thread_id",
    "log_cmute_thread_id",
    "log_vmute_thread_id",
    "log_remark_thread_id",
    "log_warn_thread_id",
    "log_verify_thread_id",
    "log_denial_thread_id",
    "log_gender_thread_id",
    "log_unpunish_thread_id",
    "log_suspend_thread_id",
    "log_reports_channel_id",
    "log_appeals_channel_id",
    "log_calls_channel_id",
    "calls_voice_category_id",
    "log_mod_vacation_thread_id",
    "log_sup_vacation_thread_id",
    "remark_duration_seconds",
    "warn_duration_seconds",
}

PRIVATE_CONFIG_COLUMNS = {
    "trigger_channel_id",
    "category_id",
    "control_channel_id",
    "default_name",
    "default_limit",
    "enabled",
}


async def init_mod_db():
    async with db_session(MOD_DB) as db:
        await db.executescript('''
            CREATE TABLE IF NOT EXISTS mod_config (
                guild_id INTEGER PRIMARY KEY,
                unverify_role_id INTEGER,
                male_role_id INTEGER,
                female_role_id INTEGER,
                denial_role_id INTEGER,
                support_role_id INTEGER,
                moderator_role_id INTEGER,
                ban_role_id INTEGER,
                cmute_role_id INTEGER,
                vmute_role_id INTEGER,
                remark_role_id INTEGER,
                log_ban_thread_id INTEGER,
                log_cmute_thread_id INTEGER,
                log_vmute_thread_id INTEGER,
                log_remark_thread_id INTEGER,
                log_warn_thread_id INTEGER,
                log_verify_thread_id INTEGER,
                log_denial_thread_id INTEGER,
                log_gender_thread_id INTEGER,
                log_unpunish_thread_id INTEGER,
                log_suspend_thread_id INTEGER,
                log_reports_channel_id INTEGER,
                log_appeals_channel_id INTEGER,
                log_calls_channel_id INTEGER,
                calls_voice_category_id INTEGER,
                log_mod_vacation_thread_id INTEGER,
                log_sup_vacation_thread_id INTEGER,
                remark_duration_seconds INTEGER DEFAULT 86400,
                warn_duration_seconds INTEGER DEFAULT 604800
            );

            CREATE TABLE IF NOT EXISTS active_punishments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                moderator_id INTEGER NOT NULL,
                punishment_type TEXT NOT NULL,
                reason TEXT NOT NULL,
                issued_at INTEGER NOT NULL,
                expires_at INTEGER,
                active INTEGER NOT NULL DEFAULT 1,
                revoked INTEGER NOT NULL DEFAULT 0,
                forum_thread_id INTEGER
            );

            CREATE INDEX IF NOT EXISTS idx_punishments_active
            ON active_punishments (guild_id, user_id, active);

            CREATE INDEX IF NOT EXISTS idx_punishments_expiry
            ON active_punishments (active, expires_at);

            CREATE INDEX IF NOT EXISTS idx_punishments_daily_mutes
            ON active_punishments (guild_id, user_id, punishment_type, issued_at);

            CREATE INDEX IF NOT EXISTS idx_punishments_history
            ON active_punishments (guild_id, user_id, issued_at DESC, id DESC);

            -- Channel Suspensions (Отстранение от канала / /channel-unblock)
            CREATE TABLE IF NOT EXISTS channel_suspensions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                moderator_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                issued_at INTEGER NOT NULL,
                expires_at INTEGER,
                active INTEGER NOT NULL DEFAULT 1
            );

            CREATE INDEX IF NOT EXISTS idx_ch_susp_active
            ON channel_suspensions (guild_id, channel_id, user_id, active);

            CREATE INDEX IF NOT EXISTS idx_ch_susp_expiry
            ON channel_suspensions (active, expires_at);

            -- Whitelist (/whitelist-menu)
            CREATE TABLE IF NOT EXISTS mod_whitelist_users (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                added_by INTEGER NOT NULL,
                added_at INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS mod_whitelist_roles (
                guild_id INTEGER NOT NULL,
                role_id INTEGER NOT NULL,
                added_by INTEGER NOT NULL,
                added_at INTEGER NOT NULL,
                PRIMARY KEY (guild_id, role_id)
            );

            -- Reports (/report)
            CREATE TABLE IF NOT EXISTS mod_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                reporter_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                evidence TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'open',
                claimed_by INTEGER,
                resolved_by INTEGER,
                resolution TEXT,
                created_at INTEGER NOT NULL,
                resolved_at INTEGER,
                channel_id INTEGER,
                message_id INTEGER
            );

            -- Appeals (/appeals)
            CREATE TABLE IF NOT EXISTS mod_appeals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                punishment_info TEXT NOT NULL,
                reason TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                reviewer_id INTEGER,
                created_at INTEGER NOT NULL,
                reviewed_at INTEGER,
                channel_id INTEGER,
                message_id INTEGER
            );

            -- Calls (/spawn-calls)
            CREATE TABLE IF NOT EXISTS mod_calls (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                caller_id INTEGER NOT NULL,
                voice_channel_id INTEGER,
                topic TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                claimed_by INTEGER,
                created_at INTEGER NOT NULL,
                claimed_at INTEGER,
                channel_id INTEGER,
                message_id INTEGER
            );

            -- Private Voice Rooms (/privates-settings)
            CREATE TABLE IF NOT EXISTS private_voice_config (
                guild_id INTEGER PRIMARY KEY,
                trigger_channel_id INTEGER,
                category_id INTEGER,
                control_channel_id INTEGER,
                default_name TEXT NOT NULL DEFAULT 'Комната {user}',
                default_limit INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS private_voice_rooms (
                channel_id INTEGER PRIMARY KEY,
                guild_id INTEGER NOT NULL,
                owner_id INTEGER NOT NULL,
                is_locked INTEGER NOT NULL DEFAULT 0,
                is_hidden INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL
            );
        ''')

        # Миграции для старых БД moderation.db
        async with db.execute("PRAGMA table_info(mod_config)") as cur:
            existing_cfg_cols = {row["name"] for row in await cur.fetchall()}

        for col in CONFIG_COLUMNS:
            if col not in existing_cfg_cols:
                if col == "remark_duration_seconds":
                    await db.execute(f"ALTER TABLE mod_config ADD COLUMN {col} INTEGER DEFAULT {DEFAULT_REMARK_DURATION}")
                elif col == "warn_duration_seconds":
                    await db.execute(f"ALTER TABLE mod_config ADD COLUMN {col} INTEGER DEFAULT {DEFAULT_WARN_DURATION}")
                else:
                    await db.execute(f"ALTER TABLE mod_config ADD COLUMN {col} INTEGER")

        async with db.execute("PRAGMA table_info(active_punishments)") as cur:
            existing_pun_cols = {row["name"] for row in await cur.fetchall()}
        if "revoked" not in existing_pun_cols:
            await db.execute("ALTER TABLE active_punishments ADD COLUMN revoked INTEGER NOT NULL DEFAULT 0")

        await db.commit()


async def get_mod_config(guild_id: int) -> dict:
    async with db_session(MOD_DB) as db:
        await db.execute(
            '''
            INSERT OR IGNORE INTO mod_config (guild_id, remark_duration_seconds, warn_duration_seconds)
            VALUES (?, ?, ?)
            ''',
            (guild_id, DEFAULT_REMARK_DURATION, DEFAULT_WARN_DURATION),
        )
        await db.commit()
        async with db.execute("SELECT * FROM mod_config WHERE guild_id = ?", (guild_id,)) as cur:
            row = await cur.fetchone()
    data = dict(row)
    if not data.get("remark_duration_seconds"):
        data["remark_duration_seconds"] = DEFAULT_REMARK_DURATION
    if not data.get("warn_duration_seconds"):
        data["warn_duration_seconds"] = DEFAULT_WARN_DURATION
    return data


async def update_mod_config(guild_id: int, **kwargs) -> dict:
    updates = {k: v for k, v in kwargs.items() if k in CONFIG_COLUMNS}
    if not updates:
        return await get_mod_config(guild_id)
    async with db_session(MOD_DB) as db:
        await db.execute(
            '''
            INSERT OR IGNORE INTO mod_config (guild_id, remark_duration_seconds, warn_duration_seconds)
            VALUES (?, ?, ?)
            ''',
            (guild_id, DEFAULT_REMARK_DURATION, DEFAULT_WARN_DURATION),
        )
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(f"UPDATE mod_config SET {set_clause} WHERE guild_id = ?", (*updates.values(), guild_id))
        await db.commit()
        async with db.execute("SELECT * FROM mod_config WHERE guild_id = ?", (guild_id,)) as cur:
            row = await cur.fetchone()
    return dict(row)


# ==============================================================================
# Punishments CRUD
# ==============================================================================

async def get_user_active_punishments(guild_id: int, user_id: int) -> list[dict]:
    async with db_session(MOD_DB) as db:
        async with db.execute(
            '''
            SELECT * FROM active_punishments
            WHERE guild_id = ? AND user_id = ? AND active = 1
            ORDER BY id ASC
            ''',
            (guild_id, user_id),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_guild_active_punishments_map(guild_id: int) -> dict[int, list[dict]]:
    result: dict[int, list[dict]] = {}
    async with db_session(MOD_DB) as db:
        async with db.execute(
            "SELECT * FROM active_punishments WHERE guild_id = ? AND active = 1 ORDER BY id ASC",
            (guild_id,),
        ) as cur:
            for row in await cur.fetchall():
                item = dict(row)
                result.setdefault(item["user_id"], []).append(item)
    return result


async def has_active_punishment_of_type(guild_id: int, user_id: int, punishment_type: str) -> bool:
    async with db_session(MOD_DB) as db:
        async with db.execute(
            '''
            SELECT 1 FROM active_punishments
            WHERE guild_id = ? AND user_id = ? AND punishment_type = ? AND active = 1
            LIMIT 1
            ''',
            (guild_id, user_id, punishment_type),
        ) as cur:
            return (await cur.fetchone()) is not None


async def get_user_punishment_history(
    guild_id: int,
    user_id: int,
    *,
    limit: int = 3,
    offset: int = 0,
) -> tuple[list[dict], int]:
    async with db_session(MOD_DB) as db:
        async with db.execute(
            "SELECT COUNT(*) AS cnt FROM active_punishments WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            total = int((await cur.fetchone())["cnt"])
        async with db.execute(
            '''
            SELECT * FROM active_punishments
            WHERE guild_id = ? AND user_id = ?
            ORDER BY issued_at DESC, id DESC
            LIMIT ? OFFSET ?
            ''',
            (guild_id, user_id, limit, offset),
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
    return rows, total


async def delete_punishment_by_id(guild_id: int, punishment_id: int, user_id: int | None = None) -> dict | None:
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        if user_id is not None:
            q = "SELECT * FROM active_punishments WHERE id = ? AND guild_id = ? AND user_id = ?"
            params = (punishment_id, guild_id, user_id)
        else:
            q = "SELECT * FROM active_punishments WHERE id = ? AND guild_id = ?"
            params = (punishment_id, guild_id)
        async with db.execute(q, params) as cur:
            row = await cur.fetchone()
        if not row:
            await db.commit()
            return None
        await db.execute("DELETE FROM active_punishments WHERE id = ? AND guild_id = ?", (punishment_id, guild_id))
        await db.commit()
    return dict(row)


async def count_active_warns(guild_id: int, user_id: int) -> int:
    async with db_session(MOD_DB) as db:
        async with db.execute(
            "SELECT COUNT(*) AS cnt FROM active_punishments WHERE guild_id = ? AND user_id = ? AND punishment_type = 'warn' AND active = 1",
            (guild_id, user_id),
        ) as cur:
            return int((await cur.fetchone())["cnt"])


async def count_daily_mutes(guild_id: int, user_id: int, window_seconds: int = 86400) -> int:
    cutoff = int(time.time()) - window_seconds
    async with db_session(MOD_DB) as db:
        async with db.execute(
            '''
            SELECT COUNT(*) AS cnt FROM active_punishments
            WHERE guild_id = ? AND user_id = ?
              AND punishment_type IN ('c.mute', 'v.mute')
              AND revoked = 0 AND issued_at >= ?
            ''',
            (guild_id, user_id, cutoff),
        ) as cur:
            return int((await cur.fetchone())["cnt"])


async def clear_active_warns(guild_id: int, user_id: int):
    async with db_session(MOD_DB) as db:
        await db.execute(
            "UPDATE active_punishments SET active = 0 WHERE guild_id = ? AND user_id = ? AND punishment_type = 'warn' AND active = 1",
            (guild_id, user_id),
        )
        await db.commit()


async def create_punishment(
    guild_id: int,
    user_id: int,
    moderator_id: int,
    punishment_type: str,
    reason: str,
    expires_at: int | None,
) -> int:
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        if punishment_type != "warn":
            await db.execute(
                "UPDATE active_punishments SET active = 0 WHERE guild_id = ? AND user_id = ? AND punishment_type = ? AND active = 1",
                (guild_id, user_id, punishment_type),
            )
        now = int(time.time())
        cur = await db.execute(
            '''
            INSERT INTO active_punishments (
                guild_id, user_id, moderator_id, punishment_type, reason, issued_at, expires_at, active, revoked
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, 0)
            ''',
            (guild_id, user_id, moderator_id, punishment_type, reason, now, expires_at),
        )
        pid = int(cur.lastrowid)
        await db.commit()
    return pid


async def deactivate_punishment_by_type(guild_id: int, user_id: int, punishment_type: str) -> dict | None:
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            '''
            SELECT * FROM active_punishments
            WHERE guild_id = ? AND user_id = ? AND punishment_type = ? AND active = 1
            ORDER BY id DESC LIMIT 1
            ''',
            (guild_id, user_id, punishment_type),
        ) as cur:
            row = await cur.fetchone()
        await db.execute(
            '''
            UPDATE active_punishments SET active = 0, revoked = 1
            WHERE guild_id = ? AND user_id = ? AND punishment_type = ? AND active = 1
            ''',
            (guild_id, user_id, punishment_type),
        )
        await db.commit()
    return dict(row) if row else None


async def remove_one_warn(guild_id: int, user_id: int) -> dict | None:
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            '''
            SELECT * FROM active_punishments
            WHERE guild_id = ? AND user_id = ? AND punishment_type = 'warn' AND active = 1
            ORDER BY id DESC LIMIT 1
            ''',
            (guild_id, user_id),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            await db.commit()
            return None
        await db.execute("UPDATE active_punishments SET active = 0, revoked = 1 WHERE id = ?", (row["id"],))
        await db.commit()
    return dict(row)


# ==============================================================================
# Channel Suspensions CRUD
# ==============================================================================

async def create_channel_suspension(
    guild_id: int,
    channel_id: int,
    user_id: int,
    moderator_id: int,
    reason: str,
    expires_at: int | None,
) -> int:
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "UPDATE channel_suspensions SET active = 0 WHERE guild_id = ? AND channel_id = ? AND user_id = ? AND active = 1",
            (guild_id, channel_id, user_id),
        )
        cur = await db.execute(
            '''
            INSERT INTO channel_suspensions (guild_id, channel_id, user_id, moderator_id, reason, issued_at, expires_at, active)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            ''',
            (guild_id, channel_id, user_id, moderator_id, reason, now, expires_at),
        )
        sid = int(cur.lastrowid)
        await db.commit()
    return sid


async def deactivate_channel_suspension(guild_id: int, channel_id: int, user_id: int) -> bool:
    async with db_session(MOD_DB) as db:
        cur = await db.execute(
            "UPDATE channel_suspensions SET active = 0 WHERE guild_id = ? AND channel_id = ? AND user_id = ? AND active = 1",
            (guild_id, channel_id, user_id),
        )
        await db.commit()
        return (cur.rowcount or 0) > 0


async def pop_expired_channel_suspensions() -> list[dict]:
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM channel_suspensions WHERE active = 1 AND expires_at IS NOT NULL AND expires_at <= ?",
            (now,),
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
        for r in rows:
            await db.execute("UPDATE channel_suspensions SET active = 0 WHERE id = ?", (r["id"],))
        await db.commit()
    return rows


# ==============================================================================
# Whitelist CRUD
# ==============================================================================

async def get_mod_whitelist(guild_id: int) -> tuple[list[int], list[int]]:
    async with db_session(MOD_DB) as db:
        async with db.execute("SELECT user_id FROM mod_whitelist_users WHERE guild_id = ?", (guild_id,)) as cur:
            users = [int(r["user_id"]) for r in await cur.fetchall()]
        async with db.execute("SELECT role_id FROM mod_whitelist_roles WHERE guild_id = ?", (guild_id,)) as cur:
            roles = [int(r["role_id"]) for r in await cur.fetchall()]
    return users, roles


async def toggle_whitelist_user(guild_id: int, user_id: int, actor_id: int) -> bool:
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        async with db.execute(
            "SELECT 1 FROM mod_whitelist_users WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            exists = await cur.fetchone()
        if exists:
            await db.execute("DELETE FROM mod_whitelist_users WHERE guild_id = ? AND user_id = ?", (guild_id, user_id))
            added = False
        else:
            await db.execute(
                "INSERT INTO mod_whitelist_users (guild_id, user_id, added_by, added_at) VALUES (?, ?, ?, ?)",
                (guild_id, user_id, actor_id, now),
            )
            added = True
        await db.commit()
    return added


async def toggle_whitelist_role(guild_id: int, role_id: int, actor_id: int) -> bool:
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        async with db.execute(
            "SELECT 1 FROM mod_whitelist_roles WHERE guild_id = ? AND role_id = ?",
            (guild_id, role_id),
        ) as cur:
            exists = await cur.fetchone()
        if exists:
            await db.execute("DELETE FROM mod_whitelist_roles WHERE guild_id = ? AND role_id = ?", (guild_id, role_id))
            added = False
        else:
            await db.execute(
                "INSERT INTO mod_whitelist_roles (guild_id, role_id, added_by, added_at) VALUES (?, ?, ?, ?)",
                (guild_id, role_id, actor_id, now),
            )
            added = True
        await db.commit()
    return added


async def clear_mod_whitelist(guild_id: int):
    async with db_session(MOD_DB) as db:
        await db.execute("DELETE FROM mod_whitelist_users WHERE guild_id = ?", (guild_id,))
        await db.execute("DELETE FROM mod_whitelist_roles WHERE guild_id = ?", (guild_id,))
        await db.commit()


# ==============================================================================
# Reports, Appeals, Calls CRUD
# ==============================================================================

async def create_report(guild_id: int, reporter_id: int, target_id: int, reason: str, evidence: str = "") -> dict:
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        cur = await db.execute(
            '''
            INSERT INTO mod_reports (guild_id, reporter_id, target_id, reason, evidence, status, created_at)
            VALUES (?, ?, ?, ?, ?, 'open', ?)
            ''',
            (guild_id, reporter_id, target_id, reason.strip(), evidence.strip(), now),
        )
        rid = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM mod_reports WHERE id = ?", (rid,)) as cur2:
            return dict(await cur2.fetchone())


async def set_report_message(report_id: int, channel_id: int, message_id: int):
    async with db_session(MOD_DB) as db:
        await db.execute("UPDATE mod_reports SET channel_id = ?, message_id = ? WHERE id = ?", (channel_id, message_id, report_id))
        await db.commit()


async def get_report(report_id: int) -> dict | None:
    async with db_session(MOD_DB) as db:
        async with db.execute("SELECT * FROM mod_reports WHERE id = ?", (report_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def update_report(report_id: int, **kwargs) -> dict | None:
    allowed = {"status", "claimed_by", "resolved_by", "resolution", "resolved_at"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return await get_report(report_id)
    async with db_session(MOD_DB) as db:
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(f"UPDATE mod_reports SET {set_clause} WHERE id = ?", (*updates.values(), report_id))
        await db.commit()
        async with db.execute("SELECT * FROM mod_reports WHERE id = ?", (report_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def create_appeal(guild_id: int, user_id: int, punishment_info: str, reason: str) -> dict:
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        cur = await db.execute(
            '''
            INSERT INTO mod_appeals (guild_id, user_id, punishment_info, reason, status, created_at)
            VALUES (?, ?, ?, ?, 'pending', ?)
            ''',
            (guild_id, user_id, punishment_info.strip(), reason.strip(), now),
        )
        aid = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM mod_appeals WHERE id = ?", (aid,)) as cur2:
            return dict(await cur2.fetchone())


async def set_appeal_message(appeal_id: int, channel_id: int, message_id: int):
    async with db_session(MOD_DB) as db:
        await db.execute("UPDATE mod_appeals SET channel_id = ?, message_id = ? WHERE id = ?", (channel_id, message_id, appeal_id))
        await db.commit()


async def get_appeal(appeal_id: int) -> dict | None:
    async with db_session(MOD_DB) as db:
        async with db.execute("SELECT * FROM mod_appeals WHERE id = ?", (appeal_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def decide_appeal(appeal_id: int, *, approve: bool, reviewer_id: int) -> dict | None:
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute("SELECT * FROM mod_appeals WHERE id = ? AND status = 'pending'", (appeal_id,)) as cur:
            row = await cur.fetchone()
        if not row:
            await db.commit()
            return None
        st = "approved" if approve else "rejected"
        await db.execute(
            "UPDATE mod_appeals SET status = ?, reviewer_id = ?, reviewed_at = ? WHERE id = ?",
            (st, reviewer_id, now, appeal_id),
        )
        await db.commit()
        async with db.execute("SELECT * FROM mod_appeals WHERE id = ?", (appeal_id,)) as cur2:
            return dict(await cur2.fetchone())


async def create_call(guild_id: int, caller_id: int, voice_channel_id: int | None, topic: str) -> dict:
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        cur = await db.execute(
            '''
            INSERT INTO mod_calls (guild_id, caller_id, voice_channel_id, topic, status, created_at)
            VALUES (?, ?, ?, ?, 'open', ?)
            ''',
            (guild_id, caller_id, voice_channel_id, topic.strip(), now),
        )
        cid = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM mod_calls WHERE id = ?", (cid,)) as cur2:
            return dict(await cur2.fetchone())


async def set_call_message(call_id: int, channel_id: int, message_id: int):
    async with db_session(MOD_DB) as db:
        await db.execute("UPDATE mod_calls SET channel_id = ?, message_id = ? WHERE id = ?", (channel_id, message_id, call_id))
        await db.commit()


async def claim_call(call_id: int, mod_id: int) -> dict | None:
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute("SELECT * FROM mod_calls WHERE id = ? AND status = 'open'", (call_id,)) as cur:
            row = await cur.fetchone()
        if not row:
            await db.commit()
            return None
        await db.execute(
            "UPDATE mod_calls SET status = 'claimed', claimed_by = ?, claimed_at = ? WHERE id = ?",
            (mod_id, now, call_id),
        )
        await db.commit()
        async with db.execute("SELECT * FROM mod_calls WHERE id = ?", (call_id,)) as cur2:
            return dict(await cur2.fetchone())


# ==============================================================================
# Private Voice Rooms CRUD
# ==============================================================================

async def get_private_config(guild_id: int) -> dict:
    async with db_session(MOD_DB) as db:
        await db.execute("INSERT OR IGNORE INTO private_voice_config (guild_id) VALUES (?)", (guild_id,))
        await db.commit()
        async with db.execute("SELECT * FROM private_voice_config WHERE guild_id = ?", (guild_id,)) as cur:
            return dict(await cur.fetchone())


async def update_private_config(guild_id: int, **kwargs) -> dict:
    updates = {k: v for k, v in kwargs.items() if k in PRIVATE_CONFIG_COLUMNS}
    if not updates:
        return await get_private_config(guild_id)
    async with db_session(MOD_DB) as db:
        await db.execute("INSERT OR IGNORE INTO private_voice_config (guild_id) VALUES (?)", (guild_id,))
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(f"UPDATE private_voice_config SET {set_clause} WHERE guild_id = ?", (*updates.values(), guild_id))
        await db.commit()
        async with db.execute("SELECT * FROM private_voice_config WHERE guild_id = ?", (guild_id,)) as cur:
            return dict(await cur.fetchone())


async def register_private_room(channel_id: int, guild_id: int, owner_id: int):
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        await db.execute(
            '''
            INSERT OR REPLACE INTO private_voice_rooms (channel_id, guild_id, owner_id, is_locked, is_hidden, created_at)
            VALUES (?, ?, ?, 0, 0, ?)
            ''',
            (channel_id, guild_id, owner_id, now),
        )
        await db.commit()


async def get_private_room(channel_id: int) -> dict | None:
    async with db_session(MOD_DB) as db:
        async with db.execute("SELECT * FROM private_voice_rooms WHERE channel_id = ?", (channel_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def update_private_room(channel_id: int, **kwargs):
    allowed = {"owner_id", "is_locked", "is_hidden"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return
    async with db_session(MOD_DB) as db:
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(f"UPDATE private_voice_rooms SET {set_clause} WHERE channel_id = ?", (*updates.values(), channel_id))
        await db.commit()


async def delete_private_room(channel_id: int):
    async with db_session(MOD_DB) as db:
        await db.execute("DELETE FROM private_voice_rooms WHERE channel_id = ?", (channel_id,))
        await db.commit()
