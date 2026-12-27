import re
import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import has_category_access, require_category
from core.style import NorisLayout, noris_card, safe_defer, send_error_card
from bots.moderation.db import (
    delete_private_room,
    get_private_config,
    get_private_room,
    register_private_room,
    update_private_config,
    update_private_room,
)

RTC_REGIONS = [
    ("Авто (лучший регион)", "auto"),
    ("Роттердам (Европа)", "rotterdam"),
    ("Франкфурт (Европа)", "frankfurt"),
    ("Милан (Европа)", "milan"),
    ("Стокгольм (Европа)", "stockholm"),
    ("Сингапур (Азия)", "singapore"),
    ("США Восток", "us-east"),
]


async def _get_owned_room_by_id(
    interaction: discord.Interaction,
    room_channel_id: int | None = None,
) -> tuple[discord.VoiceChannel | None, dict | None, str | None]:
    guild = interaction.guild
    member = interaction.user
    if not guild or not isinstance(member, discord.Member):
        return None, None, "Действие доступно только на сервере."

    vc: discord.VoiceChannel | None = None
    if room_channel_id:
        ch = guild.get_channel(room_channel_id)
        if isinstance(ch, discord.VoiceChannel):
            vc = ch
    if vc is None and isinstance(interaction.channel, discord.VoiceChannel):
        vc = interaction.channel
    if vc is None and member.voice and isinstance(member.voice.channel, discord.VoiceChannel):
        vc = member.voice.channel

    if vc is None:
        return None, None, "Вы должны находиться в своей приватной голосовой комнате."

    rec = await get_private_room(vc.id)
    if not rec:
        return None, None, "Этот голосовой канал не является временной приватной комнатой."
    if int(rec["owner_id"]) != member.id and not member.guild_permissions.administrator:
        return None, None, f"Управлять комнатой может только её владелец (<@{rec['owner_id']}>)."
    return vc, rec, None


class PrivateRenameModal(discord.ui.Modal, title="Изменить название комнаты"):
    name_in = discord.ui.TextInput(label="Новое название комнаты", max_length=64, required=True)

    def __init__(self, room_id: int | None = None):
        super().__init__()
        self.room_id = room_id

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        vc, _, err = await _get_owned_room_by_id(interaction, self.room_id)
        if err:
            return await send_error_card(interaction, "Нет доступа", err)
        try:
            await vc.edit(name=self.name_in.value.strip()[:64], reason=f"Приватка переименована {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка", "Не удалось переименовать комнату (возможен лимит запросов Discord).")
        await interaction.followup.send(
            view=noris_card("Управление приватной комнатой", f"Название изменено на **{vc.name}**.", interaction.user),
            ephemeral=True,
        )


class PrivateLimitModal(discord.ui.Modal, title="Изменить лимит участников"):
    limit_in = discord.ui.TextInput(label="Лимит (0 = без лимита, макс. 99)", placeholder="5", max_length=3, required=True)

    def __init__(self, room_id: int | None = None):
        super().__init__()
        self.room_id = room_id

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        vc, _, err = await _get_owned_room_by_id(interaction, self.room_id)
        if err:
            return await send_error_card(interaction, "Нет доступа", err)
        try:
            lim = max(0, min(99, int(self.limit_in.value.strip())))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Укажите число от 0 до 99.")
        try:
            await vc.edit(user_limit=lim, reason=f"Лимит изменён {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка", "Не удалось изменить лимит.")
        await interaction.followup.send(
            view=noris_card("Управление приватной комнатой", f"Установлен лимит: `{lim or '∞'}`.", interaction.user),
            ephemeral=True,
        )


class PrivateUserPickView(NorisLayout):
    def __init__(self, vc: discord.VoiceChannel, mode: str, caller: discord.Member):
        super().__init__(timeout=60)
        self.vc = vc
        self.mode = mode  # 'transfer' | 'whitelist' | 'mute' | 'ban'
        self.caller = caller
        ph_map = {
            "transfer": "Выберите нового владельца комнаты...",
            "whitelist": "Добавить / убрать пользователя в вайтлист комнаты...",
            "mute": "Замутить / размутить участника в этой комнате...",
            "ban": "Забанить / разбанить участника в этой комнате...",
        }
        sel = discord.ui.UserSelect(placeholder=ph_map[mode], min_values=1, max_values=1)
        sel.callback = self.on_pick
        self.add_item(self.build_container("Управление приватной комнатой", ph_map[mode], caller, discord.ui.ActionRow(sel)))

    async def on_pick(self, interaction: discord.Interaction):
        if interaction.user.id != self.caller.id:
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        target = interaction.guild.get_member(int(interaction.data["values"][0]))
        if not target or target.bot or target.id == self.caller.id:
            return await send_error_card(interaction, "Ошибка", "Выберите другого участника сервера.")

        cur = self.vc.overwrites_for(target)

        if self.mode == "transfer":
            await update_private_room(self.vc.id, owner_id=target.id)
            try:
                await self.vc.set_permissions(target, connect=True, speak=True, view_channel=True, manage_channels=True, move_members=True)
            except (discord.Forbidden, discord.HTTPException):
                pass
            msg = f"👑 Права владельца комнаты переданы {target.mention}."
        elif self.mode == "whitelist":
            allow_now = cur.connect is not True
            try:
                if allow_now:
                    await self.vc.set_permissions(target, connect=True, view_channel=True, speak=True)
                    msg = f"✅ Пользователь {target.mention} добавлен в вайтлист комнаты."
                else:
                    await self.vc.set_permissions(target, overwrite=None)
                    msg = f"➖ Пользователь {target.mention} удалён из вайтлиста комнаты."
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка", "Не удалось обновить права вайтлиста.")
        elif self.mode == "mute":
            mute_now = cur.speak is not False
            try:
                await self.vc.set_permissions(target, speak=(not mute_now), connect=cur.connect, view_channel=cur.view_channel)
                if target.voice and target.voice.channel and target.voice.channel.id == self.vc.id:
                    await target.edit(mute=mute_now, reason=f"Локальный мут в приватке от {self.caller}")
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка", "Не удалось изменить мут участника.")
            msg = f"🔇 {target.mention} замучен в комнате." if mute_now else f"🔊 С {target.mention} снят мут в комнате."
        else:  # ban
            ban_now = cur.connect is not False
            try:
                if ban_now:
                    await self.vc.set_permissions(target, connect=False, speak=False)
                    if target.voice and target.voice.channel and target.voice.channel.id == self.vc.id:
                        await target.move_to(None, reason=f"Бан в приватной комнате от {self.caller}")
                    msg = f"🚫 {target.mention} забанен в комнате и отключён из канала."
                else:
                    await self.vc.set_permissions(target, overwrite=None)
                    msg = f"✅ {target.mention} разбанен в комнате."
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка", "Не удалось обновить бан-лист комнаты.")

        await interaction.edit_original_response(view=noris_card("Управление приватной комнатой", msg, interaction.user))


class PrivateRegionPickView(NorisLayout):
    def __init__(self, vc: discord.VoiceChannel, caller: discord.Member):
        super().__init__(timeout=60)
        self.vc = vc
        self.caller = caller
        sel = discord.ui.Select(
            placeholder="Выберите голосовой регион...",
            options=[discord.SelectOption(label=lbl, value=val) for lbl, val in RTC_REGIONS],
        )
        sel.callback = self.on_pick
        self.add_item(self.build_container("Актуализация региона", "Выберите оптимальный RTC-регион для голосового канала:", caller, discord.ui.ActionRow(sel)))

    async def on_pick(self, interaction: discord.Interaction):
        if interaction.user.id != self.caller.id:
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        val = interaction.data["values"][0]
        rtc = None if val == "auto" else val
        try:
            await self.vc.edit(rtc_region=rtc, reason=f"Смена региона приватки от {self.caller}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка", "Не удалось сменить регион комнаты.")
        label = dict((v, k) for k, v in RTC_REGIONS).get(val, val)
        await interaction.edit_original_response(
            view=noris_card("Регион обновлён", f"Для комнаты {self.vc.mention} установлен регион: **{label}**.", interaction.user)
        )


class PrivateActionSelect(
    discord.ui.DynamicItem[discord.ui.Select],
    template=r"noris_prv_sel:(?P<room_id>\d+)",
):
    def __init__(self, room_id: int):
        self.room_id = room_id
        options = [
            discord.SelectOption(label="Изменить название", value="rename", emoji="✏️"),
            discord.SelectOption(label="Изменить лимит", value="limit", emoji="👥"),
            discord.SelectOption(label="Закрыть/Открыть комнату", value="lock", emoji="🔒"),
            discord.SelectOption(label="Запретить/Разрешить саундпад", value="soundboard", emoji="🔊"),
            discord.SelectOption(label="Запретить/Разрешить активности", value="activities", emoji="🎮"),
            discord.SelectOption(label="Сменить владельца", value="transfer", emoji="👑"),
            discord.SelectOption(label="Управлять вайтлистом", value="whitelist", emoji="👤"),
            discord.SelectOption(label="Управлять мутами", value="mute", emoji="🔇"),
            discord.SelectOption(label="Управлять банами", value="ban", emoji="🚫"),
            discord.SelectOption(label="Актуализировать регион", value="region", emoji="🌐"),
        ]
        super().__init__(
            discord.ui.Select(
                placeholder="Выберите действие",
                options=options,
                min_values=1,
                max_values=1,
                custom_id=f"noris_prv_sel:{room_id}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Select, match: re.Match[str]):
        return cls(int(match["room_id"]))

    async def callback(self, interaction: discord.Interaction):
        act = interaction.data["values"][0]
        target_rid = self.room_id if self.room_id > 0 else None

        if act == "rename":
            return await interaction.response.send_modal(PrivateRenameModal(target_rid))
        if act == "limit":
            return await interaction.response.send_modal(PrivateLimitModal(target_rid))

        if not await safe_defer(interaction, ephemeral=True):
            return
        vc, rec, err = await _get_owned_room_by_id(interaction, target_rid)
        if err:
            return await send_error_card(interaction, "Нет доступа", err)

        ow = vc.overwrites_for(interaction.guild.default_role)

        if act == "lock":
            new_locked = 0 if rec["is_locked"] else 1
            ow.connect = not bool(new_locked)
            try:
                await vc.set_permissions(interaction.guild.default_role, overwrite=ow)
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка", "Не удалось изменить доступ комнаты.")
            await update_private_room(vc.id, is_locked=new_locked)
            txt = "🔒 Комната **закрыта** (вход только по вайтлисту)." if new_locked else "🔓 Комната **открыта** для всех."
            return await interaction.followup.send(view=noris_card("Управление приватной комнатой", txt, interaction.user), ephemeral=True)

        if act == "soundboard":
            allow_now = ow.use_soundboard is False
            ow.use_soundboard = allow_now
            try:
                await vc.set_permissions(interaction.guild.default_role, overwrite=ow)
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка", "Не удалось обновить права саундпада.")
            txt = "🔊 Саундпад в комнате **разрешён**." if allow_now else "🔇 Саундпад в комнате **запрещён**."
            return await interaction.followup.send(view=noris_card("Управление приватной комнатой", txt, interaction.user), ephemeral=True)

        if act == "activities":
            allow_now = ow.use_embedded_activities is False
            ow.use_embedded_activities = allow_now
            try:
                await vc.set_permissions(interaction.guild.default_role, overwrite=ow)
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка", "Не удалось обновить права активностей.")
            txt = "🎮 Активности Discord в комнате **разрешены**." if allow_now else "🚫 Активности Discord в комнате **запрещены**."
            return await interaction.followup.send(view=noris_card("Управление приватной комнатой", txt, interaction.user), ephemeral=True)

        if act in ("transfer", "whitelist", "mute", "ban"):
            return await interaction.followup.send(view=PrivateUserPickView(vc, act, interaction.user), ephemeral=True)

        if act == "region":
            return await interaction.followup.send(view=PrivateRegionPickView(vc, interaction.user), ephemeral=True)


class PrivateControlButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_prv:(?P<act>rename|limit|lock|hide|kick|permit|transfer|claim)",
):
    def __init__(self, act: str):
        self.act = act
        super().__init__(discord.ui.Button(label=act, style=discord.ButtonStyle.secondary, custom_id=f"noris_prv:{act}"))

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(match["act"])

    async def callback(self, interaction: discord.Interaction):
        await send_error_card(
            interaction,
            "Панель обновлена",
            "Управление приватной комнатой теперь отправляется прямо в текстовый чат созданного голосового канала.",
        )


def build_room_welcome_panel(owner: discord.Member, room_id: int) -> discord.ui.LayoutView:
    '''Карточка управления приватной комнатой внутри её текстового чата (как на скриншоте).'''
    body = f"{owner.mention}, используйте **меню под сообщением для управления** этой комнатой"
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(
        discord.ui.Container(
            discord.ui.Section(
                discord.ui.TextDisplay("### Управление приватной комнатой"),
                discord.ui.TextDisplay(body),
                accessory=discord.ui.Thumbnail(owner.display_avatar.url),
            ),
            discord.ui.ActionRow(PrivateActionSelect(room_id)),
            accent_color=None,
        )
    )
    return view


class PrivateTriggerSelectRow(discord.ui.ActionRow["PrivatesSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.voice], placeholder="Голосовой канал-триггер (⚡ · Создать)...")
    async def on_trigger(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        vc = interaction.guild.get_channel(select.values[0].id)
        updates = {"trigger_channel_id": select.values[0].id}
        if vc and vc.category_id:
            updates["category_id"] = vc.category_id
        await update_private_config(interaction.guild.id, **updates)
        await self.view.refresh(interaction)


class PrivateCatSelectRow(discord.ui.ActionRow["PrivatesSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.category], placeholder="Категория приватных комнат (— · Приватные)...")
    async def on_cat(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_private_config(interaction.guild.id, category_id=select.values[0].id)
        await self.view.refresh(interaction)


class PrivateButtonsRow(discord.ui.ActionRow["PrivatesSettingsView"]):
    def __init__(self, enabled: bool):
        super().__init__()
        b_auto = discord.ui.Button(label="Автосоздать «— · Приватные» и «⚡ · Создать»", style=discord.ButtonStyle.primary)
        b_auto.callback = self.on_auto
        b_tog = discord.ui.Button(
            label="Выключить" if enabled else "Включить",
            style=discord.ButtonStyle.danger if enabled else discord.ButtonStyle.success,
        )
        b_tog.callback = self.on_toggle
        self.add_item(b_auto)
        self.add_item(b_tog)

    async def on_auto(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        try:
            cat = await guild.create_category("— · Приватные", reason="Privates Setup")
            vc = await guild.create_voice_channel("⚡ · Создать", category=cat, reason="Privates Setup")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось создать категорию и голосовой канал.")

        await update_private_config(
            guild.id,
            category_id=cat.id,
            trigger_channel_id=vc.id,
            enabled=1,
        )
        self.view.notice = f"Созданы категория {cat.mention} и канал {vc.mention}. Панель управления будет приходить в чат каждой созданной комнаты."
        await self.view.refresh(interaction)

    async def on_toggle(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        cfg = await get_private_config(interaction.guild.id)
        await update_private_config(interaction.guild.id, enabled=(0 if cfg["enabled"] else 1))
        await self.view.refresh(interaction)


class PrivatesSettingsView(NorisLayout):
    def __init__(self, guild: discord.Guild, author: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.author = author
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not await has_category_access(interaction.guild, interaction.user, "moderation"):
            await send_error_card(interaction, "Нет доступа", "Доступ к `/privates-settings` отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        cfg = await get_private_config(self.guild.id)
        prefix = f"> {self.notice}\n\n" if self.notice else ""
        trig = f"<#{cfg['trigger_channel_id']}>" if cfg.get("trigger_channel_id") else "`Не задан`"
        cat = f"<#{cfg['category_id']}>" if cfg.get("category_id") else "`Не задана`"
        st = "🟢 Включено" if cfg["enabled"] else "🔴 Выключено"

        body = (
            f"{prefix}• **Статус:** {st}\n"
            f"• **Канал-триггер:** {trig}\n"
            f"• **Категория комнат:** {cat}\n\n"
            "-# При входе в канал-триггер бот создаёт приватную комнату, перекидывает владельца и отправляет меню управления прямо в чат этой комнаты."
        )
        self.add_item(
            self.build_container(
                "Приватные комнаты • Настройка",
                body,
                self.author,
                PrivateTriggerSelectRow(),
                PrivateCatSelectRow(),
                PrivateButtonsRow(bool(cfg["enabled"])),
            )
        )

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class PrivatesCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot:
            return
        guild = member.guild
        cfg = await get_private_config(guild.id)

        if cfg["enabled"] and cfg.get("trigger_channel_id") and after.channel and after.channel.id == int(cfg["trigger_channel_id"]):
            cat = guild.get_channel(int(cfg["category_id"])) if cfg.get("category_id") else after.channel.category
            name = (cfg.get("default_name") or "{user}").replace("{user}", member.display_name)[:64]
            overwrites = {
                guild.me: discord.PermissionOverwrite(
                    view_channel=True, connect=True, manage_channels=True, move_members=True,
                    mute_members=True, send_messages=True, manage_permissions=True,
                ),
                member: discord.PermissionOverwrite(
                    view_channel=True, connect=True, speak=True, manage_channels=True, move_members=True,
                ),
            }
            try:
                vc = await guild.create_voice_channel(
                    name=name,
                    category=cat if isinstance(cat, discord.CategoryChannel) else None,
                    user_limit=int(cfg.get("default_limit") or 0),
                    overwrites=overwrites,
                    reason=f"Приватная комната для {member}",
                )
                await register_private_room(vc.id, guild.id, member.id)
                await member.move_to(vc, reason="Перемещение в приватную комнату")
                try:
                    await vc.send(view=build_room_welcome_panel(member, vc.id))
                except (discord.Forbidden, discord.HTTPException):
                    pass
            except (discord.Forbidden, discord.HTTPException):
                pass

        if before.channel and before.channel != after.channel:
            rec = await get_private_room(before.channel.id)
            if rec and len([m for m in before.channel.members if not m.bot]) == 0:
                await delete_private_room(before.channel.id)
                try:
                    await before.channel.delete(reason="Приватная комната опустела")
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass

    @app_commands.command(name="privates-settings", description="Настройка системы временных приватных комнат")
    @require_category("moderation")
    async def privates_settings_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = PrivatesSettingsView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(PrivatesCog(bot))
