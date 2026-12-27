from discord.ext import commands
from core.staff_engine import BRANCH_SPECS, register_staff_branch


async def setup(bot: commands.Bot):
    # Подключает 9 команд ветки Creative:
    # /creative-manage, /creative-profile, /creative-task, /creative-timeoff, /creative-vacation,
    # /creatives-blacklist, /creatives-settings, /creatives-shop, /creatives-table
    await register_staff_branch(bot, BRANCH_SPECS["creative"])
