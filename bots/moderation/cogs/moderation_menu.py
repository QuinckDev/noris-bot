import time
import traceback
from typing import Optional, Union
import discord
from discord import app_commands
from discord.ext import commands, tasks
from core.database import db_session
from core.permissions import has_category_access, is_user_quarantined, require_category
from core.staff_engine.db import increment_extra_stat
from core.style import (
    NorisLayout,
    clean_inline,
    noris_card,
    safe_defer,
    safe_send_dm,
    send_error_card,
    spawn_background,
)
from core.time_utils import format_duration, parse_duration
from bots.moderation.constants import (
    MOD_STAT_KEYS,
    MOD_STAT_POINTS,
    PUNISHMENT_BAN,
    PUNISHMENT_CMUTE,
    PUNISHMENT_DENIAL,
    PUNISHMENT_LABELS,
    PUNISHMENT_LOG_COLUMNS,
    PUNISHMENT_REMARK,
    PUNISHMENT_ROLE_COLUMNS,
    PUNISHMENT_VMUTE,
    PUNISHMENT_WARN,
)
from bots.moderation.db import (
    DEFAULT_REMARK_DURATION,
    DEFAULT_WARN_DURATION,
    MOD_DB,
    clear_active_warns,
    clear_mod_whitelist,
    count_active_warns,
    count_daily_mutes,
    create_channel_suspension,
    create_punishment,
    deactivate_channel_suspension,
    deactivate_punishment_by_type,
    get_mod_config,
    get_mod_whitelist,
    get_user_active_punishments,
    has_active_punishment_of_type,
    pop_expired_channel_suspensions,
    remove_one_warn,
    toggle_whitelist_role,
    toggle_whitelist_user,
)
from bots.moderation.logger import send_mod_log
from bots.moderation.utils import (
    check_target_hierarchy,
    detect_device,
    is_moderator_staff,
)

HAS_MODAL_CHECKBOX = hasattr(discord.ui, "Label") and hasattr(discord.ui, "Checkbox")


def _resolve_removal_thread_id(cfg: dict, ptype: str) -> int | None:
    override_id = cfg.get("log_unpunish_thread_id")
    if override_id:
        return override_id
    col = PUNISHMENT_LOG_COLUMNS.get(ptype)
    return cfg.get(col) if col else None


async def _apply_automatic_ban_for_warns(
    guild: discord.Guild,
    target: discord.Member,
    cfg: dict,
    bot_user_id: int,
):
    reason = "3/3 предупреждений"
    role_id = cfg.get(PUNISHMENT_ROLE_COLUMNS[PUNISHMENT_BAN])
    role = guild.get_role(role_id) if role_id else None

    if role and role < guild.me.top_role and role not in target.roles:
        try:
            await target.add_roles(role, reason=f"Автоблокировка: {reason}")
        except (discord.Forbidden, discord.HTTPException):
            pass

    await clear_active_warns(guild.id, target.id)
    await create_punishment(guild.id, target.id, bot_user_id, PUNISHMENT_BAN, reason, None)

    async def _post_autoban():
        fresh_target = guild.get_member(target.id) or target
        if isinstance(fresh_target, discord.Member) and fresh_target.voice and fresh_target.voice.channel:
            try:
                await fresh_target.move_to(None, reason=f"Автоблокировка: {reason}")
            except (discord.Forbidden, discord.HTTPException):
                pass

        await send_mod_log(
            guild=guild,
            thread_id=cfg.get(PUNISHMENT_LOG_COLUMNS[PUNISHMENT_BAN]),
            card_title="Модерация • Выдано: Блокировка",
            body=(
                f"• **Нарушитель:** {target.mention} (`{target.id}`)\n"
                f"• **Модератор:** Система (Автонаказание)\n"
                f"• **Срок:** Навсегда\n"
                f"• **Причина:** {reason}"
            ),
            target_user=target,
        )
        await safe_send_dm(
            target,
            f"{guild.name} • Блокировка",
            (
                f"Вам выдано автоматическое наказание: **Блокировка**\n"
                f"• **Выдал:** Система (Автонаказание)\n"
                f"• **Срок:** Навсегда\n"
                f"• **Причина:** {reason}"
            ),
        )

    spawn_background(_post_autoban(), label="autoban_post_effects")


async def _issue_warn_with_escalation(
    guild: discord.Guild,
    target: discord.Member,
    issuer_id: int,
    issuer_mention: str,
    reason: str,
    cfg: dict,
    bot_user_id: int,
) -> tuple[int, int]:
    warn_seconds = int(cfg.get("warn_duration_seconds") or DEFAULT_WARN_DURATION)
    expires_at = int(time.time()) + warn_seconds
    dur_text = format_duration(warn_seconds)

    await create_punishment(guild.id, target.id, issuer_id, PUNISHMENT_WARN, reason, expires_at)
    active_warns = await count_active_warns(guild.id, target.id)

    async def _post_warn():
        await send_mod_log(
            guild=guild,
            thread_id=cfg.get(PUNISHMENT_LOG_COLUMNS[PUNISHMENT_WARN]),
            card_title=f"Модерация • Выдано: Предупреждение ({active_warns}/3)",
            body=(
                f"• **Нарушитель:** {target.mention} (`{target.id}`)\n"
                f"• **Модератор:** {issuer_mention}\n"
                f"• **Срок:** {dur_text} (до <t:{expires_at}:f>)\n"
                f"• **Счётчик:** `{active_warns}/3`\n"
                f"• **Причина:** {reason}"
            ),
            target_user=target,
        )
        await safe_send_dm(
            target,
            f"{guild.name} • Предупреждение ({active_warns}/3)",
            (
                f"Вам выдано наказание: **Предупреждение** (`{active_warns}/3`)\n"
                f"• **Выдал:** {issuer_mention}\n"
                f"• **Срок:** {dur_text}\n"
                f"• **Причина:** {reason}"
            ),
        )

    spawn_background(_post_warn(), label="warn_post_effects")

    if active_warns >= 3:
        fresh_target = guild.get_member(target.id) or target
        await _apply_automatic_ban_for_warns(guild, fresh_target, cfg, bot_user_id)

    return active_warns, warn_seconds


async def _apply_channel_suspension(
    guild: discord.Guild,
    channel: discord.abc.GuildChannel,
    target: discord.Member,
    moderator: discord.Member,
    reason: str,
    duration_seconds: int | None,
) -> tuple[bool, str]:
    if not isinstance(channel, (discord.TextChannel, discord.VoiceChannel, discord.StageChannel)):
        return False, "Отстранять можно только от текстового, голосового или Stage-канала."

    try:
        if isinstance(channel, discord.TextChannel):
            await channel.set_permissions(
                target,
                send_messages=False,
                add_reactions=False,
                send_messages_in_threads=False,
                reason=f"Отстранение от канала ({moderator}): {reason}",
            )
        else:
            await channel.set_permissions(
                target,
                connect=False,
                speak=False,
                reason=f"Отстранение от канала ({moderator}): {reason}",
            )
            if target.voice and target.voice.channel and target.voice.channel.id == channel.id:
                try:
                    await target.move_to(None, reason=f"Отстранение от канала: {reason}")
                except (discord.Forbidden, discord.HTTPException):
                    pass
    except (discord.Forbidden, discord.HTTPException):
        return False, "Не удалось изменить права канала. Проверьте права бота («Управление правами»)."

    expires_at = (int(time.time()) + duration_seconds) if duration_seconds else None
    await create_channel_suspension(guild.id, channel.id, target.id, moderator.id, reason, expires_at)
    await increment_extra_stat(guild.id, moderator.id, "moderator", "suspensions_count", 1, points_bonus=2)

    dur_txt = format_duration(duration_seconds)
    until_txt = f"до <t:{expires_at}:f>" if expires_at else "Навсегда"
    cfg = await get_mod_config(guild.id)

    spawn_background(
        send_mod_log(
            guild=guild,
            thread_id=cfg.get("log_suspend_thread_id") or cfg.get("log_cmute_thread_id"),
            card_title="Модерация • Отстранение от канала",
            body=(
                f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                f"• **Канал:** {channel.mention} (`{channel.id}`)\n"
                f"• **Модератор:** {moderator.mention} (`{moderator.id}`)\n"
                f"• **Срок:** {dur_txt} ({until_txt})\n"
                f"• **Причина:** {reason}"
            ),
            target_user=target,
        ),
        label="suspend_log",
    )
    spawn_background(
        safe_send_dm(
            target,
            f"{guild.name} • Отстранение от канала",
            f"Вы отстранены от канала **{channel.name}**.\n• **Срок:** {dur_txt}\n• **Причина:** {reason}",
        ),
        label="suspend_dm",
    )
    return True, f"Пользователь {target.mention} отстранён от {channel.mention} ({dur_txt})."


# ==============================================================================
# Modals for /moderation-menu and Context Menus
# ==============================================================================

class IssueBanModal(discord.ui.Modal, title="Выдача блокировки (ban)"):
    reason_input = discord.ui.TextInput(label="Причина", style=discord.TextStyle.paragraph, max_length=500, required=True)
    duration_input = discord.ui.TextInput(label="Длительность (1h, 1d, 7d; пусто = навсегда)", placeholder="7d", max_length=32, required=False)
    if HAS_MODAL_CHECKBOX:
        permanent_label = discord.ui.Label(text="Бессрочная блокировка", component=discord.ui.Checkbox(default=False))

    def __init__(self, panel: "ModerationMenuView"):
        super().__init__()
        self.panel = panel

    def _is_perm(self) -> bool:
        if not HAS_MODAL_CHECKBOX:
            return False
        comp = getattr(self.permanent_label, "component", None)
        return bool(getattr(comp, "value", False))

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        target = guild.get_member(self.panel.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")
        err = await check_target_hierarchy(interaction.user, target)
        if err:
            return await send_error_card(interaction, "Ошибка иерархии", err)

        reason = self.reason_input.value.strip()
        if not reason:
            return await send_error_card(interaction, "Пустая причина", "Укажите причину.")

        raw_dur = self.duration_input.value.strip()
        is_perm = self._is_perm()
        if is_perm and raw_dur:
            return await send_error_card(interaction, "Конфликт", "Оставь поле длительности пустым при выборе бессрочного бана.")
        if is_perm or (not raw_dur and not HAS_MODAL_CHECKBOX):
            seconds = None
        else:
            if not raw_dur:
                return await send_error_card(interaction, "Нет длительности", "Укажите длительность (например `1d`, `7d`) или отметьте бессрочный бан.")
            ok, seconds = parse_duration(raw_dur, allow_permanent=not HAS_MODAL_CHECKBOX)
            if not ok or (HAS_MODAL_CHECKBOX and not seconds):
                return await send_error_card(interaction, "Неверный формат", "Укажите срок вида `1h`, `1d`, `7d`.")

        cfg = await get_mod_config(guild.id)
        role_id = cfg.get(PUNISHMENT_ROLE_COLUMNS[PUNISHMENT_BAN])
        role = guild.get_role(role_id) if role_id else None
        if not role:
            return await send_error_card(interaction, "Не настроено", "Роль `ban` не задана в `/moderation-settings`.")
        if role >= guild.me.top_role:
            return await send_error_card(interaction, "Ошибка иерархии", f"Роль {role.mention} выше роли бота.")

        try:
            if role not in target.roles:
                await target.add_roles(role, reason=f"Блокировка от {interaction.user}: {reason}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось выдать роль блокировки.")

        expires_at = None if seconds is None else (int(time.time()) + seconds)
        dur_text = format_duration(seconds)
        until_text = f"до <t:{expires_at}:f>" if expires_at else "Навсегда"

        await create_punishment(guild.id, target.id, interaction.user.id, PUNISHMENT_BAN, reason, expires_at)
        await increment_extra_stat(
            guild.id, interaction.user.id, "moderator", MOD_STAT_KEYS[PUNISHMENT_BAN], 1, points_bonus=MOD_STAT_POINTS[PUNISHMENT_BAN]
        )

        await self.panel.show_confirmation(
            interaction,
            f"Выдано: **Блокировка** (`{dur_text}`)\n• **Пользователь:** {target.mention} (`{target.id}`)\n• **Причина:** {reason}",
        )

        async def _post_ban():
            fresh = guild.get_member(target.id)
            if fresh and fresh.voice and fresh.voice.channel:
                try:
                    await fresh.move_to(None, reason="Блокировка")
                except (discord.Forbidden, discord.HTTPException):
                    pass
            await send_mod_log(
                guild=guild,
                thread_id=cfg.get(PUNISHMENT_LOG_COLUMNS[PUNISHMENT_BAN]),
                card_title="Модерация • Выдано: Блокировка",
                body=f"• **Нарушитель:** {target.mention} (`{target.id}`)\n• **Модератор:** {interaction.user.mention}\n• **Срок:** {dur_text} ({until_text})\n• **Причина:** {reason}",
                target_user=target,
            )
            await safe_send_dm(
                target,
                f"{guild.name} • Блокировка",
                f"Вам выдано наказание: **Блокировка**\n• **Выдал:** {interaction.user.mention}\n• **Срок:** {dur_text}\n• **Причина:** {reason}",
            )

        spawn_background(_post_ban(), label="ban_post")


class IssueTimedMuteModal(discord.ui.Modal, title="Выдача мута"):
    reason_input = discord.ui.TextInput(label="Причина", style=discord.TextStyle.paragraph, max_length=500, required=True)
    duration_input = discord.ui.TextInput(label="Длительность (10m, 1h, 1d)", placeholder="30m", max_length=32, required=True)

    def __init__(self, panel: "ModerationMenuView", ptype: str):
        super().__init__()
        self.panel = panel
        self.ptype = ptype

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        target = guild.get_member(self.panel.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")
        err = await check_target_hierarchy(interaction.user, target)
        if err:
            return await send_error_card(interaction, "Ошибка иерархии", err)

        reason = self.reason_input.value.strip()
        ok, seconds = parse_duration(self.duration_input.value, allow_permanent=False)
        if not ok or not seconds:
            return await send_error_card(interaction, "Неверный срок", "Укажите ограниченное время (например `10m`, `1h`, `1d`).")

        cfg = await get_mod_config(guild.id)
        label = PUNISHMENT_LABELS[self.ptype]
        role_id = cfg.get(PUNISHMENT_ROLE_COLUMNS[self.ptype])
        role = guild.get_role(role_id) if role_id else None
        if not role:
            return await send_error_card(interaction, "Не настроено", f"Роль для **{label}** не задана в `/moderation-settings`.")
        if role >= guild.me.top_role:
            return await send_error_card(interaction, "Ошибка иерархии", f"Роль {role.mention} выше роли бота.")

        try:
            if role not in target.roles:
                await target.add_roles(role, reason=f"{label} от {interaction.user}: {reason}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", f"Не удалось выдать роль **{label}**.")

        expires_at = int(time.time()) + seconds
        dur_text = format_duration(seconds)

        await create_punishment(guild.id, target.id, interaction.user.id, self.ptype, reason, expires_at)
        await increment_extra_stat(
            guild.id, interaction.user.id, "moderator", MOD_STAT_KEYS[self.ptype], 1, points_bonus=MOD_STAT_POINTS[self.ptype]
        )

        await self.panel.show_confirmation(
            interaction,
            f"Выдано: **{label}** (`{dur_text}`)\n• **Пользователь:** {target.mention} (`{target.id}`)\n• **Причина:** {reason}",
        )

        async def _post_mute():
            fresh = guild.get_member(target.id)
            if self.ptype == PUNISHMENT_VMUTE and fresh and fresh.voice and fresh.voice.channel:
                try:
                    await fresh.move_to(None, reason=f"{label}: сброс голосовой сессии")
                except (discord.Forbidden, discord.HTTPException):
                    pass

            await send_mod_log(
                guild=guild,
                thread_id=cfg.get(PUNISHMENT_LOG_COLUMNS[self.ptype]),
                card_title=f"Модерация • Выдано: {label}",
                body=f"• **Нарушитель:** {target.mention} (`{target.id}`)\n• **Модератор:** {interaction.user.mention}\n• **Срок:** {dur_text} (до <t:{expires_at}:f>)\n• **Причина:** {reason}",
                target_user=target,
            )
            await safe_send_dm(
                target,
                f"{guild.name} • {label}",
                f"Вам выдано наказание: **{label}**\n• **Выдал:** {interaction.user.mention}\n• **Срок:** {dur_text}\n• **Причина:** {reason}",
            )

            daily_mutes = await count_daily_mutes(guild.id, target.id, window_seconds=86400)
            if daily_mutes >= 4:
                fresh2 = guild.get_member(target.id)
                if fresh2:
                    await _issue_warn_with_escalation(
                        guild=guild,
                        target=fresh2,
                        issuer_id=interaction.client.user.id,
                        issuer_mention="Система (Автонаказание)",
                        reason="3/3 нарушений за день",
                        cfg=cfg,
                        bot_user_id=interaction.client.user.id,
                    )

        spawn_background(_post_mute(), label="mute_post")


class IssueFixedPunishmentModal(discord.ui.Modal, title="Выдача наказания"):
    reason_input = discord.ui.TextInput(label="Причина", style=discord.TextStyle.paragraph, max_length=500, required=True)

    def __init__(self, panel: "ModerationMenuView", ptype: str):
        super().__init__()
        self.panel = panel
        self.ptype = ptype

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        target = guild.get_member(self.panel.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")
        err = await check_target_hierarchy(interaction.user, target)
        if err:
            return await send_error_card(interaction, "Ошибка иерархии", err)

        reason = self.reason_input.value.strip()
        cfg = await get_mod_config(guild.id)
        label = PUNISHMENT_LABELS[self.ptype]

        if self.ptype == PUNISHMENT_REMARK:
            role_id = cfg.get(PUNISHMENT_ROLE_COLUMNS[PUNISHMENT_REMARK])
            role = guild.get_role(role_id) if role_id else None
            if not role or role >= guild.me.top_role:
                return await send_error_card(interaction, "Не настроено", "Роль **Замечание** не задана или выше роли бота (`/moderation-settings`).")
            try:
                if role not in target.roles:
                    await target.add_roles(role, reason=f"{label} от {interaction.user}: {reason}")
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка прав", "Не удалось выдать роль замечания.")

            secs = int(cfg.get("remark_duration_seconds") or DEFAULT_REMARK_DURATION)
            expires_at = int(time.time()) + secs
            dur_text = format_duration(secs)
            await create_punishment(guild.id, target.id, interaction.user.id, PUNISHMENT_REMARK, reason, expires_at)
            await increment_extra_stat(
                guild.id, interaction.user.id, "moderator", MOD_STAT_KEYS[PUNISHMENT_REMARK], 1, points_bonus=MOD_STAT_POINTS[PUNISHMENT_REMARK]
            )
            await self.panel.show_confirmation(
                interaction,
                f"Выдано: **{label}** (`{dur_text}`)\n• **Пользователь:** {target.mention} (`{target.id}`)\n• **Причина:** {reason}",
            )
            spawn_background(
                send_mod_log(
                    guild,
                    cfg.get(PUNISHMENT_LOG_COLUMNS[PUNISHMENT_REMARK]),
                    f"Модерация • Выдано: {label}",
                    f"• **Нарушитель:** {target.mention} (`{target.id}`)\n• **Модератор:** {interaction.user.mention}\n• **Срок:** {dur_text} (до <t:{expires_at}:f>)\n• **Причина:** {reason}",
                    target,
                ),
                label="remark_log",
            )
            spawn_background(
                safe_send_dm(target, f"{guild.name} • {label}", f"Вам выдано **{label}** на `{dur_text}`.\n• **Причина:** {reason}"),
                label="remark_dm",
            )
        elif self.ptype == PUNISHMENT_WARN:
            active_warns, warn_secs = await _issue_warn_with_escalation(
                guild=guild,
                target=target,
                issuer_id=interaction.user.id,
                issuer_mention=f"{interaction.user.mention} (`{interaction.user.id}`)",
                reason=reason,
                cfg=cfg,
                bot_user_id=interaction.client.user.id,
            )
            await increment_extra_stat(guild.id, interaction.user.id, "moderator", "remarks_count", 0, points_bonus=MOD_STAT_POINTS[PUNISHMENT_WARN])
            extra = "\n• **Автонаказание:** 3/3 — выдана блокировка" if active_warns >= 3 else ""
            await self.panel.show_confirmation(
                interaction,
                f"Выдано: **Предупреждение** (`{active_warns}/3`, `{format_duration(warn_secs)}`)\n• **Пользователь:** {target.mention}\n• **Причина:** {reason}{extra}",
            )


class RemovePunishmentModal(discord.ui.Modal, title="Снятие наказания"):
    reason_input = discord.ui.TextInput(label="Причина снятия", style=discord.TextStyle.paragraph, max_length=500, required=True)

    def __init__(self, panel: "ModerationMenuView", ptype: str):
        super().__init__()
        self.panel = panel
        self.ptype = ptype

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        target = guild.get_member(self.panel.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")

        reason = self.reason_input.value.strip()
        cfg = await get_mod_config(guild.id)
        label = PUNISHMENT_LABELS[self.ptype]

        if self.ptype == PUNISHMENT_WARN:
            await remove_one_warn(guild.id, target.id)
        else:
            await deactivate_punishment_by_type(guild.id, target.id, self.ptype)
            role_col = PUNISHMENT_ROLE_COLUMNS.get(self.ptype)
            role_id = cfg.get(role_col) if role_col else None
            role = guild.get_role(role_id) if role_id else None
            if role and role in target.roles and role < guild.me.top_role:
                try:
                    await target.remove_roles(role, reason=f"Снятие ({label}) от {interaction.user}: {reason}")
                except (discord.Forbidden, discord.HTTPException):
                    pass

        await self.panel.show_confirmation(
            interaction,
            f"Снято наказание: **{label}**\n• **Пользователь:** {target.mention} (`{target.id}`)\n• **Причина:** {reason}",
        )
        spawn_background(
            send_mod_log(
                guild,
                _resolve_removal_thread_id(cfg, self.ptype),
                f"Модерация • Снято: {label}",
                f"• **Пользователь:** {target.mention} (`{target.id}`)\n• **Снял:** {interaction.user.mention}\n• **Причина:** {reason}",
                target,
            ),
            label="remove_pun_log",
        )
        spawn_background(
            safe_send_dm(target, f"{guild.name} • Снятие наказания", f"С вас снято ограничение **{label}**.\n• **Причина:** {reason}"),
            label="remove_pun_dm",
        )


class SuspendChannelModal(discord.ui.Modal, title="Отстранить от канала"):
    reason_input = discord.ui.TextInput(label="Причина отстранения", style=discord.TextStyle.paragraph, max_length=400, required=True)
    duration_input = discord.ui.TextInput(label="Срок (1h, 1d; пусто = навсегда)", placeholder="1d", max_length=24, required=False)

    def __init__(self, target: discord.Member, channel: discord.abc.GuildChannel, panel: "ModerationMenuView | None" = None):
        super().__init__()
        self.target = target
        self.channel = channel
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        err = await check_target_hierarchy(interaction.user, self.target)
        if err:
            return await send_error_card(interaction, "Ошибка иерархии", err)

        secs = None
        if self.duration_input.value.strip():
            ok, secs = parse_duration(self.duration_input.value, allow_permanent=True)
            if not ok:
                return await send_error_card(interaction, "Неверный срок", "Укажите срок в формате `30m`, `2h`, `1d` или оставьте пустым.")

        ok, msg = await _apply_channel_suspension(
            interaction.guild,
            self.channel,
            self.target,
            interaction.user,
            self.reason_input.value.strip(),
            secs,
        )
        if not ok:
            return await send_error_card(interaction, "Ошибка", msg)

        if self.panel:
            await self.panel.show_confirmation(interaction, msg)
        else:
            await interaction.followup.send(view=noris_card("Отстранение выполнено", msg, self.target), ephemeral=True)


class ChangeNicknameModal(discord.ui.Modal, title="Изменить никнейм пользователя"):
    nick_in = discord.ui.TextInput(label="Новый никнейм (пусто = сбросить)", max_length=32, required=False)
    reason_in = discord.ui.TextInput(label="Причина смены", default="Нарушение правил никнеймов", max_length=200, required=False)

    def __init__(self, target: discord.Member):
        super().__init__()
        self.target = target
        self.nick_in.default = (target.nick or "")[:32]

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        err = await check_target_hierarchy(interaction.user, self.target)
        if err:
            return await send_error_card(interaction, "Ошибка иерархии", err)

        new_nick = self.nick_in.value.strip() or None
        reason = self.reason_in.value.strip() or "Смена никнейма модератором"
        old_nick = self.target.display_name
        try:
            await self.target.edit(nick=new_nick, reason=f"{interaction.user}: {reason}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось изменить никнейм пользователя (проверьте иерархию ролей).")

        cfg = await get_mod_config(interaction.guild.id)
        body = (
            f"• **Пользователь:** {self.target.mention} (`{self.target.id}`)\n"
            f"• **Было:** `{old_nick}` → **Стало:** `{new_nick or self.target.name}`\n"
            f"• **Модератор:** {interaction.user.mention}\n"
            f"• **Причина:** {reason}"
        )
        await interaction.followup.send(view=noris_card("Никнейм изменён", body, self.target), ephemeral=True)
        spawn_background(
            send_mod_log(interaction.guild, cfg.get("log_gender_thread_id"), "Модерация • Смена никнейма", body, self.target),
            label="nick_log",
        )


# ==============================================================================
# /moderation-menu View
# ==============================================================================

class BackToModMenuRow(discord.ui.ActionRow["ModerationMenuView"]):
    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary)
    async def go_back(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.confirmation_body = None
        await self.view.refresh(interaction)


class ModIssueSelectRow(discord.ui.ActionRow["ModerationMenuView"]):
    @discord.ui.select(
        placeholder="Выдать наказание...",
        options=[
            discord.SelectOption(label="Блокировка (ban)", value=PUNISHMENT_BAN, description="Локальный бан на срок или навсегда"),
            discord.SelectOption(label="Текстовый мут (c.mute)", value=PUNISHMENT_CMUTE, description="Запрет чата на время"),
            discord.SelectOption(label="Голосовой мут (v.mute)", value=PUNISHMENT_VMUTE, description="Запрет войса на время"),
            discord.SelectOption(label="Замечание", value=PUNISHMENT_REMARK, description="Фиксированный срок из /moderation-settings"),
            discord.SelectOption(label="Предупреждение (warn)", value=PUNISHMENT_WARN, description="3/3 = автоблокировка"),
        ],
    )
    async def on_issue(self, interaction: discord.Interaction, select: discord.ui.Select):
        ptype = select.values[0]
        if ptype == PUNISHMENT_BAN:
            await interaction.response.send_modal(IssueBanModal(self.view))
        elif ptype in (PUNISHMENT_CMUTE, PUNISHMENT_VMUTE):
            await interaction.response.send_modal(IssueTimedMuteModal(self.view, ptype))
        else:
            await interaction.response.send_modal(IssueFixedPunishmentModal(self.view, ptype))


class ModRemoveSelectRow(discord.ui.ActionRow["ModerationMenuView"]):
    def __init__(self, active_types: list[str]):
        super().__init__()
        if active_types:
            opts = [discord.SelectOption(label=f"Снять: {PUNISHMENT_LABELS[pt]}", value=pt) for pt in active_types]
            disabled = False
            ph = "Снять активное наказание..."
        else:
            opts = [discord.SelectOption(label="Нет активных наказаний", value="none")]
            disabled = True
            ph = "Нет активных наказаний для снятия"
        sel = discord.ui.Select(placeholder=ph, options=opts, disabled=disabled)
        sel.callback = self.on_remove
        self.add_item(sel)

    async def on_remove(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        if val == "none":
            return await safe_defer(interaction)
        await interaction.response.send_modal(RemovePunishmentModal(self.view, val))


class ModQuickActionsRow(discord.ui.ActionRow["ModerationMenuView"]):
    @discord.ui.button(label="Отстранить от текущего канала", style=discord.ButtonStyle.secondary)
    async def on_suspend(self, interaction: discord.Interaction, button: discord.ui.Button):
        target = interaction.guild.get_member(self.view.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")
        ch = target.voice.channel if (target.voice and target.voice.channel) else interaction.channel
        if not isinstance(ch, (discord.TextChannel, discord.VoiceChannel, discord.StageChannel)):
            return await send_error_card(interaction, "Ошибка", "Неподходящий канал для отстранения.")
        await interaction.response.send_modal(SuspendChannelModal(target, ch, panel=self.view))

    @discord.ui.button(label="Изменить никнейм", style=discord.ButtonStyle.secondary)
    async def on_nick(self, interaction: discord.Interaction, button: discord.ui.Button):
        target = interaction.guild.get_member(self.view.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")
        await interaction.response.send_modal(ChangeNicknameModal(target))


class ModerationMenuView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, target: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.target = target
        self.confirmation_body: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
            return False
        cfg = await get_mod_config(interaction.guild.id)
        if not await is_moderator_staff(interaction.user, cfg):
            await send_error_card(interaction, "Доступ закрыт", "У вас больше нет прав модератора.")
            return False
        return True

    async def build(self):
        self.clear_items()
        member = self.guild.get_member(self.target.id) or self.target
        if self.confirmation_body is not None:
            self.add_item(self.build_container("Модерация • Действие выполнено", self.confirmation_body, member, BackToModMenuRow()))
            return

        cfg = await get_mod_config(self.guild.id)
        active = await get_user_active_punishments(self.guild.id, member.id)
        by_type: dict[str, dict] = {}
        warns = 0
        nearest_w = None
        for item in active:
            pt = item["punishment_type"]
            if pt == PUNISHMENT_WARN:
                warns += 1
                exp = item.get("expires_at")
                if exp and (nearest_w is None or exp < nearest_w):
                    nearest_w = exp
            else:
                by_type[pt] = item

        def _fmt(pt: str) -> str:
            rec = by_type.get(pt)
            if rec:
                return f"До <t:{rec['expires_at']}:f>" if rec.get("expires_at") else "Навсегда"
            rc = PUNISHMENT_ROLE_COLUMNS.get(pt)
            rid = cfg.get(rc) if rc else None
            if rid and isinstance(member, discord.Member) and any(r.id == rid for r in member.roles):
                return "Активно"
            return "Нет"

        created_ts = int(member.created_at.timestamp())
        joined_ts = int(member.joined_at.timestamp()) if isinstance(member, discord.Member) and member.joined_at else None
        warn_str = f"{warns}/3" + (f" (ближайшее до <t:{nearest_w}:f>)" if warns and nearest_w else "")

        header = (
            "### Панель модерации\n"
            f"- {member.mention} (`{member.name}`)\n"
            f"- ID: `{member.id}`"
        )
        info = (
            "**Информация о пользователе:**\n"
            f"- Аккаунт создан: <t:{created_ts}:f>\n"
            f"- На сервере с: {f'<t:{joined_ts}:f>' if joined_ts else 'Неизвестно'}\n"
            f"- Устройство: {detect_device(member) if isinstance(member, discord.Member) else '—'}"
        )
        punishes = (
            "**Активные наказания:**\n"
            f"• Замечание: `{_fmt(PUNISHMENT_REMARK)}`\n"
            f"• Текстовый мут: `{_fmt(PUNISHMENT_CMUTE)}`\n"
            f"• Голосовой мут: `{_fmt(PUNISHMENT_VMUTE)}`\n"
            f"• Предупреждения: `{warn_str}`\n"
            f"• Блокировка: `{_fmt(PUNISHMENT_BAN)}`"
        )

        removable = [pt for pt in (PUNISHMENT_BAN, PUNISHMENT_CMUTE, PUNISHMENT_VMUTE, PUNISHMENT_REMARK, PUNISHMENT_DENIAL) if _fmt(pt) != "Нет"]
        if warns > 0:
            removable.append(PUNISHMENT_WARN)

        items: list[discord.ui.Item] = [
            discord.ui.Section(discord.ui.TextDisplay(header), accessory=discord.ui.Thumbnail(member.display_avatar.url)),
            discord.ui.Separator(),
            discord.ui.TextDisplay(info),
            discord.ui.Separator(),
            discord.ui.TextDisplay(punishes),
            discord.ui.Separator(),
            ModIssueSelectRow(),
            ModRemoveSelectRow(removable),
            ModQuickActionsRow(),
        ]
        self.add_item(discord.ui.Container(*items, accent_color=None))

    async def show_confirmation(self, interaction: discord.Interaction, body: str):
        self.confirmation_body = body
        await self.refresh(interaction)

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
# /whitelist-menu View
# ==============================================================================

class WhitelistUsersRow(discord.ui.ActionRow["WhitelistMenuView"]):
    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Добавить / убрать пользователя в вайтлист...", min_values=1, max_values=5)
    async def on_users(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        if not await safe_defer(interaction):
            return
        for u in select.values:
            await toggle_whitelist_user(interaction.guild.id, u.id, interaction.user.id)
        await self.view.refresh(interaction)


class WhitelistRolesRow(discord.ui.ActionRow["WhitelistMenuView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Добавить / убрать роль в вайтлист...", min_values=1, max_values=5)
    async def on_roles(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        for r in select.values:
            if not r.is_default():
                await toggle_whitelist_role(interaction.guild.id, r.id, interaction.user.id)
        await self.view.refresh(interaction)


class WhitelistClearRow(discord.ui.ActionRow["WhitelistMenuView"]):
    @discord.ui.button(label="Очистить вайтлист", style=discord.ButtonStyle.danger)
    async def on_clear(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        await clear_mod_whitelist(interaction.guild.id)
        await self.view.refresh(interaction)


class WhitelistMenuView(NorisLayout):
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
        users, roles = await get_mod_whitelist(self.guild.id)
        u_txt = ", ".join(f"<@{u}>" for u in users) or "пусто"
        r_txt = ", ".join(f"<@&{r}>" for r in roles) or "пусто"
        body = (
            f"**Защищённые пользователи:** {u_txt}\n"
            f"**Защищённые роли:** {r_txt}\n\n"
            "-# Обычные модераторы не могут выдавать наказания, менять никнейм или отстранять пользователей из вайтлиста."
        )
        self.add_item(
            self.build_container(
                "Модерация • Вайтлист защиты",
                body,
                self.caller,
                WhitelistUsersRow(),
                WhitelistRolesRow(),
                WhitelistClearRow(),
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
# Moderation Menu Cog
# ==============================================================================

class ModerationMenuCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._ctx_menus = [
            app_commands.ContextMenu(name="Отстранить от канала", callback=self.ctx_suspend_channel),
            app_commands.ContextMenu(name="Изменить никнейм", callback=self.ctx_change_nick),
        ]
        for m in self._ctx_menus:
            self.bot.tree.add_command(m)
        self.expiry_loop.start()

    def cog_unload(self):
        self.expiry_loop.cancel()
        for m in self._ctx_menus:
            self.bot.tree.remove_command(m.name, type=m.type)

    @tasks.loop(seconds=15)
    async def expiry_loop(self):
        try:
            now = int(time.time())
            async with db_session(MOD_DB) as db:
                await db.execute("BEGIN IMMEDIATE")
                async with db.execute(
                    "SELECT * FROM active_punishments WHERE active = 1 AND expires_at IS NOT NULL AND expires_at <= ?",
                    (now,),
                ) as cur:
                    expired_rows = [dict(r) for r in await cur.fetchall()]
                for row in expired_rows:
                    await db.execute("UPDATE active_punishments SET active = 0 WHERE id = ?", (row["id"],))
                await db.commit()

            for row in expired_rows:
                try:
                    guild = self.bot.get_guild(row["guild_id"])
                    if not guild:
                        continue
                    cfg = await get_mod_config(guild.id)
                    ptype = row["punishment_type"]
                    label = PUNISHMENT_LABELS.get(ptype, ptype)
                    role_col = PUNISHMENT_ROLE_COLUMNS.get(ptype)
                    role_id = cfg.get(role_col) if role_col else None
                    role = guild.get_role(role_id) if role_id else None
                    member = guild.get_member(row["user_id"])

                    if member and role and role in member.roles and role < guild.me.top_role:
                        if not await has_active_punishment_of_type(guild.id, row["user_id"], ptype):
                            try:
                                await member.remove_roles(role, reason=f"Автоснятие по истечении срока ({label})")
                            except (discord.Forbidden, discord.HTTPException):
                                pass

                    user_obj = member or self.bot.get_user(row["user_id"])
                    mention = member.mention if member else f"<@{row['user_id']}>"
                    await send_mod_log(
                        guild=guild,
                        thread_id=_resolve_removal_thread_id(cfg, ptype),
                        card_title=f"Модерация • Истёк срок: {label}",
                        body=f"• **Пользователь:** {mention} (`{row['user_id']}`)\n• **Снято:** Автоматически по таймеру",
                        target_user=user_obj,
                    )
                except Exception:
                    traceback.print_exc()

            # Автоснятие истёкших отстранений от каналов
            expired_susp = await pop_expired_channel_suspensions()
            for s in expired_susp:
                try:
                    guild = self.bot.get_guild(int(s["guild_id"]))
                    if not guild:
                        continue
                    ch = guild.get_channel(int(s["channel_id"]))
                    member = guild.get_member(int(s["user_id"]))
                    if ch and member:
                        try:
                            await ch.set_permissions(member, overwrite=None, reason="Автоснятие отстранения по сроку")
                        except (discord.Forbidden, discord.HTTPException):
                            pass
                except Exception:
                    traceback.print_exc()
        except Exception:
            traceback.print_exc()

    @expiry_loop.before_loop
    async def before_expiry_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="moderation-menu", description="Панель модерации пользователя (выдача/снятие наказаний)")
    @app_commands.describe(user="Выберите пользователя сервера")
    async def moderation_menu_cmd(self, interaction: discord.Interaction, user: discord.Member):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        cfg = await get_mod_config(interaction.guild.id)
        if not await is_moderator_staff(interaction.user, cfg):
            return await send_error_card(interaction, "Доступ закрыт", "Команда `/moderation-menu` доступна только модераторам.")
        if user.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя применить модерацию к боту.")

        view = ModerationMenuView(interaction.guild, interaction.user, user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="channel-unblock", description="Снять отстранение пользователя от текстового или голосового канала")
    @app_commands.describe(user="Пользователь", channel="Канал (пусто = текущий канал)")
    async def channel_unblock_cmd(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        channel: Optional[Union[discord.TextChannel, discord.VoiceChannel, discord.StageChannel]] = None,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        cfg = await get_mod_config(interaction.guild.id)
        if not await is_moderator_staff(interaction.user, cfg):
            return await send_error_card(interaction, "Доступ закрыт", "Команда доступна только модераторам.")

        target_ch = channel or interaction.channel
        if not isinstance(target_ch, (discord.TextChannel, discord.VoiceChannel, discord.StageChannel)):
            return await send_error_card(interaction, "Ошибка", "Укажите текстовый, голосовой или Stage-канал.")

        try:
            await target_ch.set_permissions(user, overwrite=None, reason=f"Снятие отстранения от {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось сбросить права доступа к каналу.")

        await deactivate_channel_suspension(interaction.guild.id, target_ch.id, user.id)
        body = f"С {user.mention} снято отстранение в канале {target_ch.mention}."
        await interaction.followup.send(view=noris_card("Доступ к каналу восстановлен", body, user), ephemeral=True)
        spawn_background(
            send_mod_log(
                interaction.guild,
                cfg.get("log_suspend_thread_id") or cfg.get("log_unpunish_thread_id"),
                "Модерация • Снятие отстранения от канала",
                f"• **Пользователь:** {user.mention} (`{user.id}`)\n• **Канал:** {target_ch.mention}\n• **Снял:** {interaction.user.mention}",
                user,
            ),
            label="channel_unblock_log",
        )

    @app_commands.command(name="clear", description="Очистить последние сообщения в текущем канале")
    @app_commands.describe(amount="Количество сообщений (1–100)", user="Удалить сообщения только этого пользователя (опц.)")
    async def clear_cmd(
        self,
        interaction: discord.Interaction,
        amount: app_commands.Range[int, 1, 100],
        user: Optional[discord.Member] = None,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        cfg = await get_mod_config(interaction.guild.id)
        if not (
            await has_category_access(interaction.guild, interaction.user, "moderation")
            or await is_moderator_staff(interaction.user, cfg)
        ):
            return await send_error_card(interaction, "Нет доступа", "Очистка чата доступна модераторам и администраторам модерации.")

        if not isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            return await send_error_card(interaction, "Ошибка", "Команду можно использовать только в текстовом канале или ветке.")

        check = (lambda m: m.author.id == user.id) if user else (lambda m: True)
        try:
            deleted = await interaction.channel.purge(limit=amount, check=check)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось удалить сообщения (проверьте право «Управление сообщениями»).")

        filter_note = f" от {user.mention}" if user else ""
        await interaction.followup.send(
            view=noris_card("Очистка выполнена", f"Удалено **{len(deleted)}** сообщений{filter_note} в {interaction.channel.mention}.", interaction.user),
            ephemeral=True,
        )

    @app_commands.command(name="whitelist-menu", description="Управление вайтлистом защиты от наказаний модераторов")
    @require_category("moderation")
    async def whitelist_menu_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = WhitelistMenuView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    async def ctx_suspend_channel(self, interaction: discord.Interaction, message: discord.Message):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        cfg = await get_mod_config(interaction.guild.id)
        if not await is_moderator_staff(interaction.user, cfg):
            return await send_error_card(interaction, "Доступ закрыт", "Отстранять от канала могут только модераторы.")
        member = interaction.guild.get_member(message.author.id)
        if not member:
            return await send_error_card(interaction, "Ошибка", "Автор сообщения уже покинул сервер.")
        if member.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя отстранить бота.")
        ch = message.channel
        if isinstance(ch, discord.Thread):
            ch = ch.parent
        if not isinstance(ch, (discord.TextChannel, discord.VoiceChannel, discord.StageChannel)):
            return await send_error_card(interaction, "Ошибка", "Отстранение недоступно для этого типа канала.")
        await interaction.response.send_modal(SuspendChannelModal(member, ch))

    async def ctx_change_nick(self, interaction: discord.Interaction, member: discord.Member):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        cfg = await get_mod_config(interaction.guild.id)
        if not await is_moderator_staff(interaction.user, cfg):
            return await send_error_card(interaction, "Доступ закрыт", "Изменять никнеймы могут только модераторы.")
        if member.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя изменить никнейм боту.")
        await interaction.response.send_modal(ChangeNicknameModal(member))


async def setup(bot: commands.Bot):
    await bot.add_cog(ModerationMenuCog(bot))
