import json
import time
from core.database import db_session
from core.time_utils import get_msk_day_key

STAFF_DB = "staff_system.db"

BRANCH_CONFIG_COLUMNS = {
    "staff_role_id",
    "curator_role_id",
    "vacation_role_id",
    "blacklist_role_id",
    "log_manage_channel_id",
    "log_warns_channel_id",
    "log_vacation_channel_id",
    "log_timeoff_channel_id",
    "log_task_channel_id",
    "log_shop_channel_id",
    "log_blacklist_channel_id",
    "daily_norm",
    "weekly_norm",
    "max_warns",
    "salary_per_point",
}

ALLOWED_STAFF_NUMERIC_FIELDS = {
    "points",
    "salary",
    "warns",
    "verbal_warns",
    "voice_seconds",
    "level",
}

ALLOWED_STAFF_UPDATE_FIELDS = ALLOWED_STAFF_NUMERIC_FIELDS | {
    "status",
    "rating",
    "extra_stats",
}


async def init_staff_db():
    async with db_session(STAFF_DB) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS staff_branch_config (
                guild_id INTEGER NOT NULL,
                branch TEXT NOT NULL,
                staff_role_id INTEGER,
                curator_role_id INTEGER,
                vacation_role_id INTEGER,
                blacklist_role_id INTEGER,
                log_manage_channel_id INTEGER,
                log_warns_channel_id INTEGER,
                log_vacation_channel_id INTEGER,
                log_timeoff_channel_id INTEGER,
                log_task_channel_id INTEGER,
                log_shop_channel_id INTEGER,
                log_blacklist_channel_id INTEGER,
                daily_norm INTEGER NOT NULL DEFAULT 10,
                weekly_norm INTEGER NOT NULL DEFAULT 50,
                max_warns INTEGER NOT NULL DEFAULT 3,
                salary_per_point INTEGER NOT NULL DEFAULT 10,
                PRIMARY KEY (guild_id, branch)
            );

            CREATE TABLE IF NOT EXISTS staff_members (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                branch TEXT NOT NULL,
                staff_number INTEGER NOT NULL,
                joined_at INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'Неактивен',
                level INTEGER NOT NULL DEFAULT 1,
                rating REAL NOT NULL DEFAULT 5.0,
                points INTEGER NOT NULL DEFAULT 0,
                salary INTEGER NOT NULL DEFAULT 0,
                warns INTEGER NOT NULL DEFAULT 0,
                verbal_warns INTEGER NOT NULL DEFAULT 0,
                voice_seconds INTEGER NOT NULL DEFAULT 0,
                extra_stats TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (guild_id, user_id, branch)
            );

            CREATE TABLE IF NOT EXISTS staff_daily_activity (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                branch TEXT NOT NULL,
                day_key TEXT NOT NULL,
                points INTEGER NOT NULL DEFAULT 0,
                voice_seconds INTEGER NOT NULL DEFAULT 0,
                actions_count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id, branch, day_key)
            );

            CREATE INDEX IF NOT EXISTS idx_se_daily_lookup
            ON staff_daily_activity (guild_id, branch, day_key);

            CREATE TABLE IF NOT EXISTS staff_leaves (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                branch TEXT NOT NULL,
                req_type TEXT NOT NULL DEFAULT 'vacation', -- 'vacation' | 'timeoff'
                reason TEXT NOT NULL,
                duration_seconds INTEGER NOT NULL,
                requested_at INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',    -- 'pending' | 'approved' | 'rejected' | 'ended'
                reviewed_by INTEGER,
                reviewed_at INTEGER,
                starts_at INTEGER,
                ends_at INTEGER,
                channel_id INTEGER,
                message_id INTEGER
            );

            CREATE INDEX IF NOT EXISTS idx_se_leaves_lookup
            ON staff_leaves (guild_id, user_id, branch, status);

            CREATE INDEX IF NOT EXISTS idx_se_leaves_expiry
            ON staff_leaves (status, ends_at);

            CREATE TABLE IF NOT EXISTS staff_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                branch TEXT NOT NULL,
                creator_id INTEGER NOT NULL,
                assignee_id INTEGER,
                title TEXT NOT NULL,
                description TEXT NOT NULL,
                reward_points INTEGER NOT NULL DEFAULT 10,
                reward_coins INTEGER NOT NULL DEFAULT 0,
                deadline_at INTEGER,
                status TEXT NOT NULL DEFAULT 'open', -- 'open' | 'submitted' | 'approved' | 'rejected' | 'cancelled'
                proof_text TEXT,
                submitted_by INTEGER,
                submitted_at INTEGER,
                reviewed_by INTEGER,
                reviewed_at INTEGER,
                channel_id INTEGER,
                message_id INTEGER,
                created_at INTEGER NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_se_tasks_lookup
            ON staff_tasks (guild_id, branch, status, id DESC);

            CREATE TABLE IF NOT EXISTS staff_blacklist (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                branch TEXT NOT NULL,
                reason TEXT NOT NULL,
                added_by INTEGER NOT NULL,
                added_at INTEGER NOT NULL,
                expires_at INTEGER,
                active INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY (guild_id, user_id, branch)
            );

            CREATE INDEX IF NOT EXISTS idx_se_bl_expiry
            ON staff_blacklist (active, expires_at);

            CREATE TABLE IF NOT EXISTS staff_shop_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                branch TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                price_points INTEGER NOT NULL,
                item_type TEXT NOT NULL DEFAULT 'custom', -- 'remove_warn' | 'remove_verbal' | 'coins' | 'role' | 'custom'
                payload TEXT NOT NULL DEFAULT '{}',
                enabled INTEGER NOT NULL DEFAULT 1
            );

            CREATE INDEX IF NOT EXISTS idx_se_shop_lookup
            ON staff_shop_items (guild_id, branch, enabled, price_points ASC);

            CREATE TABLE IF NOT EXISTS staff_shop_purchases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                branch TEXT NOT NULL,
                item_id INTEGER NOT NULL,
                item_name TEXT NOT NULL,
                price_points INTEGER NOT NULL,
                purchased_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS staff_global_config (
                guild_id INTEGER PRIMARY KEY,
                global_staff_role_id INTEGER
            );
        """)

        # Миграция для существующей БД staff_system.db
        async with db.execute("PRAGMA table_info(staff_branch_config)") as cur:
            cfg_cols = {row["name"] for row in await cur.fetchall()}
        if "log_warns_channel_id" not in cfg_cols:
            await db.execute("ALTER TABLE staff_branch_config ADD COLUMN log_warns_channel_id INTEGER")

        await db.commit()



# ------------------------------------------------------------------------------
# Global Staff Role Config (shared across all 6 branches)
# ------------------------------------------------------------------------------

async def get_global_staff_config(guild_id: int) -> dict:
    async with db_session(STAFF_DB) as db:
        await db.execute("INSERT OR IGNORE INTO staff_global_config (guild_id) VALUES (?)", (guild_id,))
        await db.commit()
        async with db.execute("SELECT * FROM staff_global_config WHERE guild_id = ?", (guild_id,)) as cur:
            return dict(await cur.fetchone())


async def update_global_staff_config(guild_id: int, *, global_staff_role_id: int | None) -> dict:
    async with db_session(STAFF_DB) as db:
        await db.execute("INSERT OR IGNORE INTO staff_global_config (guild_id) VALUES (?)", (guild_id,))
        await db.execute(
            "UPDATE staff_global_config SET global_staff_role_id = ? WHERE guild_id = ?",
            (global_staff_role_id, guild_id),
        )
        await db.commit()
        async with db.execute("SELECT * FROM staff_global_config WHERE guild_id = ?", (guild_id,)) as cur:
            return dict(await cur.fetchone())


async def get_all_branch_staff_role_ids(guild_id: int) -> set[int]:
    """Возвращает ID всех основных ролей веток (Moderator, Support, Creative, Closemod, Eventsmod, Mafiamod)."""
    async with db_session(STAFF_DB) as db:
        async with db.execute(
            "SELECT staff_role_id FROM staff_branch_config WHERE guild_id = ? AND staff_role_id IS NOT NULL",
            (guild_id,),
        ) as cur:
            return {int(r["staff_role_id"]) for r in await cur.fetchall()}


# ------------------------------------------------------------------------------
# Branch Config
# ------------------------------------------------------------------------------

async def get_branch_config(guild_id: int, branch: str) -> dict:
    async with db_session(STAFF_DB) as db:
        await db.execute(
            "INSERT OR IGNORE INTO staff_branch_config (guild_id, branch) VALUES (?, ?)",
            (guild_id, branch),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM staff_branch_config WHERE guild_id = ? AND branch = ?",
            (guild_id, branch),
        ) as cur:
            row = await cur.fetchone()
    return dict(row)


async def update_branch_config(guild_id: int, branch: str, **kwargs) -> dict:
    updates = {k: v for k, v in kwargs.items() if k in BRANCH_CONFIG_COLUMNS}
    if not updates:
        return await get_branch_config(guild_id, branch)
    async with db_session(STAFF_DB) as db:
        await db.execute(
            "INSERT OR IGNORE INTO staff_branch_config (guild_id, branch) VALUES (?, ?)",
            (guild_id, branch),
        )
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(
            f"UPDATE staff_branch_config SET {set_clause} WHERE guild_id = ? AND branch = ?",
            (*updates.values(), guild_id, branch),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM staff_branch_config WHERE guild_id = ? AND branch = ?",
            (guild_id, branch),
        ) as cur:
            row = await cur.fetchone()
    return dict(row)


# ------------------------------------------------------------------------------
# Staff Members & Activity
# ------------------------------------------------------------------------------

def _parse_member_row(row) -> dict:
    d = dict(row)
    try:
        d["extra_stats_dict"] = json.loads(d.get("extra_stats") or "{}")
    except (TypeError, json.JSONDecodeError):
        d["extra_stats_dict"] = {}
    return d


async def get_staff_member(guild_id: int, user_id: int, branch: str) -> dict | None:
    async with db_session(STAFF_DB) as db:
        async with db.execute(
            "SELECT * FROM staff_members WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (guild_id, user_id, branch),
        ) as cur:
            row = await cur.fetchone()
    return _parse_member_row(row) if row else None


async def ensure_staff_member(guild_id: int, user_id: int, branch: str) -> dict:
    async with db_session(STAFF_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM staff_members WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (guild_id, user_id, branch),
        ) as cur:
            existing = await cur.fetchone()
        if existing:
            await db.commit()
            return _parse_member_row(existing)

        async with db.execute(
            "SELECT COALESCE(MAX(staff_number), 0) + 1 AS next_num FROM staff_members WHERE guild_id = ? AND branch = ?",
            (guild_id, branch),
        ) as cur:
            next_num = int((await cur.fetchone())["next_num"])

        now = int(time.time())
        await db.execute(
            """
            INSERT OR IGNORE INTO staff_members (guild_id, user_id, branch, staff_number, joined_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (guild_id, user_id, branch, next_num, now),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM staff_members WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (guild_id, user_id, branch),
        ) as cur:
            created = await cur.fetchone()
    return _parse_member_row(created)


async def update_staff_member(guild_id: int, user_id: int, branch: str, **kwargs) -> dict:
    updates = {k: v for k, v in kwargs.items() if k in ALLOWED_STAFF_UPDATE_FIELDS}
    member = await ensure_staff_member(guild_id, user_id, branch)
    if not updates:
        return member
    if "extra_stats" in updates and isinstance(updates["extra_stats"], dict):
        updates["extra_stats"] = json.dumps(updates["extra_stats"], ensure_ascii=False)

    async with db_session(STAFF_DB) as db:
        set_clause = ", ".join(f"{col} = ?" for col in updates)
        await db.execute(
            f"UPDATE staff_members SET {set_clause} WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (*updates.values(), guild_id, user_id, branch),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM staff_members WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (guild_id, user_id, branch),
        ) as cur:
            row = await cur.fetchone()
    return _parse_member_row(row)


async def add_daily_activity(
    guild_id: int,
    user_id: int,
    branch: str,
    *,
    points_delta: int = 0,
    voice_delta: int = 0,
    actions_delta: int = 0,
    day_key: str | None = None,
):
    if points_delta == 0 and voice_delta == 0 and actions_delta == 0:
        return
    key = day_key or get_msk_day_key()
    async with db_session(STAFF_DB) as db:
        await db.execute(
            """
            INSERT INTO staff_daily_activity (guild_id, user_id, branch, day_key, points, voice_seconds, actions_count)
            VALUES (?, ?, ?, ?, MAX(0, ?), MAX(0, ?), MAX(0, ?))
            ON CONFLICT(guild_id, user_id, branch, day_key) DO UPDATE SET
                points = MAX(0, points + ?),
                voice_seconds = MAX(0, voice_seconds + ?),
                actions_count = MAX(0, actions_count + ?)
            """,
            (
                guild_id,
                user_id,
                branch,
                key,
                points_delta,
                voice_delta,
                actions_delta,
                points_delta,
                voice_delta,
                actions_delta,
            ),
        )
        await db.commit()


async def increment_staff_field(
    guild_id: int,
    user_id: int,
    branch: str,
    field: str,
    delta: int = 1,
    *,
    track_daily: bool = True,
) -> dict:
    if field not in ALLOWED_STAFF_NUMERIC_FIELDS or delta == 0:
        return await ensure_staff_member(guild_id, user_id, branch)

    await ensure_staff_member(guild_id, user_id, branch)
    async with db_session(STAFF_DB) as db:
        await db.execute(
            f"UPDATE staff_members SET {field} = MAX(0, {field} + ?) WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (delta, guild_id, user_id, branch),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM staff_members WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (guild_id, user_id, branch),
        ) as cur:
            row = await cur.fetchone()

    if track_daily:
        if field == "points":
            await add_daily_activity(guild_id, user_id, branch, points_delta=delta)
        elif field == "voice_seconds" and delta > 0:
            await add_daily_activity(guild_id, user_id, branch, voice_delta=delta)

    return _parse_member_row(row)


async def increment_extra_stat(
    guild_id: int,
    user_id: int,
    branch: str,
    stat_key: str,
    delta: int = 1,
    *,
    points_bonus: int = 0,
) -> dict:
    await ensure_staff_member(guild_id, user_id, branch)
    async with db_session(STAFF_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT extra_stats FROM staff_members WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (guild_id, user_id, branch),
        ) as cur:
            row = await cur.fetchone()
        try:
            stats = json.loads(row["extra_stats"] or "{}")
        except (TypeError, json.JSONDecodeError):
            stats = {}
        stats[stat_key] = max(0, int(stats.get(stat_key, 0)) + delta)
        await db.execute(
            """
            UPDATE staff_members
            SET extra_stats = ?, points = MAX(0, points + ?)
            WHERE guild_id = ? AND user_id = ? AND branch = ?
            """,
            (json.dumps(stats, ensure_ascii=False), points_bonus, guild_id, user_id, branch),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM staff_members WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (guild_id, user_id, branch),
        ) as cur:
            updated = await cur.fetchone()

    await add_daily_activity(
        guild_id,
        user_id,
        branch,
        points_delta=points_bonus,
        actions_delta=max(0, delta),
    )
    return _parse_member_row(updated)


async def get_week_activity(
    guild_id: int,
    user_id: int,
    branch: str,
    day_keys: list[str],
) -> dict[str, dict]:
    if not day_keys:
        return {}
    placeholders = ",".join("?" for _ in day_keys)
    async with db_session(STAFF_DB) as db:
        async with db.execute(
            f"""
            SELECT day_key, points, voice_seconds, actions_count
            FROM staff_daily_activity
            WHERE guild_id = ? AND user_id = ? AND branch = ? AND day_key IN ({placeholders})
            """,
            (guild_id, user_id, branch, *day_keys),
        ) as cur:
            rows = await cur.fetchall()
    return {
        row["day_key"]: {
            "points": int(row["points"]),
            "voice_seconds": int(row["voice_seconds"]),
            "actions_count": int(row["actions_count"]),
        }
        for row in rows
    }


async def get_branch_weekly_totals(guild_id: int, branch: str, day_keys: list[str]) -> dict[int, dict]:
    if not day_keys:
        return {}
    placeholders = ",".join("?" for _ in day_keys)
    async with db_session(STAFF_DB) as db:
        async with db.execute(
            f"""
            SELECT user_id,
                   SUM(points) AS week_points,
                   SUM(voice_seconds) AS week_voice,
                   SUM(actions_count) AS week_actions
            FROM staff_daily_activity
            WHERE guild_id = ? AND branch = ? AND day_key IN ({placeholders})
            GROUP BY user_id
            """,
            (guild_id, branch, *day_keys),
        ) as cur:
            rows = await cur.fetchall()
    return {
        int(r["user_id"]): {
            "points": int(r["week_points"] or 0),
            "voice_seconds": int(r["week_voice"] or 0),
            "actions_count": int(r["week_actions"] or 0),
        }
        for r in rows
    }


async def list_branch_staff(guild_id: int, branch: str) -> list[dict]:
    async with db_session(STAFF_DB) as db:
        async with db.execute(
            "SELECT * FROM staff_members WHERE guild_id = ? AND branch = ? ORDER BY staff_number ASC",
            (guild_id, branch),
        ) as cur:
            return [_parse_member_row(r) for r in await cur.fetchall()]


# ------------------------------------------------------------------------------
# Vacations & Timeoffs
# ------------------------------------------------------------------------------

async def create_leave_request(
    guild_id: int,
    user_id: int,
    branch: str,
    req_type: str,
    reason: str,
    duration_seconds: int,
) -> int:
    now = int(time.time())
    async with db_session(STAFF_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            """
            INSERT INTO staff_leaves (
                guild_id, user_id, branch, req_type, reason, duration_seconds, requested_at, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')
            """,
            (guild_id, user_id, branch, req_type, reason, duration_seconds, now),
        )
        leave_id = int(cur.lastrowid)
        await db.commit()
    return leave_id


async def set_leave_message(leave_id: int, channel_id: int, message_id: int):
    async with db_session(STAFF_DB) as db:
        await db.execute(
            "UPDATE staff_leaves SET channel_id = ?, message_id = ? WHERE id = ?",
            (channel_id, message_id, leave_id),
        )
        await db.commit()


async def get_leave_by_id(leave_id: int) -> dict | None:
    async with db_session(STAFF_DB) as db:
        async with db.execute("SELECT * FROM staff_leaves WHERE id = ?", (leave_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_active_or_pending_leave(
    guild_id: int,
    user_id: int,
    branch: str,
    *,
    req_type: str | None = None,
) -> dict | None:
    now = int(time.time())
    extra = " AND req_type = ?" if req_type else ""
    params = (guild_id, user_id, branch, now, req_type) if req_type else (guild_id, user_id, branch, now)
    async with db_session(STAFF_DB) as db:
        async with db.execute(
            f"""
            SELECT * FROM staff_leaves
            WHERE guild_id = ? AND user_id = ? AND branch = ?
              AND (status = 'pending' OR (status = 'approved' AND (ends_at IS NULL OR ends_at > ?)))
              {extra}
            ORDER BY id DESC LIMIT 1
            """,
            params,
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_active_approved_leave(guild_id: int, user_id: int, branch: str) -> dict | None:
    now = int(time.time())
    async with db_session(STAFF_DB) as db:
        async with db.execute(
            """
            SELECT * FROM staff_leaves
            WHERE guild_id = ? AND user_id = ? AND branch = ?
              AND status = 'approved' AND (ends_at IS NULL OR ends_at > ?)
            ORDER BY id DESC LIMIT 1
            """,
            (guild_id, user_id, branch, now),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def decide_leave_request(leave_id: int, *, approve: bool, reviewer_id: int) -> dict | None:
    now = int(time.time())
    async with db_session(STAFF_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM staff_leaves WHERE id = ? AND status = 'pending'",
            (leave_id,),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            await db.commit()
            return None

        if approve:
            ends_at = now + int(row["duration_seconds"])
            new_status = "Отгул" if row["req_type"] == "timeoff" else "В отпуске"
            await db.execute(
                """
                UPDATE staff_leaves
                SET status = 'approved', reviewed_by = ?, reviewed_at = ?, starts_at = ?, ends_at = ?
                WHERE id = ?
                """,
                (reviewer_id, now, now, ends_at, leave_id),
            )
            await db.execute(
                "UPDATE staff_members SET status = ? WHERE guild_id = ? AND user_id = ? AND branch = ?",
                (new_status, row["guild_id"], row["user_id"], row["branch"]),
            )
        else:
            await db.execute(
                """
                UPDATE staff_leaves
                SET status = 'rejected', reviewed_by = ?, reviewed_at = ?
                WHERE id = ?
                """,
                (reviewer_id, now, leave_id),
            )

        await db.commit()
        async with db.execute("SELECT * FROM staff_leaves WHERE id = ?", (leave_id,)) as cur:
            updated = await cur.fetchone()
    return dict(updated) if updated else None


async def end_active_leaves(guild_id: int, user_id: int, branch: str) -> int:
    async with db_session(STAFF_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            """
            UPDATE staff_leaves
            SET status = 'ended'
            WHERE guild_id = ? AND user_id = ? AND branch = ? AND status IN ('pending', 'approved')
            """,
            (guild_id, user_id, branch),
        )
        changed = cur.rowcount or 0
        await db.commit()
    return changed


async def pop_expired_leaves(branches: list[str] | None = None) -> list[dict]:
    now = int(time.time())
    async with db_session(STAFF_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        if branches:
            placeholders = ",".join("?" for _ in branches)
            query = f"""
                SELECT * FROM staff_leaves
                WHERE status = 'approved' AND ends_at IS NOT NULL AND ends_at <= ?
                  AND branch IN ({placeholders})
            """
            params = (now, *branches)
        else:
            query = """
                SELECT * FROM staff_leaves
                WHERE status = 'approved' AND ends_at IS NOT NULL AND ends_at <= ?
            """
            params = (now,)

        async with db.execute(query, params) as cur:
            rows = [dict(r) for r in await cur.fetchall()]

        if not rows:
            await db.commit()
            return []

        for r in rows:
            await db.execute("UPDATE staff_leaves SET status = 'ended' WHERE id = ?", (r["id"],))
        await db.commit()
    return rows


# ------------------------------------------------------------------------------
# Staff Tasks
# ------------------------------------------------------------------------------

async def create_task(
    guild_id: int,
    branch: str,
    creator_id: int,
    *,
    assignee_id: int | None,
    title: str,
    description: str,
    reward_points: int,
    reward_coins: int = 0,
    deadline_at: int | None = None,
) -> dict:
    now = int(time.time())
    async with db_session(STAFF_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            """
            INSERT INTO staff_tasks (
                guild_id, branch, creator_id, assignee_id, title, description,
                reward_points, reward_coins, deadline_at, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
            """,
            (
                guild_id,
                branch,
                creator_id,
                assignee_id,
                title.strip(),
                description.strip(),
                max(0, int(reward_points)),
                max(0, int(reward_coins)),
                deadline_at,
                now,
            ),
        )
        task_id = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM staff_tasks WHERE id = ?", (task_id,)) as cur2:
            row = await cur2.fetchone()
    return dict(row)


async def set_task_message(task_id: int, channel_id: int, message_id: int):
    async with db_session(STAFF_DB) as db:
        await db.execute(
            "UPDATE staff_tasks SET channel_id = ?, message_id = ? WHERE id = ?",
            (channel_id, message_id, task_id),
        )
        await db.commit()


async def get_task_by_id(task_id: int) -> dict | None:
    async with db_session(STAFF_DB) as db:
        async with db.execute("SELECT * FROM staff_tasks WHERE id = ?", (task_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def list_branch_tasks(
    guild_id: int,
    branch: str,
    *,
    user_id: int | None = None,
    only_active: bool = True,
) -> list[dict]:
    async with db_session(STAFF_DB) as db:
        conditions = ["guild_id = ?", "branch = ?"]
        params: list = [guild_id, branch]
        if only_active:
            conditions.append("status IN ('open', 'submitted')")
        if user_id is not None:
            conditions.append("(assignee_id IS NULL OR assignee_id = ?)")
            params.append(user_id)
        where_clause = " AND ".join(conditions)
        async with db.execute(
            f"SELECT * FROM staff_tasks WHERE {where_clause} ORDER BY id DESC LIMIT 50",
            params,
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def submit_task_proof(task_id: int, submitter_id: int, proof_text: str) -> dict | None:
    now = int(time.time())
    async with db_session(STAFF_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM staff_tasks WHERE id = ? AND status = 'open'",
            (task_id,),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            await db.commit()
            return None

        assignee_id = row["assignee_id"] or submitter_id
        await db.execute(
            """
            UPDATE staff_tasks
            SET status = 'submitted', assignee_id = ?, submitted_by = ?, proof_text = ?, submitted_at = ?
            WHERE id = ?
            """,
            (assignee_id, submitter_id, proof_text.strip(), now, task_id),
        )
        await db.commit()
        async with db.execute("SELECT * FROM staff_tasks WHERE id = ?", (task_id,)) as cur:
            updated = await cur.fetchone()
    return dict(updated) if updated else None


async def decide_task(task_id: int, *, approve: bool, reviewer_id: int) -> dict | None:
    now = int(time.time())
    async with db_session(STAFF_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM staff_tasks WHERE id = ? AND status = 'submitted'",
            (task_id,),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            await db.commit()
            return None

        new_status = "approved" if approve else "open"
        await db.execute(
            """
            UPDATE staff_tasks
            SET status = ?, reviewed_by = ?, reviewed_at = ?
            WHERE id = ?
            """,
            (new_status, reviewer_id, now, task_id),
        )
        await db.commit()
        async with db.execute("SELECT * FROM staff_tasks WHERE id = ?", (task_id,)) as cur:
            updated = await cur.fetchone()
    return dict(updated) if updated else None


async def cancel_task(task_id: int, reviewer_id: int) -> dict | None:
    now = int(time.time())
    async with db_session(STAFF_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM staff_tasks WHERE id = ? AND status IN ('open', 'submitted')",
            (task_id,),
        ) as cur:
            row = await cur.fetchone()
        if not row:
            await db.commit()
            return None
        await db.execute(
            "UPDATE staff_tasks SET status = 'cancelled', reviewed_by = ?, reviewed_at = ? WHERE id = ?",
            (reviewer_id, now, task_id),
        )
        await db.commit()
        async with db.execute("SELECT * FROM staff_tasks WHERE id = ?", (task_id,)) as cur:
            updated = await cur.fetchone()
    return dict(updated) if updated else None


# ------------------------------------------------------------------------------
# Staff Blacklist
# ------------------------------------------------------------------------------

async def is_blacklisted(guild_id: int, user_id: int, branch: str) -> dict | None:
    now = int(time.time())
    async with db_session(STAFF_DB) as db:
        async with db.execute(
            """
            SELECT * FROM staff_blacklist
            WHERE guild_id = ? AND user_id = ? AND branch = ? AND active = 1
              AND (expires_at IS NULL OR expires_at > ?)
            """,
            (guild_id, user_id, branch, now),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def add_to_blacklist(
    guild_id: int,
    user_id: int,
    branch: str,
    reason: str,
    added_by: int,
    expires_at: int | None = None,
) -> dict:
    now = int(time.time())
    async with db_session(STAFF_DB) as db:
        await db.execute(
            """
            INSERT OR REPLACE INTO staff_blacklist (
                guild_id, user_id, branch, reason, added_by, added_at, expires_at, active
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (guild_id, user_id, branch, reason.strip(), added_by, now, expires_at),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM staff_blacklist WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (guild_id, user_id, branch),
        ) as cur:
            row = await cur.fetchone()
    return dict(row)


async def remove_from_blacklist(guild_id: int, user_id: int, branch: str) -> bool:
    async with db_session(STAFF_DB) as db:
        cur = await db.execute(
            "UPDATE staff_blacklist SET active = 0 WHERE guild_id = ? AND user_id = ? AND branch = ? AND active = 1",
            (guild_id, user_id, branch),
        )
        await db.commit()
        return (cur.rowcount or 0) > 0


async def list_blacklist(guild_id: int, branch: str) -> list[dict]:
    now = int(time.time())
    async with db_session(STAFF_DB) as db:
        async with db.execute(
            """
            SELECT * FROM staff_blacklist
            WHERE guild_id = ? AND branch = ? AND active = 1
              AND (expires_at IS NULL OR expires_at > ?)
            ORDER BY added_at DESC
            """,
            (guild_id, branch, now),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def pop_expired_blacklist(branches: list[str] | None = None) -> list[dict]:
    now = int(time.time())
    async with db_session(STAFF_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        if branches:
            placeholders = ",".join("?" for _ in branches)
            query = f"""
                SELECT * FROM staff_blacklist
                WHERE active = 1 AND expires_at IS NOT NULL AND expires_at <= ?
                  AND branch IN ({placeholders})
            """
            params = (now, *branches)
        else:
            query = """
                SELECT * FROM staff_blacklist
                WHERE active = 1 AND expires_at IS NOT NULL AND expires_at <= ?
            """
            params = (now,)

        async with db.execute(query, params) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
        if not rows:
            await db.commit()
            return []
        for r in rows:
            await db.execute(
                "UPDATE staff_blacklist SET active = 0 WHERE guild_id = ? AND user_id = ? AND branch = ?",
                (r["guild_id"], r["user_id"], r["branch"]),
            )
        await db.commit()
    return rows


# ------------------------------------------------------------------------------
# Staff Shop
# ------------------------------------------------------------------------------

async def list_staff_shop_items(guild_id: int, branch: str) -> list[dict]:
    async with db_session(STAFF_DB) as db:
        async with db.execute(
            """
            SELECT * FROM staff_shop_items
            WHERE guild_id = ? AND branch = ? AND enabled = 1
            ORDER BY price_points ASC, id ASC
            """,
            (guild_id, branch),
        ) as cur:
            rows = []
            for r in await cur.fetchall():
                d = dict(r)
                try:
                    d["payload_dict"] = json.loads(d.get("payload") or "{}")
                except (TypeError, json.JSONDecodeError):
                    d["payload_dict"] = {}
                rows.append(d)
    return rows


async def add_staff_shop_item(
    guild_id: int,
    branch: str,
    *,
    name: str,
    description: str,
    price_points: int,
    item_type: str = "custom",
    payload: dict | None = None,
) -> int:
    async with db_session(STAFF_DB) as db:
        cur = await db.execute(
            """
            INSERT INTO staff_shop_items (guild_id, branch, name, description, price_points, item_type, payload, enabled)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (
                guild_id,
                branch,
                name.strip(),
                description.strip(),
                max(1, int(price_points)),
                item_type,
                json.dumps(payload or {}, ensure_ascii=False),
            ),
        )
        await db.commit()
        return int(cur.lastrowid)


async def delete_staff_shop_item(guild_id: int, branch: str, item_id: int) -> bool:
    async with db_session(STAFF_DB) as db:
        cur = await db.execute(
            "DELETE FROM staff_shop_items WHERE guild_id = ? AND branch = ? AND id = ?",
            (guild_id, branch, item_id),
        )
        await db.commit()
        return (cur.rowcount or 0) > 0


async def seed_default_shop_items(guild_id: int, branch: str) -> int:
    existing = await list_staff_shop_items(guild_id, branch)
    if existing:
        return 0
    defaults = [
        ("Снятие 1 выговора", "Автоматически снимает 1 строгий выговор ветки.", 100, "remove_warn", {}),
        ("Снятие 1 устного преда", "Автоматически снимает 1 устное предупреждение.", 50, "remove_verbal", {}),
        ("Обмен на 1 000 монет", "Зачисляет 1 000 серверной валюты на баланс.", 40, "coins", {"coins": 1000}),
        ("Выходной от нормы", "Уведомляет куратора о покупке выходного дня.", 60, "custom", {}),
    ]
    for name, desc, price, itype, payload in defaults:
        await add_staff_shop_item(
            guild_id,
            branch,
            name=name,
            description=desc,
            price_points=price,
            item_type=itype,
            payload=payload,
        )
    return len(defaults)


async def purchase_staff_shop_item(guild_id: int, user_id: int, branch: str, item_id: int) -> dict:
    now = int(time.time())
    await ensure_staff_member(guild_id, user_id, branch)
    async with db_session(STAFF_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM staff_shop_items WHERE guild_id = ? AND branch = ? AND id = ? AND enabled = 1",
            (guild_id, branch, item_id),
        ) as cur:
            item_row = await cur.fetchone()
        if not item_row:
            await db.commit()
            return {"ok": False, "error": "Товар не найден."}
        item = dict(item_row)
        try:
            item["payload_dict"] = json.loads(item.get("payload") or "{}")
        except (TypeError, json.JSONDecodeError):
            item["payload_dict"] = {}

        async with db.execute(
            "SELECT points, warns, verbal_warns FROM staff_members WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (guild_id, user_id, branch),
        ) as cur:
            st = await cur.fetchone()
        points = int(st["points"])
        price = int(item["price_points"])
        if points < price:
            await db.commit()
            return {"ok": False, "error": f"Недостаточно баллов (нужно `{price}`, у вас `{points}`)."}

        itype = item["item_type"]
        if itype == "remove_warn" and int(st["warns"]) <= 0:
            await db.commit()
            return {"ok": False, "error": "У вас нет активных выговоров для снятия."}
        if itype == "remove_verbal" and int(st["verbal_warns"]) <= 0:
            await db.commit()
            return {"ok": False, "error": "У вас нет устных предупреждений для снятия."}

        await db.execute(
            "UPDATE staff_members SET points = points - ? WHERE guild_id = ? AND user_id = ? AND branch = ?",
            (price, guild_id, user_id, branch),
        )
        if itype == "remove_warn":
            await db.execute(
                "UPDATE staff_members SET warns = MAX(0, warns - 1) WHERE guild_id = ? AND user_id = ? AND branch = ?",
                (guild_id, user_id, branch),
            )
        elif itype == "remove_verbal":
            await db.execute(
                "UPDATE staff_members SET verbal_warns = MAX(0, verbal_warns - 1) WHERE guild_id = ? AND user_id = ? AND branch = ?",
                (guild_id, user_id, branch),
            )

        await db.execute(
            """
            INSERT INTO staff_shop_purchases (guild_id, user_id, branch, item_id, item_name, price_points, purchased_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (guild_id, user_id, branch, item_id, item["name"], price, now),
        )
        await db.commit()
    return {"ok": True, "item": item, "points_left": points - price}
