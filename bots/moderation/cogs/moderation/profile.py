import discord
from discord import app_commands
from discord.ext import commands
from bots.moderation.constants import BRANCH_MODERATION
from bots.moderation.staff_common import handle_profile_command


class ModProfileCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="moderation-profile", description="Профиль сотрудника ветки Moderation")
    @app_commands.describe(user="Сотрудник (оставьте пустым, чтобы открыть свой профиль)")
    async def moderation_profile_cmd(self, interaction: discord.Interaction, user: discord.User | None = None):
        await handle_profile_command(self.bot, interaction, BRANCH_MODERATION, user)


async def setup(bot: commands.Bot):
    await bot.add_cog(ModProfileCog(bot))
