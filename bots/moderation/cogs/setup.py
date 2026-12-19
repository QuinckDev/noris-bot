import re
import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import has_category_access, require_category
from core.style import NorisLayout, safe_defer, send_error_card
from bots.moderation.constants import LOG_SLOT_LABELS, LOG_THREAD_SLOTS, ROLE_SLOT_META
from bots.moderation.db import (
    DEFAULT_REMARK_DURATION,
    DEFAULT_WARN_DURATION,
    get_mod_config,
    update_mod_config,
)
from bots.moderation.utils import format_duration, parse_duration

SUPPORT_SLOTS = [
    ("unverify_role_id", "Unverify (выдаётся всем новым участникам)"),
    ("male_role_id", "Парень (гендерная роль верификации)"),
    ("female_role_id", "Девушка (гендерная роль верификации)"),
    ("denial_role_id", "Недопуск (отказ в верификации)"),
    ("support_role_id", "Роль Support (доступ к кнопкам верификации)"),
]

MOD_SLOTS = [
    ("moderator_role_id", "Роль Moderator (доступ к наказаниям и смене пола)"),
    ("ban_role_id", "ban (локальная блокировка на сервере)"),
    ("cmute_role_id", "c.mute (текстовый мут)"),
    ("vmute_role_id", "v.mute (голосовой мут)"),
    ("remark_role_id", "замечание (роль замечания)"),
]

STAFF_ACCESS_SLOTS = {"support_role_id", "moderator_role_id"}


class SetPunishmentDurationModal(discord.ui.Modal):
    duration_input = discord.ui.TextInput(
        label="Длительность действия",
        placeholder="Пример: 1h, 12h, 1d, 7d, 30d",
        max_length=32,
    )

    def __init__(self, panel: "ModSetupView", config_column: str, modal_title: str):
        super().__init__(title=modal_title)
        self.panel = panel
        self.config_column = config_column

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return

        ok, seconds = parse_duration(self.duration_input.value, allow_permanent=False)
        if not ok or not seconds:
            return await send_error_card(
                interaction,
                "Неверный формат длительности",
                "Укажи положительную длительность в формате `30m`, `1h`, `1d`, `7d` (бессрочный срок здесь недоступен).",
            )

        await update_mod_config(interaction.guild.id, **{self.config_column: seconds})
        await self.panel.refresh(interaction)


class SetLogThreadModal(discord.ui.Modal, title="Указать ID ветки (поста форума)"):
    thread_input = discord.ui.TextInput(
        label="ID ветки форума (или ссылка на пост)",
        placeholder="Например: 1312345678901234567",
        max_length=120,
    )

    def __init__(self, panel: "ModSetupView"):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return

        matches = re.findall(r"\d{15,22}", self.thread_input.value.strip())
        if not matches:
            return await send_error_card(
                interaction,
                "Неверный ID",
                "Укажи корректный числовой **ID ветки (поста форума)** или ссылку на пост.",
            )

        target_id = int(matches[-1])
        guild = interaction.guild
        channel = guild.get_channel_or_thread(target_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(target_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None

        if channel is None or getattr(channel, "guild", None) != guild:
            return await send_error_card(
                interaction,
                "Ветка не найдена",
                f"Ветка или канал с ID `{target_id}` не найдены на этом сервере, либо у бота нет к ним доступа.",
            )

        if not isinstance(channel, (discord.Thread, discord.TextChannel)):
            return await send_error_card(
                interaction,
                "Неверный тип канала",
                "Укажи **ID самого поста (ветки)** внутри форума, а не ID родительского форум-канала.",
            )

        await update_mod_config(guild.id, **{self.panel.selected_log_slot: channel.id})
        await self.panel.refresh(interaction)


class SetupTabRow(discord.ui.ActionRow["ModSetupView"]):
    def __init__(self, current_tab: str):
        super().__init__()
        options = [
            discord.SelectOption(
                label="1. Роли Support и верификации",
                value="support_roles",
                default=(current_tab == "support_roles"),
            ),
            discord.SelectOption(
                label="2. Роли и сроки Moderation",
                value="mod_roles",
                default=(current_tab == "mod_roles"),
            ),
            discord.SelectOption(
                label="3. Ветки логов (ID постов форума)",
                value="logs",
                default=(current_tab == "logs"),
            ),
        ]
        sel = discord.ui.Select(placeholder="Выберите раздел настройки...", options=options)
        sel.callback = self.on_tab
        self.add_item(sel)

    async def on_tab(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.tab = interaction.data["values"][0]
        if self.view.tab == "support_roles":
            self.view.selected_slot = "unverify_role_id"
        elif self.view.tab == "mod_roles":
            self.view.selected_slot = "moderator_role_id"
        else:
            self.view.selected_log_slot = "log_ban_thread_id"
        await self.view.refresh(interaction)


class SlotSelectRow(discord.ui.ActionRow["ModSetupView"]):
    def __init__(self, slots: list[tuple[str, str]], current_slot: str):
        super().__init__()
        options = [
            discord.SelectOption(label=label, value=key, default=(key == current_slot))
            for key, label in slots
        ]
        sel = discord.ui.Select(placeholder="Выберите параметр роли...", options=options)
        sel.callback = self.on_slot
        self.add_item(sel)

    async def on_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class AssignRoleRow(discord.ui.ActionRow["ModSetupView"]):
    @discord.ui.select(
        cls=discord.ui.RoleSelect,
        placeholder="Назначить роль для выбранного параметра...",
        min_values=1,
        max_values=1,
    )
    async def pick_role(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return

        role = select.values[0]
        if role.is_default() or role.managed:
            return await send_error_card(
                interaction,
                "Ошибка",
                "Нельзя выбрать `@everyone` или интеграционную роль бота.",
            )
        if self.view.selected_slot not in STAFF_ACCESS_SLOTS and role >= interaction.guild.me.top_role:
            return await send_error_card(
                interaction,
                "Ошибка иерархии",
                f"Роль {role.mention} выше или на одном уровне с ролью бота. Подними роль бота выше неё.",
            )

        await update_mod_config(interaction.guild.id, **{self.view.selected_slot: role.id})
        await self.view.refresh(interaction)


class SupportAutoButtonsRow(discord.ui.ActionRow["ModSetupView"]):
    @discord.ui.button(label="Автосоздать недостающие роли", style=discord.ButtonStyle.secondary)
    async def auto_create_roles(self, interaction: discord.Interaction, button: discord.ui.Button):
        await _auto_create_system_roles(interaction, self.view)


class ModRolesAndDurationsRow(discord.ui.ActionRow["ModSetupView"]):
    @discord.ui.button(label="Автосоздать роли", style=discord.ButtonStyle.secondary)
    async def auto_create_roles(self, interaction: discord.Interaction, button: discord.ui.Button):
        await _auto_create_system_roles(interaction, self.view)

    @discord.ui.button(label="Срок замечания", style=discord.ButtonStyle.secondary)
    async def set_remark_duration(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(
            SetPunishmentDurationModal(self.view, "remark_duration_seconds", "Срок действия замечания")
        )

    @discord.ui.button(label="Срок предупреждения", style=discord.ButtonStyle.secondary)
    async def set_warn_duration(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(
            SetPunishmentDurationModal(self.view, "warn_duration_seconds", "Срок действия предупреждения")
        )


async def _auto_create_system_roles(interaction: discord.Interaction, view: "ModSetupView"):
    if not await safe_defer(interaction):
        return

    guild = interaction.guild
    cfg = await get_mod_config(guild.id)

    to_ensure = [
        ("unverify_role_id", "unverify"),
        ("denial_role_id", "недопуск"),
        ("ban_role_id", "ban"),
        ("cmute_role_id", "c.mute"),
        ("vmute_role_id", "v.mute"),
        ("remark_role_id", "замечание"),
    ]
    updates = {}

    for col, default_name in to_ensure:
        existing_id = cfg.get(col)
        if existing_id and guild.get_role(existing_id):
            continue
        existing_role = discord.utils.get(guild.roles, name=default_name)
        if existing_role and existing_role < guild.me.top_role and not existing_role.managed:
            updates[col] = existing_role.id
        else:
            try:
                new_role = await guild.create_role(
                    name=default_name,
                    reason="Moderation Setup: автосоздание системной роли",
                )
                updates[col] = new_role.id
            except (discord.Forbidden, discord.HTTPException):
                pass

    if updates:
        await update_mod_config(guild.id, **updates)

    await view.refresh(interaction)


class LogSlotSelectRow(discord.ui.ActionRow["ModSetupView"]):
    def __init__(self, current_slot: str):
        super().__init__()
        options = [
            discord.SelectOption(label=label, value=key, default=(key == current_slot))
            for key, label in LOG_THREAD_SLOTS
        ]
        sel = discord.ui.Select(placeholder="Выберите тип лога для настройки ветки...", options=options)
        sel.callback = self.on_log_slot
        self.add_item(sel)

    async def on_log_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_log_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class LogButtonsRow(discord.ui.ActionRow["ModSetupView"]):
    @discord.ui.button(label="Указать ID ветки (поста)", style=discord.ButtonStyle.secondary)
    async def set_thread_id_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SetLogThreadModal(self.view))

    @discord.ui.button(label="Очистить ветку", style=discord.ButtonStyle.secondary)
    async def clear_thread_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        await update_mod_config(interaction.guild.id, **{self.view.selected_log_slot: None})
        await self.view.refresh(interaction)

    @discord.ui.button(label="Автосоздать общий форум и посты", style=discord.ButtonStyle.secondary)
    async def auto_create_forum_posts(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        if "COMMUNITY" not in guild.features:
            return await send_error_card(
                interaction,
                "Требуется Сообщество (Community)",
                "Для автосоздания форума включи режим Сообщества в настройках сервера Discord, "
                "либо укажи ID веток вручную кнопкой **«Указать ID ветки (поста)»**.",
            )

        posts_to_create = [
            ("log_ban_thread_id", "Блокировки (ban)", "Ветка логов выдачи и снятия блокировок (`ban`)."),
            ("log_cmute_thread_id", "Текстовые муты (c.mute)", "Ветка логов текстовых мутов (`c.mute`)."),
            ("log_vmute_thread_id", "Голосовые муты (v.mute)", "Ветка логов голосовых мутов (`v.mute`)."),
            ("log_remark_thread_id", "Замечания", "Ветка логов замечаний."),
            ("log_warn_thread_id", "Предупреждения", "Ветка логов предупреждений."),
            ("log_verify_thread_id", "Верификации", "Ветка логов пройденных верификаций."),
            ("log_denial_thread_id", "Недопуски", "Ветка логов недопусков на верификации."),
            ("log_gender_thread_id", "Смена гендера", "Ветка логов смены гендера модераторами."),
        ]

        cfg = await get_mod_config(guild.id)
        missing_posts = [item for item in posts_to_create if not cfg.get(item[0])]
        if not missing_posts:
            return await send_error_card(
                interaction,
                "Уже настроено",
                "Все основные ветки логов уже привязаны. Чтобы пересоздать какую-то ветку, сначала очисти её.",
            )

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                send_messages_in_threads=True,
                create_public_threads=True,
                manage_threads=True,
            ),
        }
        for r_key in ("support_role_id", "moderator_role_id"):
            rid = cfg.get(r_key)
            role = guild.get_role(rid) if rid else None
            if role:
                overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages_in_threads=True)

        try:
            forum = await guild.create_forum(
                name="логи-модерации",
                overwrites=overwrites,
                topic="Общий форум логов модерации и верификации • Noris",
            )
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(
                interaction,
                "Ошибка создания форума",
                "Не удалось создать форум-канал. Проверьте права бота («Управление каналами»).",
            )

        updates = {}
        for col, post_title, starter_text in missing_posts:
            try:
                created = await forum.create_thread(name=post_title, content=starter_text)
                updates[col] = created.thread.id
            except (discord.Forbidden, discord.HTTPException):
                pass

        if updates:
            await update_mod_config(guild.id, **updates)

        await self.view.refresh(interaction)


def _fmt_role(guild: discord.Guild, role_id: int | None) -> str:
    if not role_id:
        return "`Не задана`"
    role = guild.get_role(role_id)
    return role.mention if role else f"`Удалена ({role_id})`"


def _fmt_thread(guild: discord.Guild, thread_id: int | None, empty_label: str = "`Не задана`") -> str:
    if not thread_id:
        return empty_label
    ch = guild.get_channel_or_thread(thread_id)
    if ch:
        return f"{ch.mention} (`{thread_id}`)"
    return f"<#{thread_id}> (`{thread_id}`)"


class ModSetupView(NorisLayout):
    def __init__(self, guild: discord.Guild, author: discord.abc.User):
        super().__init__(timeout=300)
        self.guild = guild
        self.author = author
        self.tab = "support_roles"
        self.selected_slot = "unverify_role_id"
        self.selected_log_slot = "log_ban_thread_id"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if not await has_category_access(interaction.guild, interaction.user, "moderation"):
            await send_error_card(interaction, "Нет доступа", "Ваш доступ к `/mod-setup` был отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        cfg = await get_mod_config(self.guild.id)

        rows: list[discord.ui.ActionRow] = [SetupTabRow(self.tab)]

        if self.tab == "support_roles":
            active_label = ROLE_SLOT_META.get(self.selected_slot, ("—", ""))[0]
            body = (
                f"**Редактируемый параметр:** `{active_label}`\n\n"
                f"• **Unverify (новички):** {_fmt_role(self.guild, cfg.get('unverify_role_id'))}\n"
                f"• **Парень:** {_fmt_role(self.guild, cfg.get('male_role_id'))}\n"
                f"• **Девушка:** {_fmt_role(self.guild, cfg.get('female_role_id'))}\n"
                f"• **Недопуск:** {_fmt_role(self.guild, cfg.get('denial_role_id'))}\n"
                f"• **Роль Support:** {_fmt_role(self.guild, cfg.get('support_role_id'))}\n\n"
                "-# Выбери нужный параметр в первом списке и укажи роль во втором."
            )
            rows.extend([
                SlotSelectRow(SUPPORT_SLOTS, self.selected_slot),
                AssignRoleRow(),
                SupportAutoButtonsRow(),
            ])

        elif self.tab == "mod_roles":
            active_label = ROLE_SLOT_META.get(self.selected_slot, ("—", ""))[0]
            remark_dur = format_duration(cfg.get("remark_duration_seconds") or DEFAULT_REMARK_DURATION)
            warn_dur = format_duration(cfg.get("warn_duration_seconds") or DEFAULT_WARN_DURATION)
            body = (
                f"**Редактируемый параметр:** `{active_label}`\n\n"
                f"• **Роль Moderator:** {_fmt_role(self.guild, cfg.get('moderator_role_id'))}\n"
                f"• **Блокировка (`ban`):** {_fmt_role(self.guild, cfg.get('ban_role_id'))}\n"
                f"• **Текстовый мут (`c.mute`):** {_fmt_role(self.guild, cfg.get('cmute_role_id'))}\n"
                f"• **Голосовой мут (`v.mute`):** {_fmt_role(self.guild, cfg.get('vmute_role_id'))}\n"
                f"• **Замечание:** {_fmt_role(self.guild, cfg.get('remark_role_id'))}\n\n"
                f"**Фиксированные сроки (модератор не выбирает):**\n"
                f"• **Длительность замечания:** `{remark_dur}`\n"
                f"• **Длительность предупреждения:** `{warn_dur}`\n\n"
                "-# Бессрочно можно выдать только блокировку (`ban`)."
            )
            rows.extend([
                SlotSelectRow(MOD_SLOTS, self.selected_slot),
                AssignRoleRow(),
                ModRolesAndDurationsRow(),
            ])

        else:
            active_log_label = LOG_SLOT_LABELS.get(self.selected_log_slot, "—")
            body = (
                f"**Редактируемая ветка:** `{active_log_label}`\n\n"
                f"• **Блокировки (`ban`):** {_fmt_thread(self.guild, cfg.get('log_ban_thread_id'))}\n"
                f"• **Текстовые муты (`c.mute`):** {_fmt_thread(self.guild, cfg.get('log_cmute_thread_id'))}\n"
                f"• **Голосовые муты (`v.mute`):** {_fmt_thread(self.guild, cfg.get('log_vmute_thread_id'))}\n"
                f"• **Замечания:** {_fmt_thread(self.guild, cfg.get('log_remark_thread_id'))}\n"
                f"• **Предупреждения:** {_fmt_thread(self.guild, cfg.get('log_warn_thread_id'))}\n"
                f"• **Верификации:** {_fmt_thread(self.guild, cfg.get('log_verify_thread_id'))}\n"
                f"• **Недопуски:** {_fmt_thread(self.guild, cfg.get('log_denial_thread_id'))}\n"
                f"• **Смена гендера:** {_fmt_thread(self.guild, cfg.get('log_gender_thread_id'))}\n"
                f"• **Снятие наказаний:** {_fmt_thread(self.guild, cfg.get('log_unpunish_thread_id'), '`В ветку самого наказания`')}\n\n"
                "-# Логи отправляются комментариями в указанные посты форума. При снятии наказания отправляется ровно 1 лог."
            )
            rows.extend([
                LogSlotSelectRow(self.selected_log_slot),
                LogButtonsRow(),
            ])

        self.add_item(self.build_container("Moderation • Настройка системы", body, self.author, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class ModSetupCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="mod-setup", description="Настройка ролей, сроков и веток логов бота модерации • Noris")
    @require_category("moderation")
    async def mod_setup_cmd(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = ModSetupView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(ModSetupCog(bot))
