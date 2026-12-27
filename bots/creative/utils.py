import discord
from core.permissions import has_category_access
from core.staff_engine.db import get_branch_config


async def is_creative_staff(member: discord.Member) -> bool:
    if member.id == member.guild.owner_id or member.guild_permissions.administrator:
        return True
    if await has_category_access(member.guild, member, "creative") or await has_category_access(member.guild, member, "creative_manage"):
        return True
    cfg = await get_branch_config(member.guild.id, "creative")
    role_ids = {int(cfg[k]) for k in ("staff_role_id", "curator_role_id") if cfg.get(k)}
    return any(r.id in role_ids for r in member.roles)


async def is_creative_manager(member: discord.Member) -> bool:
    if member.id == member.guild.owner_id or member.guild_permissions.administrator:
        return True
    if await has_category_access(member.guild, member, "creative") or await has_category_access(member.guild, member, "creative_manage"):
        return True
    cfg = await get_branch_config(member.guild.id, "creative")
    cur_id = cfg.get("curator_role_id")
    return bool(cur_id and any(r.id == int(cur_id) for r in member.roles))
