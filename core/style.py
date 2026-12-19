import asyncio
import traceback
import discord


async def safe_defer(interaction: discord.Interaction, *, ephemeral: bool = False) -> bool:
    """Мгновенно подтверждает взаимодействие (продлевая токен с 3 сек до 15 мин)."""
    if interaction.response.is_done():
        return True
    try:
        await interaction.response.defer(ephemeral=ephemeral)
        return True
    except (discord.NotFound, discord.HTTPException):
        return False


def spawn_background(coro, *, label: str = "background_task") -> asyncio.Task:
    """Запускает фоновую задачу без блокировки ответа пользователю и с перехватом ошибок."""
    async def _runner():
        try:
            await coro
        except Exception:
            print(f"[Noris Background Error: {label}]")
            traceback.print_exc()

    return asyncio.create_task(_runner())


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
    """Безопасно отправляет эфемерную карточку ошибки до или после defer()."""
    card = noris_card(title, body, interaction.user)
    try:
        if interaction.response.is_done():
            await interaction.followup.send(view=card, ephemeral=True)
        else:
            await interaction.response.send_message(view=card, ephemeral=True)
    except (discord.NotFound, discord.HTTPException):
        pass
