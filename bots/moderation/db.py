import time
from core.database import get_db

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
    "remark_duration_seconds",
    "warn_duration_seconds",
}

ALLOWED_STAFF_STAT_FIELDS = {
    "verifications_count",
    "denials_count",
    "tickets_count",
    "bans_count",
    "voice_mutes_count",
    "text_mutes_count",
    "remarks_count",
    "calls_count",
    "reports_count",
    "suspensions_count",
    "points",
    "supcoins",
    "salary",
    "warns",
    "verbal_warns",
    "voice_seconds",
}


async def init_mod_db():
    db = await get_db(MOD_DB)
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

        CREATE TABLE IF NOT EXISTS staff_profiles (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            branch TEXT NOT NULL,
            staff_number INTEGER NOT NULL,
            joined_at INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'Неактивен',
            level INTEGER NOT NULL DEFAULT 1,
            supcoins INTEGER NOT NULL DEFAULT 0,
            rating REAL NOT NULL DEFAULT 5.0,
            points INTEGER NOT NULL DEFAULT 0,
            salary INTEGER NOT NULL DEFAULT 0,
            warns INTEGER NOT NULL DEFAULT 0,
            verbal_warns INTEGER NOT NULL DEFAULT 0,
            verifications_count INTEGER NOT NULL DEFAULT 0,
            denials_count INTEGER NOT NULL DEFAULT 0,
            tickets_count INTEGER NOT NULL DEFAULT 0,
            bans_count INTEGER NOT NULL DEFAULT 0,
            voice_mutes_count INTEGER NOT NULL DEFAULT 0,
            text_mutes_count INTEGER NOT NULL DEFAULT 0,
            remarks_count INTEGER NOT NULL DEFAULT 0,
            calls_count INTEGER NOT NULL DEFAULT 0,
            reports_count INTEGER NOT NULL DEFAULT 0,
            suspensions_count INTEGER NOT NULL DEFAULT 0,
            voice_seconds INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (guild_id, user_id, branch)
        );
    ''')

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

    await db.execute(
        "UPDATE mod_config SET remark_duration_seconds = ? WHERE remark_duration_seconds IS NULL",
        (DEFAULT_REMARK_DURATION,),
    )
    await db.execute(
        "UPDATE mod_config SET warn_duration_seconds = ? WHERE warn_duration_seconds IS NULL",
        (DEFAULT_WARN_DURATION,),
    )

    async with db.execute("PRAGMA table_info(active_punishments)") as cur:
        existing_pun_cols = {row["name"] for row in await cur.fetchall()}

    if "revoked" not in existing_pun_cols:
        await db.execute("ALTER TABLE active_punishments ADD COLUMN revoked INTEGER NOT NULL DEFAULT 0")

    await db.commit()
    await db.close()


async def get_mod_config(guild_id: int) -> dict:
    db = await get_db(MOD_DB)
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
    await db.close()
    data = dict(row)
    if not data.get("remark_duration_seconds"):
        data["remark_duration_seconds"] = DEFAULT_REMARK_DURATION
    if not data.get("warn_duration_seconds"):
        data["warn_duration_seconds"] = DEFAULT_WARN_DURATION
    return data


async def update_mod_config(guild_id: int, **kwargs):
    updates = {k: v for k, v in kwargs.items() if k in CONFIG_COLUMNS}
    if not updates:
        return
    db = await get_db(MOD_DB)
    await db.execute(
        '''
        INSERT OR IGNORE INTO mod_config (guild_id, remark_duration_seconds, warn_duration_seconds)
        VALUES (?, ?, ?)
        ''',
        (guild_id, DEFAULT_REMARK_DURATION, DEFAULT_WARN_DURATION),
    )
    set_clause = ", ".join(f"{col} = ?" for col in updates)
    values = list(updates.values()) + [guild_id]
    await db.execute(f"UPDATE mod_config SET {set_clause} WHERE guild_id = ?", values)
    await db.commit()
    await db.close()


async def ensure_staff_profile(guild_id: int, user_id: int, branch: str) -> dict:
    db = await get_db(MOD_DB)
    async with db.execute(
        "SELECT * FROM staff_profiles WHERE guild_id = ? AND user_id = ? AND branch = ?",
        (guild_id, user_id, branch),
    ) as cur:
        existing = await cur.fetchone()

    if existing:
        await db.close()
        return dict(existing)

    async with db.execute(
        "SELECT COALESCE(MAX(staff_number), 0) + 1 AS next_num FROM staff_profiles WHERE guild_id = ? AND branch = ?",
        (guild_id, branch),
    ) as cur:
        num_row = await cur.fetchone()
    next_num = int(num_row["next_num"]) if num_row else 1

    now = int(time.time())
    await db.execute(
        '''
        INSERT INTO staff_profiles (guild_id, user_id, branch, staff_number, joined_at)
        VALUES (?, ?, ?, ?, ?)
        ''',
        (guild_id, user_id, branch, next_num, now),
    )
    await db.commit()

    async with db.execute(
        "SELECT * FROM staff_profiles WHERE guild_id = ? AND user_id = ? AND branch = ?",
        (guild_id, user_id, branch),
    ) as cur:
        created = await cur.fetchone()
    await db.close()
    return dict(created)


async def increment_staff_stat(guild_id: int, user_id: int, branch: str, field: str, delta: int = 1):
    if field not in ALLOWED_STAFF_STAT_FIELDS:
        return
    await ensure_staff_profile(guild_id, user_id, branch)
    db = await get_db(MOD_DB)
    await db.execute(
        f"UPDATE staff_profiles SET {field} = {field} + ? WHERE guild_id = ? AND user_id = ? AND branch = ?",
        (delta, guild_id, user_id, branch),
    )
    await db.commit()
    await db.close()


async def get_user_active_punishments(guild_id: int, user_id: int) -> list[dict]:
    db = await get_db(MOD_DB)
    async with db.execute(
        '''
        SELECT * FROM active_punishments
        WHERE guild_id = ? AND user_id = ? AND active = 1
        ORDER BY id ASC
        ''',
        (guild_id, user_id),
    ) as cur:
        rows = [dict(r) for r in await cur.fetchall()]
    await db.close()
    return rows


async def count_active_warns(guild_id: int, user_id: int) -> int:
    db = await get_db(MOD_DB)
    async with db.execute(
        '''
        SELECT COUNT(*) AS cnt FROM active_punishments
        WHERE guild_id = ? AND user_id = ? AND punishment_type = 'warn' AND active = 1
        ''',
        (guild_id, user_id),
    ) as cur:
        row = await cur.fetchone()
    await db.close()
    return int(row["cnt"]) if row else 0


async def count_daily_mutes(guild_id: int, user_id: int, window_seconds: int = 86400) -> int:
    cutoff = int(time.time()) - window_seconds
    db = await get_db(MOD_DB)
    async with db.execute(
        '''
        SELECT COUNT(*) AS cnt FROM active_punishments
        WHERE guild_id = ? AND user_id = ?
          AND punishment_type IN ('c.mute', 'v.mute')
          AND revoked = 0
          AND issued_at >= ?
        ''',
        (guild_id, user_id, cutoff),
    ) as cur:
        row = await cur.fetchone()
    await db.close()
    return int(row["cnt"]) if row else 0


async def clear_active_warns(guild_id: int, user_id: int):
    db = await get_db(MOD_DB)
    await db.execute(
        '''
        UPDATE active_punishments
        SET active = 0
        WHERE guild_id = ? AND user_id = ? AND punishment_type = 'warn' AND active = 1
        ''',
        (guild_id, user_id),
    )
    await db.commit()
    await db.close()


async def create_punishment(
    guild_id: int,
    user_id: int,
    moderator_id: int,
    punishment_type: str,
    reason: str,
    expires_at: int | None,
) -> int:
    db = await get_db(MOD_DB)
    if punishment_type != "warn":
        await db.execute(
            '''
            UPDATE active_punishments
            SET active = 0
            WHERE guild_id = ? AND user_id = ? AND punishment_type = ? AND active = 1
            ''',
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
    punishment_id = cur.lastrowid
    await db.commit()
    await db.close()
    return int(punishment_id)


async def deactivate_punishment_by_type(guild_id: int, user_id: int, punishment_type: str) -> dict | None:
    db = await get_db(MOD_DB)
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
        UPDATE active_punishments
        SET active = 0, revoked = 1
        WHERE guild_id = ? AND user_id = ? AND punishment_type = ? AND active = 1
        ''',
        (guild_id, user_id, punishment_type),
    )
    await db.commit()
    await db.close()
    return dict(row) if row else None


async def remove_one_warn(guild_id: int, user_id: int) -> dict | None:
    db = await get_db(MOD_DB)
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
        await db.close()
        return None

    await db.execute("UPDATE active_punishments SET active = 0, revoked = 1 WHERE id = ?", (row["id"],))
    await db.commit()
    await db.close()
    return dict(row)
