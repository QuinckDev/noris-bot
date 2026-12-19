import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import require_category
from bots.moderation.constants import BRANCH_SUPPORT
from bots.moderation.staff_common import handle_manage_command


class SupManageCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="sup-manage", description="Управление саппортом (поставить/снять с ветки, профиль)")
    @app_commands.describe(user="Пользователь сервера")
    @require_category("support")
    async def sup_manage_cmd(self, interaction: discord.Interaction, user: discord.Member):
        await handle_manage_command(interaction, user, BRANCH_SUPPORT)


async def setup(bot: commands.Bot):
    await bot.add_cog(SupManageCog(bot))
