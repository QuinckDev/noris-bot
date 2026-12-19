import discord
from core.style import noris_card


async def send_mod_log(
    guild: discord.Guild,
    thread_id: int | None,
    card_title: str,
    body: str,
    target_user: discord.abc.User | None = None,
) -> bool:
    '''
    Sends a single Noris UI Components V2 log card as a comment inside an existing
    Discord Forum post (Thread) or TextChannel identified by thread_id.
    Never creates new forum posts.
    '''
    if not thread_id:
        return False

    target = guild.get_channel_or_thread(thread_id)
    if target is None:
        try:
            target = await guild.fetch_channel(thread_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return False

    if not isinstance(target, (discord.Thread, discord.TextChannel)):
        return False

    try:
        if isinstance(target, discord.Thread) and target.archived:
            await target.edit(archived=False)
        await target.send(view=noris_card(card_title, body, target_user))
        return True
    except (discord.Forbidden, discord.HTTPException):
        return False
