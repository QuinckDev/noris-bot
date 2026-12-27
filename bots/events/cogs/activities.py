import re
import time
import traceback
from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands, tasks
from core.permissions import is_user_quarantined, require_category
from core.staff_engine.db import increment_extra_stat
from core.style import (
    NorisLayout,
    clean_inline,
    noris_card,
    resolve_sendable_channel,
    safe_defer,
    safe_send_dm,
    send_error_card,
    send_log_card,
    spawn_background,
)
from core.time_utils import format_duration, parse_duration
from bots.events.db import (
    create_activity_ban,
    create_activity_session,
    get_active_activity_ban,
    get_activity_config,
    get_activity_session,
    get_host_active_session,
    get_latest_active_session,
    get_mafia_priorities,
    get_session_participants,
    pop_expired_activity_bans,
    remove_activity_ban,
    toggle_mafia_priority,
    toggle_session_participant,
    update_activity_config,
    update_activity_session,
    update_mafia_penalty,
)
from bots.events.utils import is_branch_host, is_branch_manager, member_has_mafia_priority

KIND_META = {
    "closes": {
        "ru": "Клозы",
        "single_ru": "Клоз",
        "emoji": "🎮",
        "branch": "closemod",
        "host_stat": "closes_hosted",
        "ban_stat": "close_bans",
        "default_slots": 10,
        "perm": "closes",
    },
    "events": {
        "ru": "Ивенты",
        "single_ru": "Ивент",
        "emoji": "🎉",
        "branch": "eventsmod",
        "host_stat": "events_hosted",
        "ban_stat": "event_bans",
        "default_slots": 16,
        "perm": "events",
    },
    "mafia": {
        "ru": "Мафия",
        "single_ru": "Стол Мафии",
        "emoji": "🕵️",
        "branch": "mafiamod",
        "host_stat": "mafia_hosted",
        "ban_stat": "mafia_bans",
        "default_slots": 10,
        "perm": "mafia",
    },
}


def build_session_card(session: dict, participants: list[dict]) -> discord.ui.LayoutView:
    meta = KIND_META[session["kind"]]
    sid = int(session["id"])
    status = session["status"]
    max_slots = int(session["max_slots"])
    vc_id = session.get("voice_channel_id")

    if status == "open":
        st_line = "🟢 **Идёт набор участников**"
    elif status == "live":
        st_line = "🔴 **Игра запущена (LIVE)**"
    elif status == "ended":
        st_line = "🏁 **Завершено**"
    else:
        st_line = "🚫 **Отменено**"

    p_list = []
    for idx, p in enumerate(participants, start=1):
        star = "⭐ " if p.get("is_priority") else ""
        p_list.append(f"`{idx}.` {star}<@{p['user_id']}>")
    players_block = "\n".join(p_list[:25]) if p_list else "*Пока никто не записался*"

    game_line = f"\n• **Дисциплина / режим:** `{clean_inline(session['game_name'])}`" if session.get("game_name") else ""
    vc_line = f"\n• **Голосовой канал:** <#{vc_id}>" if vc_id else ""
    desc_block = f"{session['description']}\n\n" if session.get("description") else ""

    body = (
        f"### {meta['emoji']} {meta['single_ru']} #{sid} • {clean_inline(session['title'])}\n"
        f"{desc_block}"
        f"• **Статус:** {st_line}{game_line}{vc_line}\n"
        f"• **Ведущий:** <@{session['host_id']}>\n"
        f"• **Участники ({len(participants)}/{max_slots}):**\n{players_block}"
    )

    items: list[discord.ui.Item] = [discord.ui.TextDisplay(body)]
    if status in ("open", "live"):
        items.append(discord.ui.Separator())
        btns = [ActivitySessionButton("join", sid, label=f"Записаться ({len(participants)}/{max_slots})")]
        if status == "open":
            btns.append(ActivitySessionButton("start", sid, label="Начать"))
        btns.append(ActivitySessionButton("end", sid, label="Завершить"))
        btns.append(ActivitySessionButton("cancel", sid, label="Отменить"))
        items.append(discord.ui.ActionRow(*btns))

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


async def _refresh_session_message(guild: discord.Guild, session: dict):
    ch = await resolve_sendable_channel(guild, int(session["announce_channel_id"]))
    if not ch or not session.get("message_id"):
        return
    parts = await get_session_participants(int(session["id"]))
    try:
        msg = await ch.fetch_message(int(session["message_id"]))
        await msg.edit(view=build_session_card(session, parts))
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass


class ActivitySessionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_ev:(?P<act>join|start|end|cancel):(?P<sid>\d+)",
):
    STYLES = {
        "join": discord.ButtonStyle.primary,
        "start": discord.ButtonStyle.success,
        "end": discord.ButtonStyle.secondary,
        "cancel": discord.ButtonStyle.danger,
    }

    def __init__(self, act: str, sid: int, label: str | None = None):
        self.act = act
        self.sid = sid
        default_lbl = {"join": "Записаться", "start": "Начать", "end": "Завершить", "cancel": "Отменить"}[act]
        super().__init__(
            discord.ui.Button(
                label=(label or default_lbl)[:80],
                style=self.STYLES[act],
                custom_id=f"noris_ev:{act}:{sid}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(match["act"], int(match["sid"]), label=item.label)

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")

        sess = await get_activity_session(self.sid)
        if not sess or sess["status"] in ("ended", "cancelled"):
            return await send_error_card(interaction, "Закрыто", "Эта игровая сессия уже завершена.")

        kind = sess["kind"]
        meta = KIND_META[kind]
        cfg = await get_activity_config(guild.id, kind)

        if self.act == "join":
            ban = await get_active_activity_ban(guild.id, kind, interaction.user.id)
            ban_rid = cfg.get("ban_role_id")
            if ban or (ban_rid and any(r.id == int(ban_rid) for r in interaction.user.roles)):
                return await send_error_card(interaction, "Доступ запрещён", f"У вас активен бан в направлении **{meta['ru']}**.")

            is_prio = (kind == "mafia") and await member_has_mafia_priority(interaction.user)
            res, cnt = await toggle_session_participant(
                self.sid,
                interaction.user.id,
                max_slots=int(sess["max_slots"]),
                is_priority=is_prio,
            )
            if res == "full":
                return await send_error_card(interaction, "Нет свободных мест", f"Набор заполнен (`{cnt}/{sess['max_slots']}`).")

            if sess.get("voice_channel_id"):
                vc = guild.get_channel(int(sess["voice_channel_id"]))
                if isinstance(vc, discord.VoiceChannel):
                    try:
                        if res == "joined":
                            await vc.set_permissions(interaction.user, connect=True, speak=True, view_channel=True)
                        else:
                            await vc.set_permissions(interaction.user, overwrite=None)
                    except (discord.Forbidden, discord.HTTPException):
                        pass

            await _refresh_session_message(guild, sess)
            txt = (
                f"Вы записались на **{sess['title']}**!" + (" (⭐ приоритетный слот)" if is_prio else "")
                if res == "joined"
                else f"Вы вышли из списка участников **{sess['title']}**."
            )
            return await interaction.followup.send(view=noris_card(f"{meta['single_ru']} #{self.sid}", txt, interaction.user), ephemeral=True)

        # Host / Manager actions: start, end, cancel
        if interaction.user.id != int(sess["host_id"]) and not await is_branch_manager(interaction.user, kind):
            return await send_error_card(interaction, "Нет доступа", "Управлять игрой могут только ведущий или кураторы направления.")

        if self.act == "start":
            updated = await update_activity_session(self.sid, status="live")
            await _refresh_session_message(guild, updated)
            parts = await get_session_participants(self.sid)
            ch = await resolve_sendable_channel(guild, int(updated["announce_channel_id"]))
            if ch:
                mentions = " ".join(f"<@{p['user_id']}>" for p in parts[:35])
                vc_txt = f" Заходите в <#{updated['voice_channel_id']}>!" if updated.get("voice_channel_id") else ""
                try:
                    await ch.send(
                        content=mentions or None,
                        view=noris_card(f"{meta['emoji']} {meta['single_ru']} #{self.sid} начался!", f"**{updated['title']}** стартовал!{vc_txt}"),
                    )
                except (discord.Forbidden, discord.HTTPException):
                    pass
            return await interaction.followup.send(
                view=noris_card("Игра запущена", f"{meta['single_ru']} `#{self.sid}` переведён в статус **LIVE**.", interaction.user),
                ephemeral=True,
            )

        is_cancel = self.act == "cancel"
        new_st = "cancelled" if is_cancel else "ended"
        updated = await update_activity_session(self.sid, status=new_st, ended_at=int(time.time()))
        await _refresh_session_message(guild, updated)

        if updated.get("voice_channel_id"):
            vc = guild.get_channel(int(updated["voice_channel_id"]))
            if vc:
                try:
                    await vc.delete(reason=f"{meta['single_ru']} #{self.sid} {new_st}")
                except (discord.Forbidden, discord.HTTPException):
                    pass

        pts = int(cfg.get("reward_points") or 10)
        if not is_cancel:
            await increment_extra_stat(guild.id, int(updated["host_id"]), meta["branch"], meta["host_stat"], 1, points_bonus=pts)

        parts = await get_session_participants(self.sid)
        spawn_background(
            send_log_card(
                guild,
                cfg.get("log_channel_id"),
                f"{meta['ru']} • {meta['single_ru']} #{self.sid} {'отменён' if is_cancel else 'завершён'}",
                f"• **Название:** {updated['title']}\n• **Ведущий:** <@{updated['host_id']}>\n• **Закрыл:** {interaction.user.mention}\n• **Участников:** `{len(parts)}`",
                interaction.user,
            ),
            label="activity_end_log",
        )
        msg = f"{meta['single_ru']} `#{self.sid}` отменён." if is_cancel else f"{meta['single_ru']} `#{self.sid}` завершён! Ведущему начислено `+{pts}` баллов."
        await interaction.followup.send(view=noris_card("Готово", msg, interaction.user), ephemeral=True)


# ==============================================================================
# Create Session Modal
# ==============================================================================

class CreateSessionModal(discord.ui.Modal):
    def __init__(self, kind: str, target_ch: discord.abc.GuildChannel, default_slots: int, default_game: str = ""):
        meta = KIND_META[kind]
        super().__init__(title=f"Создать: {meta['single_ru']}"[:45])
        self.kind = kind
        self.target_ch = target_ch
        self.title_in = discord.ui.TextInput(label="Название", placeholder=f"Например: {meta['single_ru']} #1", max_length=80)
        self.game_in = discord.ui.TextInput(
            label="Игра / режим",
            default=default_game or ("Классическая Мафия" if kind == "mafia" else "Valorant 5x5" if kind == "closes" else "Бункер"),
            max_length=60,
        )
        self.slots_in = discord.ui.TextInput(label="Количество слотов (2–50)", default=str(default_slots), max_length=3)
        self.desc_in = discord.ui.TextInput(
            label="Правила и описание",
            style=discord.TextStyle.paragraph,
            placeholder="Укажите правила, требования или награды...",
            required=False,
            max_length=600,
        )
        for it in (self.title_in, self.game_in, self.slots_in, self.desc_in):
            self.add_item(it)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        guild = interaction.guild
        meta = KIND_META[self.kind]
        try:
            slots = max(2, min(50, int(self.slots_in.value.strip())))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Количество слотов должно быть числом от 2 до 50.")

        cfg = await get_activity_config(guild.id, self.kind)
        vc_id = None
        cat = guild.get_channel(int(cfg["category_id"])) if cfg.get("category_id") else None
        overwrites = {
            guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True, move_members=True, mute_members=True),
            interaction.user: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, mute_members=True, move_members=True),
        }
        if cfg.get("ban_role_id"):
            br = guild.get_role(int(cfg["ban_role_id"]))
            if br:
                overwrites[br] = discord.PermissionOverwrite(connect=False)
        try:
            vc = await guild.create_voice_channel(
                name=f"{meta['emoji']} {self.title_in.value.strip()[:55]}",
                category=cat if isinstance(cat, discord.CategoryChannel) else None,
                user_limit=slots + 2,
                overwrites=overwrites,
                reason=f"{meta['single_ru']} создан {interaction.user}",
            )
            vc_id = vc.id
        except (discord.Forbidden, discord.HTTPException):
            pass

        sess = await create_activity_session(
            guild.id,
            self.kind,
            interaction.user.id,
            title=self.title_in.value,
            game_name=self.game_in.value,
            description=self.desc_in.value or "",
            max_slots=slots,
            voice_channel_id=vc_id,
            announce_channel_id=self.target_ch.id,
        )

        ping_rid = cfg.get("ping_role_id")
        ping_txt = f"<@&{ping_rid}>" if ping_rid else None
        try:
            msg = await self.target_ch.send(
                content=ping_txt,
                view=build_session_card(sess, []),
                allowed_mentions=discord.AllowedMentions(roles=True),
            )
            await update_activity_session(sess["id"], message_id=msg.id)
        except (discord.Forbidden, discord.HTTPException):
            await update_activity_session(sess["id"], status="cancelled")
            return await send_error_card(interaction, "Ошибка прав", f"Не удалось отправить анонс в {self.target_ch.mention}.")

        await interaction.followup.send(
            view=noris_card(
                f"{meta['single_ru']} #{sess['id']} создан!",
                f"Анонс опубликован в {self.target_ch.mention}." + (f"\n• **Голосовой канал:** <#{vc_id}>" if vc_id else ""),
                interaction.user,
            ),
            ephemeral=True,
        )


# ==============================================================================
# Unified Settings Panel for /closes-settings, /events-settings, /mafia-settings
# ==============================================================================

class ActivityNumericModal(discord.ui.Modal, title="Слоты и награда ведущему"):
    def __init__(self, panel: "ActivitySettingsView", cfg: dict):
        super().__init__()
        self.panel = panel
        self.f_slots = discord.ui.TextInput(label="Слотов по умолчанию (2–50)", default=str(cfg["default_slots"]), max_length=3)
        self.f_pts = discord.ui.TextInput(label="Баллов ведущему за проведение", default=str(cfg["reward_points"]), max_length=5)
        self.add_item(self.f_slots)
        self.add_item(self.f_pts)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        try:
            slots = max(2, min(50, int(self.f_slots.value.strip())))
            pts = max(0, int(self.f_pts.value.strip()))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Укажите целые числа.")
        await update_activity_config(interaction.guild.id, self.panel.kind, default_slots=slots, reward_points=pts)
        await self.panel.refresh(interaction)


class ActAnnounceChRow(discord.ui.ActionRow["ActivitySettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Канал анонсов игр...")
    async def on_ch(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_activity_config(interaction.guild.id, self.view.kind, announce_channel_id=select.values[0].id)
        await self.view.refresh(interaction)


class ActCatRow(discord.ui.ActionRow["ActivitySettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.category], placeholder="Категория голосовых каналов...")
    async def on_cat(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_activity_config(interaction.guild.id, self.view.kind, category_id=select.values[0].id)
        await self.view.refresh(interaction)


class ActLogChRow(discord.ui.ActionRow["ActivitySettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Канал логов и банов...")
    async def on_log(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_activity_config(interaction.guild.id, self.view.kind, log_channel_id=select.values[0].id)
        await self.view.refresh(interaction)


class ActRoleSlotPickRow(discord.ui.ActionRow["ActivitySettingsView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Назначить роль (переключатель: Пинг / Бан)...", min_values=1, max_values=1)
    async def on_role(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        role = select.values[0]
        if role.is_default() or role.managed:
            return await send_error_card(interaction, "Ошибка", "Нельзя выбрать `@everyone` или интеграционную роль.")
        await update_activity_config(interaction.guild.id, self.view.kind, **{self.view.role_slot: role.id})
        await self.view.refresh(interaction)


class ActSettingsBtnsRow(discord.ui.ActionRow["ActivitySettingsView"]):
    def __init__(self, role_slot: str):
        super().__init__()
        b_sw = discord.ui.Button(
            label="Режим роли: Пинг" if role_slot == "ping_role_id" else "Режим роли: Бан",
            style=discord.ButtonStyle.secondary,
        )
        b_sw.callback = self.on_switch
        b_num = discord.ui.Button(label="Слоты и награда", style=discord.ButtonStyle.primary)
        b_num.callback = self.on_num
        b_for = discord.ui.Button(label="Автосоздать форум логов", style=discord.ButtonStyle.success)
        b_for.callback = self.on_auto_forum
        self.add_item(b_sw)
        self.add_item(b_num)
        self.add_item(b_for)

    async def on_switch(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.role_slot = "ban_role_id" if self.view.role_slot == "ping_role_id" else "ping_role_id"
        await self.view.refresh(interaction)

    async def on_num(self, interaction: discord.Interaction):
        cfg = await get_activity_config(interaction.guild.id, self.view.kind)
        await interaction.response.send_modal(ActivityNumericModal(self.view, cfg))

    async def on_auto_forum(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        meta = KIND_META[self.view.kind]
        if "COMMUNITY" not in guild.features:
            return await send_error_card(interaction, "Требуется Сообщество", "Включите режим Сообщества в настройках сервера Discord.")
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, send_messages_in_threads=True,
                create_public_threads=True, manage_threads=True,
            ),
        }
        try:
            forum = await guild.create_forum(name=f"логи-{self.view.kind}", overwrites=overwrites, topic=f"Форум логов направления {meta['ru']} • Noris")
            created = await forum.create_thread(name=f"Логи и баны ({meta['ru']})", content=f"Основная ветка логов игр, банов и штрафов направления {meta['ru']}.")
            await update_activity_config(guild.id, self.view.kind, log_channel_id=created.thread.id)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось создать форум-канал («Управление каналами»).")
        await self.view.refresh(interaction)


class ActivitySettingsView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, kind: str):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.kind = kind
        self.role_slot = "ping_role_id"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        return True

    async def build(self):
        self.clear_items()
        meta = KIND_META[self.kind]
        cfg = await get_activity_config(self.guild.id, self.kind)

        def _ch(k):
            return f"<#{cfg[k]}>" if cfg.get(k) else "`Не задан`"

        def _rl(k):
            return f"<@&{cfg[k]}>" if cfg.get(k) else "`Не задана`"

        editing = "Роль-пинг" if self.role_slot == "ping_role_id" else "Роль бана"
        body = (
            f"• **Канал анонсов:** {_ch('announce_channel_id')}\n"
            f"• **Категория войсов:** {_ch('category_id')}\n"
            f"• **Канал логов:** {_ch('log_channel_id')}\n"
            f"• **Роль-пинг:** {_rl('ping_role_id')} • **Роль бана:** {_rl('ban_role_id')}\n"
            f"• **Слотов по умолч.:** `{cfg['default_slots']}` • **Награда ведущему:** `{cfg['reward_points']}` баллов\n\n"
            f"-# Выбор роли ниже редактирует: **{editing}**"
        )
        self.add_item(
            self.build_container(
                f"{meta['ru']} • Настройки направления",
                body,
                self.caller,
                ActAnnounceChRow(),
                ActCatRow(),
                ActLogChRow(),
                ActRoleSlotPickRow(),
                ActSettingsBtnsRow(self.role_slot),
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


# ==============================================================================
# /mafia-priority Panel
# ==============================================================================

class MafiaPriorityUsersRow(discord.ui.ActionRow["MafiaPriorityView"]):
    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Добавить / убрать пользователя в приоритет...", min_values=1, max_values=5)
    async def on_users(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        if not await safe_defer(interaction):
            return
        for u in select.values:
            await toggle_mafia_priority(interaction.guild.id, u.id, "user", interaction.user.id)
        await self.view.refresh(interaction)


class MafiaPriorityRolesRow(discord.ui.ActionRow["MafiaPriorityView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Добавить / убрать роль в приоритет...", min_values=1, max_values=5)
    async def on_roles(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        for r in select.values:
            if not r.is_default():
                await toggle_mafia_priority(interaction.guild.id, r.id, "role", interaction.user.id)
        await self.view.refresh(interaction)


class MafiaPriorityView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        return True

    async def build(self):
        self.clear_items()
        users, roles = await get_mafia_priorities(self.guild.id)
        u_txt = ", ".join(f"<@{u}>" for u in users) or "пусто"
        r_txt = ", ".join(f"<@&{r}>" for r in roles) or "пусто"
        body = (
            f"**Приоритетные игроки:** {u_txt}\n"
            f"**Приоритетные роли:** {r_txt}\n\n"
            "-# Игроки с приоритетом отображаются со значком ⭐ вверху списка и могут записаться на стол Мафии даже при заполненных стандартных слотах."
        )
        self.add_item(
            self.build_container(
                "Mafia • Приоритет входа на столы",
                body,
                self.caller,
                MafiaPriorityUsersRow(),
                MafiaPriorityRolesRow(),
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


# ==============================================================================
# Activities Cog
# ==============================================================================

class ActivitiesCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._ctx_menus = [
            app_commands.ContextMenu(name="Выдать ППК", callback=self.ctx_mafia_ppk),
            app_commands.ContextMenu(name="Выдать пред", callback=self.ctx_mafia_warn),
            app_commands.ContextMenu(name="Выдать фол", callback=self.ctx_mafia_foul),
            app_commands.ContextMenu(name="Добавить/Убрать участника", callback=self.ctx_toggle_participant),
            app_commands.ContextMenu(name="Поднять игрока", callback=self.ctx_mafia_lift),
        ]
        for m in self._ctx_menus:
            self.bot.tree.add_command(m)
        self._ban_expiry_loop.start()

    def cog_unload(self):
        self._ban_expiry_loop.cancel()
        for m in self._ctx_menus:
            self.bot.tree.remove_command(m.name, type=m.type)

    @tasks.loop(seconds=30)
    async def _ban_expiry_loop(self):
        try:
            expired = await pop_expired_activity_bans()
            for b in expired:
                guild = self.bot.get_guild(int(b["guild_id"]))
                if not guild:
                    continue
                cfg = await get_activity_config(guild.id, b["kind"])
                ban_role = guild.get_role(cfg.get("ban_role_id")) if cfg.get("ban_role_id") else None
                member = guild.get_member(int(b["user_id"]))
                if member and ban_role and ban_role in member.roles and ban_role < guild.me.top_role:
                    try:
                        await member.remove_roles(ban_role, reason=f"Автоснятие бана ({b['kind']})")
                    except (discord.Forbidden, discord.HTTPException):
                        pass
        except Exception:
            traceback.print_exc()

    @_ban_expiry_loop.before_loop
    async def _before_ban_loop(self):
        await self.bot.wait_until_ready()

    async def _open_create_modal(self, interaction: discord.Interaction, kind: str, channel: Optional[discord.TextChannel]):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        meta = KIND_META[kind]
        if not await is_branch_host(interaction.user, kind):
            return await send_error_card(interaction, "Нет доступа", f"Создавать игры направления **{meta['ru']}** могут только ведущие ветки.")

        cfg = await get_activity_config(interaction.guild.id, kind)
        target_ch = channel
        if target_ch is None and cfg.get("announce_channel_id"):
            target_ch = interaction.guild.get_channel(int(cfg["announce_channel_id"]))
        if target_ch is None:
            target_ch = interaction.channel
        if not isinstance(target_ch, (discord.TextChannel, discord.Thread)):
            return await send_error_card(interaction, "Ошибка", "Не найден текстовый канал для анонса.")

        await interaction.response.send_modal(CreateSessionModal(kind, target_ch, int(cfg.get("default_slots") or meta["default_slots"])))

    async def _do_ban(
        self,
        interaction: discord.Interaction,
        kind: str,
        user: discord.Member,
        duration: str,
        reason: str,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        meta = KIND_META[kind]
        if not await is_branch_host(interaction.user, kind):
            return await send_error_card(interaction, "Нет доступа", f"Команда доступна только ведущим **{meta['ru']}**.")
        if user.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя выдать бан боту.")

        ok, secs = parse_duration(duration, allow_permanent=True)
        if not ok:
            return await send_error_card(interaction, "Неверный срок", "Укажите срок (`1d`, `7d`, `30d`) или `perm` / `0` для бессрочного бана.")

        cfg = await get_activity_config(interaction.guild.id, kind)
        ban_role = interaction.guild.get_role(cfg.get("ban_role_id")) if cfg.get("ban_role_id") else None
        if ban_role and ban_role < interaction.guild.me.top_role and ban_role not in user.roles:
            try:
                await user.add_roles(ban_role, reason=f"{meta['ru']} бан от {interaction.user}: {reason}")
            except (discord.Forbidden, discord.HTTPException):
                pass

        expires_at = (int(time.time()) + secs) if secs else None
        await create_activity_ban(interaction.guild.id, kind, user.id, interaction.user.id, reason, expires_at)
        await increment_extra_stat(interaction.guild.id, interaction.user.id, meta["branch"], meta["ban_stat"], 1, points_bonus=2)

        dur_txt = format_duration(secs)
        body = (
            f"• **Нарушитель:** {user.mention} (`{user.id}`)\n"
            f"• **Ведущий:** {interaction.user.mention}\n"
            f"• **Срок:** `{dur_txt}`\n"
            f"• **Причина:** {clean_inline(reason)}"
        )
        await interaction.followup.send(view=noris_card(f"{meta['ru']} • Выдан бан", body, user), ephemeral=True)
        spawn_background(send_log_card(interaction.guild, cfg.get("log_channel_id"), f"{meta['ru']} • Выдан бан", body, user), label="act_ban_log")
        spawn_background(
            safe_send_dm(user, f"{interaction.guild.name} • Бан ({meta['ru']})", f"Вам выдан бан в направлении **{meta['ru']}** на `{dur_txt}`.\n• **Причина:** {clean_inline(reason)}"),
            label="act_ban_dm",
        )

    async def _do_unban(self, interaction: discord.Interaction, kind: str, user: discord.Member, reason: str):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        meta = KIND_META[kind]
        if not await is_branch_host(interaction.user, kind):
            return await send_error_card(interaction, "Нет доступа", f"Команда доступна только ведущим **{meta['ru']}**.")

        cfg = await get_activity_config(interaction.guild.id, kind)
        ban_role = interaction.guild.get_role(cfg.get("ban_role_id")) if cfg.get("ban_role_id") else None
        if ban_role and ban_role in user.roles and ban_role < interaction.guild.me.top_role:
            try:
                await user.remove_roles(ban_role, reason=f"Снятие бана ({meta['ru']}) от {interaction.user}")
            except (discord.Forbidden, discord.HTTPException):
                pass
        await remove_activity_ban(interaction.guild.id, kind, user.id)

        body = f"• **Пользователь:** {user.mention} (`{user.id}`)\n• **Снял:** {interaction.user.mention}\n• **Причина:** {clean_inline(reason)}"
        await interaction.followup.send(view=noris_card(f"{meta['ru']} • Бан снят", body, user), ephemeral=True)
        spawn_background(send_log_card(interaction.guild, cfg.get("log_channel_id"), f"{meta['ru']} • Бан снят", body, user), label="act_unban_log")

    # ---- Closes commands ----
    @app_commands.command(name="close-create", description="Создать и анонсировать клоз")
    @app_commands.describe(channel="Канал анонса (пусто = канал из /closes-settings)")
    async def close_create_cmd(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        await self._open_create_modal(interaction, "closes", channel)

    @app_commands.command(name="close-ban", description="Выдать бан на участие в клозах")
    @app_commands.describe(user="Пользователь", duration="Срок (1d, 7d, 30d или perm)", reason="Причина бана")
    async def close_ban_cmd(self, interaction: discord.Interaction, user: discord.Member, duration: str, reason: str):
        await self._do_ban(interaction, "closes", user, duration, reason)

    @app_commands.command(name="close-unban", description="Снять бан на участие в клозах")
    @app_commands.describe(user="Пользователь", reason="Причина снятия")
    async def close_unban_cmd(self, interaction: discord.Interaction, user: discord.Member, reason: str = "Досрочное снятие"):
        await self._do_unban(interaction, "closes", user, reason)

    @app_commands.command(name="closes-settings", description="Настройки каналов, ролей и наград ветки Клозов")
    @require_category("closes")
    async def closes_settings_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = ActivitySettingsView(interaction.guild, interaction.user, "closes")
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    # ---- Events commands ----
    @app_commands.command(name="event-create", description="Создать и анонсировать ивент")
    @app_commands.describe(channel="Канал анонса (пусто = канал из /events-settings)")
    async def event_create_cmd(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        await self._open_create_modal(interaction, "events", channel)

    @app_commands.command(name="event-ban", description="Выдать бан на участие в ивентах")
    @app_commands.describe(user="Пользователь", duration="Срок (1d, 7d, 30d или perm)", reason="Причина бана")
    async def event_ban_cmd(self, interaction: discord.Interaction, user: discord.Member, duration: str, reason: str):
        await self._do_ban(interaction, "events", user, duration, reason)

    @app_commands.command(name="event-unban", description="Снять бан на участие в ивентах")
    @app_commands.describe(user="Пользователь", reason="Причина снятия")
    async def event_unban_cmd(self, interaction: discord.Interaction, user: discord.Member, reason: str = "Досрочное снятие"):
        await self._do_unban(interaction, "events", user, reason)

    @app_commands.command(name="events-settings", description="Настройки каналов, ролей и наград ветки Ивентов")
    @require_category("events")
    async def events_settings_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = ActivitySettingsView(interaction.guild, interaction.user, "events")
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    # ---- Mafia commands ----
    @app_commands.command(name="mafia-create", description="Создать стол игры в Мафию")
    @app_commands.describe(channel="Канал анонса (пусто = канал из /mafia-settings)")
    async def mafia_create_cmd(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        await self._open_create_modal(interaction, "mafia", channel)

    @app_commands.command(name="mafia-ban", description="Выдать бан на участие в Мафии")
    @app_commands.describe(user="Пользователь", duration="Срок (1d, 7d, 30d или perm)", reason="Причина бана")
    async def mafia_ban_cmd(self, interaction: discord.Interaction, user: discord.Member, duration: str, reason: str):
        await self._do_ban(interaction, "mafia", user, duration, reason)

    @app_commands.command(name="mafia-unban", description="Снять бан на участие в Мафии")
    @app_commands.describe(user="Пользователь", reason="Причина снятия")
    async def mafia_unban_cmd(self, interaction: discord.Interaction, user: discord.Member, reason: str = "Досрочное снятие"):
        await self._do_unban(interaction, "mafia", user, reason)

    @app_commands.command(name="mafia-settings", description="Настройки каналов, ролей и наград ветки Мафии")
    @require_category("mafia")
    async def mafia_settings_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = ActivitySettingsView(interaction.guild, interaction.user, "mafia")
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="mafia-priority", description="Управление приоритетом входа на столы Мафии (пользователи и роли)")
    @require_category("mafia")
    async def mafia_priority_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = MafiaPriorityView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    # ---- 5 Mafia / Game Host Context Menus ----
    async def _resolve_mafia_table(self, interaction: discord.Interaction) -> dict | None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return None
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
            return None
        if not await is_branch_host(interaction.user, "mafia"):
            await send_error_card(interaction, "Нет доступа", "Доступно только ведущим **Мафии**.")
            return None
        sess = await get_host_active_session(interaction.guild.id, interaction.user.id, kind="mafia")
        if not sess:
            sess = await get_latest_active_session(interaction.guild.id, "mafia")
        if not sess:
            await send_error_card(interaction, "Нет активного стола", "Сначала создайте стол Мафии командой `/mafia-create`.")
            return None
        return sess

    async def ctx_mafia_ppk(self, interaction: discord.Interaction, member: discord.Member):
        if not await safe_defer(interaction, ephemeral=True):
            return
        sess = await self._resolve_mafia_table(interaction)
        if not sess:
            return
        pen = await update_mafia_penalty(int(sess["id"]), member.id, ppk_delta=1)
        if member.voice and member.voice.channel and sess.get("voice_channel_id") and member.voice.channel.id == int(sess["voice_channel_id"]):
            try:
                await member.edit(mute=True, reason=f"Mafia ППК от {interaction.user}")
            except (discord.Forbidden, discord.HTTPException):
                pass
        body = (
            f"Игроку {member.mention} выдано **ППК** (стол `#{sess['id']}`).\n"
            f"• **Счётчик стола:** ППК `{pen['ppk']}` • Фолы `{pen['fouls']}/4` • Преды `{pen['warns']}`"
        )
        await interaction.followup.send(view=noris_card("Mafia • Выдано ППК", body, member), ephemeral=True)
        cfg = await get_activity_config(interaction.guild.id, "mafia")
        spawn_background(send_log_card(interaction.guild, cfg.get("log_channel_id"), f"Mafia #{sess['id']} • ППК", body + f"\n• **Ведущий:** {interaction.user.mention}", member), label="mafia_ppk_log")

    async def ctx_mafia_warn(self, interaction: discord.Interaction, member: discord.Member):
        if not await safe_defer(interaction, ephemeral=True):
            return
        sess = await self._resolve_mafia_table(interaction)
        if not sess:
            return
        pen = await update_mafia_penalty(int(sess["id"]), member.id, warn_delta=1)
        body = (
            f"Игроку {member.mention} выдано **предупреждение** (стол `#{sess['id']}`).\n"
            f"• **Счётчик стола:** Преды `{pen['warns']}` • Фолы `{pen['fouls']}/4` • ППК `{pen['ppk']}`"
        )
        await interaction.followup.send(view=noris_card("Mafia • Предупреждение", body, member), ephemeral=True)
        cfg = await get_activity_config(interaction.guild.id, "mafia")
        spawn_background(send_log_card(interaction.guild, cfg.get("log_channel_id"), f"Mafia #{sess['id']} • Пред", body + f"\n• **Ведущий:** {interaction.user.mention}", member), label="mafia_warn_log")

    async def ctx_mafia_foul(self, interaction: discord.Interaction, member: discord.Member):
        if not await safe_defer(interaction, ephemeral=True):
            return
        sess = await self._resolve_mafia_table(interaction)
        if not sess:
            return
        pen = await update_mafia_penalty(int(sess["id"]), member.id, foul_delta=1)
        fouls = int(pen["fouls"])
        note = ""
        if fouls == 3:
            note = "\n⚠️ **3-й фол:** игрок лишён права речи на текущий круг (серверный мут при наличии в войсе)."
            if member.voice and member.voice.channel and sess.get("voice_channel_id") and member.voice.channel.id == int(sess["voice_channel_id"]):
                try:
                    await member.edit(mute=True, reason="Mafia: 3/4 фолов")
                except (discord.Forbidden, discord.HTTPException):
                    pass
        elif fouls >= 4:
            await update_mafia_penalty(int(sess["id"]), member.id, lifted=1)
            note = "\n🚫 **4-й фол (дисквалификация):** игрок автоматически поднят со стола!"
            if member.voice and member.voice.channel and sess.get("voice_channel_id") and member.voice.channel.id == int(sess["voice_channel_id"]):
                try:
                    await member.move_to(None, reason="Mafia: 4/4 фолов (удаление со стола)")
                except (discord.Forbidden, discord.HTTPException):
                    pass

        body = (
            f"Игроку {member.mention} выдан **фол** (`{fouls}/4`, стол `#{sess['id']}`).{note}\n"
            f"• **Статистика стола:** Фолы `{fouls}/4` • Преды `{pen['warns']}` • ППК `{pen['ppk']}`"
        )
        await interaction.followup.send(view=noris_card("Mafia • Выдан фол", body, member), ephemeral=True)
        cfg = await get_activity_config(interaction.guild.id, "mafia")
        spawn_background(send_log_card(interaction.guild, cfg.get("log_channel_id"), f"Mafia #{sess['id']} • Фол ({fouls}/4)", body + f"\n• **Ведущий:** {interaction.user.mention}", member), label="mafia_foul_log")

    async def ctx_toggle_participant(self, interaction: discord.Interaction, member: discord.Member):
        if not await safe_defer(interaction, ephemeral=True):
            return
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        sess = await get_host_active_session(interaction.guild.id, interaction.user.id)
        if not sess:
            for k in ("mafia", "closes", "events"):
                if await is_branch_host(interaction.user, k):
                    sess = await get_latest_active_session(interaction.guild.id, k)
                    if sess:
                        break
        if not sess:
            return await send_error_card(interaction, "Нет активной игры", "У вас нет активного клоза, ивента или стола Мафии.")

        res, cnt = await toggle_session_participant(
            int(sess["id"]),
            member.id,
            max_slots=int(sess["max_slots"]),
            force_bypass_limit=True,
        )
        if sess.get("voice_channel_id"):
            vc = interaction.guild.get_channel(int(sess["voice_channel_id"]))
            if isinstance(vc, discord.VoiceChannel):
                try:
                    if res == "joined":
                        await vc.set_permissions(member, connect=True, speak=True, view_channel=True)
                    else:
                        await vc.set_permissions(member, overwrite=None)
                except (discord.Forbidden, discord.HTTPException):
                    pass
        await _refresh_session_message(interaction.guild, sess)
        verb = "добавлен в список участников" if res == "joined" else "удалён из списка участников"
        await interaction.followup.send(
            view=noris_card(f"Участники • Сессия #{sess['id']}", f"{member.mention} {verb} (`{cnt}/{sess['max_slots']}`).", member),
            ephemeral=True,
        )

    async def ctx_mafia_lift(self, interaction: discord.Interaction, member: discord.Member):
        if not await safe_defer(interaction, ephemeral=True):
            return
        sess = await self._resolve_mafia_table(interaction)
        if not sess:
            return
        await update_mafia_penalty(int(sess["id"]), member.id, lifted=1)

        if sess.get("voice_channel_id"):
            vc = interaction.guild.get_channel(int(sess["voice_channel_id"]))
            if isinstance(vc, discord.VoiceChannel):
                try:
                    await vc.set_permissions(member, speak=False, connect=True, view_channel=True)
                    if member.voice and member.voice.channel and member.voice.channel.id == vc.id:
                        await member.move_to(None, reason=f"Mafia: поднят со стола ({interaction.user})")
                except (discord.Forbidden, discord.HTTPException):
                    pass

        body = f"Игрок {member.mention} **поднят со стола** (`#{sess['id']}`) ведущим {interaction.user.mention}."
        await interaction.followup.send(view=noris_card("Mafia • Игрок поднят со стола", body, member), ephemeral=True)
        cfg = await get_activity_config(interaction.guild.id, "mafia")
        spawn_background(send_log_card(interaction.guild, cfg.get("log_channel_id"), f"Mafia #{sess['id']} • Подъём игрока", body, member), label="mafia_lift_log")


async def setup(bot: commands.Bot):
    await bot.add_cog(ActivitiesCog(bot))
