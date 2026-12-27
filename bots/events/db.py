import json
import time
from core.database import db_session

EVENTS_DB = "events.db"

ACTIVITY_CONFIG_COLS = {
    "announce_channel_id",
    "category_id",
    "ping_role_id",
    "ban_role_id",
    "log_channel_id",
    "default_slots",
    "reward_points",
}

STAGE_CONFIG_COLS = {
    "stage_category_id",
    "announce_channel_id",
    "ping_role_id",
    "log_channel_id",
}

TOURNAMENT_CONFIG_COLS = {
    "announce_channel_id",
    "category_id",
    "ping_role_id",
    "log_channel_id",
}

VALORANT_CONFIG_COLS = {
    "link_role_id",
    "log_channel_id",
    "duel_commission",
}


async def init_events_db():
    async with db_session(EVENTS_DB) as db:
        await db.executescript('''
            CREATE TABLE IF NOT EXISTS activity_config (
                guild_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                announce_channel_id INTEGER,
                category_id INTEGER,
                ping_role_id INTEGER,
                ban_role_id INTEGER,
                log_channel_id INTEGER,
                default_slots INTEGER NOT NULL DEFAULT 10,
                reward_points INTEGER NOT NULL DEFAULT 10,
                PRIMARY KEY (guild_id, kind)
            );

            CREATE TABLE IF NOT EXISTS activity_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                host_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                game_name TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                max_slots INTEGER NOT NULL DEFAULT 10,
                voice_channel_id INTEGER,
                announce_channel_id INTEGER NOT NULL,
                message_id INTEGER,
                status TEXT NOT NULL DEFAULT 'open',
                created_at INTEGER NOT NULL,
                ended_at INTEGER
            );

            CREATE INDEX IF NOT EXISTS idx_act_sess_guild
            ON activity_sessions (guild_id, kind, status, id DESC);

            CREATE TABLE IF NOT EXISTS activity_participants (
                session_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                is_priority INTEGER NOT NULL DEFAULT 0,
                joined_at INTEGER NOT NULL,
                PRIMARY KEY (session_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS activity_bans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                moderator_id INTEGER NOT NULL,
                reason TEXT NOT NULL,
                issued_at INTEGER NOT NULL,
                expires_at INTEGER,
                active INTEGER NOT NULL DEFAULT 1
            );

            CREATE INDEX IF NOT EXISTS idx_act_bans_lookup
            ON activity_bans (guild_id, kind, user_id, active);

            CREATE INDEX IF NOT EXISTS idx_act_bans_expiry
            ON activity_bans (active, expires_at);

            CREATE TABLE IF NOT EXISTS mafia_priorities (
                guild_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                target_type TEXT NOT NULL,
                added_by INTEGER NOT NULL,
                added_at INTEGER NOT NULL,
                PRIMARY KEY (guild_id, target_id, target_type)
            );

            CREATE TABLE IF NOT EXISTS mafia_table_penalties (
                session_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                fouls INTEGER NOT NULL DEFAULT 0,
                warns INTEGER NOT NULL DEFAULT 0,
                ppk INTEGER NOT NULL DEFAULT 0,
                lifted INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (session_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS stage_config (
                guild_id INTEGER PRIMARY KEY,
                stage_category_id INTEGER,
                announce_channel_id INTEGER,
                ping_role_id INTEGER,
                log_channel_id INTEGER
            );

            CREATE TABLE IF NOT EXISTS stage_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                host_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                topic TEXT NOT NULL DEFAULT '',
                channel_id INTEGER,
                announce_channel_id INTEGER,
                message_id INTEGER,
                status TEXT NOT NULL DEFAULT 'live',
                started_at INTEGER NOT NULL,
                ended_at INTEGER
            );

            CREATE TABLE IF NOT EXISTS stage_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                stage_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                question TEXT NOT NULL,
                answered INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tournament_config (
                guild_id INTEGER PRIMARY KEY,
                announce_channel_id INTEGER,
                category_id INTEGER,
                ping_role_id INTEGER,
                log_channel_id INTEGER
            );

            CREATE TABLE IF NOT EXISTS tournaments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER NOT NULL,
                host_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                game_name TEXT NOT NULL,
                format TEXT NOT NULL DEFAULT '1v1',
                prize_pool TEXT NOT NULL DEFAULT 'Не указан',
                max_slots INTEGER NOT NULL DEFAULT 16,
                starts_at INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                message_id INTEGER,
                status TEXT NOT NULL DEFAULT 'open',
                bracket_json TEXT NOT NULL DEFAULT '[]',
                winner_text TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tournament_entries (
                tournament_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                team_name TEXT NOT NULL,
                joined_at INTEGER NOT NULL,
                PRIMARY KEY (tournament_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS valorant_config (
                guild_id INTEGER PRIMARY KEY,
                link_role_id INTEGER,
                log_channel_id INTEGER,
                duel_commission INTEGER NOT NULL DEFAULT 5
            );

            CREATE TABLE IF NOT EXISTS valorant_links (
                guild_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                riot_name TEXT,
                riot_tag TEXT,
                region TEXT NOT NULL DEFAULT 'eu',
                rank_tier TEXT NOT NULL DEFAULT 'Не определён',
                elo INTEGER NOT NULL DEFAULT 0,
                duels_won INTEGER NOT NULL DEFAULT 0,
                duels_lost INTEGER NOT NULL DEFAULT 0,
                blocked INTEGER NOT NULL DEFAULT 0,
                blocked_reason TEXT NOT NULL DEFAULT '',
                linked_at INTEGER,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (guild_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS valocheck_access (
                guild_id INTEGER NOT NULL,
                target_id INTEGER NOT NULL,
                target_type TEXT NOT NULL,
                added_by INTEGER NOT NULL,
                added_at INTEGER NOT NULL,
                PRIMARY KEY (guild_id, target_id, target_type)
            );
        ''')
        await db.commit()


async def get_activity_config(guild_id: int, kind: str) -> dict:
    async with db_session(EVENTS_DB) as db:
        await db.execute("INSERT OR IGNORE INTO activity_config (guild_id, kind) VALUES (?, ?)", (guild_id, kind))
        await db.commit()
        async with db.execute("SELECT * FROM activity_config WHERE guild_id = ? AND kind = ?", (guild_id, kind)) as cur:
            return dict(await cur.fetchone())


async def update_activity_config(guild_id: int, kind: str, **kwargs) -> dict:
    updates = {k: v for k, v in kwargs.items() if k in ACTIVITY_CONFIG_COLS}
    if not updates:
        return await get_activity_config(guild_id, kind)
    async with db_session(EVENTS_DB) as db:
        await db.execute("INSERT OR IGNORE INTO activity_config (guild_id, kind) VALUES (?, ?)", (guild_id, kind))
        set_clause = ", ".join(f"{c} = ?" for c in updates)
        await db.execute(
            f"UPDATE activity_config SET {set_clause} WHERE guild_id = ? AND kind = ?",
            (*updates.values(), guild_id, kind),
        )
        await db.commit()
        async with db.execute("SELECT * FROM activity_config WHERE guild_id = ? AND kind = ?", (guild_id, kind)) as cur:
            return dict(await cur.fetchone())


async def create_activity_session(
    guild_id: int,
    kind: str,
    host_id: int,
    *,
    title: str,
    game_name: str,
    description: str,
    max_slots: int,
    voice_channel_id: int | None,
    announce_channel_id: int,
) -> dict:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        cur = await db.execute(
            '''
            INSERT INTO activity_sessions (
                guild_id, kind, host_id, title, game_name, description,
                max_slots, voice_channel_id, announce_channel_id, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
            ''',
            (
                guild_id, kind, host_id, title.strip(), game_name.strip(),
                description.strip(), max(2, max_slots), voice_channel_id, announce_channel_id, now,
            ),
        )
        sid = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM activity_sessions WHERE id = ?", (sid,)) as cur2:
            return dict(await cur2.fetchone())


async def get_activity_session(session_id: int) -> dict | None:
    async with db_session(EVENTS_DB) as db:
        async with db.execute("SELECT * FROM activity_sessions WHERE id = ?", (session_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_host_active_session(guild_id: int, host_id: int, *, kind: str | None = None) -> dict | None:
    async with db_session(EVENTS_DB) as db:
        if kind:
            q = "SELECT * FROM activity_sessions WHERE guild_id = ? AND host_id = ? AND kind = ? AND status IN ('open', 'live') ORDER BY id DESC LIMIT 1"
            params = (guild_id, host_id, kind)
        else:
            q = "SELECT * FROM activity_sessions WHERE guild_id = ? AND host_id = ? AND status IN ('open', 'live') ORDER BY id DESC LIMIT 1"
            params = (guild_id, host_id)
        async with db.execute(q, params) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_latest_active_session(guild_id: int, kind: str) -> dict | None:
    async with db_session(EVENTS_DB) as db:
        async with db.execute(
            "SELECT * FROM activity_sessions WHERE guild_id = ? AND kind = ? AND status IN ('open', 'live') ORDER BY id DESC LIMIT 1",
            (guild_id, kind),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def update_activity_session(session_id: int, **kwargs) -> dict | None:
    allowed = {"message_id", "status", "voice_channel_id", "ended_at", "title", "description"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return await get_activity_session(session_id)
    async with db_session(EVENTS_DB) as db:
        set_clause = ", ".join(f"{c} = ?" for c in updates)
        await db.execute(f"UPDATE activity_sessions SET {set_clause} WHERE id = ?", (*updates.values(), session_id))
        await db.commit()
        async with db.execute("SELECT * FROM activity_sessions WHERE id = ?", (session_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_session_participants(session_id: int) -> list[dict]:
    async with db_session(EVENTS_DB) as db:
        async with db.execute(
            "SELECT * FROM activity_participants WHERE session_id = ? ORDER BY is_priority DESC, joined_at ASC",
            (session_id,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def toggle_session_participant(
    session_id: int,
    user_id: int,
    *,
    max_slots: int,
    is_priority: bool = False,
    force_bypass_limit: bool = False,
) -> tuple[str, int]:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT 1 FROM activity_participants WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        ) as cur:
            exists = await cur.fetchone()

        if exists:
            await db.execute("DELETE FROM activity_participants WHERE session_id = ? AND user_id = ?", (session_id, user_id))
            status = "left"
        else:
            async with db.execute("SELECT COUNT(*) AS cnt FROM activity_participants WHERE session_id = ?", (session_id,)) as cur:
                cnt = int((await cur.fetchone())["cnt"])
            if cnt >= max_slots and not (is_priority or force_bypass_limit):
                await db.commit()
                return "full", cnt
            await db.execute(
                "INSERT INTO activity_participants (session_id, user_id, is_priority, joined_at) VALUES (?, ?, ?, ?)",
                (session_id, user_id, 1 if is_priority else 0, now),
            )
            status = "joined"

        async with db.execute("SELECT COUNT(*) AS cnt FROM activity_participants WHERE session_id = ?", (session_id,)) as cur:
            new_cnt = int((await cur.fetchone())["cnt"])
        await db.commit()
    return status, new_cnt


async def create_activity_ban(
    guild_id: int,
    kind: str,
    user_id: int,
    moderator_id: int,
    reason: str,
    expires_at: int | None,
) -> int:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "UPDATE activity_bans SET active = 0 WHERE guild_id = ? AND kind = ? AND user_id = ? AND active = 1",
            (guild_id, kind, user_id),
        )
        cur = await db.execute(
            '''
            INSERT INTO activity_bans (guild_id, kind, user_id, moderator_id, reason, issued_at, expires_at, active)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1)
            ''',
            (guild_id, kind, user_id, moderator_id, reason.strip(), now, expires_at),
        )
        bid = int(cur.lastrowid)
        await db.commit()
    return bid


async def get_active_activity_ban(guild_id: int, kind: str, user_id: int) -> dict | None:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        async with db.execute(
            '''
            SELECT * FROM activity_bans
            WHERE guild_id = ? AND kind = ? AND user_id = ? AND active = 1
              AND (expires_at IS NULL OR expires_at > ?)
            ORDER BY id DESC LIMIT 1
            ''',
            (guild_id, kind, user_id, now),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def remove_activity_ban(guild_id: int, kind: str, user_id: int) -> bool:
    async with db_session(EVENTS_DB) as db:
        cur = await db.execute(
            "UPDATE activity_bans SET active = 0 WHERE guild_id = ? AND kind = ? AND user_id = ? AND active = 1",
            (guild_id, kind, user_id),
        )
        await db.commit()
        return (cur.rowcount or 0) > 0


async def pop_expired_activity_bans() -> list[dict]:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT * FROM activity_bans WHERE active = 1 AND expires_at IS NOT NULL AND expires_at <= ?",
            (now,),
        ) as cur:
            rows = [dict(r) for r in await cur.fetchall()]
        for r in rows:
            await db.execute("UPDATE activity_bans SET active = 0 WHERE id = ?", (r["id"],))
        await db.commit()
    return rows


async def get_mafia_priorities(guild_id: int) -> tuple[list[int], list[int]]:
    async with db_session(EVENTS_DB) as db:
        async with db.execute("SELECT target_id, target_type FROM mafia_priorities WHERE guild_id = ?", (guild_id,)) as cur:
            rows = await cur.fetchall()
    return (
        [int(r["target_id"]) for r in rows if r["target_type"] == "user"],
        [int(r["target_id"]) for r in rows if r["target_type"] == "role"],
    )


async def toggle_mafia_priority(guild_id: int, target_id: int, target_type: str, actor_id: int) -> bool:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        async with db.execute(
            "SELECT 1 FROM mafia_priorities WHERE guild_id = ? AND target_id = ? AND target_type = ?",
            (guild_id, target_id, target_type),
        ) as cur:
            exists = await cur.fetchone()
        if exists:
            await db.execute(
                "DELETE FROM mafia_priorities WHERE guild_id = ? AND target_id = ? AND target_type = ?",
                (guild_id, target_id, target_type),
            )
            added = False
        else:
            await db.execute(
                "INSERT INTO mafia_priorities (guild_id, target_id, target_type, added_by, added_at) VALUES (?, ?, ?, ?, ?)",
                (guild_id, target_id, target_type, actor_id, now),
            )
            added = True
        await db.commit()
    return added


async def update_mafia_penalty(
    session_id: int,
    user_id: int,
    *,
    foul_delta: int = 0,
    warn_delta: int = 0,
    ppk_delta: int = 0,
    lifted: int | None = None,
) -> dict:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "INSERT OR IGNORE INTO mafia_table_penalties (session_id, user_id, updated_at) VALUES (?, ?, ?)",
            (session_id, user_id, now),
        )
        await db.execute(
            '''
            UPDATE mafia_table_penalties
            SET fouls = MAX(0, fouls + ?),
                warns = MAX(0, warns + ?),
                ppk = MAX(0, ppk + ?),
                lifted = COALESCE(?, lifted),
                updated_at = ?
            WHERE session_id = ? AND user_id = ?
            ''',
            (foul_delta, warn_delta, ppk_delta, lifted, now, session_id, user_id),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM mafia_table_penalties WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        ) as cur:
            return dict(await cur.fetchone())


async def get_mafia_penalty(session_id: int, user_id: int) -> dict | None:
    async with db_session(EVENTS_DB) as db:
        async with db.execute(
            "SELECT * FROM mafia_table_penalties WHERE session_id = ? AND user_id = ?",
            (session_id, user_id),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_stage_config(guild_id: int) -> dict:
    async with db_session(EVENTS_DB) as db:
        await db.execute("INSERT OR IGNORE INTO stage_config (guild_id) VALUES (?)", (guild_id,))
        await db.commit()
        async with db.execute("SELECT * FROM stage_config WHERE guild_id = ?", (guild_id,)) as cur:
            return dict(await cur.fetchone())


async def update_stage_config(guild_id: int, **kwargs) -> dict:
    updates = {k: v for k, v in kwargs.items() if k in STAGE_CONFIG_COLS}
    if not updates:
        return await get_stage_config(guild_id)
    async with db_session(EVENTS_DB) as db:
        await db.execute("INSERT OR IGNORE INTO stage_config (guild_id) VALUES (?)", (guild_id,))
        set_clause = ", ".join(f"{c} = ?" for c in updates)
        await db.execute(f"UPDATE stage_config SET {set_clause} WHERE guild_id = ?", (*updates.values(), guild_id))
        await db.commit()
        async with db.execute("SELECT * FROM stage_config WHERE guild_id = ?", (guild_id,)) as cur:
            return dict(await cur.fetchone())


async def create_stage_session(
    guild_id: int,
    host_id: int,
    title: str,
    topic: str,
    channel_id: int | None,
    announce_channel_id: int | None,
) -> dict:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        cur = await db.execute(
            '''
            INSERT INTO stage_sessions (guild_id, host_id, title, topic, channel_id, announce_channel_id, status, started_at)
            VALUES (?, ?, ?, ?, ?, ?, 'live', ?)
            ''',
            (guild_id, host_id, title.strip(), topic.strip(), channel_id, announce_channel_id, now),
        )
        sid = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM stage_sessions WHERE id = ?", (sid,)) as cur2:
            return dict(await cur2.fetchone())


async def update_stage_session(stage_id: int, **kwargs) -> dict | None:
    allowed = {"title", "topic", "message_id", "status", "ended_at"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return await get_stage_session(stage_id)
    async with db_session(EVENTS_DB) as db:
        set_clause = ", ".join(f"{c} = ?" for c in updates)
        await db.execute(f"UPDATE stage_sessions SET {set_clause} WHERE id = ?", (*updates.values(), stage_id))
        await db.commit()
        async with db.execute("SELECT * FROM stage_sessions WHERE id = ?", (stage_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def get_stage_session(stage_id: int) -> dict | None:
    async with db_session(EVENTS_DB) as db:
        async with db.execute("SELECT * FROM stage_sessions WHERE id = ?", (stage_id,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def list_live_stages(guild_id: int) -> list[dict]:
    async with db_session(EVENTS_DB) as db:
        async with db.execute(
            "SELECT * FROM stage_sessions WHERE guild_id = ? AND status = 'live' ORDER BY id DESC LIMIT 25",
            (guild_id,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def add_stage_question(stage_id: int, user_id: int, question: str) -> int:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        cur = await db.execute(
            "INSERT INTO stage_questions (stage_id, user_id, question, created_at) VALUES (?, ?, ?, ?)",
            (stage_id, user_id, question.strip(), now),
        )
        await db.commit()
        return int(cur.lastrowid)


async def list_stage_questions(stage_id: int) -> list[dict]:
    async with db_session(EVENTS_DB) as db:
        async with db.execute(
            "SELECT * FROM stage_questions WHERE stage_id = ? AND answered = 0 ORDER BY id ASC LIMIT 15",
            (stage_id,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def mark_stage_question_answered(q_id: int):
    async with db_session(EVENTS_DB) as db:
        await db.execute("UPDATE stage_questions SET answered = 1 WHERE id = ?", (q_id,))
        await db.commit()


async def get_tournament_config(guild_id: int) -> dict:
    async with db_session(EVENTS_DB) as db:
        await db.execute("INSERT OR IGNORE INTO tournament_config (guild_id) VALUES (?)", (guild_id,))
        await db.commit()
        async with db.execute("SELECT * FROM tournament_config WHERE guild_id = ?", (guild_id,)) as cur:
            return dict(await cur.fetchone())


async def update_tournament_config(guild_id: int, **kwargs) -> dict:
    updates = {k: v for k, v in kwargs.items() if k in TOURNAMENT_CONFIG_COLS}
    if not updates:
        return await get_tournament_config(guild_id)
    async with db_session(EVENTS_DB) as db:
        await db.execute("INSERT OR IGNORE INTO tournament_config (guild_id) VALUES (?)", (guild_id,))
        set_clause = ", ".join(f"{c} = ?" for c in updates)
        await db.execute(f"UPDATE tournament_config SET {set_clause} WHERE guild_id = ?", (*updates.values(), guild_id))
        await db.commit()
        async with db.execute("SELECT * FROM tournament_config WHERE guild_id = ?", (guild_id,)) as cur:
            return dict(await cur.fetchone())


async def create_tournament(
    guild_id: int,
    host_id: int,
    channel_id: int,
    *,
    title: str,
    game_name: str,
    fmt: str,
    prize_pool: str,
    max_slots: int,
    starts_at: int,
) -> dict:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        cur = await db.execute(
            '''
            INSERT INTO tournaments (
                guild_id, host_id, title, game_name, format, prize_pool,
                max_slots, starts_at, channel_id, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
            ''',
            (guild_id, host_id, title.strip(), game_name.strip(), fmt, prize_pool.strip(), max(2, max_slots), starts_at, channel_id, now),
        )
        tid = int(cur.lastrowid)
        await db.commit()
        async with db.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)) as cur2:
            return dict(await cur2.fetchone())


async def get_tournament(tid: int) -> dict | None:
    async with db_session(EVENTS_DB) as db:
        async with db.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def list_active_tournaments(guild_id: int) -> list[dict]:
    async with db_session(EVENTS_DB) as db:
        async with db.execute(
            "SELECT * FROM tournaments WHERE guild_id = ? AND status IN ('open', 'running') ORDER BY id DESC LIMIT 25",
            (guild_id,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def update_tournament(tid: int, **kwargs) -> dict | None:
    allowed = {"message_id", "status", "bracket_json", "winner_text"}
    updates = {k: v for k, v in kwargs.items() if k in allowed}
    if not updates:
        return await get_tournament(tid)
    if "bracket_json" in updates and not isinstance(updates["bracket_json"], str):
        updates["bracket_json"] = json.dumps(updates["bracket_json"], ensure_ascii=False)
    async with db_session(EVENTS_DB) as db:
        set_clause = ", ".join(f"{c} = ?" for c in updates)
        await db.execute(f"UPDATE tournaments SET {set_clause} WHERE id = ?", (*updates.values(), tid))
        await db.commit()
        async with db.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def toggle_tournament_entry(tid: int, user_id: int, team_name: str, max_slots: int) -> tuple[str, int]:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        await db.execute("BEGIN IMMEDIATE")
        async with db.execute(
            "SELECT 1 FROM tournament_entries WHERE tournament_id = ? AND user_id = ?",
            (tid, user_id),
        ) as cur:
            exists = await cur.fetchone()
        if exists:
            await db.execute("DELETE FROM tournament_entries WHERE tournament_id = ? AND user_id = ?", (tid, user_id))
            st = "left"
        else:
            async with db.execute("SELECT COUNT(*) AS cnt FROM tournament_entries WHERE tournament_id = ?", (tid,)) as cur:
                cnt = int((await cur.fetchone())["cnt"])
            if cnt >= max_slots:
                await db.commit()
                return "full", cnt
            await db.execute(
                "INSERT INTO tournament_entries (tournament_id, user_id, team_name, joined_at) VALUES (?, ?, ?, ?)",
                (tid, user_id, team_name.strip()[:40], now),
            )
            st = "joined"
        async with db.execute("SELECT COUNT(*) AS cnt FROM tournament_entries WHERE tournament_id = ?", (tid,)) as cur:
            new_cnt = int((await cur.fetchone())["cnt"])
        await db.commit()
    return st, new_cnt


async def get_tournament_entries(tid: int) -> list[dict]:
    async with db_session(EVENTS_DB) as db:
        async with db.execute(
            "SELECT * FROM tournament_entries WHERE tournament_id = ? ORDER BY joined_at ASC",
            (tid,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_valorant_config(guild_id: int) -> dict:
    async with db_session(EVENTS_DB) as db:
        await db.execute("INSERT OR IGNORE INTO valorant_config (guild_id) VALUES (?)", (guild_id,))
        await db.commit()
        async with db.execute("SELECT * FROM valorant_config WHERE guild_id = ?", (guild_id,)) as cur:
            return dict(await cur.fetchone())


async def update_valorant_config(guild_id: int, **kwargs) -> dict:
    updates = {k: v for k, v in kwargs.items() if k in VALORANT_CONFIG_COLS}
    if not updates:
        return await get_valorant_config(guild_id)
    async with db_session(EVENTS_DB) as db:
        await db.execute("INSERT OR IGNORE INTO valorant_config (guild_id) VALUES (?)", (guild_id,))
        set_clause = ", ".join(f"{c} = ?" for c in updates)
        await db.execute(f"UPDATE valorant_config SET {set_clause} WHERE guild_id = ?", (*updates.values(), guild_id))
        await db.commit()
        async with db.execute("SELECT * FROM valorant_config WHERE guild_id = ?", (guild_id,)) as cur:
            return dict(await cur.fetchone())


async def get_valorant_link(guild_id: int, user_id: int) -> dict | None:
    async with db_session(EVENTS_DB) as db:
        async with db.execute(
            "SELECT * FROM valorant_links WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            row = await cur.fetchone()
    return dict(row) if row else None


async def upsert_valorant_link(
    guild_id: int,
    user_id: int,
    *,
    riot_name: str,
    riot_tag: str,
    region: str = "eu",
    rank_tier: str = "Не определён",
    elo: int = 0,
) -> dict:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        await db.execute(
            '''
            INSERT INTO valorant_links (guild_id, user_id, riot_name, riot_tag, region, rank_tier, elo, linked_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id) DO UPDATE SET
                riot_name = excluded.riot_name,
                riot_tag = excluded.riot_tag,
                region = excluded.region,
                rank_tier = excluded.rank_tier,
                elo = excluded.elo,
                linked_at = COALESCE(linked_at, excluded.linked_at),
                updated_at = excluded.updated_at
            ''',
            (guild_id, user_id, riot_name.strip(), riot_tag.strip(), region.lower(), rank_tier, int(elo), now, now),
        )
        await db.commit()
        async with db.execute(
            "SELECT * FROM valorant_links WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            return dict(await cur.fetchone())


async def unlink_valorant_account(guild_id: int, user_id: int, *, block: bool = False, reason: str = "") -> bool:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        async with db.execute(
            "SELECT 1 FROM valorant_links WHERE guild_id = ? AND user_id = ?",
            (guild_id, user_id),
        ) as cur:
            exists = await cur.fetchone()
        if not exists and not block:
            return False
        if not exists:
            await db.execute(
                "INSERT INTO valorant_links (guild_id, user_id, blocked, blocked_reason, updated_at) VALUES (?, ?, 1, ?, ?)",
                (guild_id, user_id, reason.strip(), now),
            )
        else:
            await db.execute(
                '''
                UPDATE valorant_links
                SET riot_name = NULL, riot_tag = NULL, linked_at = NULL,
                    blocked = CASE WHEN ? = 1 THEN 1 ELSE blocked END,
                    blocked_reason = CASE WHEN ? = 1 THEN ? ELSE blocked_reason END,
                    updated_at = ?
                WHERE guild_id = ? AND user_id = ?
                ''',
                (1 if block else 0, 1 if block else 0, reason.strip(), now, guild_id, user_id),
            )
        await db.commit()
    return True


async def unblock_valorant_link(guild_id: int, user_id: int) -> bool:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        cur = await db.execute(
            "UPDATE valorant_links SET blocked = 0, blocked_reason = '', updated_at = ? WHERE guild_id = ? AND user_id = ? AND blocked = 1",
            (now, guild_id, user_id),
        )
        await db.commit()
        return (cur.rowcount or 0) > 0


async def record_valoduel_result(guild_id: int, winner_id: int, loser_id: int):
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        for uid, won, lost in [(winner_id, 1, 0), (loser_id, 0, 1)]:
            await db.execute(
                '''
                INSERT INTO valorant_links (guild_id, user_id, duels_won, duels_lost, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(guild_id, user_id) DO UPDATE SET
                    duels_won = duels_won + excluded.duels_won,
                    duels_lost = duels_lost + excluded.duels_lost,
                    updated_at = excluded.updated_at
                ''',
                (guild_id, uid, won, lost, now),
            )
        await db.commit()


async def get_valocheck_access(guild_id: int) -> tuple[list[int], list[int]]:
    async with db_session(EVENTS_DB) as db:
        async with db.execute("SELECT target_id, target_type FROM valocheck_access WHERE guild_id = ?", (guild_id,)) as cur:
            rows = await cur.fetchall()
    return (
        [int(r["target_id"]) for r in rows if r["target_type"] == "user"],
        [int(r["target_id"]) for r in rows if r["target_type"] == "role"],
    )


async def toggle_valocheck_access(guild_id: int, target_id: int, target_type: str, actor_id: int) -> bool:
    now = int(time.time())
    async with db_session(EVENTS_DB) as db:
        async with db.execute(
            "SELECT 1 FROM valocheck_access WHERE guild_id = ? AND target_id = ? AND target_type = ?",
            (guild_id, target_id, target_type),
        ) as cur:
            exists = await cur.fetchone()
        if exists:
            await db.execute(
                "DELETE FROM valocheck_access WHERE guild_id = ? AND target_id = ? AND target_type = ?",
                (guild_id, target_id, target_type),
            )
            added = False
        else:
            await db.execute(
                "INSERT INTO valocheck_access (guild_id, target_id, target_type, added_by, added_at) VALUES (?, ?, ?, ?, ?)",
                (guild_id, target_id, target_type, actor_id, now),
            )
            added = True
        await db.commit()
    return added
