import time
import discord
from core.permissions import has_category_access
from core.style import NorisLayout, safe_defer, send_error_card
from bots.moderation.constants import BRANCH_MODERATION, BRANCH_SUPPORT
from bots.moderation.db import (
    end_active_vacations_for_user,
    ensure_staff_profile,
    get_active_approved_vacation,
    get_current_week_day_keys,
    get_mod_config,
    get_staff_profile,
    get_staff_week_activity,
    increment_staff_stat,
    update_staff_profile_fields,
)

BRANCH_META: dict[str, dict[str, str]] = {
    BRANCH_MODERATION: {
        "title": "Moderator",
        "branch_ru": "Модерация",
        "stats_heading": "Статистика модератора:",
        "code": "MID",
        "role_col": "moderator_role_id",
        "setup_cmd": "/mod-setup",
        "vacation_log_col": "log_mod_vacation_thread_id",
        "setup_perm": "moderation",
        "manage_perm": "mod_manage",
    },
    BRANCH_SUPPORT: {
        "title": "Support",
        "branch_ru": "Саппорты",
        "stats_heading": "Статистика саппорта:",
        "code": "SID",
        "role_col": "support_role_id",
        "setup_cmd": "/sup-setup",
        "vacation_log_col": "log_sup_vacation_thread_id",
        "setup_perm": "support",
        "manage_perm": "sup_manage",
    },
}

STATUS_BADGES = {
    "Активен": "🟢 Активен",
    "Неактивен": "⚪ Неактивен",
    "В отпуске": "🟡 В отпуске",
}


def format_voice_short(seconds: int) -> str:
    total_minutes = max(0, int(seconds)) // 60
    hours, minutes = divmod(total_minutes, 60)
    if hours > 0:
        return f"{hours}ч {minutes}м"
    return f"{minutes}м"


def member_has_branch_role(member: discord.Member, cfg: dict, branch: str) -> bool:
    role_col = BRANCH_META[branch]["role_col"]
    role_id = cfg.get(role_col)
    return bool(role_id and any(r.id == role_id for r in member.roles))


async def resolve_staff_status(
    guild_id: int,
    user_id: int,
    branch: str,
    *,
    has_role: bool,
    profile: dict | None = None,
) -> tuple[str, str, dict | None]:
    """
    Автоматически определяет статус сотрудника:
    - Если стоит на ветке и есть одобренный активный отпуск -> 'В отпуске'
    - Иначе если стоит на ветке -> 'Активен'
    - Иначе -> 'Неактивен'
    Возвращает (status_raw, status_display, active_vacation_or_None).
    """
    active_vac = await get_active_approved_vacation(guild_id, user_id, branch) if has_role else None
    if has_role and active_vac:
        status_raw = "В отпуске"
        ends_at = active_vac.get("ends_at")
        ends_suffix = f" (до <t:{int(ends_at)}:f>)" if ends_at else ""
        status_display = f"{STATUS_BADGES[status_raw]}{ends_suffix}"
    elif has_role:
        status_raw = "Активен"
        status_display = STATUS_BADGES[status_raw]
    else:
        status_raw = "Неактивен"
        status_display = STATUS_BADGES[status_raw]

    if profile is not None and profile.get("status") != status_raw:
        await update_staff_profile_fields(guild_id, user_id, branch, status=status_raw)

    return status_raw, status_display, active_vac


def _format_calendar_block(branch: str, week_pairs: list[tuple[str, str]], activity_map: dict[str, dict]) -> str:
    if branch == BRANCH_MODERATION:
        cells = [
            f"{label}: {activity_map.get(dk, {}).get('points', 0)} пт."
            for label, dk in week_pairs
        ]
    else:
        cells = [
            f"{label}: {format_voice_short(activity_map.get(dk, {}).get('voice_seconds', 0))}"
            for label, dk in week_pairs
        ]

    return (
        "```\n"
        + "  │  ".join(cells[:4])
        + "\n"
        + "  │  ".join(cells[4:])
        + "\n```"
    )


async def build_staff_profile_view(
    guild: discord.Guild,
    target: discord.abc.User,
    branch: str,
    profile: dict,
    *,
    has_role: bool = True,
) -> NorisLayout:
    """Чистая карточка профиля стаффа на Discord Components V2 (без кнопок и с автостатусом)."""
    meta = BRANCH_META[branch]
    now = int(time.time())
    joined_at = int(profile.get("joined_at") or now)
    days_on_branch = max(0, (now - joined_at) // 86400)
    staff_num = int(profile.get("staff_number") or 0)
    voice_str = format_voice_short(int(profile.get("voice_seconds") or 0))

    _, status_display, _ = await resolve_staff_status(
        guild.id,
        target.id,
        branch,
        has_role=has_role,
        profile=profile,
    )

    week_pairs = get_current_week_day_keys()
    activity_map = await get_staff_week_activity(guild.id, target.id, branch, [dk for _, dk in week_pairs])
    calendar_block = _format_calendar_block(branch, week_pairs, activity_map)

    role_note = "" if has_role else "\n-# ⚠️ Пользователь сейчас не состоит на ветке (архивный профиль)"

    header_text = (
        f"### Noris • Профиль {meta['title']}\n"
        f"• **Пользователь:** {target.mention} (`{target.name}`)\n"
        f"• **ID:** `{target.id}` • **{meta['code']}:** `#{staff_num}`\n"
        f"• **Статус:** {status_display}\n"
        f"• **Дней на ветке:** `{days_on_branch}` (с <t:{joined_at}:D>)"
        f"{role_note}"
    )

    if branch == BRANCH_MODERATION:
        stats_text = (
            "**Основные показатели:**\n"
            f"• **Поинты:** `{profile.get('points', 0)}` • **Зарплата:** `{profile.get('salary', 0)}`\n"
            f"• **Выговоры:** `{profile.get('warns', 0)}/3` • **Времени онлайн:** `{voice_str}`\n\n"
            "**Статистика модерации:**\n"
            f"• **Выдано банов:** `{profile.get('bans_count', 0)}`\n"
            f"• **Голосовые муты:** `{profile.get('voice_mutes_count', 0)}` • **Текстовые муты:** `{profile.get('text_mutes_count', 0)}`\n"
            f"• **Выдано замечаний:** `{profile.get('remarks_count', 0)}` • **Выдано отстранений:** `{profile.get('suspensions_count', 0)}`\n"
            f"• **Принято вызовов:** `{profile.get('calls_count', 0)}` • **Принято репортов:** `{profile.get('reports_count', 0)}`"
        )
    else:
        rating_val = float(profile.get("rating", 5.0))
        stats_text = (
            "**Основные показатели:**\n"
            f"• **Уровень:** `{profile.get('level', 1)}` • **SupCoins:** `{profile.get('supcoins', 0)}` • **Рейтинг:** `{rating_val:.1f}`\n"
            f"• **Зарплата:** `{profile.get('salary', 0)}` • **Выговоры:** `{profile.get('warns', 0)}/3` • **Времени онлайн:** `{voice_str}`\n\n"
            "**Статистика саппорта:**\n"
            f"• **Верификации:** `{profile.get('verifications_count', 0)}`\n"
            f"• **Недопуски:** `{profile.get('denials_count', 0)}`\n"
            f"• **Принятые тикеты:** `{profile.get('tickets_count', 0)}`"
        )

    calendar_text = f"**Календарь нормы (Пн–Вс):**\n{calendar_block}"

    view = NorisLayout(timeout=None)
    items: list[discord.ui.Item] = [
        discord.ui.Section(
            discord.ui.TextDisplay(header_text),
            accessory=discord.ui.Thumbnail(target.display_avatar.url),
        ),
        discord.ui.Separator(),
        discord.ui.TextDisplay(stats_text),
        discord.ui.Separator(),
        discord.ui.TextDisplay(calendar_text),
    ]
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


async def handle_profile_command(
    bot: discord.Client,
    interaction: discord.Interaction,
    branch: str,
    user: discord.User | None,
):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return

    if not await safe_defer(interaction, ephemeral=False):
        return

    target = user or interaction.user
    if target.bot:
        return await send_error_card(interaction, "Ошибка", "У ботов нет профиля стаффа.")

    guild = interaction.guild
    cfg = await get_mod_config(guild.id)
    member = guild.get_member(target.id)
    has_role = bool(member and member_has_branch_role(member, cfg, branch))
    meta = BRANCH_META[branch]

    profile = await get_staff_profile(guild.id, target.id, branch)
    if profile is None:
        if has_role:
            profile = await ensure_staff_profile(guild.id, target.id, branch)
        else:
            return await send_error_card(
                interaction,
                "Профиль не найден",
                f"У пользователя {target.mention} нет роли **{meta['title']}** и сохранённого профиля в этой ветке.",
            )

    voice_cog = bot.get_cog("StaffVoiceTrackerCog")
    if member and has_role and voice_cog is not None and hasattr(voice_cog, "flush_single_member"):
        await voice_cog.flush_single_member(guild, member)
        profile = await ensure_staff_profile(guild.id, target.id, branch)

    view = await build_staff_profile_view(
        guild,
        member or target,
        branch,
        profile,
        has_role=has_role,
    )
    await interaction.followup.send(view=view)


# ==============================================================================
# Staff Management UI (Components V2) — /mod-manage и /sup-manage
# ==============================================================================

class ManageCurrencyModal(discord.ui.Modal, title="Управление валютой"):
    def __init__(self, panel: "StaffManagePanelView", current_profile: dict):
        super().__init__()
        self.panel = panel
        self.is_mod = panel.branch == BRANCH_MODERATION

        if self.is_mod:
            self.f_primary = discord.ui.TextInput(
                label="Поинты (+50, -20 или новое число)",
                placeholder=f"Текущее значение: {current_profile.get('points', 0)} (пусто = без изменений)",
                required=False,
                max_length=16,
            )
        else:
            self.f_primary = discord.ui.TextInput(
                label="SupCoins (+50, -20 или новое число)",
                placeholder=f"Текущее значение: {current_profile.get('supcoins', 0)} (пусто = без изменений)",
                required=False,
                max_length=16,
            )

        self.f_salary = discord.ui.TextInput(
            label="Зарплата (+500, -100 или новое число)",
            placeholder=f"Текущее значение: {current_profile.get('salary', 0)} (пусто = без изменений)",
            required=False,
            max_length=16,
        )
        self.add_item(self.f_primary)
        self.add_item(self.f_salary)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return

        meta = BRANCH_META[self.panel.branch]
        if not await has_category_access(guild, interaction.user, meta["manage_perm"]):
            return await send_error_card(interaction, "Нет доступа", "Ваш доступ к управлению веткой отозван.")

        branch = self.panel.branch
        target_id = self.panel.target.id
        primary_field = "points" if self.is_mod else "supcoins"
        primary_label = "Поинты" if self.is_mod else "SupCoins"

        raw_primary = self.f_primary.value.strip()
        raw_salary = self.f_salary.value.strip()
        if not raw_primary and not raw_salary:
            return await self.panel.refresh(interaction)

        updates: dict[str, int] = {}
        deltas: list[tuple[str, int]] = []

        try:
            if raw_primary:
                if raw_primary.startswith(("+", "-")):
                    deltas.append((primary_field, int(raw_primary)))
                else:
                    val = int(raw_primary)
                    if val < 0:
                        raise ValueError(f"{primary_label} не могут быть отрицательными.")
                    updates[primary_field] = val

            if raw_salary:
                if raw_salary.startswith(("+", "-")):
                    deltas.append(("salary", int(raw_salary)))
                else:
                    sal = int(raw_salary)
                    if sal < 0:
                        raise ValueError("Зарплата не может быть отрицательной.")
                    updates["salary"] = sal
        except ValueError as exc:
            return await send_error_card(
                interaction,
                "Некорректное значение",
                str(exc) if str(exc) else "Укажите целое число (например `100`, `+50` или `-20`).",
            )

        for field, delta in deltas:
            await increment_staff_stat(guild.id, target_id, branch, field, delta)
        if updates:
            await update_staff_profile_fields(guild.id, target_id, branch, **updates)

        self.panel.notice = "Баланс валюты обновлён."
        await self.panel.refresh(interaction)


class ManagePrimaryRow(discord.ui.ActionRow["StaffManagePanelView"]):
    def __init__(self, *, on_branch: bool, has_archive: bool):
        super().__init__()
        if on_branch:
            btn_pos = discord.ui.Button(
                label="Снять с должности",
                style=discord.ButtonStyle.danger,
            )
            btn_pos.callback = self.on_remove_position
        else:
            btn_pos = discord.ui.Button(
                label="Вернуть на должность" if has_archive else "Поставить на должность",
                style=discord.ButtonStyle.success,
            )
            btn_pos.callback = self.on_assign_position

        btn_currency = discord.ui.Button(
            label="Управление валютой",
            style=discord.ButtonStyle.primary,
            disabled=(not on_branch),
        )
        btn_currency.callback = self.on_manage_currency

        self.add_item(btn_pos)
        self.add_item(btn_currency)

    async def on_assign_position(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        target = guild.get_member(self.view.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")

        branch = self.view.branch
        meta = BRANCH_META[branch]
        cfg = await get_mod_config(guild.id)
        role_id = cfg.get(meta["role_col"])
        role = guild.get_role(role_id) if role_id else None

        if not role:
            return await send_error_card(
                interaction,
                "Роль не настроена",
                f"Роль **{meta['title']}** не настроена. Задайте её в `{meta['setup_cmd']}`.",
            )
        if role >= guild.me.top_role:
            return await send_error_card(
                interaction,
                "Ошибка иерархии",
                f"Роль {role.mention} находится выше или на одном уровне с ролью бота. Поднимите роль бота выше.",
            )

        try:
            if role not in target.roles:
                await target.add_roles(role, reason=f"Назначение на должность {meta['title']} от {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(
                interaction,
                "Ошибка прав",
                f"Не удалось выдать роль {role.mention}. Проверьте права бота («Управление ролями»).",
            )

        profile = await ensure_staff_profile(guild.id, target.id, branch)
        await update_staff_profile_fields(guild.id, target.id, branch, status="Активен")
        self.view.notice = (
            f"Пользователь {target.mention} назначен на должность **{meta['title']}** "
            f"(`{meta['code']} #{profile['staff_number']}`), выдана роль {role.mention}."
        )
        await self.view.refresh(interaction)

    async def on_remove_position(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        target = guild.get_member(self.view.target.id)
        branch = self.view.branch
        meta = BRANCH_META[branch]
        cfg = await get_mod_config(guild.id)
        role_id = cfg.get(meta["role_col"])
        role = guild.get_role(role_id) if role_id else None

        if target and role and role in target.roles:
            if role >= guild.me.top_role:
                return await send_error_card(
                    interaction,
                    "Ошибка иерархии",
                    f"Не удалось снять роль {role.mention}, так как она выше или на одном уровне с ролью бота.",
                )
            try:
                await target.remove_roles(role, reason=f"Снятие с должности {meta['title']} от {interaction.user}")
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(
                    interaction,
                    "Ошибка прав",
                    f"Не удалось снять роль {role.mention}. Проверьте права бота.",
                )

        await end_active_vacations_for_user(guild.id, self.view.target.id, branch)
        existing = await get_staff_profile(guild.id, self.view.target.id, branch)
        if existing:
            await update_staff_profile_fields(guild.id, self.view.target.id, branch, status="Неактивен")

        self.view.notice = f"Пользователь {self.view.target.mention} снят с должности **{meta['title']}**."
        await self.view.refresh(interaction)

    async def on_manage_currency(self, interaction: discord.Interaction):
        profile = await ensure_staff_profile(interaction.guild.id, self.view.target.id, self.view.branch)
        await interaction.response.send_modal(ManageCurrencyModal(self.view, profile))


class ManageSecondaryRow(discord.ui.ActionRow["StaffManagePanelView"]):
    def __init__(self, *, on_branch: bool, on_vacation: bool):
        super().__init__()
        btn_warns = discord.ui.Button(
            label="Управление выговорами",
            style=discord.ButtonStyle.secondary,
            disabled=(not on_branch),
        )
        btn_warns.callback = self.on_open_warns
        self.add_item(btn_warns)

        if on_branch and on_vacation:
            btn_end_vac = discord.ui.Button(
                label="Завершить отпуск",
                style=discord.ButtonStyle.secondary,
            )
            btn_end_vac.callback = self.on_end_vacation
            self.add_item(btn_end_vac)

    async def on_open_warns(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.mode = "warns"
        self.view.notice = None
        await self.view.refresh(interaction)

    async def on_end_vacation(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        await end_active_vacations_for_user(interaction.guild.id, self.view.target.id, self.view.branch)
        await update_staff_profile_fields(interaction.guild.id, self.view.target.id, self.view.branch, status="Активен")
        self.view.notice = "Отпуск сотрудника завершён досрочно, статус возвращён на **Активен**."
        await self.view.refresh(interaction)


class ManageWarnsRow(discord.ui.ActionRow["StaffManagePanelView"]):
    def __init__(self, current_warns: int):
        super().__init__()
        btn_add = discord.ui.Button(
            label="Выдать выговор (+1)",
            style=discord.ButtonStyle.danger,
            disabled=(current_warns >= 3),
        )
        btn_add.callback = self.on_add_warn

        btn_sub = discord.ui.Button(
            label="Снять выговор (-1)",
            style=discord.ButtonStyle.success,
            disabled=(current_warns <= 0),
        )
        btn_sub.callback = self.on_sub_warn

        btn_back = discord.ui.Button(
            label="Назад",
            style=discord.ButtonStyle.secondary,
        )
        btn_back.callback = self.on_back

        self.add_item(btn_add)
        self.add_item(btn_sub)
        self.add_item(btn_back)

    async def on_add_warn(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        profile = await ensure_staff_profile(interaction.guild.id, self.view.target.id, self.view.branch)
        new_val = min(3, int(profile.get("warns", 0)) + 1)
        await update_staff_profile_fields(interaction.guild.id, self.view.target.id, self.view.branch, warns=new_val)
        self.view.notice = f"Выдан выговор. Текущий счётчик: `{new_val}/3`."
        await self.view.refresh(interaction)

    async def on_sub_warn(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        profile = await ensure_staff_profile(interaction.guild.id, self.view.target.id, self.view.branch)
        new_val = max(0, int(profile.get("warns", 0)) - 1)
        await update_staff_profile_fields(interaction.guild.id, self.view.target.id, self.view.branch, warns=new_val)
        self.view.notice = f"Выговор снят. Текущий счётчик: `{new_val}/3`."
        await self.view.refresh(interaction)

    async def on_back(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.mode = "main"
        self.view.notice = None
        await self.view.refresh(interaction)


class StaffManagePanelView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, target: discord.Member, branch: str):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.target = target
        self.branch = branch
        self.mode = "main"  # "main" | "warns"
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        meta = BRANCH_META[self.branch]
        if not await has_category_access(interaction.guild, interaction.user, meta["manage_perm"]):
            await send_error_card(interaction, "Нет доступа", "Ваш доступ к управлению этой веткой отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        meta = BRANCH_META[self.branch]
        cfg = await get_mod_config(self.guild.id)
        member = self.guild.get_member(self.target.id) or self.target
        on_branch = isinstance(member, discord.Member) and member_has_branch_role(member, cfg, self.branch)

        profile = await get_staff_profile(self.guild.id, member.id, self.branch)
        if on_branch and profile is None:
            profile = await ensure_staff_profile(self.guild.id, member.id, self.branch)

        _, status_display, active_vac = await resolve_staff_status(
            self.guild.id,
            member.id,
            self.branch,
            has_role=on_branch,
            profile=profile,
        )

        if not on_branch:
            self.mode = "main"

        header_text = (
            "### Выбранный пользователь:\n"
            f"- {member.mention}\n"
            f"- {member.name}\n"
            f"- {member.id}"
        )

        notice_suffix = f"\n\n> {self.notice}" if self.notice else ""

        if self.mode == "warns" and on_branch and profile is not None:
            cur_warns = int(profile.get("warns", 0))
            body_text = (
                "### Управление выговорами:\n\n"
                f"• **Текущие выговоры:** `{cur_warns}/3`"
                f"{notice_suffix}"
            )
            rows: list[discord.ui.ActionRow] = [ManageWarnsRow(cur_warns)]
        else:
            if not on_branch or profile is None:
                body_text = (
                    f"### {meta['stats_heading']}\n\n"
                    "```\nСтатистика недоступна\n```"
                    f"{notice_suffix}"
                )
            else:
                now = int(time.time())
                joined_at = int(profile.get("joined_at") or now)
                days_on_branch = max(0, (now - joined_at) // 86400)
                voice_str = format_voice_short(int(profile.get("voice_seconds") or 0))

                if self.branch == BRANCH_MODERATION:
                    stats_lines = (
                        f"• **{meta['code']}:** `#{profile['staff_number']}` • **Статус:** {status_display} • **Дней:** `{days_on_branch}`\n"
                        f"• **Поинты:** `{profile.get('points', 0)}` • **Зарплата:** `{profile.get('salary', 0)}` • **Выговоры:** `{profile.get('warns', 0)}/3`\n"
                        f"• **Онлайн:** `{voice_str}` • **Баны:** `{profile.get('bans_count', 0)}` • **Муты (Г/Т):** `{profile.get('voice_mutes_count', 0)}/{profile.get('text_mutes_count', 0)}`\n"
                        f"• **Замечания:** `{profile.get('remarks_count', 0)}` • **Отстранения:** `{profile.get('suspensions_count', 0)}` • **Вызовы / Репорты:** `{profile.get('calls_count', 0)}/{profile.get('reports_count', 0)}`"
                    )
                else:
                    rating_val = float(profile.get("rating", 5.0))
                    stats_lines = (
                        f"• **{meta['code']}:** `#{profile['staff_number']}` • **Статус:** {status_display} • **Дней:** `{days_on_branch}`\n"
                        f"• **Уровень:** `{profile.get('level', 1)}` • **SupCoins:** `{profile.get('supcoins', 0)}` • **Рейтинг:** `{rating_val:.1f}`\n"
                        f"• **Зарплата:** `{profile.get('salary', 0)}` • **Выговоры:** `{profile.get('warns', 0)}/3` • **Онлайн:** `{voice_str}`\n"
                        f"• **Верификации:** `{profile.get('verifications_count', 0)}` • **Недопуски:** `{profile.get('denials_count', 0)}` • **Тикеты:** `{profile.get('tickets_count', 0)}`"
                    )

                body_text = (
                    f"### {meta['stats_heading']}\n\n"
                    f"{stats_lines}"
                    f"{notice_suffix}"
                )

            rows = [
                ManagePrimaryRow(on_branch=on_branch, has_archive=(profile is not None)),
                ManageSecondaryRow(on_branch=on_branch, on_vacation=(active_vac is not None)),
            ]

        items: list[discord.ui.Item] = [
            discord.ui.Section(
                discord.ui.TextDisplay(header_text),
                accessory=discord.ui.Thumbnail(member.display_avatar.url),
            ),
            discord.ui.Separator(),
            discord.ui.TextDisplay(body_text),
            discord.ui.Separator(),
            *rows,
        ]
        self.add_item(discord.ui.Container(*items, accent_color=None))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


async def handle_manage_command(interaction: discord.Interaction, user: discord.Member, branch: str):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return
    if not await safe_defer(interaction, ephemeral=True):
        return
    if user.bot:
        return await send_error_card(interaction, "Ошибка", "Нельзя управлять ботом как сотрудником стаффа.")

    view = StaffManagePanelView(interaction.guild, interaction.user, user, branch)
    await view.build()
    await interaction.followup.send(view=view, ephemeral=True)
