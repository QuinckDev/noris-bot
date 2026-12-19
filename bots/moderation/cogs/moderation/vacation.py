import discord
from discord import app_commands
from discord.ext import commands
from bots.moderation.constants import BRANCH_MODERATION
from bots.moderation.vacation_common import handle_vacation_command


class ModVacationCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="mod-vacation", description="Запросить отпуск по ветке Moderation")
    @app_commands.describe(
        duration="Срок отпуска (например: 3d, 7d, 14d)",
        reason="Причина ухода в отпуск",
    )
    async def mod_vacation_cmd(self, interaction: discord.Interaction, duration: str, reason: str):
        await handle_vacation_command(interaction, BRANCH_MODERATION, duration, reason)


async def setup(bot: commands.Bot):
    await bot.add_cog(ModVacationCog(bot))
