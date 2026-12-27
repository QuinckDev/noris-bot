import re
from datetime import datetime, timedelta, timezone

MSK_TZ = timezone(timedelta(hours=3))

DURATION_RE = re.compile(r"(\d+)\s*([smhdwсмчдн])", re.IGNORECASE)

UNIT_SECONDS = {
    "s": 1,
    "с": 1,
    "m": 60,
    "м": 60,
    "h": 3600,
    "ч": 3600,
    "d": 86400,
    "д": 86400,
    "w": 604800,
    "н": 604800,
}

PERMANENT_KEYWORDS = {"0", "perm", "permanent", "inf", "навсегда", "бессрочно"}
MAX_DURATION_SECONDS = 315_360_000  # 10 лет


def parse_duration(raw: str, *, allow_permanent: bool = False) -> tuple[bool, int | None]:
    cleaned = raw.strip().lower()
    if not cleaned:
        return False, None
    if cleaned in PERMANENT_KEYWORDS:
        return (True, None) if allow_permanent else (False, None)

    matches = list(DURATION_RE.finditer(cleaned))
    if not matches:
        return False, None

    reconstructed = "".join(m.group(0) for m in matches)
    if re.sub(r"\s+", "", reconstructed) != re.sub(r"\s+", "", cleaned):
        return False, None

    total = 0
    for m in matches:
        amount = int(m.group(1))
        unit = m.group(2).lower()
        total += amount * UNIT_SECONDS[unit]

    if total <= 0:
        return (True, None) if allow_permanent else (False, None)
    if total > MAX_DURATION_SECONDS:
        return False, None
    return True, total


def format_duration(seconds: int | None) -> str:
    if seconds is None or seconds <= 0:
        return "Навсегда"
    parts = []
    days, rem = divmod(int(seconds), 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days:
        parts.append(f"{days} дн.")
    if hours:
        parts.append(f"{hours} ч.")
    if minutes:
        parts.append(f"{minutes} мин.")
    if secs and not parts:
        parts.append(f"{secs} сек.")
    return " ".join(parts)


def format_voice_short(seconds: int) -> str:
    total_minutes = max(0, int(seconds)) // 60
    hours, minutes = divmod(total_minutes, 60)
    if hours > 0:
        return f"{hours}ч {minutes}м"
    return f"{minutes}м"


def get_msk_day_key(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(ts, tz=MSK_TZ) if ts is not None else datetime.now(MSK_TZ)
    return dt.strftime("%Y-%m-%d")


def get_current_week_day_keys() -> list[tuple[str, str]]:
    labels = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    today = datetime.now(MSK_TZ).date()
    monday = today - timedelta(days=today.weekday())
    return [(labels[i], (monday + timedelta(days=i)).strftime("%Y-%m-%d")) for i in range(7)]


def format_number(value: int | float) -> str:
    if isinstance(value, float) and not value.is_integer():
        return f"{value:,.2f}".replace(",", " ")
    return f"{int(value):,}".replace(",", " ")
