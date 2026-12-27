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
    create_personal_room,
    get_main_settings,
    get_personal_room_by_channel,
    get_personal_room_by_owner,
    get_room_members,
    list_expired_personal_rooms,
    toggle_room_member,
    update_main_settings,
    update_personal_room,
)


class EditRoomModal(discord.ui.Modal, title="Настройки личной комнаты"):
    name_in = discord.ui.TextInput(label="Название комнаты", max_length=64, required=False)
    limit_in = discord.ui.TextInput(label="Лимит участников (0 = без лимита, до 99)", max_length=3, required=False)

    def __init__(self, panel: "PersonalRoomManageView", rec: dict):
        super().__init__()
        self.panel = panel
        self.name_in.default = rec["name"][:64]
        self.limit_in.default = str(rec["user_limit"])

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        rec = self.panel.room_rec
        ch = guild.get_channel(int(rec["channel_id"]))
        if not isinstance(ch, discord.VoiceChannel):
            return await send_error_card(interaction, "Ошибка", "Голосовой канал комнаты не найден.")

        new_name = self.name_in.value.strip() or ch.name
        new_limit = int(rec["user_limit"])
        if self.limit_in.value.strip():
            try:
                new_limit = max(0, min(99, int(self.limit_in.value.strip())))
            except ValueError:
                return await send_error_card(interaction, "Ошибка", "Лимит должен быть числом от 0 до 99.")

        try:
            await ch.edit(name=new_name, user_limit=new_limit, reason=f"Личная комната изменена {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось обновить голосовой канал.")

        await update_personal_room(guild.id, ch.id, name=new_name, user_limit=new_limit)
        self.panel.notice = f"Комната обновлена: `{new_name}` (лимит `{new_limit}`)."
        await self.panel.refresh(interaction)


class RoomAccessSelectRow(discord.ui.ActionRow["PersonalRoomManageView"]):
    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Выдать / забрать доступ участнику...", min_values=1, max_values=1)
    async def on_member(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        rec = self.view.room_rec
        ch = guild.get_channel(int(rec["channel_id"]))
        target = guild.get_member(select.values[0].id)
        if not isinstance(ch, discord.VoiceChannel) or not target or target.bot:
            return await send_error_card(interaction, "Ошибка", "Выберите реального участника сервера.")
        if target.id == int(rec["owner_id"]):
            return await send_error_card(interaction, "Ошибка", "Владелец всегда имеет доступ.")

        added = await toggle_room_member(guild.id, ch.id, target.id)
        try:
            if added:
                await ch.set_permissions(target, connect=True, speak=True, view_channel=True)
                self.view.notice = f"Доступ к комнате выдан {target.mention}."
            else:
                await ch.set_permissions(target, overwrite=None)
                if target.voice and target.voice.channel and target.voice.channel.id == ch.id:
                    await target.move_to(None, reason="Удалён из списка доступа личной комнаты")
                self.view.notice = f"Доступ к комнате отозван у {target.mention}."
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось изменить права канала.")
        await self.view.refresh(interaction)


class RoomButtonsRow(discord.ui.ActionRow["PersonalRoomManageView"]):
    def __init__(self, is_locked: bool):
        super().__init__()
        b_edit = discord.ui.Button(label="Имя / Лимит", style=discord.ButtonStyle.primary)
        b_edit.callback = self.on_edit
        b_lock = discord.ui.Button(
            label="Открыть для всех" if is_locked else "Закрыть комнату",
            style=discord.ButtonStyle.secondary,
        )
        b_lock.callback = self.on_toggle_lock
        b_prol = discord.ui.Button(label="Продлить", style=discord.ButtonStyle.success)
        b_prol.callback = self.on_prolong
        for b in (b_edit, b_lock, b_prol):
            self.add_item(b)

    async def on_edit(self, interaction: discord.Interaction):
        await interaction.response.send_modal(EditRoomModal(self.view, self.view.room_rec))

    async def on_toggle_lock(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        rec = self.view.room_rec
        ch = guild.get_channel(int(rec["channel_id"]))
        if not isinstance(ch, discord.VoiceChannel):
            return await send_error_card(interaction, "Ошибка", "Канал комнаты не найден.")
        new_locked = 0 if rec["is_locked"] else 1
        try:
            await ch.set_permissions(guild.default_role, connect=(not bool(new_locked)), view_channel=True)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось изменить доступ канала.")
        await update_personal_room(guild.id, ch.id, is_locked=new_locked)
        self.view.notice = "Комната закрыта (вход только по списку)." if new_locked else "Комната открыта для всех."
        await self.view.refresh(interaction)

    async def on_prolong(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        eco_cfg = await get_economy_config(guild.id)
        price = int(eco_cfg.get("room_prolong_price") or 0)
        days = int(eco_cfg.get("role_duration_days") or 30)
        if price > 0:
            ok, bal = await remove_balance(
                guild.id,
                interaction.user.id,
                price,
                tx_type="room_prolong",
                description=f"Продление личной комнаты {self.view.room_rec['name']}",
            )
            if not ok:
                return await send_error_card(
                    interaction,
                    "Недостаточно средств",
                    f"Нужно `{format_currency(price, eco_cfg)}`, на балансе `{format_currency(bal, eco_cfg)}`.",
                )
        base = max(int(time.time()), int(self.view.room_rec["expires_at"]))
        new_exp = base + days * 86400
        await update_personal_room(guild.id, int(self.view.room_rec["channel_id"]), expires_at=new_exp)
        self.view.notice = f"Комната продлена на `{days}` дн. (до <t:{new_exp}:D>)."
        await self.view.refresh(interaction)


class RoomCategoryAdminRow(discord.ui.ActionRow["PersonalRoomManageView"]):
    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.category],
        placeholder="[Админ] Категория создания личных комнат...",
    )
    async def on_cat(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        if not await has_category_access(interaction.guild, interaction.user, "marry_manage"):
            return await send_error_card(interaction, "Нет доступа", "Требуется право `marry_manage`.")
        await update_main_settings(interaction.guild.id, personal_room_category_id=select.values[0].id)
        self.view.notice = f"Категория личных комнат установлена: <#{select.values[0].id}>."
        await self.view.refresh(interaction)


class PersonalRoomManageView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, room_rec: dict | None, *, is_admin: bool = False):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.room_rec = room_rec
        self.is_admin = is_admin
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        return True

    async def build(self):
        self.clear_items()
        settings = await get_main_settings(self.guild.id)
        eco_cfg = await get_economy_config(self.guild.id)
        prefix = f"> {self.notice}\n\n" if self.notice else ""
        cat_txt = f"<#{settings['personal_room_category_id']}>" if settings.get("personal_room_category_id") else "`Не задана`"

        rows: list[discord.ui.ActionRow] = []
        if self.room_rec:
            fresh = await get_personal_room_by_channel(self.guild.id, int(self.room_rec["channel_id"]))
            if fresh:
                self.room_rec = fresh
            rec = self.room_rec
            ch = self.guild.get_channel(int(rec["channel_id"]))
            members = await get_room_members(self.guild.id, int(rec["channel_id"]))
            m_txt = ", ".join(f"<@{u}>" for u in members) or "только владелец"
            lock_txt = "🔒 Закрыта" if rec["is_locked"] else "🔓 Открыта"
            body = (
                f"{prefix}• **Комната:** {ch.mention if ch else rec['name']} ({lock_txt})\n"
                f"• **Владелец:** <@{rec['owner_id']}>\n"
                f"• **Лимит:** `{rec['user_limit'] or '∞'}` • **Оплачена до:** <t:{int(rec['expires_at'])}:f>\n"
                f"• **Участники с доступом:** {m_txt}\n"
                f"• **Продление:** `{format_currency(int(eco_cfg['room_prolong_price']), eco_cfg)}`"
                + (f"\n• **Категория комнат (админ):** {cat_txt}" if self.is_admin else "")
            )
            rows.extend([RoomAccessSelectRow(), RoomButtonsRow(bool(rec["is_locked"]))])
        else:
            body = (
                f"{prefix}**Настройка категории личных комнат (админ):**\n"
                f"• **Текущая категория:** {cat_txt}\n"
                f"• **Цена создания / продления:** `{format_currency(int(eco_cfg['room_price']), eco_cfg)}` / `{format_currency(int(eco_cfg['room_prolong_price']), eco_cfg)}`"
            )

        if self.is_admin:
            rows.append(RoomCategoryAdminRow())
        self.add_item(self.build_container("Личные комнаты • Управление", body, self.caller, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class PersonalRoomsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._room_expiry_loop.start()

    def cog_unload(self):
        self._room_expiry_loop.cancel()

    @tasks.loop(seconds=60)
    async def _room_expiry_loop(self):
        try:
            expired = await list_expired_personal_rooms()
            for rec in expired:
                guild = self.bot.get_guild(int(rec["guild_id"]))
                await update_personal_room(int(rec["guild_id"]), int(rec["channel_id"]), active=0)
                if not guild:
                    continue
                ch = guild.get_channel(int(rec["channel_id"]))
                if ch:
                    try:
                        await ch.delete(reason="Noris: истёк срок аренды личной комнаты")
                    except (discord.Forbidden, discord.HTTPException):
                        pass
                owner = guild.get_member(int(rec["owner_id"]))
                spawn_background(
                    safe_send_dm(
                        owner,
                        f"{guild.name} • Личная комната удалена",
                        f"Срок аренды вашей личной комнаты **{rec['name']}** истёк, канал был удалён.",
                    ),
                    label="proom_expire_dm",
                )
        except Exception:
            traceback.print_exc()

    @_room_expiry_loop.before_loop
    async def _before_room_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="room-create", description="Создать личную голосовую комнату за серверную валюту")
    @app_commands.describe(name="Название комнаты", limit="Лимит участников (0–99)")
    async def room_create_cmd(
        self,
        interaction: discord.Interaction,
        name: str,
        limit: app_commands.Range[int, 0, 99] = 0,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")

        existing = await get_personal_room_by_owner(interaction.guild.id, interaction.user.id)
        if existing and interaction.guild.get_channel(int(existing["channel_id"])):
            return await send_error_card(
                interaction,
                "Комната уже существует",
                f"У вас уже есть личная комната <#{existing['channel_id']}>. Управляйте ею в `/room-manage`.",
            )

        settings = await get_main_settings(interaction.guild.id)
        cat_id = settings.get("personal_room_category_id")
        cat = interaction.guild.get_channel(cat_id) if cat_id else None
        if not isinstance(cat, discord.CategoryChannel):
            return await send_error_card(interaction, "Не настроено", "Категория личных комнат ещё не настроена администратором в `/room-manage`.")

        eco_cfg = await get_economy_config(interaction.guild.id)
        price = int(eco_cfg.get("room_price") or 0)
        days = int(eco_cfg.get("role_duration_days") or 30)

        if price > 0:
            ok, bal = await remove_balance(
                interaction.guild.id,
                interaction.user.id,
                price,
                tx_type="room_create",
                description=f"Создание личной комнаты: {name[:50]}",
            )
            if not ok:
                return await send_error_card(
                    interaction,
                    "Недостаточно средств",
                    f"Нужно `{format_currency(price, eco_cfg)}`, на балансе `{format_currency(bal, eco_cfg)}`.",
                )

        clean_name = name.strip()[:60]
        formatted_name = clean_name if clean_name.startswith("·") else f"· {clean_name}"
        overwrites = {
            interaction.guild.default_role: discord.PermissionOverwrite(view_channel=True, connect=False),
            interaction.guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True, move_members=True),
            interaction.user: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, manage_channels=True, move_members=True),
        }
        try:
            vc = await interaction.guild.create_voice_channel(
                name=formatted_name,
                category=cat,
                user_limit=limit,
                overwrites=overwrites,
                reason=f"Личная комната пользователя {interaction.user}",
            )
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось создать голосовой канал.")

        expires_at = int(time.time()) + days * 86400
        await create_personal_room(interaction.guild.id, interaction.user.id, vc.id, vc.name, limit, expires_at)
        await update_personal_room(interaction.guild.id, vc.id, is_locked=1)

        await interaction.followup.send(
            view=noris_card(
                "Личная комната создана",
                f"Комната {vc.mention} готова!\n• **Лимит:** `{limit or '∞'}`\n• **Оплачена до:** <t:{expires_at}:f>\n• Управление: `/room-manage`.",
                interaction.user,
            ),
            ephemeral=True,
        )

    @app_commands.command(name="room-delete", description="Удалить личную комнату")
    @app_commands.describe(owner="Владелец комнаты (только для администраторов)")
    async def room_delete_cmd(self, interaction: discord.Interaction, owner: Optional[discord.Member] = None):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        is_admin = await has_category_access(interaction.guild, interaction.user, "marry_manage")
        target = owner if (owner and is_admin) else interaction.user
        rec = await get_personal_room_by_owner(interaction.guild.id, target.id)
        if not rec:
            return await send_error_card(interaction, "Не найдено", f"У {target.mention} нет активной личной комнаты.")

        await update_personal_room(interaction.guild.id, int(rec["channel_id"]), active=0)
        ch = interaction.guild.get_channel(int(rec["channel_id"]))
        if ch:
            try:
                await ch.delete(reason=f"Личная комната удалена {interaction.user}")
            except (discord.Forbidden, discord.HTTPException):
                pass
        await interaction.followup.send(
            view=noris_card("Личная комната удалена", f"Комната **{rec['name']}** удалена.", interaction.user),
            ephemeral=True,
        )

    @app_commands.command(name="room-info", description="Информация о личной комнате")
    @app_commands.describe(user="Владелец комнаты (оставьте пустым для своей комнаты)")
    async def room_info_cmd(self, interaction: discord.Interaction, user: Optional[discord.Member] = None):
        if not interaction.guild:
            return
        if not await safe_defer(interaction):
            return
        target = user or interaction.user
        rec = await get_personal_room_by_owner(interaction.guild.id, target.id)
        if not rec:
            return await send_error_card(interaction, "Не найдено", f"У {target.mention} нет активной личной комнаты.")

        ch = interaction.guild.get_channel(int(rec["channel_id"]))
        members = await get_room_members(interaction.guild.id, int(rec["channel_id"]))
        m_txt = ", ".join(f"<@{u}>" for u in members) or "только владелец"
        lock_txt = "🔒 Закрыта" if rec["is_locked"] else "🔓 Открыта"
        body = (
            f"• **Комната:** {ch.mention if ch else rec['name']} ({lock_txt})\n"
            f"• **Владелец:** <@{rec['owner_id']}>\n"
            f"• **Лимит:** `{rec['user_limit'] or '∞'}`\n"
            f"• **Оплачена до:** <t:{int(rec['expires_at'])}:f>\n"
            f"• **Доступ выдан:** {m_txt}"
        )
        await interaction.followup.send(view=noris_card("Информация о личной комнате", body, target))

    @app_commands.command(name="room-manage", description="Панель управления личной комнатой и настройками комнат")
    @app_commands.describe(owner="Владелец комнаты (для администраторов)")
    async def room_manage_cmd(self, interaction: discord.Interaction, owner: Optional[discord.Member] = None):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        is_admin = await has_category_access(interaction.guild, interaction.user, "marry_manage")
        target = owner if (owner and is_admin) else interaction.user
        rec = await get_personal_room_by_owner(interaction.guild.id, target.id)
        if not rec and not is_admin:
            return await send_error_card(interaction, "Нет комнаты", "У вас нет активной личной комнаты. Создайте её в `/room-create`.")

        view = PersonalRoomManageView(interaction.guild, interaction.user, rec, is_admin=is_admin)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(PersonalRoomsCog(bot))
