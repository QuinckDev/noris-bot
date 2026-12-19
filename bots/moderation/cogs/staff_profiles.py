import time
import traceback
import discord
from discord import app_commands
from discord.ext import commands, tasks
from core.permissions import has_category_access, is_user_quarantined
from core.style import safe_defer, send_error_card
from bots.moderation.db import (
    ensure_staff_profile,
    get_current_week_day_keys,
    get_mod_config,
    get_staff_profile,
    get_staff_week_activity,
    increment_staff_stat,
    update_staff_profile_fields,
)

BRANCH_MODERATION = "moderation"
BRANCH_SUPPORT = "support"

BRANCH_META: dict[str, dict[str, str | int]] = {
    BRANCH_MODERATION: {
        "title": "Moderator",
        "code": "MID",
        "role_col": "moderator_role_id",
        "color": 0x2B6CB0,
    },
    BRANCH_SUPPORT: {
        "title": "Support",
        "code": "SID",
        "role_col": "support_role_id",
        "color": 0x38A3D1,
    },
}

STAFF_STATUSES = ["Активен", "Неактивен", "В отпуске"]

STATUS_BADGES = {
    "Активен": "🟢 Активен",
    "Неактивен": "⚪ Неактивен",
    "В отпуске": "🟡 В отпуске",
}


def _format_voice_short(seconds: int) -> str:
    total_minutes = max(0, int(seconds)) // 60
    hours, minutes = divmod(total_minutes, 60)
    if hours > 0:
        return f"{hours}ч {minutes}м"
    return f"{minutes}м"


def _member_has_branch_role(member: discord.Member, cfg: dict, branch: str) -> bool:
    role_col = str(BRANCH_META[branch]["role_col"])
    role_id = cfg.get(role_col)
    return bool(role_id and any(r.id == role_id for r in member.roles))


async def build_staff_profile_embed(
    guild: discord.Guild,
    target: discord.abc.User,
    branch: str,
    profile: dict,
    *,
    has_role: bool = True,
) -> discord.Embed:
    meta = BRANCH_META[branch]
    now = int(time.time())
    joined_at = int(profile.get("joined_at") or now)
    days_on_branch = max(0, (now - joined_at) // 86400)
    staff_num = int(profile.get("staff_number") or 0)
    status_raw = str(profile.get("status") or "Неактивен")
    status_display = STATUS_BADGES.get(status_raw, status_raw)
    voice_str = _format_voice_short(int(profile.get("voice_seconds") or 0))

    week_pairs = get_current_week_day_keys()
    day_keys = [dk for _, dk in week_pairs]
    activity_map = await get_staff_week_activity(guild.id, target.id, branch, day_keys)

    if branch == BRANCH_MODERATION:
        cal_cells = [
            f"{label}: {activity_map.get(dk, {}).get('points', 0)} пт."
            for label, dk in week_pairs
        ]
    else:
        cal_cells = [
            f"{label}: {_format_voice_short(activity_map.get(dk, {}).get('voice_seconds', 0))}"
            for label, dk in week_pairs
        ]

    calendar_block = (
        "```\n"
        + "  │  ".join(cal_cells[:4])
        + "\n"
        + "  │  ".join(cal_cells[4:])
        + "\n```"
    )

    role_note = "" if has_role else "\n> ⚠️ *Роль ветки сейчас отсутствует у пользователя (архивный профиль).*"
    description = (
        f"**Пользователь:** {target.mention} (`{target.name}`)\n"
        f"**Ветка:** {meta['title']} • `{meta['code']} {staff_num}`\n"
        f"**Статус:** {status_display} • **Дней на ветке:** `{days_on_branch}` (с <t:{joined_at}:D>)"
        f"{role_note}"
    )

    embed = discord.Embed(
        title=f"Noris • Профиль {meta['title']}",
        description=description,
        color=int(meta["color"]),
    )
    embed.set_thumbnail(url=target.display_avatar.url)

    if branch == BRANCH_MODERATION:
        embed.add_field(name="Поинты", value=f"**{profile.get('points', 0)}**", inline=True)
        embed.add_field(name="Зарплата", value=f"**{profile.get('salary', 0)}**", inline=True)
        embed.add_field(name="Времени онлайн", value=f"**{voice_str}**", inline=True)

        embed.add_field(name="Выдано банов", value=f"**{profile.get('bans_count', 0)}**", inline=True)
        embed.add_field(name="Голосовые муты", value=f"**{profile.get('voice_mutes_count', 0)}**", inline=True)
        embed.add_field(name="Текстовые муты", value=f"**{profile.get('text_mutes_count', 0)}**", inline=True)

        embed.add_field(name="Выдано замечаний", value=f"**{profile.get('remarks_count', 0)}**", inline=True)
        embed.add_field(name="Принято вызовов", value=f"**{profile.get('calls_count', 0)}**", inline=True)
        embed.add_field(name="Принято репортов", value=f"**{profile.get('reports_count', 0)}**", inline=True)

        embed.add_field(name="Выдано отстранений", value=f"**{profile.get('suspensions_count', 0)}**", inline=True)
        embed.add_field(name="Выговоры", value=f"**{profile.get('warns', 0)}/3**", inline=True)
        embed.add_field(name="Устники", value=f"**{profile.get('verbal_warns', 0)}/3**", inline=True)
    else:
        rating_val = float(profile.get("rating", 5.0))
        embed.add_field(name="Уровень", value=f"**{profile.get('level', 1)}**", inline=True)
        embed.add_field(name="SupCoins", value=f"**{profile.get('supcoins', 0)}**", inline=True)
        embed.add_field(name="Рейтинг", value=f"**{rating_val:.1f}**", inline=True)

        embed.add_field(name="Времени онлайн", value=f"**{voice_str}**", inline=True)
        embed.add_field(name="Верификации", value=f"**{profile.get('verifications_count', 0)}**", inline=True)
        embed.add_field(name="Недопуски", value=f"**{profile.get('denials_count', 0)}**", inline=True)

        embed.add_field(name="Принятые тикеты", value=f"**{profile.get('tickets_count', 0)}**", inline=True)
        embed.add_field(name="Выговоры", value=f"**{profile.get('warns', 0)}/3**", inline=True)
        embed.add_field(name="Устники", value=f"**{profile.get('verbal_warns', 0)}/3**", inline=True)

        embed.add_field(name="Зарплата", value=f"**{profile.get('salary', 0)}**", inline=True)

    embed.add_field(name="Календарь нормы (Пн–Вс)", value=calendar_block, inline=False)
    embed.set_footer(text=f"ID: {target.id} • {meta['code']} #{staff_num}")
    return embed


class EditStaffNumbersModal(discord.ui.Modal):
    def __init__(self, manage_view: "StaffManageView", mode: str, current_profile: dict):
        self.manage_view = manage_view
        self.mode = mode

        if mode == "economy":
            title = "Поинты и зарплата" if manage_view.branch == BRANCH_MODERATION else "Уровень, SupCoins и зарплата"
        elif mode == "discipline":
            title = "Выговоры и устники"
        else:
            title = "Счётчики активности"

        super().__init__(title=title)

        if mode == "economy":
            if manage_view.branch == BRANCH_MODERATION:
                self.f_points = discord.ui.TextInput(
                    label="Изменение поинтов (напр. +50, -20 или 100)",
                    placeholder="Оставьте пустым, чтобы не менять",
                    required=False,
                    max_length=16,
                )
                self.f_salary = discord.ui.TextInput(
                    label="Зарплата (новое значение, напр. 500)",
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
                    label="Изменение SupCoins (напр. +10, -5 или 100)",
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

        elif mode == "discipline":
            self.f_warns = discord.ui.TextInput(
                label="Выговоры (от 0 до 3)",
                default=str(current_profile.get("warns", 0)),
                required=True,
                max_length=4,
            )
            self.f_verbal = discord.ui.TextInput(
                label="Устники (от 0 до 3)",
                default=str(current_profile.get("verbal_warns", 0)),
                required=True,
                max_length=4,
            )
            self.add_item(self.f_warns)
            self.add_item(self.f_verbal)

        else:
            if manage_view.branch == BRANCH_MODERATION:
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
        if not await safe_defer(interaction, ephemeral=True):
            return

        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not await has_category_access(guild, interaction.user, "moderation"):
            return await send_error_card(interaction, "Нет доступа", "Ваш доступ к управлению профилями отозван.")

        branch = self.manage_view.branch
        target_id = self.manage_view.target.id
        updates: dict[str, int | float | str] = {}

        try:
            if self.mode == "economy":
                if branch == BRANCH_MODERATION:
                    raw_pts = self.f_points.value.strip()
                    if raw_pts:
                        if raw_pts.startswith(("+", "-")):
                            delta = int(raw_pts)
                            await increment_staff_stat(guild.id, target_id, branch, "points", delta)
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

            elif self.mode == "discipline":
                warns = int(self.f_warns.value.strip())
                verbal = int(self.f_verbal.value.strip())
                if not (0 <= warns <= 3) or not (0 <= verbal <= 3):
                    raise ValueError("Выговоры и устники должны быть в диапазоне от 0 до 3.")
                updates["warns"] = warns
                updates["verbal_warns"] = verbal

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

        await self.manage_view.refresh_both(interaction)


class StaffManageView(discord.ui.View):
    def __init__(
        self,
        parent_view: "StaffProfileView",
        guild: discord.Guild,
        target: discord.abc.User,
        branch: str,
        manager_id: int,
    ):
        super().__init__(timeout=180)
        self.parent_view = parent_view
        self.guild = guild
        self.target = target
        self.branch = branch
        self.manager_id = manager_id

        status_select = discord.ui.Select(
            placeholder="Изменить статус сотрудника...",
            options=[discord.SelectOption(label=st, value=st) for st in STAFF_STATUSES],
            row=0,
        )
        status_select.callback = self.on_status_select
        self.add_item(status_select)

        btn_econ = discord.ui.Button(
            label="Поинты / Зарплата" if branch == BRANCH_MODERATION else "Уровень / SupCoins / ЗП",
            style=discord.ButtonStyle.primary,
            row=1,
        )
        btn_econ.callback = self.on_edit_economy
        self.add_item(btn_econ)

        btn_disc = discord.ui.Button(
            label="Выговоры / Устники",
            style=discord.ButtonStyle.secondary,
            row=1,
        )
        btn_disc.callback = self.on_edit_discipline
        self.add_item(btn_disc)

        btn_cnt = discord.ui.Button(
            label="Счётчики",
            style=discord.ButtonStyle.secondary,
            row=1,
        )
        btn_cnt.callback = self.on_edit_counters
        self.add_item(btn_cnt)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.manager_id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим администратором.")
            return False
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
            return False
        if not await has_category_access(interaction.guild, interaction.user, "moderation"):
            await send_error_card(interaction, "Нет доступа", "Доступ к управлению стаффом отозван.")
            return False
        return True

    async def refresh_both(self, interaction: discord.Interaction):
        profile = await ensure_staff_profile(self.guild.id, self.target.id, self.branch)
        cfg = await get_mod_config(self.guild.id)
        fresh_member = self.guild.get_member(self.target.id)
        has_role = bool(fresh_member and _member_has_branch_role(fresh_member, cfg, self.branch))
        embed = await build_staff_profile_embed(
            self.guild,
            fresh_member or self.target,
            self.branch,
            profile,
            has_role=has_role,
        )

        # Обновляем эфемерную панель управления
        try:
            await interaction.edit_original_response(embed=embed, view=self)
        except (discord.NotFound, discord.HTTPException):
            pass

        # Обновляем исходное публичное сообщение профиля, если оно сохранено
        if self.parent_view.message is not None:
            try:
                await self.parent_view.message.edit(embed=embed, view=self.parent_view)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

    async def on_status_select(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        new_status = interaction.data["values"][0]
        if new_status not in STAFF_STATUSES:
            return
        await update_staff_profile_fields(self.guild.id, self.target.id, self.branch, status=new_status)
        await self.refresh_both(interaction)

    async def on_edit_economy(self, interaction: discord.Interaction):
        profile = await ensure_staff_profile(self.guild.id, self.target.id, self.branch)
        await interaction.response.send_modal(EditStaffNumbersModal(self, "economy", profile))

    async def on_edit_discipline(self, interaction: discord.Interaction):
        profile = await ensure_staff_profile(self.guild.id, self.target.id, self.branch)
        await interaction.response.send_modal(EditStaffNumbersModal(self, "discipline", profile))

    async def on_edit_counters(self, interaction: discord.Interaction):
        profile = await ensure_staff_profile(self.guild.id, self.target.id, self.branch)
        await interaction.response.send_modal(EditStaffNumbersModal(self, "counters", profile))


class StaffProfileView(discord.ui.View):
    def __init__(
        self,
        guild: discord.Guild,
        target: discord.abc.User,
        branch: str,
        *,
        can_toggle_status: bool,
        can_manage: bool,
    ):
        super().__init__(timeout=300)
        self.guild = guild
        self.target = target
        self.branch = branch
        self.message: discord.Message | None = None

        if not can_toggle_status:
            self.remove_item(self.btn_toggle_status)
        if not can_manage:
            self.remove_item(self.btn_manage)

    async def _build_fresh_embed(self) -> discord.Embed | None:
        cfg = await get_mod_config(self.guild.id)
        fresh_member = self.guild.get_member(self.target.id)
        has_role = bool(fresh_member and _member_has_branch_role(fresh_member, cfg, self.branch))
        profile = await get_staff_profile(self.guild.id, self.target.id, self.branch)
        if profile is None:
            if not has_role:
                return None
            profile = await ensure_staff_profile(self.guild.id, self.target.id, self.branch)
        return await build_staff_profile_embed(
            self.guild,
            fresh_member or self.target,
            self.branch,
            profile,
            has_role=has_role,
        )

    @discord.ui.button(label="Обновить", style=discord.ButtonStyle.secondary)
    async def btn_refresh(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        embed = await self._build_fresh_embed()
        if embed is None:
            return await send_error_card(interaction, "Профиль не найден", "Профиль сотрудника отсутствует в базе.")
        try:
            await interaction.edit_original_response(embed=embed, view=self)
        except (discord.NotFound, discord.HTTPException):
            pass

    @discord.ui.button(label="Сменить статус", style=discord.ButtonStyle.secondary)
    async def btn_toggle_status(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")

        is_manager = await has_category_access(interaction.guild, interaction.user, "moderation")
        cfg = await get_mod_config(interaction.guild.id)
        is_owner_with_role = (
            interaction.user.id == self.target.id
            and _member_has_branch_role(interaction.user, cfg, self.branch)
        )
        if not (is_manager or is_owner_with_role):
            return await send_error_card(
                interaction,
                "Нет доступа",
                "Сменить статус может сам сотрудник ветки или управляющий с доступом **Модерация**.",
            )

        profile = await ensure_staff_profile(self.guild.id, self.target.id, self.branch)
        current = str(profile.get("status") or "Неактивен")
        idx = STAFF_STATUSES.index(current) if current in STAFF_STATUSES else 0
        next_status = STAFF_STATUSES[(idx + 1) % len(STAFF_STATUSES)]
        await update_staff_profile_fields(self.guild.id, self.target.id, self.branch, status=next_status)

        embed = await self._build_fresh_embed()
        if embed is not None:
            try:
                await interaction.edit_original_response(embed=embed, view=self)
            except (discord.NotFound, discord.HTTPException):
                pass

    @discord.ui.button(label="Управление", style=discord.ButtonStyle.primary)
    async def btn_manage(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        if not await has_category_access(interaction.guild, interaction.user, "moderation"):
            return await send_error_card(
                interaction,
                "Нет доступа",
                "Редактировать профили стаффа могут только пользователи с доступом к категории **Модерация** (`/permissions`).",
            )

        embed = await self._build_fresh_embed()
        if embed is None:
            return await send_error_card(interaction, "Профиль не найден", "Профиль сотрудника отсутствует в базе.")

        manage_view = StaffManageView(self, self.guild, self.target, self.branch, interaction.user.id)
        await interaction.followup.send(
            content="Панель управления профилем сотрудника:",
            embed=embed,
            view=manage_view,
            ephemeral=True,
        )


class StaffProfilesCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        # (guild_id, user_id) -> monotonic/unix timestamp старта текущего отслеживаемого интервала
        self._voice_sessions: dict[tuple[int, int], float] = {}
        self._voice_flush_loop.start()

    def cog_unload(self):
        self._voice_flush_loop.cancel()

    @staticmethod
    def _is_trackable_voice(member: discord.Member, voice_state: discord.VoiceState | None) -> bool:
        if member.bot or voice_state is None or voice_state.channel is None:
            return False
        if member.guild.afk_channel and voice_state.channel.id == member.guild.afk_channel.id:
            return False
        return True

    async def _flush_member_voice(self, guild: discord.Guild, member: discord.Member, seconds: int):
        if seconds <= 0 or member.bot:
            return
        cfg = await get_mod_config(guild.id)
        for branch in (BRANCH_MODERATION, BRANCH_SUPPORT):
            if _member_has_branch_role(member, cfg, branch):
                await increment_staff_stat(guild.id, member.id, branch, "voice_seconds", seconds)

    @commands.Cog.listener()
    async def on_ready(self):
        now = time.time()
        for guild in self.bot.guilds:
            for vc in guild.voice_channels:
                if guild.afk_channel and vc.id == guild.afk_channel.id:
                    continue
                for member in vc.members:
                    if not member.bot:
                        self._voice_sessions.setdefault((guild.id, member.id), now)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        if member.bot:
            return
        key = (member.guild.id, member.id)
        now = time.time()

        was_in = self._is_trackable_voice(member, before)
        is_in = self._is_trackable_voice(member, after)

        if was_in and not is_in:
            started = self._voice_sessions.pop(key, None)
            if started is not None:
                elapsed = int(now - started)
                if elapsed > 0:
                    await self._flush_member_voice(member.guild, member, elapsed)
        elif not was_in and is_in:
            self._voice_sessions[key] = now
        elif was_in and is_in and key not in self._voice_sessions:
            self._voice_sessions[key] = now

    @tasks.loop(seconds=60)
    async def _voice_flush_loop(self):
        try:
            now = time.time()
            for key in list(self._voice_sessions.keys()):
                guild_id, user_id = key
                guild = self.bot.get_guild(guild_id)
                member = guild.get_member(user_id) if guild else None
                if not guild or not member or not self._is_trackable_voice(member, member.voice):
                    started = self._voice_sessions.pop(key, None)
                    if guild and member and started is not None:
                        elapsed = int(now - started)
                        if elapsed > 0:
                            await self._flush_member_voice(guild, member, elapsed)
                    continue

                started = self._voice_sessions.get(key)
                if started is None:
                    continue
                elapsed = int(now - started)
                if elapsed >= 60:
                    self._voice_sessions[key] = now
                    await self._flush_member_voice(guild, member, elapsed)
        except Exception:
            print("[Moderation voice_flush_loop error]")
            traceback.print_exc()

    @_voice_flush_loop.before_loop
    async def _before_voice_flush(self):
        await self.bot.wait_until_ready()

    async def _handle_profile_cmd(
        self,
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
        has_role = bool(member and _member_has_branch_role(member, cfg, branch))

        is_quarantined = await is_user_quarantined(guild.id, interaction.user.id)
        can_manage = (not is_quarantined) and await has_category_access(guild, interaction.user, "moderation")

        profile = await get_staff_profile(guild.id, target.id, branch)
        if profile is None:
            if has_role or (target.id == interaction.user.id and can_manage):
                profile = await ensure_staff_profile(guild.id, target.id, branch)
            else:
                branch_name = BRANCH_META[branch]["title"]
                return await send_error_card(
                    interaction,
                    "Профиль не найден",
                    f"У пользователя {target.mention} нет роли **{branch_name}** и сохранённого профиля в этой ветке.",
                )

        # Если сотрудник прямо сейчас в войсе — подхватим накопленные секунды до отображения
        if member and (guild.id, member.id) in self._voice_sessions and has_role:
            now = time.time()
            elapsed = int(now - self._voice_sessions[(guild.id, member.id)])
            if elapsed >= 5:
                self._voice_sessions[(guild.id, member.id)] = now
                await self._flush_member_voice(guild, member, elapsed)
                profile = await ensure_staff_profile(guild.id, target.id, branch)

        embed = await build_staff_profile_embed(
            guild,
            member or target,
            branch,
            profile,
            has_role=has_role,
        )

        can_toggle_status = (not is_quarantined) and (
            can_manage or (interaction.user.id == target.id and has_role)
        )
        view = StaffProfileView(
            guild,
            member or target,
            branch,
            can_toggle_status=can_toggle_status,
            can_manage=can_manage,
        )
        msg = await interaction.followup.send(embed=embed, view=view, wait=True)
        view.message = msg

    @app_commands.command(name="moderation-profile", description="Профиль сотрудника ветки Moderation")
    @app_commands.describe(user="Сотрудник (оставьте пустым, чтобы открыть свой профиль)")
    async def moderation_profile_cmd(self, interaction: discord.Interaction, user: discord.User | None = None):
        await self._handle_profile_cmd(interaction, BRANCH_MODERATION, user)

    @app_commands.command(name="support-profile", description="Профиль сотрудника ветки Support")
    @app_commands.describe(user="Сотрудник (оставьте пустым, чтобы открыть свой профиль)")
    async def support_profile_cmd(self, interaction: discord.Interaction, user: discord.User | None = None):
        await self._handle_profile_cmd(interaction, BRANCH_SUPPORT, user)


async def setup(bot: commands.Bot):
    await bot.add_cog(StaffProfilesCog(bot))
