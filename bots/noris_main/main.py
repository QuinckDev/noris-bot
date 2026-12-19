import os
import asyncio
from pathlib import Path
import discord
from discord.ext import commands
from dotenv import load_dotenv
from core.permissions import setup_permissions

load_dotenv()


class NorisMainBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.all()
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        # Единый модуль /permissions для всей экосистемы Noris
        await setup_permissions(self)

        # Автозагрузка будущих когов основного бота из bots/noris_main/cogs/
        cogs_dir = Path(__file__).resolve().parent / "cogs"
        for file in sorted(cogs_dir.glob("*.py")):
            if file.name.startswith("_"):
                continue
            await self.load_extension(f"bots.noris_main.cogs.{file.stem}")

        await self.tree.sync()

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
