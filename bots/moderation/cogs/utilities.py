from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands
from core.style import NorisLayout, noris_card, safe_defer, send_error_card


class HelpSelectRow(discord.ui.ActionRow["HelpView"]):
    def __init__(self, section: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Выберите раздел справки...",
            options=[
                discord.SelectOption(label="Общие команды", value="general", default=(section == "general")),
                discord.SelectOption(label="Модерация и жалобы", value="moderation", default=(section == "moderation")),
                discord.SelectOption(label="Верификация и Support", value="support", default=(section == "support")),
                discord.SelectOption(label="Стафф-система (профили, отпуска, магазин)", value="staff", default=(section == "staff")),
            ],
        )
        sel.callback = self.on_sel
        self.add_item(sel)

    async def on_sel(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.section = interaction.data["values"][0]
        await self.view.refresh(interaction)


class HelpView(NorisLayout):
    SECTIONS = {
        "general": (
            "**Доступно всем участникам:**\n"
            "• `/help` — эта интерактивная справка\n"
            "• `/avatar [user]` — аватар пользователя\n"
            "• `/banner [user]` — баннер профиля пользователя\n"
            "• `/history` — своя история нарушений\n"
            "• `/report` — пожаловаться на нарушителя модерации"
        ),
        "moderation": (
            "**Команды ветки Moderation:**\n"
            "• `/moderation-menu <user>` — выдача/снятие ban, c.mute, v.mute, замечаний, варнов\n"
            "• `/channel-unblock <user> [channel]` — снять отстранение от канала\n"
            "• `/clear <amount> [user]` — очистка сообщений в чате\n"
            "• `/moderation-settings` — роли наказаний, сроки, каналы логов/жалоб/вызовов\n"
            "• `/whitelist-menu` — вайтлист защиты от наказаний\n"
            "• `/appeals` / `/spawn-calls` / `/privates-settings` — панели апелляций, вызовов и приваток\n"
            "• ПКМ на пользователя → `Отстранить от канала`, `Изменить никнейм`"
        ),
        "support": (
            "**Команды ветки Support:**\n"
            "• `/verification-menu <user>` — панель верификации и недопусков\n"
            "• `/verification-settings` — настройка ролей Unverify, Парень, Девушка, Недопуск\n"
            "• `/support-level [user]` — уровень саппорта и прогресс\n"
            "• ПКМ на пользователя → `Верифицировать`, `Выдать недопуск`, `Снять недопуск`, `Сменить гендер`"
        ),
        "staff": (
            "**Единая стафф-система (Moderator & Support):**\n"
            "• `/moderator-profile`, `/support-profile` — карточка сотрудника и календарь нормы\n"
            "• `/moderator-manage`, `/support-manage` — назначение, снятие, выговоры, зарплата\n"
            "• `/moderator-task`, `/support-task` — выдача и сдача заданий\n"
            "• `/moderator-vacation`, `/support-vacation` — отпуск\n"
            "• `/moderator-timeoff`, `/support-timeoff` — короткий отгул\n"
            "• `/moderators-shop`, `/supports-shop` — магазин стаффа\n"
            "• `/moderators-table`, `/supports-table` — таблица нормы\n"
            "• `/moderators-blacklist`, `/supports-blacklist` — ЧС ветки\n"
            "• `/moderators-settings`, `/supports-settings` — настройки ветки"
        ),
    }

    def __init__(self, caller: discord.Member):
        super().__init__(timeout=300)
        self.caller = caller
        self.section = "general"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта справка открыта другим пользователем.")
            return False
        return True

    async def build(self):
        self.clear_items()
        body = self.SECTIONS[self.section]
        self.add_item(self.build_container("Noris Moderation • Справка по командам", body, self.caller, HelpSelectRow(self.section)))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class ModUtilitiesCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="avatar", description="Показать аватар пользователя в полном размере")
    @app_commands.describe(user="Пользователь (пусто = ваш аватар)")
    async def avatar_cmd(self, interaction: discord.Interaction, user: Optional[discord.Member] = None):
        if not await safe_defer(interaction):
            return
        target = user or interaction.user
        global_url = target.avatar.with_size(1024).url if target.avatar else target.default_avatar.url
        display_url = target.display_avatar.with_size(1024).url

        links = [f"[Открыть аватар]({display_url})"]
        if display_url != global_url:
            links.append(f"[Глобальный аватар]({global_url})")

        view = discord.ui.LayoutView(timeout=None)
        view.add_item(
            discord.ui.Container(
                discord.ui.TextDisplay(f"### Аватар • {target.display_name}\n" + " • ".join(links)),
                discord.ui.MediaGallery(discord.MediaGalleryItem(media=display_url)),
                accent_color=None,
            )
        )
        await interaction.followup.send(view=view)

    @app_commands.command(name="banner", description="Показать баннер профиля пользователя")
    @app_commands.describe(user="Пользователь (пусто = ваш баннер)")
    async def banner_cmd(self, interaction: discord.Interaction, user: Optional[discord.User] = None):
        if not await safe_defer(interaction):
            return
        target = user or interaction.user
        try:
            fetched = await self.bot.fetch_user(target.id)
        except (discord.NotFound, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка", "Не удалось загрузить профиль пользователя.")

        if not fetched.banner:
            return await interaction.followup.send(
                view=noris_card(
                    f"Баннер • {fetched.name}",
                    f"У пользователя {fetched.mention} не установлен баннер профиля.",
                    fetched,
                )
            )

        banner_url = fetched.banner.with_size(1024).url
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(
            discord.ui.Container(
                discord.ui.TextDisplay(f"### Баннер • {fetched.name}\n[Открыть в полном размере]({banner_url})"),
                discord.ui.MediaGallery(discord.MediaGalleryItem(media=banner_url)),
                accent_color=None,
            )
        )
        await interaction.followup.send(view=view)

    @app_commands.command(name="help", description="Справка по командам бота модерации и верификации")
    async def help_cmd(self, interaction: discord.Interaction):
        if not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = HelpView(interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(ModUtilitiesCog(bot))
