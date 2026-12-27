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


async def _get_owned_room(interaction: discord.Interaction) -> tuple[discord.VoiceChannel | None, dict | None, str | None]:
    member = interaction.user
    if not isinstance(member, discord.Member) or not member.voice or not member.voice.channel:
        return None, None, "Вы должны находиться в своей приватной голосовой комнате."
    vc = member.voice.channel
    rec = await get_private_room(vc.id)
    if not rec:
        return None, None, "Этот голосовой канал не является временной приватной комнатой."
    if int(rec["owner_id"]) != member.id:
        return None, None, f"Управлять комнатой может только её владелец (<@{rec['owner_id']}>)."
    return vc, rec, None


class PrivateRenameModal(discord.ui.Modal, title="Переименовать приватную комнату"):
    name_in = discord.ui.TextInput(label="Новое название комнаты", max_length=64, required=True)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        vc, _, err = await _get_owned_room(interaction)
        if err:
            return await send_error_card(interaction, "Нет доступа", err)
        try:
            await vc.edit(name=self.name_in.value.strip()[:64], reason=f"Приватка переименована {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка", "Не удалось переименовать комнату (возможен лимит запросов Discord).")
        await interaction.followup.send(
            view=noris_card("Приватная комната", f"Название изменено на **{vc.name}**.", interaction.user),
            ephemeral=True,
        )


class PrivateLimitModal(discord.ui.Modal, title="Лимит участников комнаты"):
    limit_in = discord.ui.TextInput(label="Лимит (0 = без лимита, макс. 99)", placeholder="5", max_length=3, required=True)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        vc, _, err = await _get_owned_room(interaction)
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
            view=noris_card("Приватная комната", f"Установлен лимит: `{lim or '∞'}`.", interaction.user),
            ephemeral=True,
        )


class PrivateUserPickView(NorisLayout):
    def __init__(self, vc: discord.VoiceChannel, mode: str, caller: discord.Member):
        super().__init__(timeout=60)
        self.vc = vc
        self.mode = mode  # 'kick' | 'permit' | 'transfer'
        self.caller = caller
        ph_map = {
            "kick": "Выберите участника для кика из комнаты...",
            "permit": "Выдать / забрать доступ пользователю...",
            "transfer": "Передать права владельца комнаты...",
        }
        sel = discord.ui.UserSelect(placeholder=ph_map[mode], min_values=1, max_values=1)
        sel.callback = self.on_pick
        row = discord.ui.ActionRow(sel)
        self.add_item(self.build_container("Управление приватной комнатой", ph_map[mode], caller, row))

    async def on_pick(self, interaction: discord.Interaction):
        if interaction.user.id != self.caller.id:
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        target = interaction.guild.get_member(int(interaction.data["values"][0]))
        if not target or target.bot or target.id == self.caller.id:
            return await send_error_card(interaction, "Ошибка", "Выберите другого участника сервера.")

        if self.mode == "kick":
            try:
                await self.vc.set_permissions(target, connect=False)
                if target.voice and target.voice.channel and target.voice.channel.id == self.vc.id:
                    await target.move_to(None, reason=f"Кикнут из приватки {self.caller}")
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка", "Не удалось кикнуть участника.")
            msg = f"{target.mention} кикнут из комнаты и заблокирован на вход."
        elif self.mode == "permit":
            cur = self.vc.overwrites_for(target)
            allow_now = cur.connect is not True
            try:
                await self.vc.set_permissions(target, connect=allow_now, view_channel=True, speak=allow_now)
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка", "Не удалось обновить доступ.")
            msg = f"Доступ для {target.mention} {'выдан' if allow_now else 'отозван'}."
        else:
            await update_private_room(self.vc.id, owner_id=target.id)
            try:
                await self.vc.set_permissions(target, connect=True, speak=True, view_channel=True, manage_channels=True)
            except (discord.Forbidden, discord.HTTPException):
                pass
            msg = f"Права владельца комнаты переданы {target.mention}."

        await interaction.edit_original_response(view=noris_card("Приватная комната", msg, interaction.user))


class PrivateControlButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_prv:(?P<act>rename|limit|lock|hide|kick|permit|transfer|claim)",
):
    META = {
        "rename": ("Имя", "✏️", discord.ButtonStyle.secondary),
        "limit": ("Лимит", "👥", discord.ButtonStyle.secondary),
        "lock": ("Закрыть/Открыть", "🔒", discord.ButtonStyle.secondary),
        "hide": ("Скрыть/Показать", "👁", discord.ButtonStyle.secondary),
        "kick": ("Кикнуть", "👢", discord.ButtonStyle.danger),
        "permit": ("Доступ", "✅", discord.ButtonStyle.secondary),
        "transfer": ("Передать", "👑", discord.ButtonStyle.secondary),
        "claim": ("Забрать себе", "🖐", discord.ButtonStyle.primary),
    }

    def __init__(self, act: str):
        self.act = act
        lbl, emoji, style = self.META[act]
        super().__init__(discord.ui.Button(label=lbl, emoji=emoji, style=style, custom_id=f"noris_prv:{act}"))

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(match["act"])

    async def callback(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return

        if self.act == "claim":
            if not await safe_defer(interaction, ephemeral=True):
                return
            if not interaction.user.voice or not interaction.user.voice.channel:
                return await send_error_card(interaction, "Ошибка", "Зайдите в приватную комнату, чтобы забрать права владельца.")
            vc = interaction.user.voice.channel
            rec = await get_private_room(vc.id)
            if not rec:
                return await send_error_card(interaction, "Ошибка", "Это не приватная комната.")
            old_owner = interaction.guild.get_member(int(rec["owner_id"]))
            if old_owner and old_owner in vc.members:
                return await send_error_card(interaction, "Владелец на месте", f"Владелец комнаты {old_owner.mention} сейчас находится внутри.")
            await update_private_room(vc.id, owner_id=interaction.user.id)
            await interaction.followup.send(
                view=noris_card("Приватная комната", f"Вы стали новым владельцем комнаты {vc.mention}.", interaction.user),
                ephemeral=True,
            )
            return

        if self.act == "rename":
            return await interaction.response.send_modal(PrivateRenameModal())
        if self.act == "limit":
            return await interaction.response.send_modal(PrivateLimitModal())

        if not await safe_defer(interaction, ephemeral=True):
            return
        vc, rec, err = await _get_owned_room(interaction)
        if err:
            return await send_error_card(interaction, "Нет доступа", err)

        if self.act == "lock":
            new_locked = 0 if rec["is_locked"] else 1
            try:
                await vc.set_permissions(interaction.guild.default_role, connect=(not bool(new_locked)))
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка", "Не удалось изменить права комнаты.")
            await update_private_room(vc.id, is_locked=new_locked)
            txt = "🔒 Комната закрыта от новых входов." if new_locked else "🔓 Комната открыта для всех."
            return await interaction.followup.send(view=noris_card("Приватная комната", txt, interaction.user), ephemeral=True)

        if self.act == "hide":
            new_hidden = 0 if rec["is_hidden"] else 1
            try:
                await vc.set_permissions(interaction.guild.default_role, view_channel=(not bool(new_hidden)))
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка", "Не удалось изменить видимость комнаты.")
            await update_private_room(vc.id, is_hidden=new_hidden)
            txt = "🙈 Комната скрыта от остальных участников." if new_hidden else "👁 Комната снова видима."
            return await interaction.followup.send(view=noris_card("Приватная комната", txt, interaction.user), ephemeral=True)

        if self.act in ("kick", "permit", "transfer"):
            view = PrivateUserPickView(vc, self.act, interaction.user)
            return await interaction.followup.send(view=view, ephemeral=True)


def build_private_control_panel(guild: discord.Guild) -> discord.ui.LayoutView:
    body = (
        f"### 🎙 Управление приватными комнатами • {guild.name}\n"
        "Зайдите в канал создания приваток, чтобы автоматически получить собственную голосовую комнату.\n\n"
        "• ✏️ **Имя** — переименовать комнату\n"
        "• 👥 **Лимит** — задать лимит участников\n"
        "• 🔒 **Закрыть/Открыть** — ограничить вход\n"
        "• 👁 **Скрыть/Показать** — скрыть канал из списка\n"
        "• 👢 **Кикнуть** / ✅ **Доступ** / 👑 **Передать** / 🖐 **Забрать себе**"
    )
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(
        discord.ui.Container(
            discord.ui.TextDisplay(body),
            discord.ui.Separator(),
            discord.ui.ActionRow(
                PrivateControlButton("rename"),
                PrivateControlButton("limit"),
                PrivateControlButton("lock"),
                PrivateControlButton("hide"),
            ),
            discord.ui.ActionRow(
                PrivateControlButton("kick"),
                PrivateControlButton("permit"),
                PrivateControlButton("transfer"),
                PrivateControlButton("claim"),
            ),
            accent_color=None,
        )
    )
    return view


# ==============================================================================
# /privates-settings Panel
# ==============================================================================

class PrivateTriggerSelectRow(discord.ui.ActionRow["PrivatesSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.voice], placeholder="Голосовой канал-триггер (Join-to-Create)...")
    async def on_trigger(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        vc = interaction.guild.get_channel(select.values[0].id)
        cat_id = vc.category_id if vc else None
        updates = {"trigger_channel_id": select.values[0].id}
        if cat_id:
            updates["category_id"] = cat_id
        await update_private_config(interaction.guild.id, **updates)
        await self.view.refresh(interaction)


class PrivateCatSelectRow(discord.ui.ActionRow["PrivatesSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.category], placeholder="Категория создания приватных комнат...")
    async def on_cat(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_private_config(interaction.guild.id, category_id=select.values[0].id)
        await self.view.refresh(interaction)


class PrivateButtonsRow(discord.ui.ActionRow["PrivatesSettingsView"]):
    def __init__(self, enabled: bool):
        super().__init__()
        b_auto = discord.ui.Button(label="Автосоздать категорию и канал", style=discord.ButtonStyle.primary)
        b_auto.callback = self.on_auto
        b_panel = discord.ui.Button(label="Опубликовать панель сюда", style=discord.ButtonStyle.success)
        b_panel.callback = self.on_panel
        b_tog = discord.ui.Button(
            label="Выключить" if enabled else "Включить",
            style=discord.ButtonStyle.danger if enabled else discord.ButtonStyle.secondary,
        )
        b_tog.callback = self.on_toggle
        for b in (b_auto, b_panel, b_tog):
            self.add_item(b)

    async def on_auto(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        try:
            cat = await guild.create_category("🎙 Приватные комнаты", reason="Privates Setup")
            txt = await guild.create_text_channel("управление-приваткой", category=cat, reason="Privates Setup")
            vc = await guild.create_voice_channel("➕ Создать комнату", category=cat, reason="Privates Setup")
            await txt.send(view=build_private_control_panel(guild))
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось создать каналы приваток.")

        await update_private_config(
            guild.id,
            category_id=cat.id,
            trigger_channel_id=vc.id,
            control_channel_id=txt.id,
            enabled=1,
        )
        self.view.notice = f"Созданы {cat.mention}, {vc.mention} и панель в {txt.mention}."
        await self.view.refresh(interaction)

    async def on_panel(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        if not isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            return await send_error_card(interaction, "Ошибка", "Нельзя опубликовать панель в этом канале.")
        try:
            await interaction.channel.send(view=build_private_control_panel(interaction.guild))
            await update_private_config(interaction.guild.id, control_channel_id=interaction.channel.id)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось отправить панель управления.")
        self.view.notice = f"Панель управления приватками опубликована в {interaction.channel.mention}."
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
        ctrl = f"<#{cfg['control_channel_id']}>" if cfg.get("control_channel_id") else "`Не задан`"
        st = "🟢 Включено" if cfg["enabled"] else "🔴 Выключено"

        body = (
            f"{prefix}• **Статус:** {st}\n"
            f"• **Канал-триггер (Join-to-Create):** {trig}\n"
            f"• **Категория комнат:** {cat}\n"
            f"• **Канал панели управления:** {ctrl}"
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

        # 1. Создание приватки при входе в триггер-канал
        if cfg["enabled"] and cfg.get("trigger_channel_id") and after.channel and after.channel.id == int(cfg["trigger_channel_id"]):
            cat = guild.get_channel(int(cfg["category_id"])) if cfg.get("category_id") else after.channel.category
            name = (cfg.get("default_name") or "Комната {user}").replace("{user}", member.display_name)[:64]
            overwrites = {
                guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True, move_members=True),
                member: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, manage_channels=True, move_members=True),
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
            except (discord.Forbidden, discord.HTTPException):
                pass

        # 2. Удаление пустой приватки при выходе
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
