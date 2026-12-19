import os
import asyncio
import traceback
from pathlib import Path
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv
from core.permissions import init_permissions_db
from core.style import send_error_card
from bots.moderation.db import init_mod_db
from bots.moderation.vacation_common import VacationDecisionButton

load_dotenv()

LEGACY_ROOT_COGS = {"setup.py", "staff_profiles.py", "history.py"}


class ModerationBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.all()
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        await init_mod_db()
        await init_permissions_db()

        self.tree.on_error = self._on_tree_error
        self.add_dynamic_items(VacationDecisionButton)

        cogs_root = Path(__file__).resolve().parent / "cogs"
        for file in sorted(cogs_root.rglob("*.py")):
            if file.name.startswith("_"):
                continue
            if file.parent == cogs_root and file.name in LEGACY_ROOT_COGS:
                print(f"[Moderation] Пропуск устаревшего дубля кога: {file.relative_to(cogs_root)}")
                continue
            rel = file.relative_to(cogs_root).with_suffix("")
            ext_name = "bots.moderation.cogs." + ".".join(rel.parts)
            await self.load_extension(ext_name)

        await self.tree.sync()

    async def _on_tree_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.CheckFailure):
            return
        print(f"[Moderation Command Error: {interaction.command}]")
        traceback.print_exception(type(error), error, error.__traceback__)
        await send_error_card(
            interaction,
            "Ошибка выполнения команды",
            "Произошла внутренняя ошибка. Попробуйте позже.",
        )

    async def on_ready(self):
        print(f"[Moderation] Запущен как {self.user} ({self.user.id})")


async def main():
    token = os.getenv("TOKEN_MOD")
    if not token:
        raise RuntimeError("Не задан TOKEN_MOD в файле .env")
    bot = ModerationBot()
    await bot.start(token)


if __name__ == "__main__":
    asyncio.run(main())
