import time
import traceback
import discord
from discord.ext import commands, tasks
from bots.moderation.constants import BRANCH_MODERATION, BRANCH_SUPPORT
from bots.moderation.db import get_mod_config, increment_staff_stat
from bots.moderation.staff_common import member_has_branch_role


class StaffVoiceTrackerCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._voice_sessions: dict[tuple[int, int], float] = {}
        self._voice_flush_loop.start()

    def cog_unload(self):
        self._voice_flush_loop.cancel()

    @staticmethod
    def _is_trackable_voice(member: discord.Member, voice_state: discord.VoiceState | None) -> bool:
        if member.bot or voice_state is None or voice_state.channel is None:
            return False
        if member.guild.afk_channel and voice_state.channel.id == member.guild.afk_channel.id:
            return False
        return True

    async def _flush_member_voice(self, guild: discord.Guild, member: discord.Member, seconds: int):
        if seconds <= 0 or member.bot:
            return
        cfg = await get_mod_config(guild.id)
        for branch in (BRANCH_MODERATION, BRANCH_SUPPORT):
            if member_has_branch_role(member, cfg, branch):
                await increment_staff_stat(guild.id, member.id, branch, "voice_seconds", seconds)

    async def flush_single_member(self, guild: discord.Guild, member: discord.Member):
        key = (guild.id, member.id)
        started = self._voice_sessions.get(key)
        if started is None:
            return
        now = time.time()
        elapsed = int(now - started)
        if elapsed >= 5:
            self._voice_sessions[key] = now
            await self._flush_member_voice(guild, member, elapsed)

    @commands.Cog.listener()
    async def on_ready(self):
        now = time.time()
        for guild in self.bot.guilds:
            for vc in guild.voice_channels:
                if guild.afk_channel and vc.id == guild.afk_channel.id:
                    continue
                for member in vc.members:
                    if not member.bot:
                        self._voice_sessions.setdefault((guild.id, member.id), now)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        if member.bot:
            return
        key = (member.guild.id, member.id)
        now = time.time()

        was_in = self._is_trackable_voice(member, before)
        is_in = self._is_trackable_voice(member, after)

        if was_in and not is_in:
            started = self._voice_sessions.pop(key, None)
            if started is not None:
                elapsed = int(now - started)
                if elapsed > 0:
                    await self._flush_member_voice(member.guild, member, elapsed)
        elif not was_in and is_in:
            self._voice_sessions[key] = now
        elif was_in and is_in and key not in self._voice_sessions:
            self._voice_sessions[key] = now

    @tasks.loop(seconds=60)
    async def _voice_flush_loop(self):
        try:
            now = time.time()
            for key in list(self._voice_sessions.keys()):
                guild_id, user_id = key
                guild = self.bot.get_guild(guild_id)
                member = guild.get_member(user_id) if guild else None
                if not guild or not member or not self._is_trackable_voice(member, member.voice):
                    started = self._voice_sessions.pop(key, None)
                    if guild and member and started is not None:
                        elapsed = int(now - started)
                        if elapsed > 0:
                            await self._flush_member_voice(guild, member, elapsed)
                    continue

                started = self._voice_sessions.get(key)
                if started is None:
                    continue
                elapsed = int(now - started)
                if elapsed >= 60:
                    self._voice_sessions[key] = now
                    await self._flush_member_voice(guild, member, elapsed)
        except Exception:
            print("[Moderation voice_flush_loop error]")
            traceback.print_exc()

    @_voice_flush_loop.before_loop
    async def _before_voice_flush(self):
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot):
    await bot.add_cog(StaffVoiceTrackerCog(bot))
