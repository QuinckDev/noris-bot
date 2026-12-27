import discord
from core.style import send_log_card


async def send_mod_log(
    guild: discord.Guild,
    thread_id: int | None,
    card_title: str,
    body: str,
    target_user: discord.abc.User | None = None,
) -> bool:
    return await send_log_card(guild, thread_id, card_title, body, target_user)
