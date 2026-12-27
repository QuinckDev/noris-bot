import os
import asyncio
import traceback
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
from core.economy import init_economy_db
from core.permissions import init_permissions_db
from core.staff_engine import init_staff_db, register_staff_dynamic_items
from core.style import send_error_card
from bots.creative.db import init_creative_db
from bots.creative.cogs.afisha import AfishaJoinButton
from bots.creative.cogs.mailer import MailerToggleButton

load_dotenv()

CREATIVE_EXTENSIONS = [
    "bots.creative.cogs.staff_branch",
    "bots.creative.cogs.afisha",
    "bots.creative.cogs.actions",
    "bots.creative.cogs.mailer",
    "bots.creative.cogs.settings",
]


class CreativeBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.all()
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        await init_permissions_db()
        await init_economy_db()
        await init_staff_db()
        await init_creative_db()

        self.tree.on_error = self._on_tree_error
        register_staff_dynamic_items(self)
        self.add_dynamic_items(AfishaJoinButton, MailerToggleButton)

        for ext_name in CREATIVE_EXTENSIONS:
            await self.load_extension(ext_name)

        await self.tree.sync()

    async def _on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.CheckFailure):
            return
        print(f"[Creative Command Error: {interaction.command}]")
        traceback.print_exception(type(error), error, error.__traceback__)
        await send_error_card(
            interaction,
            "Ошибка выполнения команды",
            "Произошла внутренняя ошибка. Попробуйте позже.",
        )

    async def on_ready(self):
        print(f"[Creative] Запущен как {self.user} ({self.user.id})")


async def main():
    token = os.getenv("TOKEN_CREATIVE")
    if not token:
        raise RuntimeError("Не задан TOKEN_CREATIVE в файле .env")
    bot = CreativeBot()
    await bot.start(token)


if __name__ == "__main__":
    asyncio.run(main())
