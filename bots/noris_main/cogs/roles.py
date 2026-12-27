import re
import time
import traceback
from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands, tasks
from core.economy import format_currency, get_economy_config, remove_balance
from core.permissions import has_category_access, is_user_quarantined
from core.style import NorisLayout, noris_card, safe_defer, safe_send_dm, send_error_card, spawn_background
from bots.noris_main.db import (
    create_personal_role,
    get_main_settings,
    get_personal_role_by_owner,
    get_personal_role_by_role_id,
    get_role_holders,
    list_expired_personal_roles,
    set_role_holder,
    update_main_settings,
    update_personal_role,
)

HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6})$")


def _parse_hex_color(raw: str) -> tuple[str, discord.Color] | None:
    m = HEX_RE.match(raw.strip())
    if not m:
        return None
    hex_str = f"#{m.group(1).upper()}"
    return hex_str, discord.Color(int(m.group(1), 16))


class EditPersonalRoleModal(discord.ui.Modal, title="Редактировать личную роль"):
    name_in = discord.ui.TextInput(label="Новое название роли", max_length=64, required=False)
    color_in = discord.ui.TextInput(label="Новый цвет (HEX, например #FF5588)", max_length=12, required=False)

    def __init__(self, panel: "PersonalRoleManageView", rec: dict):
        super().__init__()
        self.panel = panel
        self.name_in.default = rec["name"][:64]
        self.color_in.default = rec["color_hex"]

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        rec = self.panel.role_rec
        role = guild.get_role(int(rec["role_id"]))
        if not role:
            return await send_error_card(interaction, "Ошибка", "Роль была удалена с сервера.")

        new_name = self.name_in.value.strip() or role.name
        new_hex = rec["color_hex"]
        new_color = role.color
        if self.color_in.value.strip():
            parsed = _parse_hex_color(self.color_in.value)
            if not parsed:
                return await send_error_card(interaction, "Неверный цвет", "Укажите цвет в формате HEX, например `#FF5588`.")
            new_hex, new_color = parsed

        try:
            await role.edit(name=new_name, colour=new_color, reason=f"Личная роль изменена {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось отредактировать роль.")

        await update_personal_role(guild.id, role.id, name=new_name, color_hex=new_hex)
        self.panel.notice = f"Роль обновлена: {role.mention} (`{new_hex}`)."
        await self.panel.refresh(interaction)


class PersonalRoleHolderSelectRow(discord.ui.ActionRow["PersonalRoleManageView"]):
    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Выдать / снять роль у участника...", min_values=1, max_values=1)
    async def on_toggle_holder(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        rec = self.view.role_rec
        role = guild.get_role(int(rec["role_id"]))
        target = guild.get_member(select.values[0].id)
        if not role or not target or target.bot:
            return await send_error_card(interaction, "Ошибка", "Выберите реального участника сервера.")
        if target.id == int(rec["owner_id"]):
            return await send_error_card(interaction, "Ошибка", "Владелец роли всегда носит свою роль.")

        settings = await get_main_settings(guild.id)
        max_h = int(settings.get("personal_role_max_holders") or 5)
        holders = await get_role_holders(guild.id, role.id)

        if role in target.roles:
            try:
                await target.remove_roles(role, reason=f"Личная роль снята владельцем {interaction.user}")
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка прав", "Не удалось снять роль.")
            await set_role_holder(guild.id, role.id, target.id, False)
            self.view.notice = f"Роль снята с {target.mention}."
        else:
            if len(holders) >= max_h:
                return await send_error_card(interaction, "Лимит участников", f"Достигнут лимит носителей роли (`{max_h}`).")
            try:
                await target.add_roles(role, reason=f"Личная роль выдана владельцем {interaction.user}")
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка прав", "Не удалось выдать роль.")
            await set_role_holder(guild.id, role.id, target.id, True)
            self.view.notice = f"Роль выдана пользователю {target.mention}."
        await self.view.refresh(interaction)


class PersonalRoleButtonsRow(discord.ui.ActionRow["PersonalRoleManageView"]):
    @discord.ui.button(label="Название / Цвет", style=discord.ButtonStyle.primary)
    async def on_edit(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(EditPersonalRoleModal(self.view, self.view.role_rec))

    @discord.ui.button(label="Продлить роль", style=discord.ButtonStyle.success)
    async def on_prolong(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        eco_cfg = await get_economy_config(guild.id)
        price = int(eco_cfg.get("role_prolong_price") or 0)
        days = int(eco_cfg.get("role_duration_days") or 30)

        if price > 0:
            ok, bal = await remove_balance(
                guild.id,
                interaction.user.id,
                price,
                tx_type="role_prolong",
                description=f"Продление личной роли {self.view.role_rec['name']}",
            )
            if not ok:
                return await send_error_card(
                    interaction,
                    "Недостаточно средств",
                    f"Нужно `{format_currency(price, eco_cfg)}`, на балансе `{format_currency(bal, eco_cfg)}`.",
                )

        base = max(int(time.time()), int(self.view.role_rec["expires_at"]))
        new_exp = base + days * 86400
        await update_personal_role(guild.id, int(self.view.role_rec["role_id"]), expires_at=new_exp)
        self.view.notice = f"Личная роль продлена на `{days}` дн. (до <t:{new_exp}:D>)."
        await self.view.refresh(interaction)

    @discord.ui.button(label="Удалить роль", style=discord.ButtonStyle.danger)
    async def on_delete(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        role_id = int(self.view.role_rec["role_id"])
        role = guild.get_role(role_id)
        await update_personal_role(guild.id, role_id, active=0)
        if role:
            try:
                await role.delete(reason=f"Личная роль удалена {interaction.user}")
            except (discord.Forbidden, discord.HTTPException):
                pass
        await interaction.edit_original_response(
            view=noris_card("Личная роль удалена", f"Роль **{self.view.role_rec['name']}** успешно удалена.", interaction.user)
        )


class PersonalRoleAnchorRow(discord.ui.ActionRow["PersonalRoleManageView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="[Админ] Роль-якорь (личные роли создаются под ней)...", min_values=1, max_values=1)
    async def on_anchor(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        if not await has_category_access(interaction.guild, interaction.user, "economy"):
            return await send_error_card(interaction, "Нет доступа", "Доступно только администраторам экономики.")
        role = select.values[0]
        await update_main_settings(interaction.guild.id, personal_role_anchor_id=role.id)
        self.view.notice = f"Роль-якорь установлена: {role.mention}."
        await self.view.refresh(interaction)


class PersonalRoleManageView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, role_rec: dict, *, is_admin: bool = False):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.role_rec = role_rec
        self.is_admin = is_admin
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        return True

    async def build(self):
        self.clear_items()
        fresh = await get_personal_role_by_role_id(self.guild.id, int(self.role_rec["role_id"]))
        if fresh:
            self.role_rec = fresh
        rec = self.role_rec
        role = self.guild.get_role(int(rec["role_id"]))
        holders = await get_role_holders(self.guild.id, int(rec["role_id"]))
        eco_cfg = await get_economy_config(self.guild.id)
        settings = await get_main_settings(self.guild.id)

        prefix = f"> {self.notice}\n\n" if self.notice else ""
        holders_txt = ", ".join(f"<@{u}>" for u in holders) or "—"
        anchor_txt = f"<@&{settings['personal_role_anchor_id']}>" if settings.get("personal_role_anchor_id") else "`Не задана`"
        body = (
            f"{prefix}• **Роль:** {role.mention if role else rec['name']} (`{rec['color_hex']}`)\n"
            f"• **Владелец:** <@{rec['owner_id']}>\n"
            f"• **Действует до:** <t:{int(rec['expires_at'])}:f>\n"
            f"• **Носители ({len(holders)}/{settings.get('personal_role_max_holders', 5)}):** {holders_txt}\n"
            f"• **Продление ({eco_cfg['role_duration_days']} дн.):** `{format_currency(int(eco_cfg['role_prolong_price']), eco_cfg)}`"
            + (f"\n• **Роль-якорь (админ):** {anchor_txt}" if self.is_admin else "")
        )

        rows: list[discord.ui.ActionRow] = [PersonalRoleHolderSelectRow(), PersonalRoleButtonsRow()]
        if self.is_admin:
            rows.append(PersonalRoleAnchorRow())
        self.add_item(self.build_container("Личная роль • Управление", body, self.caller, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class PersonalRolesCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._role_expiry_loop.start()

    def cog_unload(self):
        self._role_expiry_loop.cancel()

    @tasks.loop(seconds=60)
    async def _role_expiry_loop(self):
        try:
            expired = await list_expired_personal_roles()
            for rec in expired:
                guild = self.bot.get_guild(int(rec["guild_id"]))
                await update_personal_role(int(rec["guild_id"]), int(rec["role_id"]), active=0)
                if not guild:
                    continue
                role = guild.get_role(int(rec["role_id"]))
                if role:
                    try:
                        await role.delete(reason="Noris: истёк срок аренды личной роли")
                    except (discord.Forbidden, discord.HTTPException):
                        pass
                owner = guild.get_member(int(rec["owner_id"]))
                spawn_background(
                    safe_send_dm(
                        owner,
                        f"{guild.name} • Личная роль удалена",
                        f"Срок аренды вашей личной роли **{rec['name']}** истёк, роль была автоматически удалена.",
                    ),
                    label="prole_expire_dm",
                )
        except Exception:
            traceback.print_exc()

    @_role_expiry_loop.before_loop
    async def _before_role_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="role-create", description="Создать личную роль за серверную валюту")
    @app_commands.describe(name="Название роли", color="Цвет роли в HEX (например: #FF5588)")
    async def role_create_cmd(self, interaction: discord.Interaction, name: str, color: str = "#99AAB5"):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")

        existing = await get_personal_role_by_owner(interaction.guild.id, interaction.user.id)
        if existing and interaction.guild.get_role(int(existing["role_id"])):
            return await send_error_card(
                interaction,
                "Роль уже существует",
                f"У вас уже есть личная роль <@&{existing['role_id']}>. Управляйте ей через `/role-manage`.",
            )

        parsed = _parse_hex_color(color)
        if not parsed:
            return await send_error_card(interaction, "Неверный цвет", "Укажите HEX-цвет вида `#FF5588`.")
        color_hex, color_obj = parsed

        eco_cfg = await get_economy_config(interaction.guild.id)
        price = int(eco_cfg.get("role_create_price") or 0)
        days = int(eco_cfg.get("role_duration_days") or 30)

        if price > 0:
            ok, bal = await remove_balance(
                interaction.guild.id,
                interaction.user.id,
                price,
                tx_type="role_create",
                description=f"Создание личной роли: {name[:50]}",
            )
            if not ok:
                return await send_error_card(
                    interaction,
                    "Недостаточно средств",
                    f"Стоимость создания: `{format_currency(price, eco_cfg)}`, на балансе: `{format_currency(bal, eco_cfg)}`.",
                )

        try:
            new_role = await interaction.guild.create_role(
                name=name.strip()[:64],
                colour=color_obj,
                reason=f"Личная роль пользователя {interaction.user}",
            )
            settings = await get_main_settings(interaction.guild.id)
            anchor_id = settings.get("personal_role_anchor_id")
            anchor_role = interaction.guild.get_role(anchor_id) if anchor_id else None
            if anchor_role and anchor_role < interaction.guild.me.top_role and anchor_role.position > 1:
                try:
                    await new_role.edit(position=max(1, anchor_role.position - 1))
                except (discord.Forbidden, discord.HTTPException):
                    pass
            await interaction.user.add_roles(new_role, reason="Выдача личной роли владельцу")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось создать или выдать роль. Проверьте права бота.")

        expires_at = int(time.time()) + days * 86400
        await create_personal_role(interaction.guild.id, interaction.user.id, new_role.id, new_role.name, color_hex, expires_at)

        body = (
            f"Личная роль {new_role.mention} успешно создана!\n\n"
            f"• **Цвет:** `{color_hex}`\n"
            f"• **Срок действия:** до <t:{expires_at}:f>\n"
            "• Настроить цвет, название и раздать роль друзьям можно в `/role-manage`."
        )
        await interaction.followup.send(view=noris_card("Личная роль создана", body, interaction.user), ephemeral=True)

    @app_commands.command(name="role-info", description="Информация о личной роли")
    @app_commands.describe(role="Личная роль (если не указана — ваша личная роль)", user="Владелец личной роли")
    async def role_info_cmd(
        self,
        interaction: discord.Interaction,
        role: Optional[discord.Role] = None,
        user: Optional[discord.Member] = None,
    ):
        if not interaction.guild:
            return
        if not await safe_defer(interaction):
            return
        rec = None
        if role:
            rec = await get_personal_role_by_role_id(interaction.guild.id, role.id)
        else:
            target = user or interaction.user
            rec = await get_personal_role_by_owner(interaction.guild.id, target.id)

        if not rec:
            return await send_error_card(interaction, "Не найдено", "Личная роль не найдена.")

        r_obj = interaction.guild.get_role(int(rec["role_id"]))
        holders = await get_role_holders(interaction.guild.id, int(rec["role_id"]))
        holders_txt = ", ".join(f"<@{u}>" for u in holders) or "—"
        body = (
            f"• **Роль:** {r_obj.mention if r_obj else rec['name']} (`{rec['color_hex']}`)\n"
            f"• **Владелец:** <@{rec['owner_id']}>\n"
            f"• **Создана:** <t:{int(rec['created_at'])}:D>\n"
            f"• **Оплачена до:** <t:{int(rec['expires_at'])}:f>\n"
            f"• **Носители ({len(holders)}):** {holders_txt}"
        )
        owner = interaction.guild.get_member(int(rec["owner_id"])) or interaction.user
        await interaction.followup.send(view=noris_card("Информация о личной роли", body, owner))

    @app_commands.command(name="role-manage", description="Управление личной ролью (цвет, имя, участники, продление)")
    @app_commands.describe(owner="Владелец роли (только для администраторов экономики)")
    async def role_manage_cmd(self, interaction: discord.Interaction, owner: Optional[discord.Member] = None):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return

        is_admin = await has_category_access(interaction.guild, interaction.user, "economy")
        target = owner if (owner and is_admin) else interaction.user
        rec = await get_personal_role_by_owner(interaction.guild.id, target.id)
        if not rec:
            return await send_error_card(
                interaction,
                "Нет личной роли",
                f"У {target.mention} нет активной личной роли. Создать её можно через `/role-create`.",
            )

        view = PersonalRoleManageView(interaction.guild, interaction.user, rec, is_admin=is_admin)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(PersonalRolesCog(bot))
