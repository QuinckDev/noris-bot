import discord
from discord import app_commands
from discord.ext import commands
from bots.moderation.constants import BRANCH_SUPPORT
from bots.moderation.staff_common import handle_profile_command


class SupProfileCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="support-profile", description="Профиль сотрудника ветки Support")
    @app_commands.describe(user="Сотрудник (оставьте пустым, чтобы открыть свой профиль)")
    async def support_profile_cmd(self, interaction: discord.Interaction, user: discord.User | None = None):
        await handle_profile_command(self.bot, interaction, BRANCH_SUPPORT, user)


async def setup(bot: commands.Bot):
    await bot.add_cog(SupProfileCog(bot))
