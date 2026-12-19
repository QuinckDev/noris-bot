import time
from datetime import datetime, timedelta, timezone
from core.database import db_session

MOD_DB = "moderation.db"
MSK_TZ = timezone(timedelta(hours=3))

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
    "log_mod_vacation_thread_id",
    "log_sup_vacation_thread_id",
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

ALLOWED_STAFF_PROFILE_UPDATE_FIELDS = ALLOWED_STAFF_STAT_FIELDS | {
    "status",
    "level",
    "rating",
}


def get_msk_day_key(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(ts, tz=MSK_TZ) if ts is not None else datetime.now(MSK_TZ)
    return dt.strftime("%Y-%m-%d")


def get_current_week_day_keys() -> list[tuple[str, str]]:
    """Возвращает 7 пар (метка дня недели, YYYY-MM-DD) с Пн по Вс текущей недели по МСК."""
    labels = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    today = datetime.now(MSK_TZ).date()
    monday = today - timedelta(days=today.weekday())
    return [(labels[i], (monday + timedelta(days=i)).strftime("%Y-%m-%d")) for i in range(7)]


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

            CREATE TABLE IF NOT EXISTS staff_daily_activity (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                branch TEXT NOT NULL,
                day_key TEXT NOT NULL,
                points INTEGER NOT NULL DEFAULT 0,
                voice_seconds INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id, branch, day_key)
            );

            CREATE INDEX IF NOT EXISTS idx_staff_daily_lookup
            ON staff_daily_activity (guild_id, user_id, branch, day_key);

            CREATE TABLE IF NOT EXISTS staff_vacations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                branch TEXT NOT NULL,
                reason TEXT NOT NULL,
                duration_seconds INTEGER NOT NULL,
                requested_at INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                reviewed_by INTEGER,
                reviewed_at INTEGER,
                starts_at INTEGER,
                ends_at INTEGER,
                message_id INTEGER,
                channel_id INTEGER
            );

            CREATE INDEX IF NOT EXISTS idx_vacations_lookup
            ON staff_vacations (guild_id, user_id, branch, status);

            CREATE INDEX IF NOT EXISTS idx_vacations_expiry
            ON staff_vacations (status, ends_at);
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


async def update_mod_config(guild_id: int, **kwargs):
    updates = {k: v for k, v in kwargs.items() if k in CONFIG_COLUMNS}
    if not updates:
        return
    async with db_session(MOD_DB) as db:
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


async def get_staff_profile(guild_id: int, user_id: int, branch: str) -> dict | None:
    async with db_session(MOD_DB) as db:
        async with db.execute(
            "SELECT * FROM staff_profiles WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (guild_id, user_id, branch),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def ensure_staff_profile(guild_id: int, user_id: int, branch: str) -> dict:
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM staff_profiles WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (guild_id, user_id, branch),
        ) as cur:
            existing = await cur.fetchone()

        if existing:
            await db.commit()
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
            INSERT OR IGNORE INTO staff_profiles (guild_id, user_id, branch, staff_number, joined_at)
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
        return dict(created)


async def update_staff_profile_fields(guild_id: int, user_id: int, branch: str, **kwargs) -> dict:
    updates = {k: v for k, v in kwargs.items() if k in ALLOWED_STAFF_PROFILE_UPDATE_FIELDS}
    profile = await ensure_staff_profile(guild_id, user_id, branch)
    if not updates:
        return profile

    async with db_session(MOD_DB) as db:
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        values = list(updates.values()) + [guild_id, user_id, branch]
        await db.execute(
            f"UPDATE staff_profiles SET {set_clause} WHERE guild_id = ? AND user_id = ? AND branch = ?",
            values,
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM staff_profiles WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (guild_id, user_id, branch),
        ) as cur:
            row = await cur.fetchone()
    return dict(row)


async def add_staff_daily_activity(
    guild_id: int,
    user_id: int,
    branch: str,
    *,
    points_delta: int = 0,
    voice_delta: int = 0,
    day_key: str | None = None,
):
    if points_delta == 0 and voice_delta == 0:
        return
    key = day_key or get_msk_day_key()
    async with db_session(MOD_DB) as db:
        await db.execute(
            '''
            INSERT INTO staff_daily_activity (guild_id, user_id, branch, day_key, points, voice_seconds)
            VALUES (?, ?, ?, ?, MAX(0, ?), MAX(0, ?))
            ON CONFLICT(guild_id, user_id, branch, day_key) DO UPDATE SET
                points = MAX(0, points + excluded.points),
                voice_seconds = MAX(0, voice_seconds + excluded.voice_seconds)
            ''',
            (guild_id, user_id, branch, key, points_delta, voice_delta),
        )
        await db.commit()


async def adjust_staff_daily_points(
    guild_id: int,
    user_id: int,
    branch: str,
    points_delta: int,
    day_key: str | None = None,
):
    """Корректирует дневные поинты нормы (поддерживает и положительный, и отрицательный сдвиг)."""
    if points_delta == 0:
        return
    key = day_key or get_msk_day_key()
    async with db_session(MOD_DB) as db:
        await db.execute(
            '''
            INSERT INTO staff_daily_activity (guild_id, user_id, branch, day_key, points, voice_seconds)
            VALUES (?, ?, ?, ?, MAX(0, ?), 0)
            ON CONFLICT(guild_id, user_id, branch, day_key) DO UPDATE SET
                points = MAX(0, points + ?)
            ''',
            (guild_id, user_id, branch, key, points_delta, points_delta),
        )
        await db.commit()


async def get_staff_week_activity(
    guild_id: int,
    user_id: int,
    branch: str,
    day_keys: list[str],
) -> dict[str, dict]:
    if not day_keys:
        return {}
    placeholders = ",".join("?" for _ in day_keys)
    async with db_session(MOD_DB) as db:
        async with db.execute(
            f'''
            SELECT day_key, points, voice_seconds
            FROM staff_daily_activity
            WHERE guild_id = ? AND user_id = ? AND branch = ? AND day_key IN ({placeholders})
            ''',
            (guild_id, user_id, branch, *day_keys),
        ) as cur:
            rows = await cur.fetchall()
    return {
        row["day_key"]: {"points": int(row["points"]), "voice_seconds": int(row["voice_seconds"])}
        for row in rows
    }


async def increment_staff_stat(guild_id: int, user_id: int, branch: str, field: str, delta: int = 1):
    if field not in ALLOWED_STAFF_STAT_FIELDS or delta == 0:
        return
    await ensure_staff_profile(guild_id, user_id, branch)
    async with db_session(MOD_DB) as db:
        await db.execute(
            f"UPDATE staff_profiles SET {field} = MAX(0, {field} + ?) WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (delta, guild_id, user_id, branch),
        )
        await db.commit()

    if field == "points":
        await adjust_staff_daily_points(guild_id, user_id, branch, delta)
    elif field == "voice_seconds" and delta > 0:
        await add_staff_daily_activity(guild_id, user_id, branch, voice_delta=delta)


# ------------------------------------------------------------------------------
# Vacations CRUD
# ------------------------------------------------------------------------------

async def create_vacation_request(
    guild_id: int,
    user_id: int,
    branch: str,
    reason: str,
    duration_seconds: int,
) -> int:
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            '''
            INSERT INTO staff_vacations (
                guild_id, user_id, branch, reason, duration_seconds, requested_at, status
            )
            VALUES (?, ?, ?, ?, ?, ?, 'pending')
            ''',
            (guild_id, user_id, branch, reason, duration_seconds, now),
        )
        vac_id = int(cur.lastrowid)
        await db.commit()
        return vac_id


async def set_vacation_message(vacation_id: int, channel_id: int, message_id: int):
    async with db_session(MOD_DB) as db:
        await db.execute(
            "UPDATE staff_vacations SET channel_id = ?, message_id = ? WHERE id = ?",
            (channel_id, message_id, vacation_id),
        )
        await db.commit()


async def get_vacation_by_id(vacation_id: int) -> dict | None:
    async with db_session(MOD_DB) as db:
        async with db.execute("SELECT * FROM staff_vacations WHERE id = ?", (vacation_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_active_or_pending_vacation(guild_id: int, user_id: int, branch: str) -> dict | None:
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        async with db.execute(
            '''
            SELECT * FROM staff_vacations
            WHERE guild_id = ? AND user_id = ? AND branch = ?
              AND (status = 'pending' OR (status = 'approved' AND (ends_at IS NULL OR ends_at > ?)))
            ORDER BY id DESC LIMIT 1
            ''',
            (guild_id, user_id, branch, now),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_active_approved_vacation(guild_id: int, user_id: int, branch: str) -> dict | None:
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        async with db.execute(
            '''
            SELECT * FROM staff_vacations
            WHERE guild_id = ? AND user_id = ? AND branch = ?
              AND status = 'approved' AND (ends_at IS NULL OR ends_at > ?)
            ORDER BY id DESC LIMIT 1
            ''',
            (guild_id, user_id, branch, now),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def decide_vacation_request(
    vacation_id: int,
    *,
    approve: bool,
    reviewer_id: int,
) -> dict | None:
    """Атомарно одобряет или отклоняет заявку со статусом pending. Возвращает обновлённую запись или None."""
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM staff_vacations WHERE id = ? AND status = 'pending'",
            (vacation_id,),
        ) as cur:
            row = await cur.fetchone()

        if not row:
            await db.commit()
            return None

        if approve:
            ends_at = now + int(row["duration_seconds"])
            await db.execute(
                '''
                UPDATE staff_vacations
                SET status = 'approved', reviewed_by = ?, reviewed_at = ?, starts_at = ?, ends_at = ?
                WHERE id = ?
                ''',
                (reviewer_id, now, now, ends_at, vacation_id),
            )
            await db.execute(
                '''
                UPDATE staff_profiles
                SET status = 'В отпуске'
                WHERE guild_id = ? AND user_id = ? AND branch = ?
                ''',
                (row["guild_id"], row["user_id"], row["branch"]),
            )
        else:
            await db.execute(
                '''
                UPDATE staff_vacations
                SET status = 'rejected', reviewed_by = ?, reviewed_at = ?
                WHERE id = ?
                ''',
                (reviewer_id, now, vacation_id),
            )

        await db.commit()
        async with db.execute("SELECT * FROM staff_vacations WHERE id = ?", (vacation_id,)) as cur:
            updated = await cur.fetchone()
        return dict(updated) if updated else None


async def end_active_vacations_for_user(guild_id: int, user_id: int, branch: str) -> int:
    """Завершает все активные/ожидающие отпуска сотрудника ветки (при снятии с должности или досрочном закрытии)."""
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            '''
            UPDATE staff_vacations
            SET status = 'ended'
            WHERE guild_id = ? AND user_id = ? AND branch = ? AND status IN ('pending', 'approved')
            ''',
            (guild_id, user_id, branch),
        )
        changed = cur.rowcount or 0
        await db.commit()
        return changed


async def pop_expired_approved_vacations() -> list[dict]:
    """Находит истёкшие одобренные отпуска и помечает их как ended."""
    now = int(time.time())
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            '''
            SELECT * FROM staff_vacations
            WHERE status = 'approved' AND ends_at IS NOT NULL AND ends_at <= ?
            ''',
            (now,),
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]

        if not rows:
            await db.commit()
            return []

        for row in rows:
            await db.execute("UPDATE staff_vacations SET status = 'ended' WHERE id = ?", (row["id"],))
        await db.commit()
        return rows


# ------------------------------------------------------------------------------
# Punishments CRUD
# ------------------------------------------------------------------------------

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
            '''
            SELECT * FROM active_punishments
            WHERE guild_id = ? AND active = 1
            ORDER BY id ASC
            ''',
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
    limit: int = 2,
    offset: int = 0,
) -> tuple[list[dict], int]:
    async with db_session(MOD_DB) as db:
        async with db.execute(
            "SELECT COUNT(*) AS cnt FROM active_punishments WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            total_row = await cur.fetchone()
        total = int(total_row["cnt"]) if total_row else 0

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


async def delete_punishment_by_id(
    guild_id: int,
    punishment_id: int,
    user_id: int | None = None,
) -> dict | None:
    async with db_session(MOD_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        if user_id is not None:
            query = "SELECT * FROM active_punishments WHERE id = ? AND guild_id = ? AND user_id = ?"
            params = (punishment_id, guild_id, user_id)
        else:
            query = "SELECT * FROM active_punishments WHERE id = ? AND guild_id = ?"
            params = (punishment_id, guild_id)

        async with db.execute(query, params) as cur:
            row = await cur.fetchone()

        if not row:
            await db.commit()
            return None

        await db.execute(
            "DELETE FROM active_punishments WHERE id = ? AND guild_id = ?",
            (punishment_id, guild_id),
        )
        await db.commit()
        return dict(row)


async def count_active_warns(guild_id: int, user_id: int) -> int:
    async with db_session(MOD_DB) as db:
        async with db.execute(
            '''
            SELECT COUNT(*) AS cnt FROM active_punishments
            WHERE guild_id = ? AND user_id = ? AND punishment_type = 'warn' AND active = 1
            ''',
            (guild_id, user_id),
        ) as cur:
            row = await cur.fetchone()
    return int(row["cnt"]) if row else 0


async def count_daily_mutes(guild_id: int, user_id: int, window_seconds: int = 86400) -> int:
    cutoff = int(time.time()) - window_seconds
    async with db_session(MOD_DB) as db:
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
    return int(row["cnt"]) if row else 0


async def clear_active_warns(guild_id: int, user_id: int):
    async with db_session(MOD_DB) as db:
        await db.execute(
            '''
            UPDATE active_punishments
            SET active = 0
            WHERE guild_id = ? AND user_id = ? AND punishment_type = 'warn' AND active = 1
            ''',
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
        return int(punishment_id)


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
            UPDATE active_punishments
            SET active = 0, revoked = 1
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
