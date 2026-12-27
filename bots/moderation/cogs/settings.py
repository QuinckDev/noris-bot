import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import has_category_access, require_category
from core.staff_engine.db import update_branch_config
from core.style import NorisLayout, safe_defer, send_error_card
from core.time_utils import format_duration
from bots.moderation.constants import (
    LOG_SLOT_LABELS,
    MOD_LOG_SLOTS,
    MOD_ROLE_SLOTS,
    VERIFY_LOG_SLOTS,
    VERIFY_ROLE_SLOTS,
)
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


# ==============================================================================
# /moderation-settings
# ==============================================================================

class ModSettingsTabRow(discord.ui.ActionRow["ModerationSettingsView"]):
    def __init__(self, tab: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Раздел настроек модерации...",
            options=[
                discord.SelectOption(label="1. Роли и сроки наказаний", value="roles", default=(tab == "roles")),
                discord.SelectOption(label="2. Каналы и ветки логов / жалоб / вызовов", value="logs", default=(tab == "logs")),
            ],
        )
        sel.callback = self.on_tab
        self.add_item(sel)

    async def on_tab(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.tab = interaction.data["values"][0]
        await self.view.refresh(interaction)


class ModRoleSlotRow(discord.ui.ActionRow["ModerationSettingsView"]):
    def __init__(self, current: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Выберите слот роли...",
            options=[discord.SelectOption(label=lbl, value=k, default=(k == current)) for k, lbl in MOD_ROLE_SLOTS],
        )
        sel.callback = self.on_slot
        self.add_item(sel)

    async def on_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_role_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class ModRolePickRow(discord.ui.ActionRow["ModerationSettingsView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Назначить роль...", min_values=1, max_values=1)
    async def on_pick(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        role = select.values[0]
        if role.is_default() or role.managed:
            return await send_error_card(interaction, "Ошибка", "Нельзя выбрать `@everyone` или интеграционную роль.")
        if self.view.selected_role_slot != "moderator_role_id" and role >= interaction.guild.me.top_role:
            return await send_error_card(interaction, "Ошибка иерархии", f"Роль {role.mention} выше или равна роли бота.")

        await update_mod_config(interaction.guild.id, **{self.view.selected_role_slot: role.id})
        if self.view.selected_role_slot == "moderator_role_id":
            await update_branch_config(interaction.guild.id, "moderator", staff_role_id=role.id)
        await self.view.refresh(interaction)


class ModRolesActionRow(discord.ui.ActionRow["ModerationSettingsView"]):
    @discord.ui.button(label="Автосоздать роли наказаний", style=discord.ButtonStyle.secondary)
    async def on_auto(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        cfg = await get_mod_config(guild.id)
        updates = {}
        for col, name in [("ban_role_id", "ban"), ("cmute_role_id", "c.mute"), ("vmute_role_id", "v.mute"), ("remark_role_id", "замечание")]:
            if cfg.get(col) and guild.get_role(cfg[col]):
                continue
            existing = discord.utils.get(guild.roles, name=name)
            if existing and existing < guild.me.top_role and not existing.managed:
                updates[col] = existing.id
            else:
                try:
                    nr = await guild.create_role(name=name, reason="Moderation Settings: автосоздание")
                    updates[col] = nr.id
                except (discord.Forbidden, discord.HTTPException):
                    pass
        if updates:
            await update_mod_config(guild.id, **updates)
        await self.view.refresh(interaction)

    @discord.ui.button(label="Срок замечания", style=discord.ButtonStyle.secondary)
    async def on_rem(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SetPunishmentDurationModal(self.view, "remark_duration_seconds", "Срок замечания"))

    @discord.ui.button(label="Срок предупреждения", style=discord.ButtonStyle.secondary)
    async def on_warn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SetPunishmentDurationModal(self.view, "warn_duration_seconds", "Срок предупреждения"))


class ModLogSlotRow(discord.ui.ActionRow["ModerationSettingsView"]):
    def __init__(self, current: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Выберите канал / ветку лога...",
            options=[discord.SelectOption(label=lbl, value=k, default=(k == current)) for k, lbl in MOD_LOG_SLOTS],
        )
        sel.callback = self.on_slot
        self.add_item(sel)

    async def on_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_log_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class ModLogButtonsRow(discord.ui.ActionRow["ModerationSettingsView"]):
    @discord.ui.button(label="Указать ID канала / ветки", style=discord.ButtonStyle.primary)
    async def on_set(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SetLogThreadModal(self.view))

    @discord.ui.button(label="Очистить", style=discord.ButtonStyle.secondary)
    async def on_clear(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        await update_mod_config(interaction.guild.id, **{self.view.selected_log_slot: None})
        await self.view.refresh(interaction)


class ModerationSettingsView(NorisLayout):
    def __init__(self, guild: discord.Guild, author: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.author = author
        self.tab = "roles"
        self.selected_role_slot = "moderator_role_id"
        self.selected_log_slot = "log_ban_thread_id"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not await has_category_access(interaction.guild, interaction.user, "moderation"):
            await send_error_card(interaction, "Нет доступа", "Доступ к `/moderation-settings` отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        cfg = await get_mod_config(self.guild.id)
        rows: list[discord.ui.ActionRow] = [ModSettingsTabRow(self.tab)]

        if self.tab == "roles":
            slot_lbl = dict(MOD_ROLE_SLOTS).get(self.selected_role_slot, "—")
            rem_dur = format_duration(cfg.get("remark_duration_seconds") or DEFAULT_REMARK_DURATION)
            warn_dur = format_duration(cfg.get("warn_duration_seconds") or DEFAULT_WARN_DURATION)
            body = (
                f"**Редактируемый слот:** `{slot_lbl}`\n\n"
                f"• **Роль Moderator:** {fmt_role(self.guild, cfg.get('moderator_role_id'), warn_hierarchy=True)}\n"
                f"• **Блокировка (`ban`):** {fmt_role(self.guild, cfg.get('ban_role_id'))}\n"
                f"• **Текстовый мут (`c.mute`):** {fmt_role(self.guild, cfg.get('cmute_role_id'))}\n"
                f"• **Голосовой мут (`v.mute`):** {fmt_role(self.guild, cfg.get('vmute_role_id'))}\n"
                f"• **Замечание:** {fmt_role(self.guild, cfg.get('remark_role_id'))}\n\n"
                f"• **Срок замечания:** `{rem_dur}` • **Срок предупреждения:** `{warn_dur}`"
            )
            rows.extend([ModRoleSlotRow(self.selected_role_slot), ModRolePickRow(), ModRolesActionRow()])
        else:
            slot_lbl = LOG_SLOT_LABELS.get(self.selected_log_slot, "—")
            lines = [f"**Редактируемый канал / ветка:** `{slot_lbl}`", ""]
            for k, lbl in MOD_LOG_SLOTS:
                empty = "`В ветку наказания`" if k == "log_unpunish_thread_id" else "`Не задан`"
                lines.append(f"• **{lbl}:** {fmt_thread(self.guild, cfg.get(k), empty)}")
            body = "\n".join(lines)
            rows.extend([ModLogSlotRow(self.selected_log_slot), ModLogButtonsRow()])

        self.add_item(self.build_container("Moderation • Настройки системы", body, self.author, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


# ==============================================================================
# /verification-settings
# ==============================================================================

class VerifySettingsTabRow(discord.ui.ActionRow["VerificationSettingsView"]):
    def __init__(self, tab: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Раздел настроек верификации...",
            options=[
                discord.SelectOption(label="1. Роли верификации и Support", value="roles", default=(tab == "roles")),
                discord.SelectOption(label="2. Ветки логов верификации", value="logs", default=(tab == "logs")),
            ],
        )
        sel.callback = self.on_tab
        self.add_item(sel)

    async def on_tab(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.tab = interaction.data["values"][0]
        await self.view.refresh(interaction)


class VerifyRoleSlotRow(discord.ui.ActionRow["VerificationSettingsView"]):
    def __init__(self, current: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Выберите роль верификации...",
            options=[discord.SelectOption(label=lbl, value=k, default=(k == current)) for k, lbl in VERIFY_ROLE_SLOTS],
        )
        sel.callback = self.on_slot
        self.add_item(sel)

    async def on_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_role_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class VerifyRolePickRow(discord.ui.ActionRow["VerificationSettingsView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Назначить роль...", min_values=1, max_values=1)
    async def on_pick(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        role = select.values[0]
        if role.is_default() or role.managed:
            return await send_error_card(interaction, "Ошибка", "Нельзя выбрать `@everyone` или интеграционную роль.")
        if self.view.selected_role_slot != "support_role_id" and role >= interaction.guild.me.top_role:
            return await send_error_card(interaction, "Ошибка иерархии", f"Роль {role.mention} выше или равна роли бота.")

        await update_mod_config(interaction.guild.id, **{self.view.selected_role_slot: role.id})
        if self.view.selected_role_slot == "support_role_id":
            await update_branch_config(interaction.guild.id, "support", staff_role_id=role.id)
        await self.view.refresh(interaction)


class VerifyAutoRolesRow(discord.ui.ActionRow["VerificationSettingsView"]):
    @discord.ui.button(label="Автосоздать Unverify и Недопуск", style=discord.ButtonStyle.secondary)
    async def on_auto(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        cfg = await get_mod_config(guild.id)
        updates = {}
        for col, name in [("unverify_role_id", "unverify"), ("denial_role_id", "недопуск")]:
            if cfg.get(col) and guild.get_role(cfg[col]):
                continue
            existing = discord.utils.get(guild.roles, name=name)
            if existing and existing < guild.me.top_role and not existing.managed:
                updates[col] = existing.id
            else:
                try:
                    nr = await guild.create_role(name=name, reason="Verification Settings: автосоздание")
                    updates[col] = nr.id
                except (discord.Forbidden, discord.HTTPException):
                    pass
        if updates:
            await update_mod_config(guild.id, **updates)
        await self.view.refresh(interaction)


class VerifyLogSlotRow(discord.ui.ActionRow["VerificationSettingsView"]):
    def __init__(self, current: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Выберите ветку лога верификации...",
            options=[discord.SelectOption(label=lbl, value=k, default=(k == current)) for k, lbl in VERIFY_LOG_SLOTS],
        )
        sel.callback = self.on_slot
        self.add_item(sel)

    async def on_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_log_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class VerifyLogButtonsRow(discord.ui.ActionRow["VerificationSettingsView"]):
    @discord.ui.button(label="Указать ID канала / ветки", style=discord.ButtonStyle.primary)
    async def on_set(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(SetLogThreadModal(self.view))

    @discord.ui.button(label="Очистить", style=discord.ButtonStyle.secondary)
    async def on_clear(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        await update_mod_config(interaction.guild.id, **{self.view.selected_log_slot: None})
        await self.view.refresh(interaction)


class VerificationSettingsView(NorisLayout):
    def __init__(self, guild: discord.Guild, author: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.author = author
        self.tab = "roles"
        self.selected_role_slot = "unverify_role_id"
        self.selected_log_slot = "log_verify_thread_id"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not await has_category_access(interaction.guild, interaction.user, "support"):
            await send_error_card(interaction, "Нет доступа", "Доступ к `/verification-settings` отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        cfg = await get_mod_config(self.guild.id)
        rows: list[discord.ui.ActionRow] = [VerifySettingsTabRow(self.tab)]

        if self.tab == "roles":
            slot_lbl = dict(VERIFY_ROLE_SLOTS).get(self.selected_role_slot, "—")
            body = (
                f"**Редактируемый слот:** `{slot_lbl}`\n\n"
                f"• **Unverify (новички):** {fmt_role(self.guild, cfg.get('unverify_role_id'))}\n"
                f"• **Парень:** {fmt_role(self.guild, cfg.get('male_role_id'))}\n"
                f"• **Девушка:** {fmt_role(self.guild, cfg.get('female_role_id'))}\n"
                f"• **Недопуск:** {fmt_role(self.guild, cfg.get('denial_role_id'))}\n"
                f"• **Роль Support:** {fmt_role(self.guild, cfg.get('support_role_id'), warn_hierarchy=True)}"
            )
            rows.extend([VerifyRoleSlotRow(self.selected_role_slot), VerifyRolePickRow(), VerifyAutoRolesRow()])
        else:
            slot_lbl = LOG_SLOT_LABELS.get(self.selected_log_slot, "—")
            body = (
                f"**Редактируемая ветка:** `{slot_lbl}`\n\n"
                f"• **Верификации:** {fmt_thread(self.guild, cfg.get('log_verify_thread_id'))}\n"
                f"• **Недопуски:** {fmt_thread(self.guild, cfg.get('log_denial_thread_id'))}"
            )
            rows.extend([VerifyLogSlotRow(self.selected_log_slot), VerifyLogButtonsRow()])

        self.add_item(self.build_container("Verification • Настройки верификации", body, self.author, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class SettingsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="moderation-settings", description="Настройка ролей наказаний, сроков, логов, жалоб и вызовов")
    @require_category("moderation")
    async def moderation_settings_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = ModerationSettingsView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="verification-settings", description="Настройка ролей и логов верификации (Unverify, Парень, Девушка, Недопуск)")
    @require_category("support")
    async def verification_settings_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = VerificationSettingsView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(SettingsCog(bot))
