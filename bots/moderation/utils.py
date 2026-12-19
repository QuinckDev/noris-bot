import re
import discord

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
    """
    Парсит строки длительности вроде '10m', '1h', '7d', '1d 12h'.
    При allow_permanent=False допускаются только строго положительные сроки.
    Возвращает (is_valid, seconds_or_None_for_permanent).
    """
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
    days, rem = divmod(seconds, 86400)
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


def detect_device(member: discord.Member) -> str:
    devices = []
    if member.desktop_status != discord.Status.offline:
        devices.append("Компьютер")
    if member.mobile_status != discord.Status.offline:
        devices.append("Телефон")
    if member.web_status != discord.Status.offline:
        devices.append("Браузер")
    return ", ".join(devices) if devices else "Неизвестное устройство"


def can_use_support(member: discord.Member, cfg: dict) -> bool:
    if member.guild_permissions.administrator or member.id == member.guild.owner_id:
        return True
    role_id = cfg.get("support_role_id")
    return bool(role_id and any(r.id == role_id for r in member.roles))


def can_use_moderator(member: discord.Member, cfg: dict) -> bool:
    if member.guild_permissions.administrator or member.id == member.guild.owner_id:
        return True
    role_id = cfg.get("moderator_role_id")
    return bool(role_id and any(r.id == role_id for r in member.roles))


def check_target_hierarchy(caller: discord.Member, target: discord.Member) -> str | None:
    """Возвращает текст ошибки, если caller не имеет права наказывать target."""
    if caller.id == caller.guild.owner_id:
        return None
    if target.id == caller.id:
        return "Нельзя применить наказание к самому себе."
    if target.id == caller.guild.owner_id:
        return "Нельзя применить наказание к владельцу сервера."
    if target.top_role >= caller.top_role:
        return "Нельзя применить наказание к пользователю с ролью выше или равной вашей."
    return None
