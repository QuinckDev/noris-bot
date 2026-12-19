import discord
from discord import app_commands
from discord.ext import commands
from bots.moderation.constants import BRANCH_SUPPORT
from bots.moderation.vacation_common import handle_vacation_command


class SupVacationCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="sup-vacation", description="Запросить отпуск по ветке Support")
    @app_commands.describe(
        duration="Срок отпуска (например: 3d, 7d, 14d)",
        reason="Причина ухода в отпуск",
    )
    async def sup_vacation_cmd(self, interaction: discord.Interaction, duration: str, reason: str):
        await handle_vacation_command(interaction, BRANCH_SUPPORT, duration, reason)


async def setup(bot: commands.Bot):
    await bot.add_cog(SupVacationCog(bot))
