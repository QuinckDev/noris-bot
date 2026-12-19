from contextlib import asynccontextmanager
from pathlib import Path
import aiosqlite

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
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
