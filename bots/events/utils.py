import discord
from core.permissions import has_category_access
from core.staff_engine.db import get_branch_config
from bots.events.db import get_mafia_priorities, get_valocheck_access

KIND_TO_BRANCH = {
    "closes": ("closemod", "closes", "closemod_manage"),
    "events": ("eventsmod", "events", "eventsmod_manage"),
    "mafia": ("mafiamod", "mafia", "mafiamod_manage"),
}


async def is_branch_host(member: discord.Member, kind: str) -> bool:
    if member.id == member.guild.owner_id or member.guild_permissions.administrator:
        return True
    branch_key, setup_perm, manage_perm = KIND_TO_BRANCH[kind]
    if await has_category_access(member.guild, member, setup_perm) or await has_category_access(member.guild, member, manage_perm):
        return True
    cfg = await get_branch_config(member.guild.id, branch_key)
    r_ids = {int(cfg[k]) for k in ("staff_role_id", "curator_role_id") if cfg.get(k)}
    return any(r.id in r_ids for r in member.roles)


async def is_branch_manager(member: discord.Member, kind: str) -> bool:
    if member.id == member.guild.owner_id or member.guild_permissions.administrator:
        return True
    branch_key, setup_perm, manage_perm = KIND_TO_BRANCH[kind]
    if await has_category_access(member.guild, member, setup_perm) or await has_category_access(member.guild, member, manage_perm):
        return True
    cfg = await get_branch_config(member.guild.id, branch_key)
    cur_id = cfg.get("curator_role_id")
    return bool(cur_id and any(r.id == int(cur_id) for r in member.roles))


async def member_has_mafia_priority(member: discord.Member) -> bool:
    users, roles = await get_mafia_priorities(member.guild.id)
    if member.id in users:
        return True
    role_set = set(roles)
    return any(r.id in role_set for r in member.roles if not r.is_default())


async def can_use_valocheck(member: discord.Member) -> bool:
    if member.id == member.guild.owner_id or member.guild_permissions.administrator:
        return True
    if await has_category_access(member.guild, member, "valorant"):
        return True
    if await is_branch_host(member, "closes"):
        return True
    users, roles = await get_valocheck_access(member.guild.id)
    if member.id in users:
        return True
    role_set = set(roles)
    return any(r.id in role_set for r in member.roles if not r.is_default())
