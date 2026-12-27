import asyncio
import io
import math
import re
import time
import discord
from discord.ext import commands
from core.economy import add_balance, format_currency, get_economy_config
from core.image_cards import fetch_image_bytes, render_staff_profile_card
from core.permissions import has_category_access, is_user_quarantined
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
from core.time_utils import (
    format_duration,
    format_number,
    format_voice_short,
    get_current_week_day_keys,
    parse_duration,
)
from core.staff_engine.db import (
    add_staff_shop_item,
    add_to_blacklist,
    cancel_task,
    create_task,
    decide_leave_request,
    decide_task,
    delete_staff_shop_item,
    end_active_leaves,
    ensure_staff_member,
    get_active_approved_leave,
    get_all_branch_staff_role_ids,
    get_branch_config,
    get_global_staff_config,
    get_branch_weekly_totals,
    get_leave_by_id,
    get_staff_member,
    get_task_by_id,
    get_week_activity,
    increment_staff_field,
    is_blacklisted,
    list_blacklist,
    list_branch_staff,
    list_branch_tasks,
    list_staff_shop_items,
    purchase_staff_shop_item,
    remove_from_blacklist,
    seed_default_shop_items,
    set_task_message,
    submit_task_proof,
    update_branch_config,
    update_global_staff_config,
    update_staff_member,
)
from core.staff_engine.spec import BRANCH_SPECS, BranchSpec

STATUS_BADGES = {
    "Активен": "🟢 Активен",
    "Неактивен": "⚪ Неактивен",
    "В отпуске": "🟡 В отпуске",
    "Отгул": "🔵 Отгул",
}

ROLE_SLOTS = [
    ("staff_role_id", "Основная роль ветки"),
    ("curator_role_id", "Роль куратора ветки"),
    ("vacation_role_id", "Роль на время отпуска (опц.)"),
    ("blacklist_role_id", "Роль ЧС ветки (опц.)"),
    ("global_staff_role_id", "Общая роль Staff (выдаётся всем веткам)"),
]

LOG_SLOTS = [
    ("log_manage_channel_id", "Логи управления составом"),
    ("log_warns_channel_id", "Логи выговоров и устных"),
    ("log_vacation_channel_id", "Заявки на отпуск"),
    ("log_timeoff_channel_id", "Заявки на отгул"),
    ("log_task_channel_id", "Канал/ветка заданий"),
    ("log_shop_channel_id", "Логи покупок и выплат"),
    ("log_blacklist_channel_id", "Логи ЧС ветки"),
]


def member_has_branch_role(member: discord.Member, cfg: dict) -> bool:
    role_id = cfg.get("staff_role_id")
    return bool(role_id and any(r.id == role_id for r in member.roles))


def member_is_branch_curator(member: discord.Member, cfg: dict) -> bool:
    cur_id = cfg.get("curator_role_id")
    return bool(cur_id and any(r.id == cur_id for r in member.roles))


async def can_manage_branch(guild: discord.Guild, member: discord.Member, spec: BranchSpec, cfg: dict | None = None) -> bool:
    if await is_user_quarantined(guild.id, member.id):
        return False
    if await has_category_access(guild, member, spec.manage_perm):
        return True
    if cfg is None:
        cfg = await get_branch_config(guild.id, spec.key)
    return member_is_branch_curator(member, cfg)


async def sync_global_staff_role(
    guild: discord.Guild,
    member: discord.Member | None,
    *,
    force_has_branch: bool | None = None,
    removed_branch_role_id: int | None = None,
) -> str:
    """
    Автоматически синхронизирует общую роль Staff:
    - Выдаёт её, если у пользователя есть хотя бы одна роль из всех 6 веток стаффа.
    - Снимает её, только если пользователь больше не состоит ни в одной ветке.
    """
    if member is None:
        return ""
    gcfg = await get_global_staff_config(guild.id)
    staff_rid = gcfg.get("global_staff_role_id")
    if not staff_rid:
        return ""
    staff_role = guild.get_role(int(staff_rid))
    if not staff_role or staff_role >= guild.me.top_role:
        return ""

    if force_has_branch is True:
        should_have = True
    else:
        branch_rids = await get_all_branch_staff_role_ids(guild.id)
        member_rids = {r.id for r in member.roles if not r.is_default()}
        if removed_branch_role_id is not None:
            member_rids.discard(int(removed_branch_role_id))
        should_have = bool(member_rids & branch_rids)

    try:
        if should_have and staff_role not in member.roles:
            await member.add_roles(staff_role, reason="Noris Staff: автовыдача общей роли Staff")
            return f" + {staff_role.mention}"
        if not should_have and staff_role in member.roles:
            await member.remove_roles(staff_role, reason="Noris Staff: снят со всех веток, снятие общей роли Staff")
            return f" (снята общая роль {staff_role.mention})"
    except (discord.Forbidden, discord.HTTPException):
        pass
    return ""


def fmt_role(guild: discord.Guild, role_id: int | None) -> str:
    if not role_id:
        return "`Не задана`"
    role = guild.get_role(role_id)
    if not role:
        return f"`Удалена ({role_id})`"
    warn = " *(выше бота)*" if role >= guild.me.top_role else ""
    return f"{role.mention}{warn}"


def fmt_channel(guild: discord.Guild, channel_id: int | None) -> str:
    if not channel_id:
        return "`Не задан`"
    ch = guild.get_channel_or_thread(channel_id)
    return f"{ch.mention} (`{channel_id}`)" if ch else f"<#{channel_id}> (`{channel_id}`)"


async def resolve_staff_status(
    guild_id: int,
    user_id: int,
    branch: str,
    *,
    has_role: bool,
    profile: dict | None = None,
) -> tuple[str, str, dict | None]:
    active_leave = await get_active_approved_leave(guild_id, user_id, branch) if has_role else None
    if has_role and active_leave:
        status_raw = "Отгул" if active_leave.get("req_type") == "timeoff" else "В отпуске"
        ends_at = active_leave.get("ends_at")
        ends_suffix = f" (до <t:{int(ends_at)}:f>)" if ends_at else ""
        status_display = f"{STATUS_BADGES[status_raw]}{ends_suffix}"
    elif has_role:
        status_raw = "Активен"
        status_display = STATUS_BADGES[status_raw]
    else:
        status_raw = "Неактивен"
        status_display = STATUS_BADGES[status_raw]

    if profile is not None and profile.get("status") != status_raw:
        await update_staff_member(guild_id, user_id, branch, status=status_raw)

    return status_raw, status_display, active_leave


# ==============================================================================
# 1. Profile Card (Components V2)
# ==============================================================================

def _format_calendar(spec: BranchSpec, week_pairs: list[tuple[str, str]], activity: dict[str, dict]) -> str:
    if spec.norm_metric == "voice_seconds":
        cells = [
            f"{lbl}: {format_voice_short(activity.get(dk, {}).get('voice_seconds', 0))}"
            for lbl, dk in week_pairs
        ]
    elif spec.norm_metric == "actions_count":
        cells = [
            f"{lbl}: {activity.get(dk, {}).get('actions_count', 0)}"
            for lbl, dk in week_pairs
        ]
    else:
        cells = [
            f"{lbl}: {activity.get(dk, {}).get('points', 0)} б."
            for lbl, dk in week_pairs
        ]

    return "```\n" + "  │  ".join(cells[:4]) + "\n" + "  │  ".join(cells[4:]) + "\n```"


async def build_staff_profile_view(
    guild: discord.Guild,
    target: discord.abc.User,
    spec: BranchSpec,
    profile: dict,
    *,
    has_role: bool = True,
) -> NorisLayout:
    cfg = await get_branch_config(guild.id, spec.key)
    now = int(time.time())
    joined_at = int(profile.get("joined_at") or now)
    days_on = max(0, (now - joined_at) // 86400)
    voice_str = format_voice_short(int(profile.get("voice_seconds") or 0))
    max_warns = int(cfg.get("max_warns") or 3)

    _, status_display, _ = await resolve_staff_status(
        guild.id,
        target.id,
        spec.key,
        has_role=has_role,
        profile=profile,
    )

    week_pairs = get_current_week_day_keys()
    week_activity = await get_week_activity(guild.id, target.id, spec.key, [dk for _, dk in week_pairs])
    calendar_block = _format_calendar(spec, week_pairs, week_activity)
    week_points = sum(v.get("points", 0) for v in week_activity.values())

    role_note = "" if has_role else "\n-# ⚠️ Пользователь сейчас не состоит на ветке (архивный профиль)"

    header_text = (
        f"### Noris • Профиль {spec.title}\n"
        f"• **Пользователь:** {target.mention} (`{target.name}`)\n"
        f"• **ID:** `{target.id}` • **{spec.code}:** `#{profile['staff_number']}`\n"
        f"• **Статус:** {status_display}\n"
        f"• **Дней на ветке:** `{days_on}` (с <t:{joined_at}:D>)"
        f"{role_note}"
    )

    rating_val = float(profile.get("rating") or 5.0)
    stats_lines = [
        "**Основные показатели:**",
        f"• **Уровень:** `{profile.get('level', 1)}` • **Рейтинг:** `{rating_val:.1f}` • **Онлайн:** `{voice_str}`",
        f"• **{spec.currency_name}:** `{format_number(profile.get('points', 0))}` • **Зарплата к выплате:** `{format_number(profile.get('salary', 0))}`",
        f"• **Выговоры:** `{profile.get('warns', 0)}/{max_warns}` • **Устные преды:** `{profile.get('verbal_warns', 0)}/2`",
    ]

    extra = profile.get("extra_stats_dict") or {}
    if spec.stat_fields:
        stats_lines.append("")
        stats_lines.append(f"**Статистика ветки ({spec.branch_ru}):**")
        for key, label in spec.stat_fields:
            stats_lines.append(f"• **{label}:** `{format_number(extra.get(key, 0))}`")

    norm_text = (
        f"**Календарь нормы (Пн–Вс)** • Неделя: `{week_points}/{cfg.get('weekly_norm', 50)}`:\n"
        f"{calendar_block}"
    )

    view = NorisLayout(timeout=None)
    items: list[discord.ui.Item] = [
        discord.ui.Section(
            discord.ui.TextDisplay(header_text),
            accessory=discord.ui.Thumbnail(target.display_avatar.url),
        ),
        discord.ui.Separator(),
        discord.ui.TextDisplay("\n".join(stats_lines)),
        discord.ui.Separator(),
        discord.ui.TextDisplay(norm_text),
    ]
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


async def build_staff_profile_image_payload(
    guild: discord.Guild,
    target: discord.abc.User,
    spec: BranchSpec,
    profile: dict,
    *,
    has_role: bool = True,
) -> tuple[NorisLayout, discord.File]:
    """Рендерит профиль сотрудника ветки в виде PNG-карточки и упаковывает в Components V2."""
    cfg = await get_branch_config(guild.id, spec.key)
    now = int(time.time())
    joined_at = int(profile.get("joined_at") or now)
    days_on = max(0, (now - joined_at) // 86400)
    voice_str = format_voice_short(int(profile.get("voice_seconds") or 0))
    max_warns = int(cfg.get("max_warns") or 3)

    status_raw, _, _ = await resolve_staff_status(
        guild.id,
        target.id,
        spec.key,
        has_role=has_role,
        profile=profile,
    )

    week_pairs = get_current_week_day_keys()
    week_activity = await get_week_activity(guild.id, target.id, spec.key, [dk for _, dk in week_pairs])
    week_points = sum(v.get("points", 0) for v in week_activity.values())

    week_cells: list[tuple[str, str, bool]] = []
    for lbl, dk in week_pairs:
        day_rec = week_activity.get(dk, {})
        if spec.norm_metric == "voice_seconds":
            sec = int(day_rec.get("voice_seconds", 0))
            week_cells.append((lbl, format_voice_short(sec), sec > 0))
        elif spec.norm_metric == "actions_count":
            cnt = int(day_rec.get("actions_count", 0))
            week_cells.append((lbl, str(cnt), cnt > 0))
        else:
            pts = int(day_rec.get("points", 0))
            week_cells.append((lbl, f"{pts} б.", pts > 0))

    extra = profile.get("extra_stats_dict") or {}
    stat_items = [(label, format_number(extra.get(key, 0))) for key, label in spec.stat_fields]
    if not stat_items:
        stat_items = [("Всего баллов", format_number(profile.get("points", 0)))]

    avatar_bytes = await fetch_image_bytes(target.display_avatar.with_size(256).url)
    png_bytes = await asyncio.to_thread(
        render_staff_profile_card,
        branch_key=spec.key,
        branch_title=spec.title,
        branch_code=spec.code,
        staff_number=int(profile["staff_number"]),
        username=target.name,
        display_name=getattr(target, "display_name", target.name),
        user_id=target.id,
        status_raw=status_raw,
        days_on_branch=days_on,
        level=int(profile.get("level") or 1),
        rating=float(profile.get("rating") or 5.0),
        currency_name=spec.currency_name,
        points=int(profile.get("points") or 0),
        salary=int(profile.get("salary") or 0),
        warns=int(profile.get("warns") or 0),
        max_warns=max_warns,
        verbal_warns=int(profile.get("verbal_warns") or 0),
        voice_str=voice_str,
        stat_items=stat_items,
        week_cells=week_cells,
        week_points=week_points,
        weekly_norm=int(cfg.get("weekly_norm") or 50),
        avatar_bytes=avatar_bytes,
        has_role=has_role,
    )

    filename = f"profile_{spec.key}_{target.id}.png"
    file = discord.File(io.BytesIO(png_bytes), filename=filename)
    view = NorisLayout(timeout=None)
    view.add_item(
        discord.ui.Container(
            discord.ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{filename}")),
            accent_color=None,
        )
    )
    return view, file


# ==============================================================================
# 2. Persistent Leave Requests (Vacation & Timeoff)
# ==============================================================================

def build_leave_report_view(
    target_user: discord.abc.User,
    spec: BranchSpec,
    leave: dict,
    *,
    staff_number: int | None = None,
    reviewer: discord.abc.User | None = None,
) -> discord.ui.LayoutView:
    leave_id = int(leave["id"])
    is_timeoff = leave.get("req_type") == "timeoff"
    req_title = "Запрос на отгул" if is_timeoff else "Запрос на отпуск"
    dur_text = format_duration(int(leave["duration_seconds"]))
    reason = clean_inline(leave.get("reason"))
    status = str(leave.get("status") or "pending")
    requested_at = int(leave.get("requested_at") or 0)

    staff_tag = f" • `{spec.code} #{staff_number}`" if staff_number else ""
    header_text = (
        f"### {req_title} • {spec.title}\n"
        f"• **Сотрудник:** {target_user.mention} (`{target_user.name}`){staff_tag}\n"
        f"• **ID:** `{target_user.id}`\n"
        f"• **Подано:** <t:{requested_at}:f>"
    )

    if status == "pending":
        status_line = "• **Статус:** ⏳ На рассмотрении"
    elif status == "approved":
        ends_at = leave.get("ends_at")
        ends_text = f" (до <t:{int(ends_at)}:f>)" if ends_at else ""
        rev_text = f" • {reviewer.mention}" if reviewer else (f" • <@{leave['reviewed_by']}>" if leave.get("reviewed_by") else "")
        status_line = f"• **Статус:** ✅ Одобрено{ends_text}{rev_text}"
    elif status == "rejected":
        rev_text = f" • {reviewer.mention}" if reviewer else (f" • <@{leave['reviewed_by']}>" if leave.get("reviewed_by") else "")
        status_line = f"• **Статус:** ❌ Отклонено{rev_text}"
    else:
        status_line = "• **Статус:** ⚪ Завершено"

    details_text = (
        f"• **Срок:** `{dur_text}`\n"
        f"• **Причина:** {reason}\n"
        f"{status_line}\n\n"
        f"-# Заявка #{leave_id} • Ветка: {spec.branch_ru}"
    )

    items: list[discord.ui.Item] = [
        discord.ui.Section(
            discord.ui.TextDisplay(header_text),
            accessory=discord.ui.Thumbnail(target_user.display_avatar.url),
        ),
        discord.ui.Separator(),
        discord.ui.TextDisplay(details_text),
    ]

    if status == "pending":
        items.append(discord.ui.Separator())
        items.append(
            discord.ui.ActionRow(
                StaffLeaveDecisionButton("approve", leave_id),
                StaffLeaveDecisionButton("reject", leave_id),
            )
        )
    elif status in ("approved", "rejected"):
        rev_name = reviewer.name if reviewer else str(leave.get("reviewed_by") or "Куратор")
        btn_label = f"Одобрил {rev_name}" if status == "approved" else f"Отклонил {rev_name}"
        btn_style = discord.ButtonStyle.success if status == "approved" else discord.ButtonStyle.danger
        items.append(discord.ui.Separator())
        items.append(
            discord.ui.ActionRow(
                discord.ui.Button(
                    label=btn_label[:80],
                    style=btn_style,
                    disabled=True,
                    custom_id=f"noris_sl:done:{leave_id}",
                )
            )
        )

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


class StaffLeaveDecisionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_sl:(?P<action>approve|reject):(?P<leave_id>\d+)",
):
    def __init__(self, action: str, leave_id: int):
        self.action = action
        self.leave_id = leave_id
        is_approve = action == "approve"
        super().__init__(
            discord.ui.Button(
                label="Одобрить" if is_approve else "Отклонить",
                style=discord.ButtonStyle.success if is_approve else discord.ButtonStyle.danger,
                custom_id=f"noris_sl:{action}:{leave_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ):
        return cls(match["action"], int(match["leave_id"]))

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return

        leave = await get_leave_by_id(self.leave_id)
        if not leave or int(leave["guild_id"]) != guild.id:
            return await send_error_card(interaction, "Не найдено", "Заявка не найдена.")

        spec = BRANCH_SPECS.get(leave["branch"])
        if not spec:
            return await send_error_card(interaction, "Ошибка", "Неизвестная ветка стаффа.")

        cfg = await get_branch_config(guild.id, spec.key)
        if not await can_manage_branch(guild, interaction.user, spec, cfg):
            return await send_error_card(
                interaction,
                "Нет доступа",
                f"Рассматривать заявки ветки **{spec.branch_ru}** могут только кураторы и администраторы ветки.",
            )

        approve = self.action == "approve"
        updated = await decide_leave_request(self.leave_id, approve=approve, reviewer_id=interaction.user.id)
        if not updated:
            return await send_error_card(interaction, "Уже рассмотрено", "Эта заявка уже обработана.")

        uid = int(updated["user_id"])
        member = guild.get_member(uid)
        if approve and member and updated.get("req_type") == "vacation":
            vac_role_id = cfg.get("vacation_role_id")
            vac_role = guild.get_role(vac_role_id) if vac_role_id else None
            if vac_role and vac_role < guild.me.top_role and vac_role not in member.roles:
                try:
                    await member.add_roles(vac_role, reason=f"Отпуск ({spec.title}) одобрен {interaction.user}")
                except (discord.Forbidden, discord.HTTPException):
                    pass

        target_user = member
        if target_user is None:
            try:
                target_user = await interaction.client.fetch_user(uid)
            except (discord.NotFound, discord.HTTPException):
                target_user = interaction.user

        profile = await get_staff_member(guild.id, uid, spec.key)
        staff_num = int(profile["staff_number"]) if profile else None
        new_view = build_leave_report_view(
            target_user,
            spec,
            updated,
            staff_number=staff_num,
            reviewer=interaction.user,
        )
        try:
            await interaction.edit_original_response(view=new_view)
        except (discord.NotFound, discord.HTTPException):
            pass

        kind = "отгул" if updated.get("req_type") == "timeoff" else "отпуск"
        dur_text = format_duration(int(updated["duration_seconds"]))
        if approve:
            ends_at = int(updated["ends_at"])
            dm_title = f"{guild.name} • Заявка на {kind} одобрена ({spec.title})"
            dm_body = (
                f"Ваш запрос на **{kind}** по ветке **{spec.title}** одобрен.\n"
                f"• **Одобрил:** {interaction.user.mention}\n"
                f"• **Срок:** `{dur_text}` (до <t:{ends_at}:f>)"
            )
        else:
            dm_title = f"{guild.name} • Заявка на {kind} отклонена ({spec.title})"
            dm_body = (
                f"Ваш запрос на **{kind}** по ветке **{spec.title}** отклонён.\n"
                f"• **Рассмотрел:** {interaction.user.mention}\n"
                f"• **Запрошенный срок:** `{dur_text}`"
            )
        spawn_background(safe_send_dm(target_user, dm_title, dm_body), label="staff_leave_dm")


# ==============================================================================
# 3. Persistent Staff Tasks (DynamicItem)
# ==============================================================================

def build_task_card_view(
    guild: discord.Guild,
    spec: BranchSpec,
    task: dict,
    *,
    eco_cfg: dict | None = None,
) -> discord.ui.LayoutView:
    task_id = int(task["id"])
    status = str(task.get("status") or "open")
    assignee_id = task.get("assignee_id")
    assignee_txt = f"<@{assignee_id}>" if assignee_id else "Свободное (для всей ветки)"
    deadline_txt = f"<t:{int(task['deadline_at'])}:f>" if task.get("deadline_at") else "Без срока"

    rewards = [f"`{task['reward_points']}` {spec.currency_name}"]
    if int(task.get("reward_coins") or 0) > 0:
        rewards.append(f"`{format_currency(int(task['reward_coins']), eco_cfg)}`")
    reward_str = " + ".join(rewards)

    status_map = {
        "open": "📌 Открыто",
        "submitted": "⏳ На проверке у куратора",
        "approved": "✅ Выполнено и оплачено",
        "cancelled": "🚫 Отменено",
    }
    status_line = status_map.get(status, status)

    body_lines = [
        f"### Задание #{task_id} • {spec.title}",
        f"**{clean_inline(task['title'])}**",
        "",
        task["description"],
        "",
        f"• **Исполнитель:** {assignee_txt}",
        f"• **Награда:** {reward_str}",
        f"• **Дедлайн:** {deadline_txt}",
        f"• **Создал:** <@{task['creator_id']}>",
        f"• **Статус:** {status_line}",
    ]
    if task.get("proof_text"):
        body_lines.append(f"• **Отчёт сотрудника:** {task['proof_text']}")
    if task.get("reviewed_by") and status in ("approved", "cancelled"):
        body_lines.append(f"• **Проверил:** <@{task['reviewed_by']}>")

    items: list[discord.ui.Item] = [discord.ui.TextDisplay("\n".join(body_lines))]

    if status == "open":
        items.append(discord.ui.Separator())
        items.append(
            discord.ui.ActionRow(
                StaffTaskActionButton("submit", task_id),
                StaffTaskActionButton("cancel", task_id),
            )
        )
    elif status == "submitted":
        items.append(discord.ui.Separator())
        items.append(
            discord.ui.ActionRow(
                StaffTaskActionButton("approve", task_id),
                StaffTaskActionButton("reject", task_id),
                StaffTaskActionButton("cancel", task_id),
            )
        )

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


class TaskSubmitProofModal(discord.ui.Modal, title="Сдача задания"):
    proof_input = discord.ui.TextInput(
        label="Отчёт / ссылка на доказательства",
        style=discord.TextStyle.paragraph,
        placeholder="Приложите ссылку на скриншот/сообщение или опишите результат...",
        max_length=600,
        required=True,
    )

    def __init__(self, task_id: int):
        super().__init__()
        self.task_id = task_id

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return

        task = await get_task_by_id(self.task_id)
        if not task or int(task["guild_id"]) != guild.id:
            return await send_error_card(interaction, "Не найдено", "Задание не найдено.")

        spec = BRANCH_SPECS.get(task["branch"])
        if not spec:
            return
        cfg = await get_branch_config(guild.id, spec.key)
        if not member_has_branch_role(interaction.user, cfg) and not await can_manage_branch(guild, interaction.user, spec, cfg):
            return await send_error_card(interaction, "Нет доступа", f"Сдавать задания могут только сотрудники ветки **{spec.title}**.")

        if task.get("assignee_id") and int(task["assignee_id"]) != interaction.user.id:
            return await send_error_card(interaction, "Чужое задание", f"Это задание назначено на <@{task['assignee_id']}>.")

        updated = await submit_task_proof(self.task_id, interaction.user.id, self.proof_input.value)
        if not updated:
            return await send_error_card(interaction, "Недоступно", "Задание уже сдано или закрыто.")

        eco_cfg = await get_economy_config(guild.id)
        view = build_task_card_view(guild, spec, updated, eco_cfg=eco_cfg)
        try:
            await interaction.edit_original_response(view=view)
        except (discord.NotFound, discord.HTTPException):
            pass


class StaffTaskActionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_st:(?P<action>submit|approve|reject|cancel):(?P<task_id>\d+)",
):
    LABELS = {
        "submit": ("Сдать задание", discord.ButtonStyle.primary),
        "approve": ("Принять и начислить", discord.ButtonStyle.success),
        "reject": ("На доработку", discord.ButtonStyle.secondary),
        "cancel": ("Отменить", discord.ButtonStyle.danger),
    }

    def __init__(self, action: str, task_id: int):
        self.action = action
        self.task_id = task_id
        label, style = self.LABELS[action]
        super().__init__(
            discord.ui.Button(
                label=label,
                style=style,
                custom_id=f"noris_st:{action}:{task_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ):
        return cls(match["action"], int(match["task_id"]))

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return

        if self.action == "submit":
            if await is_user_quarantined(guild.id, interaction.user.id):
                return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
            return await interaction.response.send_modal(TaskSubmitProofModal(self.task_id))

        if not await safe_defer(interaction):
            return

        task = await get_task_by_id(self.task_id)
        if not task or int(task["guild_id"]) != guild.id:
            return await send_error_card(interaction, "Не найдено", "Задание не найдено.")

        spec = BRANCH_SPECS.get(task["branch"])
        if not spec:
            return
        cfg = await get_branch_config(guild.id, spec.key)
        if not await can_manage_branch(guild, interaction.user, spec, cfg):
            return await send_error_card(interaction, "Нет доступа", "Проверять и отменять задания могут только кураторы ветки.")

        if self.action == "cancel":
            updated = await cancel_task(self.task_id, interaction.user.id)
        else:
            updated = await decide_task(self.task_id, approve=(self.action == "approve"), reviewer_id=interaction.user.id)

        if not updated:
            return await send_error_card(interaction, "Ошибка", "Статус задания уже изменился.")

        eco_cfg = await get_economy_config(guild.id)

        if self.action == "approve":
            target_uid = int(updated.get("submitted_by") or updated.get("assignee_id") or 0)
            if target_uid:
                pts = int(updated.get("reward_points") or 0)
                coins = int(updated.get("reward_coins") or 0)
                if pts > 0:
                    await increment_staff_field(guild.id, target_uid, spec.key, "points", pts)
                if coins > 0:
                    await add_balance(
                        guild.id,
                        target_uid,
                        coins,
                        tx_type="staff_task",
                        description=f"Награда за задание #{self.task_id} ({spec.title})",
                        counterparty_id=interaction.user.id,
                    )
                target_user = guild.get_member(target_uid)
                spawn_background(
                    safe_send_dm(
                        target_user,
                        f"{guild.name} • Задание #{self.task_id} принято",
                        (
                            f"Куратор {interaction.user.mention} принял ваше задание **{updated['title']}**.\n"
                            f"• **Начислено:** `{pts}` {spec.currency_name}"
                            + (f" + `{format_currency(coins, eco_cfg)}`" if coins > 0 else "")
                        ),
                    ),
                    label="task_approve_dm",
                )
        elif self.action == "reject":
            target_uid = int(updated.get("submitted_by") or updated.get("assignee_id") or 0)
            if target_uid:
                target_user = guild.get_member(target_uid)
                spawn_background(
                    safe_send_dm(
                        target_user,
                        f"{guild.name} • Задание #{self.task_id} возвращено на доработку",
                        f"Куратор {interaction.user.mention} вернул задание **{updated['title']}** на доработку.",
                    ),
                    label="task_reject_dm",
                )

        view = build_task_card_view(guild, spec, updated, eco_cfg=eco_cfg)
        try:
            await interaction.edit_original_response(view=view)
        except (discord.NotFound, discord.HTTPException):
            pass


# ==============================================================================
# 4. Staff Manage Panel (/<branch>-manage)
# ==============================================================================

class ManageCurrencyModal(discord.ui.Modal, title="Управление баллами и зарплатой"):
    def __init__(self, panel: "StaffManagePanelView", current_profile: dict):
        super().__init__()
        self.panel = panel
        self.f_points = discord.ui.TextInput(
            label=f"{panel.spec.currency_name} (+50, -20 или число)",
            placeholder=f"Сейчас: {current_profile.get('points', 0)} (пусто = без изменений)",
            required=False,
            max_length=16,
        )
        self.f_salary = discord.ui.TextInput(
            label="Зарплата (+500, -100 или число)",
            placeholder=f"Сейчас: {current_profile.get('salary', 0)} (пусто = без изменений)",
            required=False,
            max_length=16,
        )
        self.f_level = discord.ui.TextInput(
            label="Уровень (целое число >= 1)",
            placeholder=f"Сейчас: {current_profile.get('level', 1)} (пусто = без изменений)",
            required=False,
            max_length=6,
        )
        self.f_rating = discord.ui.TextInput(
            label="Рейтинг (например 4.8)",
            placeholder=f"Сейчас: {float(current_profile.get('rating', 5.0)):.1f} (пусто = без изменений)",
            required=False,
            max_length=6,
        )
        self.add_item(self.f_points)
        self.add_item(self.f_salary)
        self.add_item(self.f_level)
        self.add_item(self.f_rating)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        spec = self.panel.spec
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not await can_manage_branch(guild, interaction.user, spec):
            return await send_error_card(interaction, "Нет доступа", "Доступ к управлению веткой отозван.")

        updates: dict = {}
        deltas: list[tuple[str, int]] = []
        try:
            raw_pts = self.f_points.value.strip()
            if raw_pts:
                if raw_pts.startswith(("+", "-")):
                    deltas.append(("points", int(raw_pts)))
                else:
                    v = int(raw_pts)
                    if v < 0:
                        raise ValueError("Баллы не могут быть отрицательными.")
                    updates["points"] = v

            raw_sal = self.f_salary.value.strip()
            if raw_sal:
                if raw_sal.startswith(("+", "-")):
                    deltas.append(("salary", int(raw_sal)))
                else:
                    v = int(raw_sal)
                    if v < 0:
                        raise ValueError("Зарплата не может быть отрицательной.")
                    updates["salary"] = v

            raw_lvl = self.f_level.value.strip()
            if raw_lvl:
                lvl = int(raw_lvl)
                if lvl < 1 or lvl > 100:
                    raise ValueError("Уровень должен быть от 1 до 100.")
                updates["level"] = lvl

            raw_rat = self.f_rating.value.strip().replace(",", ".")
            if raw_rat:
                rat = float(raw_rat)
                if rat < 0 or rat > 10:
                    raise ValueError("Рейтинг должен быть от 0.0 до 10.0.")
                updates["rating"] = round(rat, 2)
        except ValueError as exc:
            return await send_error_card(interaction, "Некорректное значение", str(exc) or "Проверьте формат чисел.")

        for field, delta in deltas:
            await increment_staff_field(guild.id, self.panel.target.id, spec.key, field, delta)
        if updates:
            await update_staff_member(guild.id, self.panel.target.id, spec.key, **updates)

        self.panel.notice = "Показатели сотрудника обновлены."
        await self.panel.refresh(interaction)

        cfg = await get_branch_config(guild.id, spec.key)
        spawn_background(
            send_log_card(
                guild,
                cfg.get("log_manage_channel_id"),
                f"{spec.branch_ru} • Изменение показателей",
                f"• **Сотрудник:** {self.panel.target.mention} (`{self.panel.target.id}`)\n• **Куратор:** {interaction.user.mention}\n• **Изменения:** дельты `{deltas or '—'}`, поля `{updates or '—'}`",
                self.panel.target,
            ),
            label="staff_currency_log",
        )


class ManagePrimaryRow(discord.ui.ActionRow["StaffManagePanelView"]):
    def __init__(self, *, on_branch: bool, has_archive: bool, salary_amount: int):
        super().__init__()
        if on_branch:
            btn_pos = discord.ui.Button(label="Снять с должности", style=discord.ButtonStyle.danger)
            btn_pos.callback = self.on_remove_position
        else:
            btn_pos = discord.ui.Button(
                label="Вернуть на должность" if has_archive else "Поставить на должность",
                style=discord.ButtonStyle.success,
            )
            btn_pos.callback = self.on_assign_position

        btn_cur = discord.ui.Button(label="Баллы / Зарплата / Уровень", style=discord.ButtonStyle.primary, disabled=(not on_branch))
        btn_cur.callback = self.on_manage_currency

        btn_pay = discord.ui.Button(
            label=f"Выплатить ({format_number(salary_amount)})",
            style=discord.ButtonStyle.success,
            disabled=(not on_branch or salary_amount <= 0),
        )
        btn_pay.callback = self.on_payout_salary

        self.add_item(btn_pos)
        self.add_item(btn_cur)
        self.add_item(btn_pay)

    async def on_assign_position(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        spec = self.view.spec
        target = guild.get_member(self.view.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")

        bl = await is_blacklisted(guild.id, target.id, spec.key)
        if bl:
            return await send_error_card(
                interaction,
                "Пользователь в ЧС ветки",
                f"{target.mention} находится в ЧС **{spec.branch_ru}** по причине: **{bl['reason']}**.\n"
                f"Сначала удалите его через `/{spec.plural}-blacklist`.",
            )

        cfg = await get_branch_config(guild.id, spec.key)
        role_id = cfg.get("staff_role_id")
        role = guild.get_role(role_id) if role_id else None
        if not role:
            return await send_error_card(
                interaction,
                "Роль не настроена",
                f"Задайте основную роль ветки в `/{spec.plural}-settings`.",
            )
        if role >= guild.me.top_role:
            return await send_error_card(interaction, "Ошибка иерархии", f"Роль {role.mention} выше или равна роли бота.")

        try:
            if role not in target.roles:
                await target.add_roles(role, reason=f"Назначение на {spec.title} от {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", f"Не удалось выдать роль {role.mention}.")

        staff_note = await sync_global_staff_role(guild, target, force_has_branch=True)
        profile = await ensure_staff_member(guild.id, target.id, spec.key)
        await update_staff_member(guild.id, target.id, spec.key, status="Активен")
        self.view.notice = f"Назначен на **{spec.title}** (`{spec.code} #{profile['staff_number']}`), выдана {role.mention}{staff_note}."
        await self.view.refresh(interaction)

        spawn_background(
            send_log_card(
                guild,
                cfg.get("log_manage_channel_id"),
                f"{spec.branch_ru} • Назначение на должность",
                f"• **Сотрудник:** {target.mention} (`{target.id}`)\n• **Куратор:** {interaction.user.mention}\n• **Номер:** `{spec.code} #{profile['staff_number']}`",
                target,
            ),
            label="staff_assign_log",
        )

    async def on_remove_position(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        spec = self.view.spec
        target = guild.get_member(self.view.target.id)
        cfg = await get_branch_config(guild.id, spec.key)

        for key in ("staff_role_id", "vacation_role_id"):
            rid = cfg.get(key)
            role = guild.get_role(rid) if rid else None
            if target and role and role in target.roles and role < guild.me.top_role:
                try:
                    await target.remove_roles(role, reason=f"Снятие с {spec.title} от {interaction.user}")
                except (discord.Forbidden, discord.HTTPException):
                    pass

        staff_note = await sync_global_staff_role(guild, target, removed_branch_role_id=cfg.get("staff_role_id"))
        await end_active_leaves(guild.id, self.view.target.id, spec.key)
        if await get_staff_member(guild.id, self.view.target.id, spec.key):
            await update_staff_member(guild.id, self.view.target.id, spec.key, status="Неактивен")

        self.view.notice = f"Сотрудник {self.view.target.mention} снят с должности **{spec.title}**{staff_note}."
        await self.view.refresh(interaction)

        spawn_background(
            send_log_card(
                guild,
                cfg.get("log_manage_channel_id"),
                f"{spec.branch_ru} • Снятие с должности",
                f"• **Сотрудник:** {self.view.target.mention} (`{self.view.target.id}`)\n• **Куратор:** {interaction.user.mention}",
                self.view.target,
            ),
            label="staff_remove_log",
        )

    async def on_manage_currency(self, interaction: discord.Interaction):
        profile = await ensure_staff_member(interaction.guild.id, self.view.target.id, self.view.spec.key)
        await interaction.response.send_modal(ManageCurrencyModal(self.view, profile))

    async def on_payout_salary(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        spec = self.view.spec
        profile = await ensure_staff_member(guild.id, self.view.target.id, spec.key)
        sal = int(profile.get("salary") or 0)
        if sal <= 0:
            self.view.notice = "Нет накопленной зарплаты к выплате."
            return await self.view.refresh(interaction)

        await update_staff_member(guild.id, self.view.target.id, spec.key, salary=0)
        await add_balance(
            guild.id,
            self.view.target.id,
            sal,
            tx_type="staff_salary",
            description=f"Зарплата стаффа ({spec.title})",
            counterparty_id=interaction.user.id,
        )
        eco_cfg = await get_economy_config(guild.id)
        self.view.notice = f"Выплачено **{format_currency(sal, eco_cfg)}** на серверный баланс."
        await self.view.refresh(interaction)

        cfg = await get_branch_config(guild.id, spec.key)
        spawn_background(
            send_log_card(
                guild,
                cfg.get("log_manage_channel_id"),
                f"{spec.branch_ru} • Выплата зарплаты",
                f"• **Сотрудник:** {self.view.target.mention}\n• **Сумма:** {format_currency(sal, eco_cfg)}\n• **Выплатил:** {interaction.user.mention}",
                self.view.target,
            ),
            label="staff_salary_log",
        )


class ManageSecondaryRow(discord.ui.ActionRow["StaffManagePanelView"]):
    def __init__(self, *, on_branch: bool, on_leave: bool):
        super().__init__()
        btn_warns = discord.ui.Button(label="Выговоры / Устные", style=discord.ButtonStyle.secondary, disabled=(not on_branch))
        btn_warns.callback = self.on_open_warns
        self.add_item(btn_warns)

        if on_branch and on_leave:
            btn_end = discord.ui.Button(label="Завершить отпуск / отгул", style=discord.ButtonStyle.secondary)
            btn_end.callback = self.on_end_leave
            self.add_item(btn_end)

    async def on_open_warns(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.mode = "warns"
        self.view.notice = None
        await self.view.refresh(interaction)

    async def on_end_leave(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        spec = self.view.spec
        await end_active_leaves(guild.id, self.view.target.id, spec.key)
        await update_staff_member(guild.id, self.view.target.id, spec.key, status="Активен")
        cfg = await get_branch_config(guild.id, spec.key)
        vac_role = guild.get_role(cfg.get("vacation_role_id")) if cfg.get("vacation_role_id") else None
        member = guild.get_member(self.view.target.id)
        if member and vac_role and vac_role in member.roles and vac_role < guild.me.top_role:
            try:
                await member.remove_roles(vac_role, reason="Досрочное завершение отпуска")
            except (discord.Forbidden, discord.HTTPException):
                pass
        self.view.notice = "Отпуск / отгул завершён досрочно, статус возвращён на **Активен**."
        await self.view.refresh(interaction)


class ManageWarnsRow(discord.ui.ActionRow["StaffManagePanelView"]):
    def __init__(self, warns: int, max_warns: int, verbal: int):
        super().__init__()
        b_wa = discord.ui.Button(label="Выговор +1", style=discord.ButtonStyle.danger, disabled=(warns >= max_warns))
        b_wa.callback = self.on_warn_add
        b_ws = discord.ui.Button(label="Выговор -1", style=discord.ButtonStyle.success, disabled=(warns <= 0))
        b_ws.callback = self.on_warn_sub
        b_va = discord.ui.Button(label="Устный +1", style=discord.ButtonStyle.secondary)
        b_va.callback = self.on_verbal_add
        b_vs = discord.ui.Button(label="Устный -1", style=discord.ButtonStyle.secondary, disabled=(verbal <= 0))
        b_vs.callback = self.on_verbal_sub
        b_back = discord.ui.Button(label="Назад", style=discord.ButtonStyle.secondary)
        b_back.callback = self.on_back
        for b in (b_wa, b_ws, b_va, b_vs, b_back):
            self.add_item(b)

    async def _change_warn(self, interaction: discord.Interaction, delta: int):
        if not await safe_defer(interaction):
            return
        cfg = await get_branch_config(interaction.guild.id, self.view.spec.key)
        max_w = int(cfg.get("max_warns") or 3)
        prof = await ensure_staff_member(interaction.guild.id, self.view.target.id, self.view.spec.key)
        new_w = max(0, min(max_w, int(prof.get("warns", 0)) + delta))
        await update_staff_member(interaction.guild.id, self.view.target.id, self.view.spec.key, warns=new_w)
        self.view.notice = f"Выговоры обновлены: `{new_w}/{max_w}`."
        await self.view.refresh(interaction)
        action_txt = "Выдан выговор (+1)" if delta > 0 else "Снят выговор (-1)"
        spawn_background(
            send_log_card(
                interaction.guild,
                cfg.get("log_warns_channel_id") or cfg.get("log_manage_channel_id"),
                f"{self.view.spec.branch_ru} • {action_txt}",
                f"• **Сотрудник:** {self.view.target.mention} (`{self.view.target.id}`)\n• **Куратор:** {interaction.user.mention}\n• **Счётчик выговоров:** `{new_w}/{max_w}`",
                self.view.target,
            ),
            label="staff_warn_log",
        )

    async def on_warn_add(self, interaction: discord.Interaction):
        await self._change_warn(interaction, 1)

    async def on_warn_sub(self, interaction: discord.Interaction):
        await self._change_warn(interaction, -1)

    async def on_verbal_add(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        cfg = await get_branch_config(interaction.guild.id, self.view.spec.key)
        max_w = int(cfg.get("max_warns") or 3)
        prof = await ensure_staff_member(interaction.guild.id, self.view.target.id, self.view.spec.key)
        new_v = int(prof.get("verbal_warns", 0)) + 1
        if new_v >= 2:
            new_w = min(max_w, int(prof.get("warns", 0)) + 1)
            await update_staff_member(interaction.guild.id, self.view.target.id, self.view.spec.key, warns=new_w, verbal_warns=0)
            self.view.notice = f"2/2 устных конвертированы в строгий выговор (`{new_w}/{max_w}`)."
        else:
            await update_staff_member(interaction.guild.id, self.view.target.id, self.view.spec.key, verbal_warns=new_v)
            self.view.notice = f"Выдан устный пред (`{new_v}/2`)."
        await self.view.refresh(interaction)
        spawn_background(
            send_log_card(
                interaction.guild,
                cfg.get("log_warns_channel_id") or cfg.get("log_manage_channel_id"),
                f"{self.view.spec.branch_ru} • Выдан устный пред",
                f"• **Сотрудник:** {self.view.target.mention} (`{self.view.target.id}`)\n• **Куратор:** {interaction.user.mention}\n• **Итог:** {self.view.notice}",
                self.view.target,
            ),
            label="staff_verbal_add_log",
        )

    async def on_verbal_sub(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        prof = await ensure_staff_member(interaction.guild.id, self.view.target.id, self.view.spec.key)
        new_v = max(0, int(prof.get("verbal_warns", 0)) - 1)
        await update_staff_member(interaction.guild.id, self.view.target.id, self.view.spec.key, verbal_warns=new_v)
        self.view.notice = f"Устный пред снят (`{new_v}/2`)."
        await self.view.refresh(interaction)

    async def on_back(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.mode = "main"
        self.view.notice = None
        await self.view.refresh(interaction)


class StaffManagePanelView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, target: discord.Member, spec: BranchSpec):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.target = target
        self.spec = spec
        self.mode = "main"
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if not await can_manage_branch(interaction.guild, interaction.user, self.spec):
            await send_error_card(interaction, "Нет доступа", "Ваш доступ к управлению этой веткой отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        cfg = await get_branch_config(self.guild.id, self.spec.key)
        member = self.guild.get_member(self.target.id) or self.target
        on_branch = isinstance(member, discord.Member) and member_has_branch_role(member, cfg)
        max_warns = int(cfg.get("max_warns") or 3)

        profile = await get_staff_member(self.guild.id, member.id, self.spec.key)
        if on_branch and profile is None:
            profile = await ensure_staff_member(self.guild.id, member.id, self.spec.key)

        _, status_display, active_leave = await resolve_staff_status(
            self.guild.id,
            member.id,
            self.spec.key,
            has_role=on_branch,
            profile=profile,
        )

        if not on_branch:
            self.mode = "main"

        header_text = (
            f"### Управление • {self.spec.title}\n"
            f"- {member.mention} (`{member.name}`)\n"
            f"- ID: `{member.id}`"
        )
        notice_suffix = f"\n\n> {self.notice}" if self.notice else ""

        if self.mode == "warns" and on_branch and profile is not None:
            cur_w = int(profile.get("warns", 0))
            cur_v = int(profile.get("verbal_warns", 0))
            body_text = (
                "### Выговоры и устные предупреждения:\n\n"
                f"• **Строгие выговоры:** `{cur_w}/{max_warns}`\n"
                f"• **Устные преды:** `{cur_v}/2` *(2 устных = 1 строгий)*"
                f"{notice_suffix}"
            )
            rows: list[discord.ui.ActionRow] = [ManageWarnsRow(cur_w, max_warns, cur_v)]
        else:
            if not on_branch or profile is None:
                bl = await is_blacklisted(self.guild.id, member.id, self.spec.key)
                bl_line = f"\n⚠️ **В ЧС ветки:** {bl['reason']}" if bl else ""
                body_text = (
                    f"### Статистика ({self.spec.branch_ru}):\n\n"
                    "```\nПользователь не состоит на ветке\n```"
                    f"{bl_line}{notice_suffix}"
                )
                sal_amt = 0
            else:
                now = int(time.time())
                days_on = max(0, (now - int(profile.get("joined_at") or now)) // 86400)
                voice_str = format_voice_short(int(profile.get("voice_seconds") or 0))
                sal_amt = int(profile.get("salary") or 0)
                body_text = (
                    f"### Статистика ({self.spec.branch_ru}):\n\n"
                    f"• **{self.spec.code}:** `#{profile['staff_number']}` • **Статус:** {status_display} • **Дней:** `{days_on}`\n"
                    f"• **Уровень:** `{profile.get('level', 1)}` • **Рейтинг:** `{float(profile.get('rating', 5.0)):.1f}` • **Онлайн:** `{voice_str}`\n"
                    f"• **{self.spec.currency_name}:** `{format_number(profile.get('points', 0))}` • **Зарплата:** `{format_number(sal_amt)}`\n"
                    f"• **Выговоры:** `{profile.get('warns', 0)}/{max_warns}` • **Устные:** `{profile.get('verbal_warns', 0)}/2`"
                    f"{notice_suffix}"
                )

            rows = [
                ManagePrimaryRow(on_branch=on_branch, has_archive=(profile is not None), salary_amount=sal_amt),
                ManageSecondaryRow(on_branch=on_branch, on_leave=(active_leave is not None)),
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


# ==============================================================================
# 5. Staff Settings Panel (/<plural>-settings)
# ==============================================================================

class StaffLogChannelModal(discord.ui.Modal, title="Указать канал / ветку форума"):
    ch_input = discord.ui.TextInput(
        label="ID канала или ветки форума (или ссылка)",
        placeholder="1312345678901234567",
        max_length=120,
    )

    def __init__(self, panel: "StaffSettingsView"):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        matches = re.findall(r"\d{15,22}", self.ch_input.value.strip())
        if not matches:
            return await send_error_card(interaction, "Неверный ID", "Укажите корректный числовой ID канала или ветки.")
        target_id = int(matches[-1])
        ch = await resolve_sendable_channel(interaction.guild, target_id)
        if ch is None or getattr(ch, "guild", None) != interaction.guild:
            return await send_error_card(interaction, "Не найдено", "Текстовый канал или ветка форума не найдены либо недоступны боту.")
        await update_branch_config(interaction.guild.id, self.panel.spec.key, **{self.panel.selected_log_slot: ch.id})
        await self.panel.refresh(interaction)


class StaffNormsModal(discord.ui.Modal, title="Нормы и лимиты ветки"):
    def __init__(self, panel: "StaffSettingsView", cfg: dict):
        super().__init__()
        self.panel = panel
        self.f_daily = discord.ui.TextInput(label="Дневная норма (баллы/действия)", default=str(cfg.get("daily_norm", 10)), max_length=6)
        self.f_weekly = discord.ui.TextInput(label="Недельная норма", default=str(cfg.get("weekly_norm", 50)), max_length=6)
        self.f_warns = discord.ui.TextInput(label="Макс. выговоров до снятия", default=str(cfg.get("max_warns", 3)), max_length=2)
        self.f_sal = discord.ui.TextInput(label="Зарплата за 1 балл (монет)", default=str(cfg.get("salary_per_point", 10)), max_length=6)
        for item in (self.f_daily, self.f_weekly, self.f_warns, self.f_sal):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        try:
            daily = max(0, int(self.f_daily.value.strip()))
            weekly = max(0, int(self.f_weekly.value.strip()))
            warns = max(1, min(10, int(self.f_warns.value.strip())))
            sal = max(0, int(self.f_sal.value.strip()))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Все поля должны быть целыми числами.")
        await update_branch_config(
            interaction.guild.id,
            self.panel.spec.key,
            daily_norm=daily,
            weekly_norm=weekly,
            max_warns=warns,
            salary_per_point=sal,
        )
        await self.panel.refresh(interaction)


class AddStaffShopItemModal(discord.ui.Modal, title="Добавить товар в магазин ветки"):
    name_in = discord.ui.TextInput(label="Название товара", placeholder="Например: Снятие выговора", max_length=64)
    desc_in = discord.ui.TextInput(label="Описание", placeholder="Краткое описание товара", max_length=200, required=False)
    price_in = discord.ui.TextInput(label="Цена в баллах ветки", placeholder="50", max_length=8)
    type_in = discord.ui.TextInput(
        label="Тип товара (remove_warn/coins/role/custom)",
        placeholder="remove_warn, remove_verbal, coins, role, custom",
        default="custom",
        max_length=20,
    )
    payload_in = discord.ui.TextInput(
        label="Параметр (coins: сумма / role: ID роли)",
        placeholder="Необязательно",
        required=False,
        max_length=32,
    )

    def __init__(self, panel: "StaffSettingsView"):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        try:
            price = max(1, int(self.price_in.value.strip()))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Цена должна быть целым числом > 0.")

        itype = self.type_in.value.strip().lower()
        if itype not in ("remove_warn", "remove_verbal", "coins", "role", "custom"):
            return await send_error_card(interaction, "Неверный тип", "Доступные типы: `remove_warn`, `remove_verbal`, `coins`, `role`, `custom`.")

        payload = {}
        raw_p = self.payload_in.value.strip()
        if itype == "coins":
            try:
                coins = max(1, int(raw_p))
            except ValueError:
                return await send_error_card(interaction, "Ошибка", "Для типа `coins` укажите сумму монет в поле Параметр.")
            payload = {"coins": coins}
        elif itype == "role":
            digits = re.sub(r"\D", "", raw_p)
            role = interaction.guild.get_role(int(digits)) if digits else None
            if not role or role.is_default() or role.managed or role >= interaction.guild.me.top_role:
                return await send_error_card(interaction, "Ошибка роли", "Укажите валидный ID роли ниже роли бота.")
            payload = {"role_id": role.id}

        await add_staff_shop_item(
            interaction.guild.id,
            self.panel.spec.key,
            name=self.name_in.value,
            description=self.desc_in.value or "Товар магазина ветки",
            price_points=price,
            item_type=itype,
            payload=payload,
        )
        await self.panel.refresh(interaction)


class SettingsTabRow(discord.ui.ActionRow["StaffSettingsView"]):
    def __init__(self, current_tab: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Раздел настроек ветки...",
            options=[
                discord.SelectOption(label="1. Роли ветки", value="roles", default=(current_tab == "roles")),
                discord.SelectOption(label="2. Каналы и ветки логов", value="logs", default=(current_tab == "logs")),
                discord.SelectOption(label="3. Нормы и лимиты", value="norms", default=(current_tab == "norms")),
                discord.SelectOption(label="4. Магазин ветки", value="shop", default=(current_tab == "shop")),
            ],
        )
        sel.callback = self.on_tab
        self.add_item(sel)

    async def on_tab(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.tab = interaction.data["values"][0]
        await self.view.refresh(interaction)


class SettingsRoleSlotRow(discord.ui.ActionRow["StaffSettingsView"]):
    def __init__(self, current_slot: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Выберите слот роли...",
            options=[discord.SelectOption(label=lbl, value=k, default=(k == current_slot)) for k, lbl in ROLE_SLOTS],
        )
        sel.callback = self.on_slot
        self.add_item(sel)

    async def on_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_role_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class SettingsRolePickRow(discord.ui.ActionRow["StaffSettingsView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Назначить роль...", min_values=1, max_values=1)
    async def on_pick(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        role = select.values[0]
        if role.is_default() or role.managed:
            return await send_error_card(interaction, "Ошибка", "Нельзя выбрать `@everyone` или роль интеграции.")
        if self.view.selected_role_slot == "global_staff_role_id":
            if role >= interaction.guild.me.top_role:
                return await send_error_card(interaction, "Ошибка иерархии", f"Роль {role.mention} выше или равна роли бота.")
            await update_global_staff_config(interaction.guild.id, global_staff_role_id=role.id)
        else:
            await update_branch_config(interaction.guild.id, self.view.spec.key, **{self.view.selected_role_slot: role.id})
        await self.view.refresh(interaction)


class SettingsRoleClearRow(discord.ui.ActionRow["StaffSettingsView"]):
    @discord.ui.button(label="Очистить выбранную роль", style=discord.ButtonStyle.secondary)
    async def on_clear(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        if self.view.selected_role_slot == "global_staff_role_id":
            await update_global_staff_config(interaction.guild.id, global_staff_role_id=None)
        else:
            await update_branch_config(interaction.guild.id, self.view.spec.key, **{self.view.selected_role_slot: None})
        await self.view.refresh(interaction)


class SettingsLogSlotRow(discord.ui.ActionRow["StaffSettingsView"]):
    def __init__(self, current_slot: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Выберите тип лога / отчёта...",
            options=[discord.SelectOption(label=lbl, value=k, default=(k == current_slot)) for k, lbl in LOG_SLOTS],
        )
        sel.callback = self.on_slot
        self.add_item(sel)

    async def on_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_log_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class SettingsLogBtnsRow(discord.ui.ActionRow["StaffSettingsView"]):
    @discord.ui.button(label="Указать ID канала / ветки", style=discord.ButtonStyle.primary)
    async def on_set(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(StaffLogChannelModal(self.view))

    @discord.ui.button(label="Очистить", style=discord.ButtonStyle.secondary)
    async def on_clear(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        await update_branch_config(interaction.guild.id, self.view.spec.key, **{self.view.selected_log_slot: None})
        await self.view.refresh(interaction)

    @discord.ui.button(label="Автосоздать форум и посты", style=discord.ButtonStyle.success)
    async def on_auto_forum(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        spec = self.view.spec
        if "COMMUNITY" not in guild.features:
            return await send_error_card(
                interaction,
                "Требуется Сообщество (Community)",
                "Для автосоздания форума включите режим Сообщества в настройках сервера Discord, либо укажите ID каналов вручную.",
            )

        cfg = await get_branch_config(guild.id, spec.key)
        posts = [
            ("log_manage_channel_id", "Управление составом", f"Логи назначений, снятий и изменений показателей ветки {spec.branch_ru}."),
            ("log_warns_channel_id", "Выговоры и устные", f"Логи выдачи и снятия выговоров и устных предупреждений ({spec.branch_ru})."),
            ("log_vacation_channel_id", "Заявки на отпуск", f"Отчёты на отпуск сотрудников ветки {spec.branch_ru}."),
            ("log_timeoff_channel_id", "Заявки на отгул", f"Запросы на короткие отгулы сотрудников ветки {spec.branch_ru}."),
            ("log_task_channel_id", "Задания ветки", f"Активные и выполненные задания ветки {spec.branch_ru}."),
            ("log_shop_channel_id", "Магазин и выплаты", f"Покупки в магазине стаффа и выплаты зарплат ({spec.branch_ru})."),
            ("log_blacklist_channel_id", "Чёрный список", f"Логи внесения и выноса из ЧС ветки {spec.branch_ru}."),
        ]
        missing = [p for p in posts if not cfg.get(p[0])]
        if not missing:
            return await send_error_card(
                interaction,
                "Уже настроено",
                "Все ветки логов уже привязаны. Чтобы пересоздать какую-либо ветку, сначала очистите её.",
            )

        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, send_messages_in_threads=True,
                create_public_threads=True, manage_threads=True,
            ),
        }
        for rk in ("staff_role_id", "curator_role_id"):
            r = guild.get_role(cfg.get(rk)) if cfg.get(rk) else None
            if r:
                overwrites[r] = discord.PermissionOverwrite(view_channel=True, send_messages_in_threads=True)

        try:
            forum = await guild.create_forum(
                name=f"логи-{spec.plural}",
                overwrites=overwrites,
                topic=f"Форум логов, отпусков и заданий ветки {spec.branch_ru} • Noris",
            )
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось создать форум-канал («Управление каналами»).")

        updates = {}
        for col, title, starter in missing:
            try:
                created = await forum.create_thread(name=title, content=starter)
                updates[col] = created.thread.id
            except (discord.Forbidden, discord.HTTPException):
                pass
        if updates:
            await update_branch_config(guild.id, spec.key, **updates)
        await self.view.refresh(interaction)


class SettingsNormsBtnRow(discord.ui.ActionRow["StaffSettingsView"]):
    @discord.ui.button(label="Изменить нормы и лимиты", style=discord.ButtonStyle.primary)
    async def on_edit(self, interaction: discord.Interaction, button: discord.ui.Button):
        cfg = await get_branch_config(interaction.guild.id, self.view.spec.key)
        await interaction.response.send_modal(StaffNormsModal(self.view, cfg))


class SettingsShopBtnsRow(discord.ui.ActionRow["StaffSettingsView"]):
    @discord.ui.button(label="Добавить товар", style=discord.ButtonStyle.primary)
    async def on_add(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(AddStaffShopItemModal(self.view))

    @discord.ui.button(label="Добавить базовые товары", style=discord.ButtonStyle.secondary)
    async def on_seed(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        await seed_default_shop_items(interaction.guild.id, self.view.spec.key)
        await self.view.refresh(interaction)


class SettingsShopDeleteRow(discord.ui.ActionRow["StaffSettingsView"]):
    def __init__(self, items: list[dict]):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Удалить товар из магазина...",
            options=[
                discord.SelectOption(
                    label=f"#{it['id']} • {it['name']} ({it['price_points']} б.)"[:100],
                    value=str(it["id"]),
                )
                for it in items[:25]
            ],
        )
        sel.callback = self.on_del
        self.add_item(sel)

    async def on_del(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        item_id = int(interaction.data["values"][0])
        await delete_staff_shop_item(interaction.guild.id, self.view.spec.key, item_id)
        await self.view.refresh(interaction)


class StaffSettingsView(NorisLayout):
    def __init__(self, guild: discord.Guild, author: discord.Member, spec: BranchSpec):
        super().__init__(timeout=300)
        self.guild = guild
        self.author = author
        self.spec = spec
        self.tab = "roles"
        self.selected_role_slot = "staff_role_id"
        self.selected_log_slot = "log_manage_channel_id"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if not await has_category_access(interaction.guild, interaction.user, self.spec.setup_perm):
            await send_error_card(interaction, "Нет доступа", "Ваш доступ к настройкам ветки отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        cfg = await get_branch_config(self.guild.id, self.spec.key)
        rows: list[discord.ui.ActionRow] = [SettingsTabRow(self.tab)]

        if self.tab == "roles":
            gcfg = await get_global_staff_config(self.guild.id)
            slot_lbl = dict(ROLE_SLOTS).get(self.selected_role_slot, "—")
            body = (
                f"**Редактируемый параметр:** `{slot_lbl}`\n\n"
                f"• **Основная роль ({self.spec.title}):** {fmt_role(self.guild, cfg.get('staff_role_id'))}\n"
                f"• **Роль куратора:** {fmt_role(self.guild, cfg.get('curator_role_id'))}\n"
                f"• **Роль отпуска:** {fmt_role(self.guild, cfg.get('vacation_role_id'))}\n"
                f"• **Роль ЧС ветки:** {fmt_role(self.guild, cfg.get('blacklist_role_id'))}\n"
                f"• **Общая роль Staff (все ветки):** {fmt_role(self.guild, gcfg.get('global_staff_role_id'))}\n\n"
                "-# Общая роль Staff выдаётся автоматически при назначении на любую ветку и снимается только при снятии со всех веток."
            )
            rows.extend([SettingsRoleSlotRow(self.selected_role_slot), SettingsRolePickRow(), SettingsRoleClearRow()])
        elif self.tab == "logs":
            slot_lbl = dict(LOG_SLOTS).get(self.selected_log_slot, "—")
            lines = [f"**Редактируемый слот:** `{slot_lbl}`", ""]
            for k, lbl in LOG_SLOTS:
                lines.append(f"• **{lbl}:** {fmt_channel(self.guild, cfg.get(k))}")
            body = "\n".join(lines)
            rows.extend([SettingsLogSlotRow(self.selected_log_slot), SettingsLogBtnsRow()])
        elif self.tab == "norms":
            body = (
                f"• **Дневная норма:** `{cfg.get('daily_norm', 10)}`\n"
                f"• **Недельная норма:** `{cfg.get('weekly_norm', 50)}`\n"
                f"• **Максимум выговоров:** `{cfg.get('max_warns', 3)}`\n"
                f"• **Курс зарплаты за 1 балл:** `{cfg.get('salary_per_point', 10)}` монет"
            )
            rows.append(SettingsNormsBtnRow())
        else:
            shop_items = await list_staff_shop_items(self.guild.id, self.spec.key)
            if shop_items:
                lines = [
                    f"• `#{it['id']}` **{it['name']}** — `{it['price_points']}` {self.spec.currency_name} (`{it['item_type']}`)"
                    for it in shop_items
                ]
                body = "**Товары магазина ветки:**\n" + "\n".join(lines)
            else:
                body = "В магазине ветки пока нет товаров. Добавьте их вручную или нажмите **«Добавить базовые товары»**."
            rows.append(SettingsShopBtnsRow())
            if shop_items:
                rows.append(SettingsShopDeleteRow(shop_items))

        self.add_item(self.build_container(f"{self.spec.branch_ru} • Настройки ветки", body, self.author, *rows))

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
# 6. Staff Blacklist Panel (/<plural>-blacklist)
# ==============================================================================

class BlacklistAddModal(discord.ui.Modal, title="Добавить в ЧС ветки"):
    reason_in = discord.ui.TextInput(
        label="Причина внесения в ЧС",
        style=discord.TextStyle.paragraph,
        max_length=400,
        required=True,
    )
    dur_in = discord.ui.TextInput(
        label="Срок (например: 30d, пусто = навсегда)",
        placeholder="30d / 90d / пусто",
        max_length=24,
        required=False,
    )

    def __init__(self, panel: "StaffBlacklistView", target: discord.abc.User):
        super().__init__()
        self.panel = panel
        self.target = target

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        spec = self.panel.spec
        expires_at = None
        raw_dur = self.dur_in.value.strip()
        if raw_dur:
            ok, secs = parse_duration(raw_dur, allow_permanent=True)
            if not ok:
                return await send_error_card(interaction, "Неверный срок", "Укажите срок в формате `7d`, `30d` или оставьте пустым для бессрочного ЧС.")
            if secs:
                expires_at = int(time.time()) + secs

        await add_to_blacklist(guild.id, self.target.id, spec.key, self.reason_in.value, interaction.user.id, expires_at)

        cfg = await get_branch_config(guild.id, spec.key)
        member = guild.get_member(self.target.id)
        if member:
            for rk in ("staff_role_id", "vacation_role_id"):
                role = guild.get_role(cfg.get(rk)) if cfg.get(rk) else None
                if role and role in member.roles and role < guild.me.top_role:
                    try:
                        await member.remove_roles(role, reason=f"ЧС ветки {spec.title}")
                    except (discord.Forbidden, discord.HTTPException):
                        pass
            bl_role = guild.get_role(cfg.get("blacklist_role_id")) if cfg.get("blacklist_role_id") else None
            if bl_role and bl_role < guild.me.top_role and bl_role not in member.roles:
                try:
                    await member.add_roles(bl_role, reason=f"ЧС ветки {spec.title}")
                except (discord.Forbidden, discord.HTTPException):
                    pass

        if member:
            await sync_global_staff_role(guild, member, removed_branch_role_id=cfg.get("staff_role_id"))
        await end_active_leaves(guild.id, self.target.id, spec.key)
        if await get_staff_member(guild.id, self.target.id, spec.key):
            await update_staff_member(guild.id, self.target.id, spec.key, status="Неактивен")

        self.panel.notice = f"Пользователь {self.target.mention} добавлен в ЧС ветки **{spec.branch_ru}**."
        await self.panel.refresh(interaction)

        exp_txt = f"до <t:{expires_at}:f>" if expires_at else "Навсегда"
        spawn_background(
            send_log_card(
                guild,
                cfg.get("log_blacklist_channel_id") or cfg.get("log_manage_channel_id"),
                f"{spec.branch_ru} • Добавлен в ЧС",
                f"• **Пользователь:** {self.target.mention} (`{self.target.id}`)\n• **Куратор:** {interaction.user.mention}\n• **Срок:** {exp_txt}\n• **Причина:** {clean_inline(self.reason_in.value)}",
                self.target,
            ),
            label="staff_bl_add_log",
        )


class BlacklistUserAddRow(discord.ui.ActionRow["StaffBlacklistView"]):
    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Добавить пользователя в ЧС ветки...", min_values=1, max_values=1)
    async def on_pick(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        target = select.values[0]
        if target.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя добавить бота в ЧС ветки.")
        await interaction.response.send_modal(BlacklistAddModal(self.view, target))


class BlacklistRemoveRow(discord.ui.ActionRow["StaffBlacklistView"]):
    def __init__(self, guild: discord.Guild, entries: list[dict]):
        super().__init__()
        options = []
        for rec in entries[:25]:
            uid = int(rec["user_id"])
            m = guild.get_member(uid)
            label = f"Убрать из ЧС: {m.name if m else uid}"[:100]
            options.append(discord.SelectOption(label=label, value=str(uid), description=clean_inline(rec["reason"])[:100]))
        sel = discord.ui.Select(placeholder="Убрать пользователя из ЧС...", options=options)
        sel.callback = self.on_remove
        self.add_item(sel)

    async def on_remove(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        spec = self.view.spec
        uid = int(interaction.data["values"][0])
        await remove_from_blacklist(guild.id, uid, spec.key)

        cfg = await get_branch_config(guild.id, spec.key)
        bl_role = guild.get_role(cfg.get("blacklist_role_id")) if cfg.get("blacklist_role_id") else None
        member = guild.get_member(uid)
        if member and bl_role and bl_role in member.roles and bl_role < guild.me.top_role:
            try:
                await member.remove_roles(bl_role, reason=f"Вынос из ЧС ветки {spec.title}")
            except (discord.Forbidden, discord.HTTPException):
                pass

        self.view.notice = f"Пользователь <@{uid}> удалён из ЧС ветки."
        await self.view.refresh(interaction)


class GenericPaginationRow(discord.ui.ActionRow):
    def __init__(self, page: int, total_pages: int):
        super().__init__()
        self.btn_prev.disabled = page <= 1
        self.btn_next.disabled = page >= total_pages

    @discord.ui.button(label="‹ Назад", style=discord.ButtonStyle.secondary)
    async def btn_prev(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.page = max(1, self.view.page - 1)
        await self.view.refresh(interaction)

    @discord.ui.button(label="Вперёд ›", style=discord.ButtonStyle.secondary)
    async def btn_next(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.page = min(self.view.total_pages, self.view.page + 1)
        await self.view.refresh(interaction)


class StaffBlacklistView(NorisLayout):
    PER_PAGE = 6

    def __init__(self, guild: discord.Guild, caller: discord.Member, spec: BranchSpec):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.spec = spec
        self.page = 1
        self.total_pages = 1
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if not await can_manage_branch(interaction.guild, interaction.user, self.spec):
            await send_error_card(interaction, "Нет доступа", "Нет прав управления ЧС ветки.")
            return False
        return True

    async def build(self):
        self.clear_items()
        entries = await list_blacklist(self.guild.id, self.spec.key)
        self.total_pages = max(1, math.ceil(len(entries) / self.PER_PAGE))
        self.page = min(self.page, self.total_pages)
        start = (self.page - 1) * self.PER_PAGE
        page_entries = entries[start : start + self.PER_PAGE]

        prefix = f"> {self.notice}\n\n" if self.notice else ""
        if not page_entries:
            body = f"{prefix}Чёрный список ветки **{self.spec.branch_ru}** пуст."
        else:
            lines = []
            for idx, rec in enumerate(page_entries, start=start + 1):
                exp = f"до <t:{int(rec['expires_at'])}:d>" if rec.get("expires_at") else "Навсегда"
                lines.append(
                    f"**{idx}.** <@{rec['user_id']}> (`{rec['user_id']}`) • {exp}\n"
                    f"└ Причина: {clean_inline(rec['reason'])} *(выдал <@{rec['added_by']}>)*"
                )
            body = f"{prefix}" + "\n".join(lines) + f"\n\n-# Страница {self.page}/{self.total_pages} • Всего в ЧС: {len(entries)}"

        rows: list[discord.ui.ActionRow] = [BlacklistUserAddRow()]
        if page_entries:
            rows.append(BlacklistRemoveRow(self.guild, page_entries))
        if self.total_pages > 1:
            rows.append(GenericPaginationRow(self.page, self.total_pages))

        self.add_item(self.build_container(f"{self.spec.branch_ru} • Чёрный список", body, self.caller, *rows))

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
# 7. Staff Shop View (/<plural>-shop)
# ==============================================================================

class StaffShopBuyRow(discord.ui.ActionRow["StaffShopView"]):
    def __init__(self, items: list[dict], currency_name: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Выберите товар для покупки...",
            options=[
                discord.SelectOption(
                    label=f"{it['name']} — {it['price_points']} {currency_name}"[:100],
                    value=str(it["id"]),
                    description=(it.get("description") or "Купить товар")[:100],
                )
                for it in items[:25]
            ],
        )
        sel.callback = self.on_buy
        self.add_item(sel)

    async def on_buy(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        spec = self.view.spec
        item_id = int(interaction.data["values"][0])

        res = await purchase_staff_shop_item(guild.id, interaction.user.id, spec.key, item_id)
        if not res["ok"]:
            self.view.notice = f"❌ {res['error']}"
            return await self.view.refresh(interaction)

        item = res["item"]
        itype = item["item_type"]
        payload = item["payload_dict"]
        extra_note = ""

        if itype == "coins":
            coins = int(payload.get("coins") or 0)
            if coins > 0:
                await add_balance(
                    guild.id,
                    interaction.user.id,
                    coins,
                    tx_type="staff_shop",
                    description=f"Обмен в магазине {spec.title}: {item['name']}",
                )
                eco_cfg = await get_economy_config(guild.id)
                extra_note = f" Начислено **{format_currency(coins, eco_cfg)}**."
        elif itype == "role":
            rid = payload.get("role_id")
            role = guild.get_role(int(rid)) if rid else None
            if role and role < guild.me.top_role:
                try:
                    await interaction.user.add_roles(role, reason=f"Покупка в магазине {spec.title}")
                    extra_note = f" Выдана роль {role.mention}."
                except (discord.Forbidden, discord.HTTPException):
                    extra_note = " Не удалось выдать роль автоматически — обратитесь к куратору."
        elif itype == "remove_warn":
            extra_note = " Снят 1 строгий выговор."
        elif itype == "remove_verbal":
            extra_note = " Снято 1 устное предупреждение."

        self.view.notice = (
            f"✅ Куплено: **{item['name']}** за `{item['price_points']}` {spec.currency_name}. "
            f"Остаток: `{res['points_left']}`.{extra_note}"
        )
        await self.view.refresh(interaction)

        cfg = await get_branch_config(guild.id, spec.key)
        spawn_background(
            send_log_card(
                guild,
                cfg.get("log_shop_channel_id") or cfg.get("log_manage_channel_id"),
                f"{spec.branch_ru} • Покупка в магазине",
                f"• **Сотрудник:** {interaction.user.mention} (`{interaction.user.id}`)\n• **Товар:** {item['name']}\n• **Цена:** `{item['price_points']}` {spec.currency_name}",
                interaction.user,
            ),
            label="staff_shop_log",
        )


class StaffShopView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, spec: BranchSpec):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.spec = spec
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        return True

    async def build(self):
        self.clear_items()
        profile = await ensure_staff_member(self.guild.id, self.caller.id, self.spec.key)
        items = await list_staff_shop_items(self.guild.id, self.spec.key)
        prefix = f"> {self.notice}\n\n" if self.notice else ""

        if not items:
            body = (
                f"{prefix}**Ваш баланс:** `{format_number(profile.get('points', 0))}` {self.spec.currency_name}\n\n"
                f"Магазин ветки пока пуст. Настройте товары в `/{self.spec.plural}-settings`."
            )
            rows: list[discord.ui.ActionRow] = []
        else:
            lines = [
                f"**Ваш баланс:** `{format_number(profile.get('points', 0))}` {self.spec.currency_name}",
                "",
            ]
            for it in items:
                lines.append(
                    f"• **{it['name']}** — `{format_number(it['price_points'])}` {self.spec.currency_name}\n"
                    f"  -# {clean_inline(it.get('description'))}"
                )
            body = f"{prefix}" + "\n".join(lines)
            rows = [StaffShopBuyRow(items, self.spec.currency_name)]

        self.add_item(self.build_container(f"{self.spec.branch_ru} • Магазин стаффа", body, self.caller, *rows))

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
# 8. Staff Table View (/<plural>-table)
# ==============================================================================

class TableSortRow(discord.ui.ActionRow["StaffTableView"]):
    def __init__(self, current_sort: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Сортировка таблицы...",
            options=[
                discord.SelectOption(label="По баллам за неделю", value="week_points", default=(current_sort == "week_points")),
                discord.SelectOption(label="По общим баллам", value="points", default=(current_sort == "points")),
                discord.SelectOption(label="По онлайну (войс)", value="voice", default=(current_sort == "voice")),
                discord.SelectOption(label="По выговорам", value="warns", default=(current_sort == "warns")),
            ],
        )
        sel.callback = self.on_sort
        self.add_item(sel)

    async def on_sort(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.sort_by = interaction.data["values"][0]
        self.view.page = 1
        await self.view.refresh(interaction)


class StaffTableView(NorisLayout):
    PER_PAGE = 8

    def __init__(self, guild: discord.Guild, caller: discord.Member, spec: BranchSpec):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.spec = spec
        self.sort_by = "week_points"
        self.page = 1
        self.total_pages = 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта таблица открыта другим пользователем.")
            return False
        return True

    async def build(self):
        self.clear_items()
        cfg = await get_branch_config(self.guild.id, self.spec.key)
        all_rows = await list_branch_staff(self.guild.id, self.spec.key)
        week_pairs = get_current_week_day_keys()
        week_totals = await get_branch_weekly_totals(self.guild.id, self.spec.key, [dk for _, dk in week_pairs])

        enriched = []
        for r in all_rows:
            uid = int(r["user_id"])
            member = self.guild.get_member(uid)
            if not member or not member_has_branch_role(member, cfg):
                continue
            wt = week_totals.get(uid, {"points": 0, "voice_seconds": 0, "actions_count": 0})
            enriched.append({**r, "week_points": wt["points"], "week_voice": wt["voice_seconds"]})

        if self.sort_by == "points":
            enriched.sort(key=lambda x: (-int(x["points"]), int(x["staff_number"])))
        elif self.sort_by == "voice":
            enriched.sort(key=lambda x: (-int(x["voice_seconds"]), int(x["staff_number"])))
        elif self.sort_by == "warns":
            enriched.sort(key=lambda x: (-int(x["warns"]), -int(x["verbal_warns"]), int(x["staff_number"])))
        else:
            enriched.sort(key=lambda x: (-int(x["week_points"]), -int(x["points"])))

        self.total_pages = max(1, math.ceil(len(enriched) / self.PER_PAGE))
        self.page = min(self.page, self.total_pages)
        start = (self.page - 1) * self.PER_PAGE
        page_rows = enriched[start : start + self.PER_PAGE]
        weekly_norm = int(cfg.get("weekly_norm") or 50)
        max_warns = int(cfg.get("max_warns") or 3)

        if not page_rows:
            body = f"На ветке **{self.spec.branch_ru}** пока нет активных сотрудников."
        else:
            lines = []
            for idx, r in enumerate(page_rows, start=start + 1):
                badge = STATUS_BADGES.get(r["status"], "🟢 Активен").split()[0]
                norm_mark = "✅" if r["week_points"] >= weekly_norm else "▫"
                lines.append(
                    f"**{idx}.** {badge} <@{r['user_id']}> (`{self.spec.code} #{r['staff_number']}`)\n"
                    f"└ Неделя: `{r['week_points']}/{weekly_norm}` {norm_mark} • Всего: `{r['points']}` • Войс: `{format_voice_short(r['voice_seconds'])}` • Выг: `{r['warns']}/{max_warns}`"
                )
            body = "\n".join(lines) + f"\n\n-# Страница {self.page}/{self.total_pages} • Активных сотрудников: {len(enriched)}"

        rows: list[discord.ui.ActionRow] = [TableSortRow(self.sort_by)]
        if self.total_pages > 1:
            rows.append(GenericPaginationRow(self.page, self.total_pages))

        self.add_item(self.build_container(f"{self.spec.branch_ru} • Таблица нормы", body, self.caller, *rows))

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
# 9. Staff Task Creation Modal & Active Tasks Overview (/<branch>-task)
# ==============================================================================

class CreateTaskModal(discord.ui.Modal, title="Создать задание для ветки"):
    title_in = discord.ui.TextInput(label="Заголовок задания", max_length=80, required=True)
    desc_in = discord.ui.TextInput(label="Описание задания", style=discord.TextStyle.paragraph, max_length=600, required=True)
    pts_in = discord.ui.TextInput(label="Награда в баллах ветки", default="15", max_length=6, required=True)
    coins_in = discord.ui.TextInput(label="Доп. награда в монетах (0 = без монет)", default="0", max_length=8, required=False)
    deadline_in = discord.ui.TextInput(label="Дедлайн (24h, 3d; пусто = без срока)", required=False, max_length=20)

    def __init__(self, spec: BranchSpec, assignee: discord.Member | None):
        super().__init__()
        self.spec = spec
        self.assignee = assignee

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        guild = interaction.guild
        try:
            pts = max(0, int(self.pts_in.value.strip()))
            coins = max(0, int((self.coins_in.value or "0").strip()))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Награды должны быть целыми числами.")

        deadline_at = None
        raw_dl = self.deadline_in.value.strip()
        if raw_dl:
            ok, secs = parse_duration(raw_dl, allow_permanent=False)
            if not ok or not secs:
                return await send_error_card(interaction, "Неверный дедлайн", "Укажите срок в формате `12h`, `2d`, `1w`.")
            deadline_at = int(time.time()) + secs

        task = await create_task(
            guild.id,
            self.spec.key,
            interaction.user.id,
            assignee_id=self.assignee.id if self.assignee else None,
            title=self.title_in.value,
            description=self.desc_in.value,
            reward_points=pts,
            reward_coins=coins,
            deadline_at=deadline_at,
        )

        cfg = await get_branch_config(guild.id, self.spec.key)
        eco_cfg = await get_economy_config(guild.id)
        target_ch = await resolve_sendable_channel(guild, cfg.get("log_task_channel_id"))
        if target_ch is None and isinstance(interaction.channel, (discord.TextChannel, discord.Thread)):
            target_ch = interaction.channel

        card_view = build_task_card_view(guild, self.spec, task, eco_cfg=eco_cfg)
        if target_ch:
            try:
                msg = await target_ch.send(view=card_view)
                await set_task_message(task["id"], target_ch.id, msg.id)
                await interaction.followup.send(
                    view=noris_card(
                        f"Задание #{task['id']} опубликовано",
                        f"Карточка задания отправлена в {target_ch.mention}.",
                        interaction.user,
                    ),
                    ephemeral=True,
                )
                return
            except (discord.Forbidden, discord.HTTPException):
                pass

        await interaction.followup.send(
            view=noris_card(
                f"Задание #{task['id']} создано",
                f"Задание сохранено, но канал заданий не настроен в `/{self.spec.plural}-settings`.",
                interaction.user,
            ),
            ephemeral=True,
        )


def register_staff_dynamic_items(bot: commands.Bot):
    """Регистрирует persistent DynamicItem-кнопки отпусков и заданий (вызывать в setup_hook)."""
    bot.add_dynamic_items(StaffLeaveDecisionButton, StaffTaskActionButton)
