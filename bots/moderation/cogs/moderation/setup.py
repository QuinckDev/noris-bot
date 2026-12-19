import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import has_category_access, require_category
from core.style import NorisLayout, safe_defer, send_error_card
from bots.moderation.constants import LOG_SLOT_LABELS, MOD_LOG_THREAD_SLOTS, MOD_ROLE_SLOT_META
from bots.moderation.db import (
    DEFAULT_REMARK_DURATION,
    DEFAULT_WARN_DURATION,
    get_mod_config,
    update_mod_config,
)
from bots.moderation.setup_common import (
    SetLogThreadModal,
    SetPunishmentDurationModal,
    fmt_role,
    fmt_thread,
)
from bots.moderation.utils import format_duration

MOD_SLOTS = [
    ("moderator_role_id", "Роль Moderator (доступ к наказаниям, выдаётся в /mod-manage)"),
    ("ban_role_id", "ban (локальная блокировка на сервере)"),
    ("cmute_role_id", "c.mute (текстовый мут)"),
    ("vmute_role_id", "v.mute (голосовой мут)"),
    ("remark_role_id", "замечание (роль замечания)"),
]


class ModSetupTabRow(discord.ui.ActionRow["ModSetupView"]):
    def __init__(self, current_tab: str):
        super().__init__()
        options = [
            discord.SelectOption(
                label="1. Роли и сроки Moderation",
                value="mod_roles",
                default=(current_tab == "mod_roles"),
            ),
            discord.SelectOption(
                label="2. Ветки логов и отпусков модерации",
                value="logs",
                default=(current_tab == "logs"),
            ),
        ]
        sel = discord.ui.Select(placeholder="Выберите раздел настройки модерации...", options=options)
        sel.callback = self.on_tab
        self.add_item(sel)

    async def on_tab(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.tab = interaction.data["values"][0]
        if self.view.tab == "mod_roles":
            self.view.selected_slot = "moderator_role_id"
        else:
            self.view.selected_log_slot = "log_ban_thread_id"
        await self.view.refresh(interaction)


class ModSlotSelectRow(discord.ui.ActionRow["ModSetupView"]):
    def __init__(self, current_slot: str):
        super().__init__()
        options = [
            discord.SelectOption(label=label, value=key, default=(key == current_slot))
            for key, label in MOD_SLOTS
        ]
        sel = discord.ui.Select(placeholder="Выберите параметр роли...", options=options)
        sel.callback = self.on_slot
        self.add_item(sel)

    async def on_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class ModAssignRoleRow(discord.ui.ActionRow["ModSetupView"]):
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
        if self.view.selected_slot != "moderator_role_id" and role >= interaction.guild.me.top_role:
            return await send_error_card(
                interaction,
                "Ошибка иерархии",
                f"Роль {role.mention} выше или на одном уровне с ролью бота. Подними роль бота выше неё.",
            )

        await update_mod_config(interaction.guild.id, **{self.view.selected_slot: role.id})
        await self.view.refresh(interaction)


class ModRolesAndDurationsRow(discord.ui.ActionRow["ModSetupView"]):
    @discord.ui.button(label="Автосоздать роли наказаний", style=discord.ButtonStyle.secondary)
    async def auto_create_roles(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        cfg = await get_mod_config(guild.id)
        to_ensure = [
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
                        reason="Moderation Setup: автосоздание роли наказания",
                    )
                    updates[col] = new_role.id
                except (discord.Forbidden, discord.HTTPException):
                    pass

        if updates:
            await update_mod_config(guild.id, **updates)
        await self.view.refresh(interaction)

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


class ModLogSlotSelectRow(discord.ui.ActionRow["ModSetupView"]):
    def __init__(self, current_slot: str):
        super().__init__()
        options = [
            discord.SelectOption(label=label, value=key, default=(key == current_slot))
            for key, label in MOD_LOG_THREAD_SLOTS
        ]
        sel = discord.ui.Select(placeholder="Выберите тип лога / отчёта модерации...", options=options)
        sel.callback = self.on_log_slot
        self.add_item(sel)

    async def on_log_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_log_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class ModLogButtonsRow(discord.ui.ActionRow["ModSetupView"]):
    @discord.ui.button(label="Указать ID канала / ветки", style=discord.ButtonStyle.secondary)
    async def set_thread_id_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SetLogThreadModal(self.view))

    @discord.ui.button(label="Очистить", style=discord.ButtonStyle.secondary)
    async def clear_thread_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        await update_mod_config(interaction.guild.id, **{self.view.selected_log_slot: None})
        await self.view.refresh(interaction)

    @discord.ui.button(label="Автосоздать форум и посты", style=discord.ButtonStyle.secondary)
    async def auto_create_forum_posts(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        if "COMMUNITY" not in guild.features:
            return await send_error_card(
                interaction,
                "Требуется Сообщество (Community)",
                "Для автосоздания форума включи режим Сообщества в настройках сервера Discord, "
                "либо укажи ID каналов/веток вручную кнопкой **«Указать ID канала / ветки»**.",
            )

        posts_to_create = [
            ("log_ban_thread_id", "Блокировки (ban)", "Ветка логов выдачи и снятия блокировок (`ban`)."),
            ("log_cmute_thread_id", "Текстовые муты (c.mute)", "Ветка логов текстовых мутов (`c.mute`)."),
            ("log_vmute_thread_id", "Голосовые муты (v.mute)", "Ветка логов голосовых мутов (`v.mute`)."),
            ("log_remark_thread_id", "Замечания", "Ветка логов замечаний."),
            ("log_warn_thread_id", "Предупреждения", "Ветка логов предупреждений."),
            ("log_gender_thread_id", "Смена гендера", "Ветка логов смены гендера модераторами."),
            ("log_mod_vacation_thread_id", "Отчёты на отпуск (Moderation)", "Ветка запросов на отпуск от модераторов (`/mod-vacation`)."),
        ]

        cfg = await get_mod_config(guild.id)
        missing_posts = [item for item in posts_to_create if not cfg.get(item[0])]
        if not missing_posts:
            return await send_error_card(
                interaction,
                "Уже настроено",
                "Все основные ветки модерации уже привязаны. Чтобы пересоздать какую-то ветку, сначала очисти её.",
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
        mod_rid = cfg.get("moderator_role_id")
        mod_role = guild.get_role(mod_rid) if mod_rid else None
        if mod_role:
            overwrites[mod_role] = discord.PermissionOverwrite(view_channel=True, send_messages_in_threads=True)

        try:
            forum = await guild.create_forum(
                name="логи-модерации",
                overwrites=overwrites,
                topic="Форум логов и отпусков ветки модерации • Noris",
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


class ModSetupView(NorisLayout):
    def __init__(self, guild: discord.Guild, author: discord.abc.User):
        super().__init__(timeout=300)
        self.guild = guild
        self.author = author
        self.tab = "mod_roles"
        self.selected_slot = "moderator_role_id"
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
        rows: list[discord.ui.ActionRow] = [ModSetupTabRow(self.tab)]

        if self.tab == "mod_roles":
            active_label = MOD_ROLE_SLOT_META.get(self.selected_slot, ("—", ""))[0]
            remark_dur = format_duration(cfg.get("remark_duration_seconds") or DEFAULT_REMARK_DURATION)
            warn_dur = format_duration(cfg.get("warn_duration_seconds") or DEFAULT_WARN_DURATION)
            body = (
                f"**Редактируемый параметр:** `{active_label}`\n\n"
                f"• **Роль Moderator:** {fmt_role(self.guild, cfg.get('moderator_role_id'), warn_hierarchy=True)}\n"
                f"• **Блокировка (`ban`):** {fmt_role(self.guild, cfg.get('ban_role_id'))}\n"
                f"• **Текстовый мут (`c.mute`):** {fmt_role(self.guild, cfg.get('cmute_role_id'))}\n"
                f"• **Голосовой мут (`v.mute`):** {fmt_role(self.guild, cfg.get('vmute_role_id'))}\n"
                f"• **Замечание:** {fmt_role(self.guild, cfg.get('remark_role_id'))}\n\n"
                f"**Фиксированные сроки (модератор не выбирает):**\n"
                f"• **Длительность замечания:** `{remark_dur}`\n"
                f"• **Длительность предупреждения:** `{warn_dur}`\n\n"
                "-# Настройка ролей и логов верификации/саппортов находится в `/sup-setup`."
            )
            rows.extend([
                ModSlotSelectRow(self.selected_slot),
                ModAssignRoleRow(),
                ModRolesAndDurationsRow(),
            ])
        else:
            active_log_label = LOG_SLOT_LABELS.get(self.selected_log_slot, "—")
            body = (
                f"**Редактируемый канал / ветка:** `{active_log_label}`\n\n"
                f"• **Блокировки (`ban`):** {fmt_thread(self.guild, cfg.get('log_ban_thread_id'))}\n"
                f"• **Текстовые муты (`c.mute`):** {fmt_thread(self.guild, cfg.get('log_cmute_thread_id'))}\n"
                f"• **Голосовые муты (`v.mute`):** {fmt_thread(self.guild, cfg.get('log_vmute_thread_id'))}\n"
                f"• **Замечания:** {fmt_thread(self.guild, cfg.get('log_remark_thread_id'))}\n"
                f"• **Предупреждения:** {fmt_thread(self.guild, cfg.get('log_warn_thread_id'))}\n"
                f"• **Смена гендера:** {fmt_thread(self.guild, cfg.get('log_gender_thread_id'))}\n"
                f"• **Снятие наказаний:** {fmt_thread(self.guild, cfg.get('log_unpunish_thread_id'), '`В ветку самого наказания`')}\n"
                f"• **Отчёты на отпуск (`/mod-vacation`):** {fmt_thread(self.guild, cfg.get('log_mod_vacation_thread_id'))}\n\n"
                "-# Можно указать ID как текстового канала, так и поста (ветки) форума."
            )
            rows.extend([
                ModLogSlotSelectRow(self.selected_log_slot),
                ModLogButtonsRow(),
            ])

        self.add_item(self.build_container("Moderation • Настройка ветки", body, self.author, *rows))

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

    @app_commands.command(name="mod-setup", description="Настройка ролей, сроков, логов и отпусков модерации • Noris")
    @require_category("moderation")
    async def mod_setup_cmd(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = ModSetupView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(ModSetupCog(bot))
