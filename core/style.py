import asyncio
import traceback
import discord


async def safe_defer(interaction: discord.Interaction, *, ephemeral: bool = False) -> bool:
    if interaction.response.is_done():
        return True
    try:
        await interaction.response.defer(ephemeral=ephemeral)
        return True
    except (discord.NotFound, discord.HTTPException):
        return False


def spawn_background(coro, *, label: str = "background_task") -> asyncio.Task:
    async def _runner():
        try:
            await coro
        except Exception:
            print(f"[Noris Background Error: {label}]")
            traceback.print_exc()

    return asyncio.create_task(_runner())


def clean_inline(text: str | None, *, fallback: str = "—") -> str:
    cleaned = " ".join((text or "").splitlines()).strip()
    return cleaned.replace("**", r"\*\*") if cleaned else fallback


class NorisLayout(discord.ui.LayoutView):
    def __init__(self, *, timeout: float | None = 180):
        super().__init__(timeout=timeout)

    def build_container(
        self,
        title: str,
        body: str,
        user: discord.abc.User | None = None,
        *rows: discord.ui.ActionRow,
    ) -> discord.ui.Container:
        if user is not None:
            header: discord.ui.Item = discord.ui.Section(
                discord.ui.TextDisplay(f"### {title}"),
                discord.ui.TextDisplay(body),
                accessory=discord.ui.Thumbnail(user.display_avatar.url),
            )
        else:
            header = discord.ui.TextDisplay(f"### {title}\n{body}")

        items: list[discord.ui.Item] = [header]
        if rows:
            items.append(discord.ui.Separator())
            items.extend(rows)

        return discord.ui.Container(*items, accent_color=None)

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: discord.ui.Item):
        if isinstance(error, discord.NotFound):
            return
        print(f"[Noris UI Error in {type(self).__name__}]")
        traceback.print_exc()
        await send_error_card(
            interaction,
            "Ошибка взаимодействия",
            "Не удалось выполнить действие. Попробуйте открыть панель заново.",
        )


def noris_card(
    title: str,
    body: str,
    user: discord.abc.User | None = None,
    timeout: float | None = 180,
) -> NorisLayout:
    view = NorisLayout(timeout=timeout)
    view.add_item(view.build_container(title, body, user))
    return view


async def send_error_card(interaction: discord.Interaction, title: str, body: str):
    card = noris_card(title, body, interaction.user)
    try:
        if interaction.response.is_done():
            await interaction.followup.send(view=card, ephemeral=True)
        else:
            await interaction.response.send_message(view=card, ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        pass


async def send_info_card(
    interaction: discord.Interaction,
    title: str,
    body: str,
    *,
    user: discord.abc.User | None = None,
    ephemeral: bool = True,
):
    card = noris_card(title, body, user if user is not None else interaction.user)
    try:
        if interaction.response.is_done():
            await interaction.followup.send(view=card, ephemeral=ephemeral)
        else:
            await interaction.response.send_message(view=card, ephemeral=ephemeral)
    except (discord.NotFound, discord.HTTPException):
        pass


async def safe_send_dm(user: discord.abc.User | None, title: str, body: str) -> bool:
    if user is None:
        return False
    try:
        await user.send(view=noris_card(title, body))
        return True
    except (discord.Forbidden, discord.HTTPException):
        return False


async def resolve_sendable_channel(guild: discord.Guild, channel_id: int | None):
    if not channel_id:
        return None
    target = guild.get_channel_or_thread(channel_id)
    if target is None:
        try:
            target = await guild.fetch_channel(channel_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None
    if not isinstance(target, (discord.Thread, discord.TextChannel)):
        return None
    if isinstance(target, discord.Thread) and target.archived:
        try:
            await target.edit(archived=False)
        except (discord.Forbidden, discord.HTTPException):
            return None
    return target


async def send_log_card(
    guild: discord.Guild,
    channel_id: int | None,
    title: str,
    body: str,
    user: discord.abc.User | None = None,
) -> bool:
    target = await resolve_sendable_channel(guild, channel_id)
    if target is None:
        return False
    try:
        await target.send(view=noris_card(title, body, user))
        return True
    except (discord.Forbidden, discord.HTTPException):
        return False
