import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import require_category
from bots.moderation.constants import BRANCH_MODERATION
from bots.moderation.staff_common import handle_manage_command


class ModManageCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="mod-manage", description="Управление модератором (поставить/снять с ветки, профиль)")
    @app_commands.describe(user="Пользователь сервера")
    @require_category("moderation")
    async def mod_manage_cmd(self, interaction: discord.Interaction, user: discord.Member):
        await handle_manage_command(interaction, user, BRANCH_MODERATION)


async def setup(bot: commands.Bot):
    await bot.add_cog(ModManageCog(bot))
