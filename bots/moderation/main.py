import os
import asyncio
from pathlib import Path
import discord
from discord.ext import commands
from dotenv import load_dotenv
from core.permissions import init_permissions_db
from bots.moderation.db import init_mod_db

load_dotenv()


class ModerationBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.all()
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        await init_mod_db()
        await init_permissions_db()

        cogs_path = Path(__file__).resolve().parent / "cogs"
        for file in sorted(cogs_path.glob("*.py")):
            if file.name.startswith("_"):
                continue
            await self.load_extension(f"bots.moderation.cogs.{file.stem}")

        await self.tree.sync()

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
