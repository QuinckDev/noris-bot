import asyncio
import discord
from discord.ext import commands
from core.style import spawn_background
from bots.moderation.constants import PUNISHMENT_ROLE_COLUMNS
from bots.moderation.db import (
    get_guild_active_punishments_map,
    get_mod_config,
    get_user_active_punishments,
)


class MemberEntryCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._initial_sync_done = False

    async def _apply_entry_roles(
        self,
        member: discord.Member,
        cfg: dict,
        active_list: list[dict] | None = None,
    ) -> bool:
        if member.bot:
            return False

        guild = member.guild
        bot_top = guild.me.top_role
        roles_to_add: list[discord.Role] = []

        if active_list is None:
            active_list = await get_user_active_punishments(guild.id, member.id)

        member_role_ids = {r.id for r in member.roles}
        denial_id = cfg.get("denial_role_id")
        has_denial = bool(denial_id and denial_id in member_role_ids)

        for item in active_list:
            ptype = item["punishment_type"]
            if ptype == "denial":
                has_denial = True
            col = PUNISHMENT_ROLE_COLUMNS.get(ptype)
            role_id = cfg.get(col) if col else None
            if role_id and role_id not in member_role_ids:
                role = guild.get_role(role_id)
                if role and role < bot_top and role not in roles_to_add:
                    roles_to_add.append(role)

        male_id = cfg.get("male_role_id")
        female_id = cfg.get("female_role_id")
        unverify_id = cfg.get("unverify_role_id")

        is_verified = (male_id and male_id in member_role_ids) or (female_id and female_id in member_role_ids)

        if not is_verified and not has_denial and unverify_id and unverify_id not in member_role_ids:
            unverify_role = guild.get_role(unverify_id)
            if unverify_role and unverify_role < bot_top and unverify_role not in roles_to_add:
                roles_to_add.append(unverify_role)

        if roles_to_add:
            try:
                await member.add_roles(
                    *roles_to_add,
                    reason="Noris Moderation: вход на сервер (unverify / активные ограничения)",
                )
                return True
            except (discord.Forbidden, discord.HTTPException):
                return False
        return False

    async def _initial_sync(self):
        for guild in list(self.bot.guilds):
            cfg = await get_mod_config(guild.id)
            active_map = await get_guild_active_punishments_map(guild.id)
            has_unverify = bool(cfg.get("unverify_role_id"))
            if not has_unverify and not active_map:
                continue

            for member in list(guild.members):
                if member.bot:
                    continue
                user_active = active_map.get(member.id, [])
                if not has_unverify and not user_active:
                    continue
                changed = await self._apply_entry_roles(member, cfg, active_list=user_active)
                if changed:
                    await asyncio.sleep(0.15)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return
        cfg = await get_mod_config(member.guild.id)
        await self._apply_entry_roles(member, cfg)

    @commands.Cog.listener()
    async def on_ready(self):
        if self._initial_sync_done:
            return
        self._initial_sync_done = True
        spawn_background(self._initial_sync(), label="initial_entry_role_sync")


async def setup(bot: commands.Bot):
    await bot.add_cog(MemberEntryCog(bot))
