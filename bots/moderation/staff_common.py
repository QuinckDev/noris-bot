import time
import discord
from core.permissions import has_category_access, is_user_quarantined
from core.style import NorisLayout, safe_defer, send_error_card
from bots.moderation.constants import BRANCH_MODERATION, BRANCH_SUPPORT
from bots.moderation.db import (
    ensure_staff_profile,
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
        "code": "MID",
        "role_col": "moderator_role_id",
        "setup_cmd": "/mod-setup",
        "permission_cat": "moderation",
    },
    BRANCH_SUPPORT: {
        "title": "Support",
        "branch_ru": "Саппорты",
        "code": "SID",
        "role_col": "support_role_id",
        "setup_cmd": "/sup-setup",
        "permission_cat": "support",
    },
}

STAFF_STATUSES = ["Активен", "Неактивен", "В отпуске"]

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
    """Строит чистую карточку профиля стаффа на Discord Components V2 (без кнопок и без устников)."""
    meta = BRANCH_META[branch]
    now = int(time.time())
    joined_at = int(profile.get("joined_at") or now)
    days_on_branch = max(0, (now - joined_at) // 86400)
    staff_num = int(profile.get("staff_number") or 0)
    status_raw = str(profile.get("status") or "Неактивен")
    status_display = STATUS_BADGES.get(status_raw, status_raw)
    voice_str = format_voice_short(int(profile.get("voice_seconds") or 0))

    week_pairs = get_current_week_day_keys()
    activity_map = await get_staff_week_activity(guild.id, target.id, branch, [dk for _, dk in week_pairs])
    calendar_block = _format_calendar_block(branch, week_pairs, activity_map)

    role_note = "" if has_role else "\n-# ⚠️ Роль ветки сейчас отсутствует у пользователя (архивный профиль)"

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
    is_quarantined = await is_user_quarantined(guild.id, interaction.user.id)
    can_manage = (not is_quarantined) and await has_category_access(guild, interaction.user, meta["permission_cat"])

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

    # Подхватим накопленный онлайн из трекера войса, если ког загружен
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

class ManageStaffModal(discord.ui.Modal):
    def __init__(self, panel: "StaffManagePanelView", mode: str, current_profile: dict):
        self.panel = panel
        self.mode = mode

        if mode == "economy":
            title = "Поинты и зарплата" if panel.branch == BRANCH_MODERATION else "Уровень, SupCoins и ЗП"
        elif mode == "warns":
            title = "Управление выговорами"
        else:
            title = "Счётчики активности"

        super().__init__(title=title)

        if mode == "economy":
            if panel.branch == BRANCH_MODERATION:
                self.f_points = discord.ui.TextInput(
                    label="Поинты (+50, -20 или новое число)",
                    placeholder="Оставьте пустым, чтобы не менять",
                    required=False,
                    max_length=16,
                )
                self.f_salary = discord.ui.TextInput(
                    label="Зарплата (новое значение)",
                    default=str(current_profile.get("salary", 0)),
                    required=False,
                    max_length=16,
                )
                self.add_item(self.f_points)
                self.add_item(self.f_salary)
            else:
                self.f_level = discord.ui.TextInput(
                    label="Уровень (целое число >= 1)",
                    default=str(current_profile.get("level", 1)),
                    required=False,
                    max_length=8,
                )
                self.f_supcoins = discord.ui.TextInput(
                    label="SupCoins (+10, -5 или новое число)",
                    placeholder="Оставьте пустым, чтобы не менять",
                    required=False,
                    max_length=16,
                )
                self.f_rating = discord.ui.TextInput(
                    label="Рейтинг (от 0.0 до 5.0)",
                    default=f"{float(current_profile.get('rating', 5.0)):.1f}",
                    required=False,
                    max_length=8,
                )
                self.f_salary = discord.ui.TextInput(
                    label="Зарплата (новое значение)",
                    default=str(current_profile.get("salary", 0)),
                    required=False,
                    max_length=16,
                )
                self.add_item(self.f_level)
                self.add_item(self.f_supcoins)
                self.add_item(self.f_rating)
                self.add_item(self.f_salary)

        elif mode == "warns":
            self.f_warns = discord.ui.TextInput(
                label="Выговоры (от 0 до 3)",
                default=str(current_profile.get("warns", 0)),
                required=True,
                max_length=4,
            )
            self.add_item(self.f_warns)

        else:
            if panel.branch == BRANCH_MODERATION:
                self.f_calls = discord.ui.TextInput(
                    label="Принято вызовов",
                    default=str(current_profile.get("calls_count", 0)),
                    required=True,
                    max_length=10,
                )
                self.f_reports = discord.ui.TextInput(
                    label="Принято репортов",
                    default=str(current_profile.get("reports_count", 0)),
                    required=True,
                    max_length=10,
                )
                self.f_susp = discord.ui.TextInput(
                    label="Выдано отстранений",
                    default=str(current_profile.get("suspensions_count", 0)),
                    required=True,
                    max_length=10,
                )
                self.add_item(self.f_calls)
                self.add_item(self.f_reports)
                self.add_item(self.f_susp)
            else:
                self.f_tickets = discord.ui.TextInput(
                    label="Принятые тикеты",
                    default=str(current_profile.get("tickets_count", 0)),
                    required=True,
                    max_length=10,
                )
                self.f_verif = discord.ui.TextInput(
                    label="Верификации",
                    default=str(current_profile.get("verifications_count", 0)),
                    required=True,
                    max_length=10,
                )
                self.f_denials = discord.ui.TextInput(
                    label="Недопуски",
                    default=str(current_profile.get("denials_count", 0)),
                    required=True,
                    max_length=10,
                )
                self.add_item(self.f_tickets)
                self.add_item(self.f_verif)
                self.add_item(self.f_denials)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return

        meta = BRANCH_META[self.panel.branch]
        if not await has_category_access(guild, interaction.user, meta["permission_cat"]):
            return await send_error_card(interaction, "Нет доступа", "Ваш доступ к управлению веткой отозван.")

        branch = self.panel.branch
        target_id = self.panel.target.id
        updates: dict[str, int | float | str] = {}

        try:
            if self.mode == "economy":
                if branch == BRANCH_MODERATION:
                    raw_pts = self.f_points.value.strip()
                    if raw_pts:
                        if raw_pts.startswith(("+", "-")):
                            await increment_staff_stat(guild.id, target_id, branch, "points", int(raw_pts))
                        else:
                            val = int(raw_pts)
                            if val < 0:
                                raise ValueError("Поинты не могут быть отрицательными.")
                            updates["points"] = val

                    raw_sal = self.f_salary.value.strip()
                    if raw_sal:
                        sal = int(raw_sal)
                        if sal < 0:
                            raise ValueError("Зарплата не может быть отрицательной.")
                        updates["salary"] = sal
                else:
                    raw_lvl = self.f_level.value.strip()
                    if raw_lvl:
                        lvl = int(raw_lvl)
                        if lvl < 1:
                            raise ValueError("Уровень должен быть >= 1.")
                        updates["level"] = lvl

                    raw_sc = self.f_supcoins.value.strip()
                    if raw_sc:
                        if raw_sc.startswith(("+", "-")):
                            await increment_staff_stat(guild.id, target_id, branch, "supcoins", int(raw_sc))
                        else:
                            sc = int(raw_sc)
                            if sc < 0:
                                raise ValueError("SupCoins не могут быть отрицательными.")
                            updates["supcoins"] = sc

                    raw_rat = self.f_rating.value.strip().replace(",", ".")
                    if raw_rat:
                        rat = round(float(raw_rat), 1)
                        if not (0.0 <= rat <= 5.0):
                            raise ValueError("Рейтинг должен быть от 0.0 до 5.0.")
                        updates["rating"] = rat

                    raw_sal = self.f_salary.value.strip()
                    if raw_sal:
                        sal = int(raw_sal)
                        if sal < 0:
                            raise ValueError("Зарплата не может быть отрицательной.")
                        updates["salary"] = sal

            elif self.mode == "warns":
                warns = int(self.f_warns.value.strip())
                if not (0 <= warns <= 3):
                    raise ValueError("Выговоры должны быть в диапазоне от 0 до 3.")
                updates["warns"] = warns

            else:
                if branch == BRANCH_MODERATION:
                    calls = int(self.f_calls.value.strip())
                    reports = int(self.f_reports.value.strip())
                    susp = int(self.f_susp.value.strip())
                    if min(calls, reports, susp) < 0:
                        raise ValueError("Счётчики не могут быть отрицательными.")
                    updates["calls_count"] = calls
                    updates["reports_count"] = reports
                    updates["suspensions_count"] = susp
                else:
                    tickets = int(self.f_tickets.value.strip())
                    verif = int(self.f_verif.value.strip())
                    denials = int(self.f_denials.value.strip())
                    if min(tickets, verif, denials) < 0:
                        raise ValueError("Счётчики не могут быть отрицательными.")
                    updates["tickets_count"] = tickets
                    updates["verifications_count"] = verif
                    updates["denials_count"] = denials
        except ValueError as exc:
            return await send_error_card(
                interaction,
                "Некорректное значение",
                str(exc) if str(exc) else "Проверьте правильность введённых чисел.",
            )

        if updates:
            await update_staff_profile_fields(guild.id, target_id, branch, **updates)

        self.panel.notice = "Данные профиля успешно обновлены."
        await self.panel.refresh(interaction)


class PutOnBranchRow(discord.ui.ActionRow["StaffManagePanelView"]):
    def __init__(self, branch_title: str):
        super().__init__()
        btn = discord.ui.Button(
            label=f"Поставить на ветку ({branch_title})",
            style=discord.ButtonStyle.success,
        )
        btn.callback = self.on_put_on_branch
        self.add_item(btn)

    async def on_put_on_branch(self, interaction: discord.Interaction):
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
                await target.add_roles(role, reason=f"Постановка на ветку {meta['title']} от {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(
                interaction,
                "Ошибка прав",
                f"Не удалось выдать роль {role.mention}. Проверьте права бота («Управление ролями»).",
            )

        profile = await ensure_staff_profile(guild.id, target.id, branch)
        await update_staff_profile_fields(guild.id, target.id, branch, status="Активен")
        self.view.notice = (
            f"Пользователь {target.mention} поставлен на ветку **{meta['title']}** "
            f"(`{meta['code']} #{profile['staff_number']}`), выдана роль {role.mention}."
        )
        await self.view.refresh(interaction)


class ManageStatusRow(discord.ui.ActionRow["StaffManagePanelView"]):
    def __init__(self, current_status: str):
        super().__init__()
        options = [
            discord.SelectOption(label=st, value=st, default=(st == current_status))
            for st in STAFF_STATUSES
        ]
        sel = discord.ui.Select(placeholder="Изменить статус сотрудника...", options=options)
        sel.callback = self.on_status
        self.add_item(sel)

    async def on_status(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        new_status = interaction.data["values"][0]
        if new_status not in STAFF_STATUSES:
            return
        await update_staff_profile_fields(
            interaction.guild.id,
            self.view.target.id,
            self.view.branch,
            status=new_status,
        )
        self.view.notice = f"Статус изменён на **{new_status}**."
        await self.view.refresh(interaction)


class ManageActionsRow(discord.ui.ActionRow["StaffManagePanelView"]):
    def __init__(self, branch: str):
        super().__init__()
        btn_econ = discord.ui.Button(
            label="Поинты / Зарплата" if branch == BRANCH_MODERATION else "Уровень / SupCoins / ЗП",
            style=discord.ButtonStyle.secondary,
        )
        btn_econ.callback = self.on_econ
        self.add_item(btn_econ)

        btn_warns = discord.ui.Button(
            label="Выговоры",
            style=discord.ButtonStyle.secondary,
        )
        btn_warns.callback = self.on_warns
        self.add_item(btn_warns)

        btn_cnt = discord.ui.Button(
            label="Счётчики",
            style=discord.ButtonStyle.secondary,
        )
        btn_cnt.callback = self.on_counters
        self.add_item(btn_cnt)

        btn_remove = discord.ui.Button(
            label="Снять с ветки",
            style=discord.ButtonStyle.danger,
        )
        btn_remove.callback = self.on_remove_from_branch
        self.add_item(btn_remove)

    async def on_econ(self, interaction: discord.Interaction):
        profile = await ensure_staff_profile(interaction.guild.id, self.view.target.id, self.view.branch)
        await interaction.response.send_modal(ManageStaffModal(self.view, "economy", profile))

    async def on_warns(self, interaction: discord.Interaction):
        profile = await ensure_staff_profile(interaction.guild.id, self.view.target.id, self.view.branch)
        await interaction.response.send_modal(ManageStaffModal(self.view, "warns", profile))

    async def on_counters(self, interaction: discord.Interaction):
        profile = await ensure_staff_profile(interaction.guild.id, self.view.target.id, self.view.branch)
        await interaction.response.send_modal(ManageStaffModal(self.view, "counters", profile))

    async def on_remove_from_branch(self, interaction: discord.Interaction):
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
                await target.remove_roles(role, reason=f"Снятие с ветки {meta['title']} от {interaction.user}")
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(
                    interaction,
                    "Ошибка прав",
                    f"Не удалось снять роль {role.mention}. Проверьте права бота.",
                )

        existing = await get_staff_profile(guild.id, self.view.target.id, branch)
        if existing:
            await update_staff_profile_fields(guild.id, self.view.target.id, branch, status="Неактивен")

        self.view.notice = f"Пользователь {self.view.target.mention} снят с ветки **{meta['title']}**."
        await self.view.refresh(interaction)


class StaffManagePanelView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, target: discord.Member, branch: str):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.target = target
        self.branch = branch
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        meta = BRANCH_META[self.branch]
        if not await has_category_access(interaction.guild, interaction.user, meta["permission_cat"]):
            await send_error_card(interaction, "Нет доступа", "Ваш доступ к управлению этой веткой отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        meta = BRANCH_META[self.branch]
        cfg = await get_mod_config(self.guild.id)
        member = self.guild.get_member(self.target.id) or self.target
        role_id = cfg.get(meta["role_col"])
        role = self.guild.get_role(role_id) if role_id else None
        on_branch = isinstance(member, discord.Member) and member_has_branch_role(member, cfg, self.branch)

        profile = await get_staff_profile(self.guild.id, member.id, self.branch)
        if on_branch and profile is None:
            profile = await ensure_staff_profile(self.guild.id, member.id, self.branch)

        notice_block = f"> {self.notice}\n\n" if self.notice else ""
        role_display = role.mention if role else f"`Не настроена в {meta['setup_cmd']}`"

        header_text = (
            f"### {meta['branch_ru']} • Управление сотрудником\n"
            f"• **Пользователь:** {member.mention} (`{member.name}`)\n"
            f"• **ID:** `{member.id}`\n"
            f"• **Роль ветки:** {role_display}\n"
            f"• **На ветке:** {'🟢 Состоит' if on_branch else '🔴 Не состоит'}"
        )

        rows: list[discord.ui.ActionRow] = []

        if not on_branch:
            archive_line = ""
            if profile:
                archive_line = (
                    f"\n\n**Архивный профиль (`{meta['code']} #{profile['staff_number']}`):**\n"
                    f"• **Выговоры:** `{profile.get('warns', 0)}/3` • **Зарплата:** `{profile.get('salary', 0)}` • "
                    f"**Онлайн:** `{format_voice_short(int(profile.get('voice_seconds') or 0))}`"
                )

            body_text = (
                f"{notice_block}"
                f"Пользователь сейчас не состоит на ветке **{meta['title']}**.\n"
                f"Нажми кнопку ниже, чтобы поставить его на ветку и выдать роль {role_display}."
                f"{archive_line}"
            )
            rows.append(PutOnBranchRow(meta["title"]))
        else:
            now = int(time.time())
            joined_at = int(profile.get("joined_at") or now)
            days_on_branch = max(0, (now - joined_at) // 86400)
            status_raw = str(profile.get("status") or "Неактивен")
            status_display = STATUS_BADGES.get(status_raw, status_raw)
            voice_str = format_voice_short(int(profile.get("voice_seconds") or 0))

            if self.branch == BRANCH_MODERATION:
                stats_lines = (
                    f"• **{meta['code']}:** `#{profile['staff_number']}` • **Статус:** {status_display} • **Дней:** `{days_on_branch}`\n"
                    f"• **Поинты:** `{profile.get('points', 0)}` • **Зарплата:** `{profile.get('salary', 0)}` • **Выговоры:** `{profile.get('warns', 0)}/3`\n"
                    f"• **Онлайн:** `{voice_str}` • **Баны:** `{profile.get('bans_count', 0)}` • **Муты (Г/Т):** `{profile.get('voice_mutes_count', 0)}/{profile.get('text_mutes_count', 0)}`\n"
                    f"• **Замечания:** `{profile.get('remarks_count', 0)}` • **Отстранения:** `{profile.get('suspensions_count', 0)}` • **Вызовы/Репорты:** `{profile.get('calls_count', 0)}/{profile.get('reports_count', 0)}`"
                )
            else:
                rating_val = float(profile.get("rating", 5.0))
                stats_lines = (
                    f"• **{meta['code']}:** `#{profile['staff_number']}` • **Статус:** {status_display} • **Дней:** `{days_on_branch}`\n"
                    f"• **Уровень:** `{profile.get('level', 1)}` • **SupCoins:** `{profile.get('supcoins', 0)}` • **Рейтинг:** `{rating_val:.1f}`\n"
                    f"• **Зарплата:** `{profile.get('salary', 0)}` • **Выговоры:** `{profile.get('warns', 0)}/3` • **Онлайн:** `{voice_str}`\n"
                    f"• **Верификации:** `{profile.get('verifications_count', 0)}` • **Недопуски:** `{profile.get('denials_count', 0)}` • **Тикеты:** `{profile.get('tickets_count', 0)}`"
                )

            body_text = f"{notice_block}**Текущие данные профиля:**\n{stats_lines}"
            rows.append(ManageStatusRow(status_raw))
            rows.append(ManageActionsRow(self.branch))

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
