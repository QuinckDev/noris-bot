import discord
from core.permissions import has_category_access
from core.staff_engine.db import get_branch_config
from core.time_utils import format_duration, parse_duration
from bots.moderation.db import get_mod_whitelist


def detect_device(member: discord.Member) -> str:
    devices = []
    if member.desktop_status != discord.Status.offline:
        devices.append("Компьютер")
    if member.mobile_status != discord.Status.offline:
        devices.append("Телефон")
    if member.web_status != discord.Status.offline:
        devices.append("Браузер")
    return ", ".join(devices) if devices else "Неизвестное устройство"


async def is_support_staff(member: discord.Member, cfg: dict) -> bool:
    if member.id == member.guild.owner_id or member.guild_permissions.administrator:
        return True
    if await has_category_access(member.guild, member, "support") or await has_category_access(member.guild, member, "sup_manage"):
        return True
    role_ids = set()
    if cfg.get("support_role_id"):
        role_ids.add(int(cfg["support_role_id"]))
    se_cfg = await get_branch_config(member.guild.id, "support")
    if se_cfg.get("staff_role_id"):
        role_ids.add(int(se_cfg["staff_role_id"]))
    if se_cfg.get("curator_role_id"):
        role_ids.add(int(se_cfg["curator_role_id"]))
    return any(r.id in role_ids for r in member.roles)


async def is_moderator_staff(member: discord.Member, cfg: dict) -> bool:
    if member.id == member.guild.owner_id or member.guild_permissions.administrator:
        return True
    if await has_category_access(member.guild, member, "moderation") or await has_category_access(member.guild, member, "mod_manage"):
        return True
    role_ids = set()
    if cfg.get("moderator_role_id"):
        role_ids.add(int(cfg["moderator_role_id"]))
    se_cfg = await get_branch_config(member.guild.id, "moderator")
    if se_cfg.get("staff_role_id"):
        role_ids.add(int(se_cfg["staff_role_id"]))
    if se_cfg.get("curator_role_id"):
        role_ids.add(int(se_cfg["curator_role_id"]))
    return any(r.id in role_ids for r in member.roles)


async def is_target_whitelisted(guild: discord.Guild, target: discord.Member) -> bool:
    if target.id == guild.owner_id:
        return True
    users, roles = await get_mod_whitelist(guild.id)
    if target.id in users:
        return True
    role_set = set(roles)
    return any(r.id in role_set for r in target.roles if not r.is_default())


async def check_target_hierarchy(caller: discord.Member, target: discord.Member) -> str | None:
    if caller.id == caller.guild.owner_id:
        return None
    if target.id == caller.id:
        return "Нельзя применить наказание к самому себе."
    if target.id == caller.guild.owner_id:
        return "Нельзя применить наказание к владельцу сервера."
    if target.top_role >= caller.top_role:
        return "Нельзя применить наказание к пользователю с ролью выше или равной вашей."

    if await is_target_whitelisted(caller.guild, target):
        bypass = (
            await has_category_access(caller.guild, caller, "mod_manage")
            or await has_category_access(caller.guild, caller, "moderation")
        )
        if not bypass:
            return "Этот пользователь находится в **вайтлисте модерации** (`/whitelist-menu`). Наказание заблокировано."
    return None
