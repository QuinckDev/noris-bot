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
from bots.events.db import init_events_db
from bots.events.cogs.activities import ActivitySessionButton
from bots.events.cogs.stages import StageSpeakerDecisionButton
from bots.events.cogs.tournaments import TournamentJoinButton
from bots.events.cogs.valorant import ValoLinkButton

load_dotenv()

EVENTS_EXTENSIONS = [
    "bots.events.cogs.staff_branches",
    "bots.events.cogs.activities",
    "bots.events.cogs.stages",
    "bots.events.cogs.tournaments",
    "bots.events.cogs.valorant",
]


class EventsBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.all()
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        await init_permissions_db()
        await init_economy_db()
        await init_staff_db()
        await init_events_db()

        self.tree.on_error = self._on_tree_error
        register_staff_dynamic_items(self)
        self.add_dynamic_items(
            ActivitySessionButton,
            StageSpeakerDecisionButton,
            TournamentJoinButton,
            ValoLinkButton,
        )

        for ext_name in EVENTS_EXTENSIONS:
            await self.load_extension(ext_name)

        await self.tree.sync()

    async def _on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.CheckFailure):
            return
        print(f"[Events Command Error: {interaction.command}]")
        traceback.print_exception(type(error), error, error.__traceback__)
        await send_error_card(
            interaction,
            "Ошибка выполнения команды",
            "Произошла внутренняя ошибка. Попробуйте позже.",
        )

    async def on_ready(self):
        print(f"[Events] Запущен как {self.user} ({self.user.id})")


async def main():
    token = os.getenv("TOKEN_EVENTS")
    if not token:
        raise RuntimeError("Не задан TOKEN_EVENTS в файле .env")
    bot = EventsBot()
    await bot.start(token)


if __name__ == "__main__":
    asyncio.run(main())
