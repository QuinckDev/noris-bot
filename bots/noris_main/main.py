import os
import asyncio
import traceback
from pathlib import Path
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
from core.economy import init_economy_db
from core.permissions import setup_permissions
from core.staff_engine import init_staff_db
from core.style import send_error_card
from bots.noris_main.db import init_main_db
from bots.noris_main.cogs.auctions import AuctionBidButton
from bots.noris_main.cogs.giveaways import GiveawayJoinButton
from bots.noris_main.cogs.recruitments import (
    ActivityRequestDecisionButton,
    RecruitmentApplyButton,
    RecruitmentDecisionButton,
)

load_dotenv()


class NorisMainBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.all()
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        await init_economy_db()
        await init_main_db()
        await init_staff_db()
        await setup_permissions(self)
        self.tree.on_error = self._on_tree_error

        self.add_dynamic_items(
            AuctionBidButton,
            GiveawayJoinButton,
            RecruitmentApplyButton,
            RecruitmentDecisionButton,
            ActivityRequestDecisionButton,
        )

        cogs_root = Path(__file__).resolve().parent / "cogs"
        for file in sorted(cogs_root.rglob("*.py")):
            if file.name.startswith("_"):
                continue
            rel = file.relative_to(cogs_root).with_suffix("")
            ext_name = "bots.noris_main.cogs." + ".".join(rel.parts)
            await self.load_extension(ext_name)

        await self.tree.sync()

    async def _on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.CheckFailure):
            return
        print(f"[Noris Main Command Error: {interaction.command}]")
        traceback.print_exception(type(error), error, error.__traceback__)
        await send_error_card(
            interaction,
            "Ошибка выполнения команды",
            "Произошла внутренняя ошибка. Попробуйте позже.",
        )

    async def on_ready(self):
        print(f"[Noris Main] Запущен как {self.user} ({self.user.id})")


async def main():
    token = os.getenv("TOKEN_MAIN")
    if not token:
        raise RuntimeError("Не задан TOKEN_MAIN в файле .env")
    bot = NorisMainBot()
    await bot.start(token)


if __name__ == "__main__":
    asyncio.run(main())
