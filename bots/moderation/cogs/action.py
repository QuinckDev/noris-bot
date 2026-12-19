import time
import traceback
import discord
from discord import app_commands
from discord.ext import commands, tasks
from core.database import db_session
from core.permissions import is_user_quarantined
from core.style import NorisLayout, noris_card, safe_defer, send_error_card, spawn_background
from bots.moderation.constants import (
    MOD_STAT_COLUMNS,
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
    count_active_warns,
    count_daily_mutes,
    create_punishment,
    deactivate_punishment_by_type,
    get_mod_config,
    get_user_active_punishments,
    has_active_punishment_of_type,
    increment_staff_stat,
    remove_one_warn,
)
from bots.moderation.logger import send_mod_log
from bots.moderation.utils import (
    can_use_moderator,
    can_use_support,
    check_target_hierarchy,
    detect_device,
    format_duration,
    parse_duration,
)

HAS_MODAL_CHECKBOX = hasattr(discord.ui, "Label") and hasattr(discord.ui, "Checkbox")


async def _notify_user_dm(user: discord.abc.User | None, title: str, body: str):
    if user is None:
        return
    try:
        await user.send(view=noris_card(title, body))
    except (discord.Forbidden, discord.HTTPException):
        pass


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

        await _notify_user_dm(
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
    issuer_dm: str,
    reason: str,
    cfg: dict,
    bot_user_id: int,
) -> tuple[int, int]:
    """Выдаёт предупреждение и при 3/3 сразу применяет автоблокировку. Возвращает (active_warns, warn_seconds)."""
    warn_seconds = int(cfg.get("warn_duration_seconds") or DEFAULT_WARN_DURATION)
    now = int(time.time())
    expires_at = now + warn_seconds
    dur_text = format_duration(warn_seconds)

    await create_punishment(guild.id, target.id, issuer_id, PUNISHMENT_WARN, reason, expires_at)
    active_warns = await count_active_warns(guild.id, target.id)

    async def _post_warn_effects():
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

        await _notify_user_dm(
            target,
            f"{guild.name} • Предупреждение ({active_warns}/3)",
            (
                f"Вам выдано наказание: **Предупреждение** (`{active_warns}/3`)\n"
                f"• **Выдал:** {issuer_dm}\n"
                f"• **Срок:** {dur_text}\n"
                f"• **Причина:** {reason}"
            ),
        )

    spawn_background(_post_warn_effects(), label="warn_post_effects")

    if active_warns >= 3:
        fresh_target = guild.get_member(target.id) or target
        await _apply_automatic_ban_for_warns(guild, fresh_target, cfg, bot_user_id)

    return active_warns, warn_seconds


class DenialModal(discord.ui.Modal, title="Недопуск на верификации"):
    reason_input = discord.ui.TextInput(
        label="Причина недопуска",
        style=discord.TextStyle.paragraph,
        placeholder="Укажите причину недопуска...",
        max_length=500,
    )

    def __init__(self, panel: "ActionPanelView"):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        target = guild.get_member(self.panel.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")

        hierarchy_err = check_target_hierarchy(interaction.user, target)
        if hierarchy_err:
            return await send_error_card(interaction, "Ошибка иерархии", hierarchy_err)

        reason = self.reason_input.value.strip()
        if not reason:
            return await send_error_card(interaction, "Пустая причина", "Укажите непустую причину недопуска.")

        cfg = await get_mod_config(guild.id)
        denial_role_id = cfg.get("denial_role_id")
        denial_role = guild.get_role(denial_role_id) if denial_role_id else None
        if not denial_role:
            return await send_error_card(interaction, "Не настроено", "Роль **Недопуск** не настроена в `/sup-setup`.")
        if denial_role >= guild.me.top_role:
            return await send_error_card(interaction, "Ошибка иерархии", f"Роль {denial_role.mention} выше роли бота.")

        roles_to_remove = []
        for k in ("unverify_role_id", "male_role_id", "female_role_id"):
            rid = cfg.get(k)
            r = guild.get_role(rid) if rid else None
            if r and r in target.roles and r < guild.me.top_role:
                roles_to_remove.append(r)

        try:
            if roles_to_remove:
                await target.remove_roles(*roles_to_remove, reason=f"Недопуск от {interaction.user}")
            if denial_role not in target.roles:
                await target.add_roles(denial_role, reason=f"Недопуск от {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(
                interaction,
                "Ошибка прав",
                "Не удалось изменить роли пользователя. Проверьте права бота и иерархию ролей.",
            )

        await create_punishment(guild.id, target.id, interaction.user.id, PUNISHMENT_DENIAL, reason, None)
        await increment_staff_stat(guild.id, interaction.user.id, "support", "denials_count", 1)

        await self.panel.show_confirmation(
            interaction,
            (
                f"Вы успешно выдали наказание: **Недопуск**\n\n"
                f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                f"• **Причина:** {reason}"
            ),
        )

        async def _post_denial():
            await send_mod_log(
                guild=guild,
                thread_id=cfg.get("log_denial_thread_id"),
                card_title="Верификация • Выдан недопуск",
                body=(
                    f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                    f"• **Саппорт:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                    f"• **Причина:** {reason}"
                ),
                target_user=target,
            )

            await _notify_user_dm(
                target,
                f"{guild.name} • Недопуск",
                (
                    f"Вам выдан **недопуск** на верификации.\n"
                    f"• **Выдал:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                    f"• **Причина:** {reason}"
                ),
            )

        spawn_background(_post_denial(), label="denial_post_effects")


class IssueBanModal(discord.ui.Modal, title="Выдача наказания"):
    reason_input = discord.ui.TextInput(
        label="Причина",
        style=discord.TextStyle.paragraph,
        placeholder="Укажите причину наказания...",
        max_length=500,
        required=True,
    )
    duration_input = discord.ui.TextInput(
        label="Длительность",
        placeholder="Пример: 1m, 1h, 1d",
        max_length=32,
        required=False,
    )
    if HAS_MODAL_CHECKBOX:
        permanent_label = discord.ui.Label(
            text="Бессрочная блокировка",
            component=discord.ui.Checkbox(default=False),
        )

    def __init__(self, panel: "ActionPanelView"):
        super().__init__()
        self.panel = panel

    def _is_permanent_checked(self) -> bool:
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

        hierarchy_err = check_target_hierarchy(interaction.user, target)
        if hierarchy_err:
            return await send_error_card(interaction, "Ошибка иерархии", hierarchy_err)

        reason = self.reason_input.value.strip()
        if not reason:
            return await send_error_card(interaction, "Пустая причина", "Укажите непустую причину наказания.")

        raw_dur = self.duration_input.value.strip()
        is_perm = self._is_permanent_checked()

        if is_perm and raw_dur:
            return await send_error_card(
                interaction,
                "Конфликт параметров",
                "Оставь поле **Длительность** пустым, если выбрана **Бессрочная блокировка**, либо сними галочку.",
            )

        if is_perm:
            seconds = None
        else:
            if not raw_dur:
                return await send_error_card(
                    interaction,
                    "Не указана длительность",
                    "Укажи длительность блокировки (например: `1h`, `1d`, `7d`) или отметь **Бессрочная блокировка**.",
                )
            ok, seconds = parse_duration(raw_dur, allow_permanent=not HAS_MODAL_CHECKBOX)
            if not ok or (HAS_MODAL_CHECKBOX and not seconds):
                return await send_error_card(
                    interaction,
                    "Неверный формат длительности",
                    "Укажи положительную длительность в формате `10m`, `1h`, `7d`. Для бана навсегда используй галочку **Бессрочная блокировка**.",
                )

        cfg = await get_mod_config(guild.id)
        label = PUNISHMENT_LABELS[PUNISHMENT_BAN]

        role_id = cfg.get(PUNISHMENT_ROLE_COLUMNS[PUNISHMENT_BAN])
        role = guild.get_role(role_id) if role_id else None
        if not role:
            return await send_error_card(interaction, "Не настроено", f"Роль для **{label}** не задана в `/mod-setup`.")
        if role >= guild.me.top_role:
            return await send_error_card(
                interaction,
                "Ошибка иерархии",
                f"Роль {role.mention} находится выше или на одном уровне с ролью бота.",
            )

        try:
            if role not in target.roles:
                await target.add_roles(role, reason=f"{label} от {interaction.user}: {reason}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(
                interaction,
                "Ошибка прав",
                "Не удалось выдать роль блокировки. Проверьте права бота и иерархию ролей.",
            )

        now = int(time.time())
        expires_at = None if seconds is None else (now + seconds)
        dur_text = format_duration(seconds)
        until_text = f"до <t:{expires_at}:f>" if expires_at else "Навсегда"

        await create_punishment(guild.id, target.id, interaction.user.id, PUNISHMENT_BAN, reason, expires_at)
        await increment_staff_stat(guild.id, interaction.user.id, "moderation", MOD_STAT_COLUMNS[PUNISHMENT_BAN], 1)

        await self.panel.show_confirmation(
            interaction,
            (
                f"Вы успешно выдали наказание: **{label}** длительностью: **{dur_text}**\n\n"
                f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                f"• **Причина:** {reason}"
            ),
        )

        async def _post_ban():
            fresh_target = guild.get_member(target.id)
            if fresh_target and fresh_target.voice and fresh_target.voice.channel:
                try:
                    await fresh_target.move_to(None, reason=f"{label}: обновление голосовой сессии")
                except (discord.Forbidden, discord.HTTPException):
                    pass

            await send_mod_log(
                guild=guild,
                thread_id=cfg.get(PUNISHMENT_LOG_COLUMNS[PUNISHMENT_BAN]),
                card_title=f"Модерация • Выдано: {label}",
                body=(
                    f"• **Нарушитель:** {target.mention} (`{target.id}`)\n"
                    f"• **Модератор:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                    f"• **Срок:** {dur_text} ({until_text})\n"
                    f"• **Причина:** {reason}"
                ),
                target_user=target,
            )

            await _notify_user_dm(
                target,
                f"{guild.name} • {label}",
                (
                    f"Вам выдано наказание: **{label}**\n"
                    f"• **Выдал:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                    f"• **Срок:** {dur_text}\n"
                    f"• **Причина:** {reason}"
                ),
            )

        spawn_background(_post_ban(), label="ban_post_effects")


class IssueTimedMuteModal(discord.ui.Modal, title="Выдача наказания"):
    reason_input = discord.ui.TextInput(
        label="Причина",
        style=discord.TextStyle.paragraph,
        placeholder="Укажите причину наказания...",
        max_length=500,
        required=True,
    )
    duration_input = discord.ui.TextInput(
        label="Длительность",
        placeholder="Пример: 10m, 1h, 1d",
        max_length=32,
        required=True,
    )

    def __init__(self, panel: "ActionPanelView", punishment_type: str):
        super().__init__()
        self.panel = panel
        self.punishment_type = punishment_type

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        target = guild.get_member(self.panel.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")

        hierarchy_err = check_target_hierarchy(interaction.user, target)
        if hierarchy_err:
            return await send_error_card(interaction, "Ошибка иерархии", hierarchy_err)

        reason = self.reason_input.value.strip()
        if not reason:
            return await send_error_card(interaction, "Пустая причина", "Укажите непустую причину наказания.")

        ok, seconds = parse_duration(self.duration_input.value, allow_permanent=False)
        if not ok or not seconds:
            return await send_error_card(
                interaction,
                "Неверный формат длительности",
                "Муты можно выдать только на ограниченное время (например: `10m`, `1h`, `1d`).",
            )

        cfg = await get_mod_config(guild.id)
        ptype = self.punishment_type
        label = PUNISHMENT_LABELS[ptype]

        role_id = cfg.get(PUNISHMENT_ROLE_COLUMNS[ptype])
        role = guild.get_role(role_id) if role_id else None
        if not role:
            return await send_error_card(interaction, "Не настроено", f"Роль для **{label}** не задана в `/mod-setup`.")
        if role >= guild.me.top_role:
            return await send_error_card(
                interaction,
                "Ошибка иерархии",
                f"Роль {role.mention} находится выше или на одном уровне с ролью бота.",
            )

        try:
            if role not in target.roles:
                await target.add_roles(role, reason=f"{label} от {interaction.user}: {reason}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(
                interaction,
                "Ошибка прав",
                f"Не удалось выдать роль для **{label}**. Проверьте права бота и иерархию ролей.",
            )

        now = int(time.time())
        expires_at = now + seconds
        dur_text = format_duration(seconds)

        await create_punishment(guild.id, target.id, interaction.user.id, ptype, reason, expires_at)
        await increment_staff_stat(guild.id, interaction.user.id, "moderation", MOD_STAT_COLUMNS[ptype], 1)

        await self.panel.show_confirmation(
            interaction,
            (
                f"Вы успешно выдали наказание: **{label}** длительностью: **{dur_text}**\n\n"
                f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                f"• **Причина:** {reason}"
            ),
        )

        async def _post_mute():
            fresh_target = guild.get_member(target.id)
            if ptype == PUNISHMENT_VMUTE and fresh_target and fresh_target.voice and fresh_target.voice.channel:
                try:
                    await fresh_target.move_to(None, reason=f"{label}: обновление голосовой сессии")
                except (discord.Forbidden, discord.HTTPException):
                    pass

            await send_mod_log(
                guild=guild,
                thread_id=cfg.get(PUNISHMENT_LOG_COLUMNS[ptype]),
                card_title=f"Модерация • Выдано: {label}",
                body=(
                    f"• **Нарушитель:** {target.mention} (`{target.id}`)\n"
                    f"• **Модератор:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                    f"• **Срок:** {dur_text} (до <t:{expires_at}:f>)\n"
                    f"• **Причина:** {reason}"
                ),
                target_user=target,
            )

            await _notify_user_dm(
                target,
                f"{guild.name} • {label}",
                (
                    f"Вам выдано наказание: **{label}**\n"
                    f"• **Выдал:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                    f"• **Срок:** {dur_text}\n"
                    f"• **Причина:** {reason}"
                ),
            )

            # На 4-й и каждый последующий мут за день (24ч) — автоварн по причине "3/3 нарушений за день"
            daily_mutes = await count_daily_mutes(guild.id, target.id, window_seconds=86400)
            if daily_mutes >= 4:
                fresh_target = guild.get_member(target.id)
                if fresh_target:
                    await _issue_warn_with_escalation(
                        guild=guild,
                        target=fresh_target,
                        issuer_id=interaction.client.user.id,
                        issuer_mention="Система (Автонаказание)",
                        issuer_dm="Система (Автонаказание)",
                        reason="3/3 нарушений за день",
                        cfg=cfg,
                        bot_user_id=interaction.client.user.id,
                    )

        spawn_background(_post_mute(), label="mute_post_effects")


class IssueFixedPunishmentModal(discord.ui.Modal, title="Выдача наказания"):
    reason_input = discord.ui.TextInput(
        label="Причина",
        style=discord.TextStyle.paragraph,
        placeholder="Укажите причину наказания...",
        max_length=500,
        required=True,
    )

    def __init__(self, panel: "ActionPanelView", punishment_type: str):
        super().__init__()
        self.panel = panel
        self.punishment_type = punishment_type

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        target = guild.get_member(self.panel.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")

        hierarchy_err = check_target_hierarchy(interaction.user, target)
        if hierarchy_err:
            return await send_error_card(interaction, "Ошибка иерархии", hierarchy_err)

        reason = self.reason_input.value.strip()
        if not reason:
            return await send_error_card(interaction, "Пустая причина", "Укажите непустую причину наказания.")

        cfg = await get_mod_config(guild.id)
        ptype = self.punishment_type
        label = PUNISHMENT_LABELS[ptype]

        if ptype == PUNISHMENT_REMARK:
            role_id = cfg.get(PUNISHMENT_ROLE_COLUMNS[PUNISHMENT_REMARK])
            role = guild.get_role(role_id) if role_id else None
            if not role:
                return await send_error_card(interaction, "Не настроено", f"Роль для **{label}** не задана в `/mod-setup`.")
            if role >= guild.me.top_role:
                return await send_error_card(
                    interaction,
                    "Ошибка иерархии",
                    f"Роль {role.mention} находится выше или на одном уровне с ролью бота.",
                )

            try:
                if role not in target.roles:
                    await target.add_roles(role, reason=f"{label} от {interaction.user}: {reason}")
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(
                    interaction,
                    "Ошибка прав",
                    "Не удалось выдать роль замечания. Проверьте права бота и иерархию ролей.",
                )

            remark_seconds = int(cfg.get("remark_duration_seconds") or DEFAULT_REMARK_DURATION)
            expires_at = int(time.time()) + remark_seconds
            dur_text = format_duration(remark_seconds)

            await create_punishment(guild.id, target.id, interaction.user.id, PUNISHMENT_REMARK, reason, expires_at)
            await increment_staff_stat(guild.id, interaction.user.id, "moderation", MOD_STAT_COLUMNS[PUNISHMENT_REMARK], 1)

            await self.panel.show_confirmation(
                interaction,
                (
                    f"Вы успешно выдали наказание: **{label}** длительностью: **{dur_text}**\n\n"
                    f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                    f"• **Причина:** {reason}"
                ),
            )

            async def _post_remark():
                await send_mod_log(
                    guild=guild,
                    thread_id=cfg.get(PUNISHMENT_LOG_COLUMNS[PUNISHMENT_REMARK]),
                    card_title=f"Модерация • Выдано: {label}",
                    body=(
                        f"• **Нарушитель:** {target.mention} (`{target.id}`)\n"
                        f"• **Модератор:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                        f"• **Срок:** {dur_text} (до <t:{expires_at}:f>)\n"
                        f"• **Причина:** {reason}"
                    ),
                    target_user=target,
                )

                await _notify_user_dm(
                    target,
                    f"{guild.name} • {label}",
                    (
                        f"Вам выдано наказание: **{label}**\n"
                        f"• **Выдал:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                        f"• **Срок:** {dur_text}\n"
                        f"• **Причина:** {reason}"
                    ),
                )

            spawn_background(_post_remark(), label="remark_post_effects")

        elif ptype == PUNISHMENT_WARN:
            active_warns, warn_seconds = await _issue_warn_with_escalation(
                guild=guild,
                target=target,
                issuer_id=interaction.user.id,
                issuer_mention=f"{interaction.user.mention} (`{interaction.user.id}`)",
                issuer_dm=f"{interaction.user.mention} (`{interaction.user.id}`)",
                reason=reason,
                cfg=cfg,
                bot_user_id=interaction.client.user.id,
            )
            dur_text = format_duration(warn_seconds)
            extra = "\n• **Автонаказание:** Достигнуто `3/3` — выдана блокировка" if active_warns >= 3 else ""

            await self.panel.show_confirmation(
                interaction,
                (
                    f"Вы успешно выдали наказание: **{label}** длительностью: **{dur_text}**\n\n"
                    f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                    f"• **Счётчик:** `{active_warns}/3`\n"
                    f"• **Причина:** {reason}{extra}"
                ),
            )


class RemovePunishmentModal(discord.ui.Modal, title="Снятие наказания"):
    reason_input = discord.ui.TextInput(
        label="Причина снятия",
        style=discord.TextStyle.paragraph,
        placeholder="Укажите причину досрочного снятия...",
        max_length=500,
    )

    def __init__(self, panel: "ActionPanelView", punishment_type: str):
        super().__init__()
        self.panel = panel
        self.punishment_type = punishment_type

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        target = guild.get_member(self.panel.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")

        reason = self.reason_input.value.strip()
        if not reason:
            return await send_error_card(interaction, "Пустая причина", "Укажите непустую причину снятия.")

        cfg = await get_mod_config(guild.id)
        ptype = self.punishment_type
        label = PUNISHMENT_LABELS[ptype]

        if ptype == PUNISHMENT_WARN:
            await remove_one_warn(guild.id, target.id)
        else:
            await deactivate_punishment_by_type(guild.id, target.id, ptype)
            role_col = PUNISHMENT_ROLE_COLUMNS.get(ptype)
            role_id = cfg.get(role_col) if role_col else None
            role = guild.get_role(role_id) if role_id else None
            if role and role in target.roles and role < guild.me.top_role:
                try:
                    await target.remove_roles(role, reason=f"Снятие ({label}) от {interaction.user}: {reason}")
                except (discord.Forbidden, discord.HTTPException):
                    pass

            if ptype == PUNISHMENT_DENIAL:
                male_id = cfg.get("male_role_id")
                female_id = cfg.get("female_role_id")
                member_role_ids = {r.id for r in target.roles}
                has_gender = (male_id and male_id in member_role_ids) or (female_id and female_id in member_role_ids)
                unv_id = cfg.get("unverify_role_id")
                unv_role = guild.get_role(unv_id) if unv_id else None
                if not has_gender and unv_role and unv_role not in target.roles and unv_role < guild.me.top_role:
                    try:
                        await target.add_roles(unv_role, reason="Снятие недопуска: возврат Unverify")
                    except (discord.Forbidden, discord.HTTPException):
                        pass

        await self.panel.show_confirmation(
            interaction,
            (
                f"Вы успешно сняли наказание: **{label}**\n\n"
                f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                f"• **Причина:** {reason}"
            ),
        )

        async def _post_remove():
            await send_mod_log(
                guild=guild,
                thread_id=_resolve_removal_thread_id(cfg, ptype),
                card_title=f"Модерация • Снято: {label}",
                body=(
                    f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                    f"• **Снял:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                    f"• **Причина снятия:** {reason}"
                ),
                target_user=target,
            )

            await _notify_user_dm(
                target,
                f"{guild.name} • Снятие наказания",
                (
                    f"С вас снято ограничение: **{label}**\n"
                    f"• **Снял:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                    f"• **Причина:** {reason}"
                ),
            )

        spawn_background(_post_remove(), label="remove_punishment_post_effects")


class BackToActionPanelRow(discord.ui.ActionRow["ActionPanelView"]):
    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary)
    async def go_back(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.confirmation_title = None
        self.view.confirmation_body = None
        await self.view.refresh(interaction)


class SupportVerifyRow(discord.ui.ActionRow["ActionPanelView"]):
    async def _verify_gender(self, interaction: discord.Interaction, gender: str):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        target = guild.get_member(self.view.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")

        cfg = await get_mod_config(guild.id)
        role_key = "male_role_id" if gender == "male" else "female_role_id"
        opp_key = "female_role_id" if gender == "male" else "male_role_id"
        gender_title = "Парень" if gender == "male" else "Девушка"

        target_role_id = cfg.get(role_key)
        target_role = guild.get_role(target_role_id) if target_role_id else None
        if not target_role:
            return await send_error_card(interaction, "Не настроено", f"Роль **{gender_title}** не задана в `/sup-setup`.")
        if target_role >= guild.me.top_role:
            return await send_error_card(interaction, "Ошибка иерархии", f"Роль {target_role.mention} выше роли бота.")

        to_remove = []
        for k in ("unverify_role_id", "denial_role_id", opp_key):
            rid = cfg.get(k)
            r = guild.get_role(rid) if rid else None
            if r and r in target.roles and r < guild.me.top_role:
                to_remove.append(r)

        try:
            if to_remove:
                await target.remove_roles(*to_remove, reason=f"Верификация ({gender_title}) от {interaction.user}")
            if target_role not in target.roles:
                await target.add_roles(target_role, reason=f"Верификация ({gender_title}) от {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(
                interaction,
                "Ошибка прав",
                "Не удалось обновить роли верификации. Проверьте права бота и иерархию ролей.",
            )

        await deactivate_punishment_by_type(guild.id, target.id, PUNISHMENT_DENIAL)
        await increment_staff_stat(guild.id, interaction.user.id, "support", "verifications_count", 1)

        await self.view.show_confirmation(
            interaction,
            (
                f"Вы успешно выдали верификацию: **{gender_title}** ({target_role.mention})\n\n"
                f"• **Пользователь:** {target.mention} (`{target.id}`)"
            ),
        )

        spawn_background(
            send_mod_log(
                guild=guild,
                thread_id=cfg.get("log_verify_thread_id"),
                card_title="Верификация пройдена",
                body=(
                    f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                    f"• **Выданный гендер:** {target_role.mention} ({gender_title})\n"
                    f"• **Саппорт:** {interaction.user.mention} (`{interaction.user.id}`)"
                ),
                target_user=target,
            ),
            label="verify_log",
        )

    @discord.ui.button(label="Парень", style=discord.ButtonStyle.secondary)
    async def btn_male(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._verify_gender(interaction, "male")

    @discord.ui.button(label="Девушка", style=discord.ButtonStyle.secondary)
    async def btn_female(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._verify_gender(interaction, "female")

    @discord.ui.button(label="Недопуск", style=discord.ButtonStyle.danger)
    async def btn_denial(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(DenialModal(self.view))


class IssuePunishmentSelectRow(discord.ui.ActionRow["ActionPanelView"]):
    @discord.ui.select(
        placeholder="Выберите наказание для выдачи...",
        options=[
            discord.SelectOption(label="Блокировка", value=PUNISHMENT_BAN, description="Выдать роль ban на сервере (на срок или навсегда)"),
            discord.SelectOption(label="Текстовый мут", value=PUNISHMENT_CMUTE, description="Запрет отправки сообщений на время (c.mute)"),
            discord.SelectOption(label="Голосовой мут", value=PUNISHMENT_VMUTE, description="Запрет общения в войсе на время (v.mute)"),
            discord.SelectOption(label="Замечание", value=PUNISHMENT_REMARK, description="Выдать роль замечания (срок из /mod-setup)"),
            discord.SelectOption(label="Предупреждение", value=PUNISHMENT_WARN, description="Добавить предупреждение (срок из /mod-setup)"),
        ],
    )
    async def select_issue(self, interaction: discord.Interaction, select: discord.ui.Select):
        ptype = select.values[0]
        if ptype == PUNISHMENT_BAN:
            await interaction.response.send_modal(IssueBanModal(self.view))
        elif ptype in (PUNISHMENT_CMUTE, PUNISHMENT_VMUTE):
            await interaction.response.send_modal(IssueTimedMuteModal(self.view, ptype))
        else:
            await interaction.response.send_modal(IssueFixedPunishmentModal(self.view, ptype))


class RemovePunishmentSelectRow(discord.ui.ActionRow["ActionPanelView"]):
    def __init__(self, active_types: list[str]):
        super().__init__()
        if active_types:
            options = [
                discord.SelectOption(label=f"Снять: {PUNISHMENT_LABELS[pt]}", value=pt)
                for pt in active_types
            ]
            disabled = False
            placeholder = "Выберите наказание для снятия..."
        else:
            options = [discord.SelectOption(label="Нет активных наказаний", value="none")]
            disabled = True
            placeholder = "Выберите наказание для снятия (нет активных)..."

        sel = discord.ui.Select(placeholder=placeholder, options=options, disabled=disabled)
        sel.callback = self.on_remove_select
        self.add_item(sel)

    async def on_remove_select(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        if val == "none":
            return await safe_defer(interaction)
        await interaction.response.send_modal(RemovePunishmentModal(self.view, val))


class ModeratorExtraRow(discord.ui.ActionRow["ActionPanelView"]):
    @discord.ui.button(label="Сменить гендер", style=discord.ButtonStyle.secondary)
    async def switch_gender(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        target = guild.get_member(self.view.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")

        cfg = await get_mod_config(guild.id)
        male_id = cfg.get("male_role_id")
        female_id = cfg.get("female_role_id")
        male_role = guild.get_role(male_id) if male_id else None
        female_role = guild.get_role(female_id) if female_id else None

        if not male_role or not female_role:
            return await send_error_card(
                interaction,
                "Не настроено",
                "Роли **Парень** и **Девушка** должны быть заданы в `/sup-setup`.",
            )

        if male_role in target.roles:
            new_role, old_role, new_label = female_role, male_role, "Девушка"
        elif female_role in target.roles:
            new_role, old_role, new_label = male_role, female_role, "Парень"
        else:
            return await send_error_card(
                interaction,
                "Пользователь не верифицирован",
                "У пользователя нет гендерной роли. Сначала проведите верификацию.",
            )

        if new_role >= guild.me.top_role or old_role >= guild.me.top_role:
            return await send_error_card(interaction, "Ошибка иерархии", "Гендерные роли выше роли бота.")

        try:
            await target.remove_roles(old_role, reason=f"Смена гендера от {interaction.user}")
            await target.add_roles(new_role, reason=f"Смена гендера от {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(
                interaction,
                "Ошибка прав",
                "Не удалось сменить гендерные роли. Проверьте права бота и иерархию ролей.",
            )

        await self.view.show_confirmation(
            interaction,
            (
                f"Вы успешно сменили гендер на: **{new_label}** ({new_role.mention})\n\n"
                f"• **Пользователь:** {target.mention} (`{target.id}`)"
            ),
        )

        spawn_background(
            send_mod_log(
                guild=guild,
                thread_id=cfg.get("log_gender_thread_id"),
                card_title="Модерация • Смена гендера",
                body=(
                    f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                    f"• **Новый гендер:** {new_role.mention} ({new_label})\n"
                    f"• **Модератор:** {interaction.user.mention} (`{interaction.user.id}`)"
                ),
                target_user=target,
            ),
            label="switch_gender_log",
        )


class ActionPanelView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, target: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.target = target
        self.confirmation_title: str | None = None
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
        if not (can_use_support(interaction.user, cfg) or can_use_moderator(interaction.user, cfg)):
            await send_error_card(interaction, "Доступ закрыт", "У вас больше нет прав стаффа для этой панели.")
            return False
        return True

    async def build(self):
        self.clear_items()
        member = self.guild.get_member(self.target.id) or self.target

        if self.confirmation_body is not None:
            title = self.confirmation_title or "Действие выполнено"
            self.add_item(
                self.build_container(
                    title,
                    self.confirmation_body,
                    member,
                    BackToActionPanelRow(),
                )
            )
            return

        cfg = await get_mod_config(self.guild.id)
        active_punishments = await get_user_active_punishments(self.guild.id, member.id)

        by_type: dict[str, dict] = {}
        warn_count = 0
        nearest_warn_exp: int | None = None
        for item in active_punishments:
            pt = item["punishment_type"]
            if pt == PUNISHMENT_WARN:
                warn_count += 1
                exp = item.get("expires_at")
                if exp and (nearest_warn_exp is None or exp < nearest_warn_exp):
                    nearest_warn_exp = exp
            else:
                by_type[pt] = item

        def _fmt_status(ptype: str) -> str:
            rec = by_type.get(ptype)
            if rec:
                exp = rec.get("expires_at")
                return f"До <t:{exp}:f>" if exp else "Навсегда"
            role_col = PUNISHMENT_ROLE_COLUMNS.get(ptype)
            rid = cfg.get(role_col) if role_col else None
            if rid and isinstance(member, discord.Member) and any(r.id == rid for r in member.roles):
                return "Активно"
            return "Нет"

        created_ts = int(member.created_at.timestamp())
        joined_ts = int(member.joined_at.timestamp()) if isinstance(member, discord.Member) and member.joined_at else None
        joined_str = f"<t:{joined_ts}:f>" if joined_ts else "Неизвестно"
        device_str = detect_device(member) if isinstance(member, discord.Member) else "Неизвестное устройство"

        warn_line = f"{warn_count}/3"
        if warn_count > 0 and nearest_warn_exp:
            warn_line += f" (ближайшее до <t:{nearest_warn_exp}:f>)"

        header_text = (
            "**Выбранный пользователь:**\n"
            f"- {member.mention}\n"
            f"- {member.name}\n"
            f"- `{member.id}`"
        )
        info_text = (
            "**Информация о пользователе:**\n"
            f"- Создал аккаунт: <t:{created_ts}:f>\n"
            f"- Зашёл на сервер: {joined_str}\n"
            f"- Устройство: {device_str}"
        )
        denial_status = _fmt_status(PUNISHMENT_DENIAL)
        denial_line = f"\nНедопуск: {denial_status}" if denial_status != "Нет" else ""
        punish_text = (
            "**Активные наказания:**\n"
            f"Замечание: {_fmt_status(PUNISHMENT_REMARK)}\n"
            f"Текстовый мут: {_fmt_status(PUNISHMENT_CMUTE)}\n"
            f"Голосовой мут: {_fmt_status(PUNISHMENT_VMUTE)}\n"
            f"Предупреждений: {warn_line}\n"
            f"Блокировка: {_fmt_status(PUNISHMENT_BAN)}{denial_line}"
        )

        removable_types: list[str] = []
        for pt in (PUNISHMENT_BAN, PUNISHMENT_CMUTE, PUNISHMENT_VMUTE, PUNISHMENT_REMARK, PUNISHMENT_DENIAL):
            if _fmt_status(pt) != "Нет":
                removable_types.append(pt)
        if warn_count > 0:
            removable_types.append(PUNISHMENT_WARN)

        caller_member = self.guild.get_member(self.caller.id) or self.caller
        is_sup = isinstance(caller_member, discord.Member) and can_use_support(caller_member, cfg)
        is_mod = isinstance(caller_member, discord.Member) and can_use_moderator(caller_member, cfg)

        rows: list[discord.ui.ActionRow] = []
        if is_sup:
            rows.append(SupportVerifyRow())
        if is_mod:
            rows.append(IssuePunishmentSelectRow())
            rows.append(RemovePunishmentSelectRow(removable_types))
            rows.append(ModeratorExtraRow())

        items: list[discord.ui.Item] = [
            discord.ui.Section(
                discord.ui.TextDisplay(header_text),
                accessory=discord.ui.Thumbnail(member.display_avatar.url),
            ),
            discord.ui.Separator(),
            discord.ui.TextDisplay(info_text),
            discord.ui.Separator(),
            discord.ui.TextDisplay(punish_text),
        ]
        if rows:
            items.append(discord.ui.Separator())
            items.extend(rows)

        self.add_item(discord.ui.Container(*items, accent_color=None))

    async def show_confirmation(
        self,
        interaction: discord.Interaction,
        body: str,
        title: str = "Действие выполнено",
    ):
        self.confirmation_title = title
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


class ActionCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.expiry_loop.start()

    def cog_unload(self):
        self.expiry_loop.cancel()

    @tasks.loop(seconds=15)
    async def expiry_loop(self):
        try:
            now = int(time.time())
            async with db_session(MOD_DB) as db:
                await db.execute("BEGIN IMMEDIATE")
                async with db.execute(
                    '''
                    SELECT * FROM active_punishments
                    WHERE active = 1 AND expires_at IS NOT NULL AND expires_at <= ?
                    ''',
                    (now,),
                ) as cur:
                    expired_rows = [dict(r) for r in await cur.fetchall()]

                if not expired_rows:
                    await db.commit()
                    return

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
                        still_active = await has_active_punishment_of_type(guild.id, row["user_id"], ptype)
                        if not still_active:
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
                    print(f"[Moderation expiry_loop row error: id={row.get('id')}]")
                    traceback.print_exc()
        except Exception:
            print("[Moderation expiry_loop fatal error]")
            traceback.print_exc()

    @expiry_loop.before_loop
    async def before_expiry_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="action", description="Панель взаимодействия с пользователем (верификация / наказания)")
    @app_commands.describe(user="Выберите пользователя сервера")
    async def action_cmd(self, interaction: discord.Interaction, user: discord.Member):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return

        if not await safe_defer(interaction, ephemeral=True):
            return

        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(
                interaction,
                "Доступ ограничен",
                "Вы находитесь в карантине анти-нюка и не можете использовать `/action`.",
            )

        cfg = await get_mod_config(interaction.guild.id)
        if not (can_use_support(interaction.user, cfg) or can_use_moderator(interaction.user, cfg)):
            return await send_error_card(
                interaction,
                "Доступ закрыт",
                "Команда `/action` доступна только стаффу веток **Support** и **Moderation**.",
            )

        if user.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя применить `/action` к боту.")

        view = ActionPanelView(interaction.guild, interaction.user, user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(ActionCog(bot))
