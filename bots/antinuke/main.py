import os
import asyncio
import traceback
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
from core.permissions import init_permissions_db
from core.style import send_error_card
from bots.antinuke.db import init_antinuke_db
from bots.antinuke.alerts import UnquarantineButton

load_dotenv()


class AntinukeBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.all()
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        await init_antinuke_db()
        await init_permissions_db()
        self.tree.on_error = self._on_tree_error
        self.add_dynamic_items(UnquarantineButton)
        await self.load_extension("bots.antinuke.cogs.protector")
        await self.load_extension("bots.antinuke.cogs.panel")
        await self.load_extension("bots.antinuke.cogs.quarantine")
        await self.tree.sync()

    async def _on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.CheckFailure):
            return
        print(f"[Antinuke Command Error: {interaction.command}]")
        traceback.print_exception(type(error), error, error.__traceback__)
        await send_error_card(
            interaction,
            "Ошибка выполнения команды",
            "Произошла внутренняя ошибка. Попробуйте позже.",
        )

    async def on_ready(self):
        print(f"[Antinuke] Запущен как {self.user} ({self.user.id})")


async def main():
    token = os.getenv("TOKEN_ANTINUKE")
    if not token:
        raise RuntimeError("Не задан TOKEN_ANTINUKE в файле .env")
    bot = AntinukeBot()
    await bot.start(token)


if __name__ == "__main__":
    asyncio.run(main())
