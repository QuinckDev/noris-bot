import asyncio
import os
import signal
import traceback
from dotenv import load_dotenv

load_dotenv()

from core.database import DATA_DIR
from bots.noris_main.main import NorisMainBot
from bots.antinuke.main import AntinukeBot
from bots.moderation.main import ModerationBot
from bots.creative.main import CreativeBot
from bots.events.main import EventsBot

BOT_REGISTRY = {
    "main": ("Noris Main", "TOKEN_MAIN", NorisMainBot),
    "antinuke": ("Antinuke", "TOKEN_ANTINUKE", AntinukeBot),
    "moderation": ("Moderation", "TOKEN_MOD", ModerationBot),
    "creative": ("Creative", "TOKEN_CREATIVE", CreativeBot),
    "events": ("Events", "TOKEN_EVENTS", EventsBot),
}


def _select_bot_keys() -> list[str]:
    raw_mode = os.getenv("BOT_MODE", "all").strip().lower()
    if not raw_mode or raw_mode == "all":
        return list(BOT_REGISTRY.keys())

    selected: list[str] = []
    for part in raw_mode.split(","):
        key = part.strip()
        if not key:
            continue
        if key not in BOT_REGISTRY:
            valid = ", ".join(BOT_REGISTRY.keys())
            raise RuntimeError(f"Неизвестное значение BOT_MODE='{key}'. Доступно: all, {valid}")
        if key not in selected:
            selected.append(key)
    return selected


async def _run_single_bot(name: str, token: str, bot_cls, stop_event: asyncio.Event):
    backoff = 5
    while not stop_event.is_set():
        bot = bot_cls()
        start_task = asyncio.create_task(bot.start(token))
        stop_task = asyncio.create_task(stop_event.wait())
        try:
            done, _ = await asyncio.wait(
                {start_task, stop_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop_task in done:
                print(f"[Launcher] Остановка бота {name}...")
                await bot.close()
                start_task.cancel()
                try:
                    await start_task
                except (asyncio.CancelledError, Exception):
                    pass
                break

            stop_task.cancel()
            exc = start_task.exception()
            if exc is not None:
                raise exc
            print(f"[Launcher] Бот {name} завершился штатно.")
            break
        except asyncio.CancelledError:
            await bot.close()
            raise
        except Exception:
            print(f"[Launcher] Ошибка в боте {name}, перезапуск через {backoff}с:")
            traceback.print_exc()
            try:
                await bot.close()
            except Exception:
                pass
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                backoff = min(backoff * 2, 60)


async def main():
    print(f"[Launcher] Каталог баз данных (DATA_DIR): {DATA_DIR}")

    selected_keys = _select_bot_keys()
    to_launch: list[tuple[str, str, type]] = []

    for key in selected_keys:
        name, env_var, bot_cls = BOT_REGISTRY[key]
        token = os.getenv(env_var, "").strip()
        if not token:
            print(f"[Launcher] Пропуск {name}: переменная {env_var} не задана.")
            continue
        to_launch.append((name, token, bot_cls))

    if not to_launch:
        raise RuntimeError(
            "Не задан ни один токен бота (TOKEN_MAIN, TOKEN_ANTINUKE, TOKEN_MOD, TOKEN_CREATIVE, TOKEN_EVENTS). "
            "Добавьте их в переменные окружения или в локальный .env."
        )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    names_str = ", ".join(name for name, _, _ in to_launch)
    print(f"[Launcher] Запуск ботов: {names_str}")

    tasks = [
        asyncio.create_task(_run_single_bot(name, token, bot_cls, stop_event))
        for name, token, bot_cls in to_launch
    ]
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
