import os
from contextlib import asynccontextmanager
from pathlib import Path
import aiosqlite

BASE_DIR = Path(__file__).resolve().parent.parent


def _resolve_data_dir() -> Path:
    env_dir = os.getenv("DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir)

    # На Amvera постоянное хранилище по умолчанию примонтировано в /data
    amvera_data = Path("/data")
    if amvera_data.is_dir() and os.access(amvera_data, os.W_OK):
        return amvera_data

    return BASE_DIR / "data"


DATA_DIR = _resolve_data_dir()
DATA_DIR.mkdir(parents=True, exist_ok=True)


async def get_db(db_name: str) -> aiosqlite.Connection:
    db = await aiosqlite.connect(DATA_DIR / db_name)
    await db.execute("PRAGMA journal_mode=WAL;")
    await db.execute("PRAGMA busy_timeout=5000;")
    db.row_factory = aiosqlite.Row
    return db


@asynccontextmanager
async def db_session(db_name: str):
    db = await get_db(db_name)
    try:
        yield db
    except Exception:
        try:
            await db.rollback()
        except Exception:
            pass
        raise
    finally:
        await db.close()
