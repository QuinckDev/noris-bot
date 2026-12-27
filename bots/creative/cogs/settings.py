import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import has_category_access, require_category
from core.style import NorisLayout, safe_defer, send_error_card
from bots.creative.db import (
    ensure_mailer_options,
    get_creative_config,
    get_mailer_option,
    update_creative_config,
    update_mailer_option,
)

ROLE_SLOTS = [
    ("afisha_ping_role_id", "Роль-пинг при публикации афиш"),
    ("creative_ban_role_id", "Роль креатив-бана (/creative-action)"),
    ("creative_reward_role_id", "Призовая роль мероприятий (/creative-action)"),
]


class CreativeLimitsModal(discord.ui.Modal, title="Лимиты наград и афиш"):
    def __init__(self, panel: "CreativeSettingsView", cfg: dict):
        super().__init__()
        self.panel = panel
        self.f_max = discord.ui.TextInput(label="Макс. награда монетами за 1 выдачу", default=str(cfg["max_coin_reward"]), max_length=8)
        self.f_lim = discord.ui.TextInput(label="Лимит мест в войсе афиши (0 = ∞)", default=str(cfg["default_afisha_limit"]), max_length=3)
        self.add_item(self.f_max)
        self.add_item(self.f_lim)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        try:
            max_r = max(1, int(self.f_max.value.strip()))
            lim = max(0, min(99, int(self.f_lim.value.strip())))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Укажите целые числа.")
        await update_creative_config(interaction.guild.id, max_coin_reward=max_r, default_afisha_limit=lim)
        await self.panel.refresh(interaction)


class CreativeTabRow(discord.ui.ActionRow["CreativeSettingsView"]):
    def __init__(self, tab: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Раздел настроек Creative...",
            options=[
                discord.SelectOption(label="1. Каналы и категория афиш", value="channels", default=(tab == "channels")),
                discord.SelectOption(label="2. Роли и лимиты наград", value="roles", default=(tab == "roles")),
                discord.SelectOption(label="3. Рассылка /spawn-mailer", value="mailer", default=(tab == "mailer")),
            ],
        )
        sel.callback = self.on_tab
        self.add_item(sel)

    async def on_tab(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.tab = interaction.data["values"][0]
        await self.view.refresh(interaction)


class AfishaChannelRow(discord.ui.ActionRow["CreativeSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Канал публикации афиш по умолчанию...")
    async def on_ch(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_creative_config(interaction.guild.id, afisha_channel_id=select.values[0].id)
        await self.view.refresh(interaction)


class AfishaCatRow(discord.ui.ActionRow["CreativeSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.category], placeholder="Категория для голосовых каналов афиш...")
    async def on_cat(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_creative_config(interaction.guild.id, afisha_category_id=select.values[0].id)
        await self.view.refresh(interaction)


class CreativeLogChRow(discord.ui.ActionRow["CreativeSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Канал логов афиш и действий Creative...")
    async def on_log(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_creative_config(interaction.guild.id, log_channel_id=select.values[0].id)
        await self.view.refresh(interaction)


class CreativeRoleSlotRow(discord.ui.ActionRow["CreativeSettingsView"]):
    def __init__(self, current: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Выберите слот роли...",
            options=[discord.SelectOption(label=lbl, value=k, default=(k == current)) for k, lbl in ROLE_SLOTS],
        )
        sel.callback = self.on_slot
        self.add_item(sel)

    async def on_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_role_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class CreativeRolePickRow(discord.ui.ActionRow["CreativeSettingsView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Назначить роль...", min_values=1, max_values=1)
    async def on_pick(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        role = select.values[0]
        if role.is_default() or role.managed:
            return await send_error_card(interaction, "Ошибка", "Нельзя выбрать `@everyone` или интеграционную роль.")
        await update_creative_config(interaction.guild.id, **{self.view.selected_role_slot: role.id})
        await self.view.refresh(interaction)


class CreativeLimitsBtnRow(discord.ui.ActionRow["CreativeSettingsView"]):
    @discord.ui.button(label="Изменить лимиты наград и войса", style=discord.ButtonStyle.primary)
    async def on_lim(self, interaction: discord.Interaction, button: discord.ui.Button):
        cfg = await get_creative_config(interaction.guild.id)
        await interaction.response.send_modal(CreativeLimitsModal(self.view, cfg))


class MailerSlotRow(discord.ui.ActionRow["CreativeSettingsView"]):
    def __init__(self, opts: list[dict], current_key: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Выберите пункт рассылки...",
            options=[
                discord.SelectOption(
                    label=f"{o['emoji']} {o['label']} ({'Вкл' if o['enabled'] else 'Выкл'})"[:100],
                    value=o["opt_key"],
                    default=(o["opt_key"] == current_key),
                )
                for o in opts[:25]
            ],
        )
        sel.callback = self.on_sel
        self.add_item(sel)

    async def on_sel(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_mailer_key = interaction.data["values"][0]
        await self.view.refresh(interaction)


class MailerRolePickRow(discord.ui.ActionRow["CreativeSettingsView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Назначить роль уведомлений для выбранного пункта...", min_values=1, max_values=1)
    async def on_role(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        role = select.values[0]
        if role.is_default() or role.managed or role >= interaction.guild.me.top_role:
            return await send_error_card(interaction, "Ошибка роли", "Выберите обычную роль ниже роли бота.")
        await update_mailer_option(interaction.guild.id, self.view.selected_mailer_key, role_id=role.id, enabled=1)
        await self.view.refresh(interaction)


class MailerToggleBtnRow(discord.ui.ActionRow["CreativeSettingsView"]):
    def __init__(self, enabled: bool):
        super().__init__()
        b_tog = discord.ui.Button(
            label="Отключить пункт" if enabled else "Включить пункт",
            style=discord.ButtonStyle.danger if enabled else discord.ButtonStyle.success,
        )
        b_tog.callback = self.on_toggle
        b_auto = discord.ui.Button(label="Автосоздать недостающие роли", style=discord.ButtonStyle.secondary)
        b_auto.callback = self.on_auto_roles
        self.add_item(b_tog)
        self.add_item(b_auto)

    async def on_toggle(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        opt = await get_mailer_option(interaction.guild.id, self.view.selected_mailer_key)
        if opt:
            await update_mailer_option(interaction.guild.id, self.view.selected_mailer_key, enabled=(0 if opt["enabled"] else 1))
        await self.view.refresh(interaction)

    async def on_auto_roles(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        opts = await ensure_mailer_options(guild.id)
        for o in opts:
            if o.get("role_id") and guild.get_role(int(o["role_id"])):
                continue
            rname = f"Уведомления: {o['label']}"
            existing = discord.utils.get(guild.roles, name=rname)
            if existing and existing < guild.me.top_role and not existing.managed:
                await update_mailer_option(guild.id, o["opt_key"], role_id=existing.id)
            else:
                try:
                    nr = await guild.create_role(name=rname, mentionable=True, reason="Creative Mailer: автосоздание роли")
                    await update_mailer_option(guild.id, o["opt_key"], role_id=nr.id)
                except (discord.Forbidden, discord.HTTPException):
                    pass
        await self.view.refresh(interaction)


class CreativeSettingsView(NorisLayout):
    def __init__(self, guild: discord.Guild, author: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.author = author
        self.tab = "channels"
        self.selected_role_slot = "afisha_ping_role_id"
        self.selected_mailer_key = "afisha"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not await has_category_access(interaction.guild, interaction.user, "creative"):
            await send_error_card(interaction, "Нет доступа", "Доступ к `/creative-settings` отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        cfg = await get_creative_config(self.guild.id)
        rows: list[discord.ui.ActionRow] = [CreativeTabRow(self.tab)]

        if self.tab == "channels":
            ch_af = f"<#{cfg['afisha_channel_id']}>" if cfg.get("afisha_channel_id") else "`Не задан`"
            cat_af = f"<#{cfg['afisha_category_id']}>" if cfg.get("afisha_category_id") else "`Не задана`"
            ch_log = f"<#{cfg['log_channel_id']}>" if cfg.get("log_channel_id") else "`Не задан`"
            body = (
                f"• **Канал афиш по умолчанию:** {ch_af}\n"
                f"• **Категория войсов афиш:** {cat_af}\n"
                f"• **Канал логов Creative:** {ch_log}"
            )
            rows.extend([AfishaChannelRow(), AfishaCatRow(), CreativeLogChRow()])
        elif self.tab == "roles":
            def _r(col: str) -> str:
                return f"<@&{cfg[col]}>" if cfg.get(col) else "`Не задана`"

            body = (
                f"**Редактируемый слот:** `{dict(ROLE_SLOTS).get(self.selected_role_slot, '—')}`\n\n"
                f"• **Пинг при афишах:** {_r('afisha_ping_role_id')}\n"
                f"• **Креатив-бан:** {_r('creative_ban_role_id')}\n"
                f"• **Призовая роль:** {_r('creative_reward_role_id')}\n\n"
                f"• **Макс. награда за раз:** `{cfg['max_coin_reward']}` монет\n"
                f"• **Лимит войса афиши:** `{cfg['default_afisha_limit'] or '∞'}`"
            )
            rows.extend([CreativeRoleSlotRow(self.selected_role_slot), CreativeRolePickRow(), CreativeLimitsBtnRow()])
        else:
            opts = await ensure_mailer_options(self.guild.id)
            cur = next((o for o in opts if o["opt_key"] == self.selected_mailer_key), opts[0])
            self.selected_mailer_key = cur["opt_key"]
            lines = [f"**Редактируемая подписка:** {cur['emoji']} `{cur['label']}`", ""]
            for o in opts:
                r_txt = f"<@&{o['role_id']}>" if o.get("role_id") else "`Роль не задана`"
                st = "🟢" if o["enabled"] else "🔴"
                lines.append(f"{st} {o['emoji']} **{o['label']}** — {r_txt}")
            body = "\n".join(lines)
            rows.extend([MailerSlotRow(opts, self.selected_mailer_key), MailerRolePickRow(), MailerToggleBtnRow(bool(cur["enabled"]))])

        self.add_item(self.build_container("Creative • Настройки мероприятий и рассылки", body, self.author, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class CreativeSettingsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="creative-settings", description="Настройка афиш, наград Creative и ролей рассылки /spawn-mailer")
    @require_category("creative")
    async def creative_settings_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = CreativeSettingsView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(CreativeSettingsCog(bot))
