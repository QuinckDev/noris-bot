import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import has_category_access, require_category
from core.style import NorisLayout, safe_defer, send_error_card
from bots.moderation.constants import LOG_SLOT_LABELS, SUP_LOG_THREAD_SLOTS, SUP_ROLE_SLOT_META
from bots.moderation.db import get_mod_config, update_mod_config
from bots.moderation.setup_common import SetLogThreadModal, fmt_role, fmt_thread

SUPPORT_SLOTS = [
    ("unverify_role_id", "Unverify (выдаётся всем новым участникам)"),
    ("male_role_id", "Парень (гендерная роль верификации)"),
    ("female_role_id", "Девушка (гендерная роль верификации)"),
    ("denial_role_id", "Недопуск (отказ в верификации)"),
    ("support_role_id", "Роль Support (доступ к верификации, выдаётся в /sup-manage)"),
]


class SupSetupTabRow(discord.ui.ActionRow["SupSetupView"]):
    def __init__(self, current_tab: str):
        super().__init__()
        options = [
            discord.SelectOption(
                label="1. Роли Support и верификации",
                value="support_roles",
                default=(current_tab == "support_roles"),
            ),
            discord.SelectOption(
                label="2. Ветки логов и отпусков саппортов",
                value="logs",
                default=(current_tab == "logs"),
            ),
        ]
        sel = discord.ui.Select(placeholder="Выберите раздел настройки саппортов...", options=options)
        sel.callback = self.on_tab
        self.add_item(sel)

    async def on_tab(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.tab = interaction.data["values"][0]
        if self.view.tab == "support_roles":
            self.view.selected_slot = "unverify_role_id"
        else:
            self.view.selected_log_slot = "log_verify_thread_id"
        await self.view.refresh(interaction)


class SupSlotSelectRow(discord.ui.ActionRow["SupSetupView"]):
    def __init__(self, current_slot: str):
        super().__init__()
        options = [
            discord.SelectOption(label=label, value=key, default=(key == current_slot))
            for key, label in SUPPORT_SLOTS
        ]
        sel = discord.ui.Select(placeholder="Выберите параметр роли...", options=options)
        sel.callback = self.on_slot
        self.add_item(sel)

    async def on_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class SupAssignRoleRow(discord.ui.ActionRow["SupSetupView"]):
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
        if self.view.selected_slot != "support_role_id" and role >= interaction.guild.me.top_role:
            return await send_error_card(
                interaction,
                "Ошибка иерархии",
                f"Роль {role.mention} выше или на одном уровне с ролью бота. Подними роль бота выше неё.",
            )

        await update_mod_config(interaction.guild.id, **{self.view.selected_slot: role.id})
        await self.view.refresh(interaction)


class SupAutoButtonsRow(discord.ui.ActionRow["SupSetupView"]):
    @discord.ui.button(label="Автосоздать роли верификации", style=discord.ButtonStyle.secondary)
    async def auto_create_roles(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        cfg = await get_mod_config(guild.id)
        to_ensure = [
            ("unverify_role_id", "unverify"),
            ("denial_role_id", "недопуск"),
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
                        reason="Support Setup: автосоздание роли верификации",
                    )
                    updates[col] = new_role.id
                except (discord.Forbidden, discord.HTTPException):
                    pass

        if updates:
            await update_mod_config(guild.id, **updates)
        await self.view.refresh(interaction)


class SupLogSlotSelectRow(discord.ui.ActionRow["SupSetupView"]):
    def __init__(self, current_slot: str):
        super().__init__()
        options = [
            discord.SelectOption(label=label, value=key, default=(key == current_slot))
            for key, label in SUP_LOG_THREAD_SLOTS
        ]
        sel = discord.ui.Select(placeholder="Выберите тип лога / отчёта саппортов...", options=options)
        sel.callback = self.on_log_slot
        self.add_item(sel)

    async def on_log_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_log_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class SupLogButtonsRow(discord.ui.ActionRow["SupSetupView"]):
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
            ("log_verify_thread_id", "Верификации", "Ветка логов пройденных верификаций."),
            ("log_denial_thread_id", "Недопуски", "Ветка логов недопусков на верификации."),
            ("log_sup_vacation_thread_id", "Отчёты на отпуск (Support)", "Ветка запросов на отпуск от саппортов (`/sup-vacation`)."),
        ]

        cfg = await get_mod_config(guild.id)
        missing_posts = [item for item in posts_to_create if not cfg.get(item[0])]
        if not missing_posts:
            return await send_error_card(
                interaction,
                "Уже настроено",
                "Все ветки логов саппортов уже привязаны. Чтобы пересоздать ветку, сначала очисти её.",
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
        sup_rid = cfg.get("support_role_id")
        sup_role = guild.get_role(sup_rid) if sup_rid else None
        if sup_role:
            overwrites[sup_role] = discord.PermissionOverwrite(view_channel=True, send_messages_in_threads=True)

        try:
            forum = await guild.create_forum(
                name="логи-саппортов",
                overwrites=overwrites,
                topic="Форум логов верификации и отпусков саппортов • Noris",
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


class SupSetupView(NorisLayout):
    def __init__(self, guild: discord.Guild, author: discord.abc.User):
        super().__init__(timeout=300)
        self.guild = guild
        self.author = author
        self.tab = "support_roles"
        self.selected_slot = "unverify_role_id"
        self.selected_log_slot = "log_verify_thread_id"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if not await has_category_access(interaction.guild, interaction.user, "support"):
            await send_error_card(interaction, "Нет доступа", "Ваш доступ к `/sup-setup` был отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        cfg = await get_mod_config(self.guild.id)
        rows: list[discord.ui.ActionRow] = [SupSetupTabRow(self.tab)]

        if self.tab == "support_roles":
            active_label = SUP_ROLE_SLOT_META.get(self.selected_slot, ("—", ""))[0]
            body = (
                f"**Редактируемый параметр:** `{active_label}`\n\n"
                f"• **Unverify (новички):** {fmt_role(self.guild, cfg.get('unverify_role_id'))}\n"
                f"• **Парень:** {fmt_role(self.guild, cfg.get('male_role_id'))}\n"
                f"• **Девушка:** {fmt_role(self.guild, cfg.get('female_role_id'))}\n"
                f"• **Недопуск:** {fmt_role(self.guild, cfg.get('denial_role_id'))}\n"
                f"• **Роль Support:** {fmt_role(self.guild, cfg.get('support_role_id'), warn_hierarchy=True)}\n\n"
                "-# Выбери нужный параметр в первом списке и укажи роль во втором."
            )
            rows.extend([
                SupSlotSelectRow(self.selected_slot),
                SupAssignRoleRow(),
                SupAutoButtonsRow(),
            ])
        else:
            active_log_label = LOG_SLOT_LABELS.get(self.selected_log_slot, "—")
            body = (
                f"**Редактируемый канал / ветка:** `{active_log_label}`\n\n"
                f"• **Верификации:** {fmt_thread(self.guild, cfg.get('log_verify_thread_id'))}\n"
                f"• **Недопуски:** {fmt_thread(self.guild, cfg.get('log_denial_thread_id'))}\n"
                f"• **Отчёты на отпуск (`/sup-vacation`):** {fmt_thread(self.guild, cfg.get('log_sup_vacation_thread_id'))}\n\n"
                "-# Можно указать ID как текстового канала, так и поста (ветки) форума."
            )
            rows.extend([
                SupLogSlotSelectRow(self.selected_log_slot),
                SupLogButtonsRow(),
            ])

        self.add_item(self.build_container("Support • Настройка ветки", body, self.author, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class SupSetupCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="sup-setup", description="Настройка ролей верификации, логов и отпусков саппортов • Noris")
    @require_category("support")
    async def sup_setup_cmd(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = SupSetupView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(SupSetupCog(bot))
