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
from bots.moderation.db import init_mod_db
from bots.moderation.cogs.privates import PrivateActionSelect, PrivateControlButton
from bots.moderation.cogs.tickets import (
    AppealDecisionButton,
    AppealOpenButton,
    CallClaimButton,
    CallSpawnButton,
    ReportActionButton,
)

load_dotenv()

MOD_EXTENSIONS = [
    "bots.moderation.cogs.staff_branches",
    "bots.moderation.cogs.moderation_menu",
    "bots.moderation.cogs.verification_menu",
    "bots.moderation.cogs.settings",
    "bots.moderation.cogs.history_view",
    "bots.moderation.cogs.tickets",
    "bots.moderation.cogs.privates",
    "bots.moderation.cogs.utilities",
    "bots.moderation.cogs.on_join",
]


class ModerationBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.all()
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        await init_mod_db()
        await init_permissions_db()
        await init_economy_db()
        await init_staff_db()

        self.tree.on_error = self._on_tree_error
        register_staff_dynamic_items(self)
        self.add_dynamic_items(
            ReportActionButton,
            AppealOpenButton,
            AppealDecisionButton,
            CallSpawnButton,
            CallClaimButton,
            PrivateActionSelect,
            PrivateControlButton,
        )

        for ext_name in MOD_EXTENSIONS:
            await self.load_extension(ext_name)

        try:
            synced = await self.tree.sync()
            print(f"[Moderation] Синхронизировано команд: {len(synced)}")
        except discord.HTTPException:
            print("[Moderation] Ошибка синхронизации команд Discord:")
            traceback.print_exc()
            raise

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
