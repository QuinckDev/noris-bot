import re
import discord
from core.permissions import has_category_access, is_user_quarantined
from core.style import NorisLayout, noris_card, safe_defer, send_error_card, spawn_background
from bots.moderation.db import (
    create_vacation_request,
    decide_vacation_request,
    ensure_staff_profile,
    get_active_or_pending_vacation,
    get_mod_config,
    get_staff_profile,
    get_vacation_by_id,
    set_vacation_message,
)
from bots.moderation.staff_common import BRANCH_META, member_has_branch_role
from bots.moderation.utils import format_duration, parse_duration

MIN_VACATION_SECONDS = 3600         # 1 час
MAX_VACATION_SECONDS = 60 * 86400   # 60 дней


async def _notify_user_dm(user: discord.abc.User | None, title: str, body: str):
    if user is None:
        return
    try:
        await user.send(view=noris_card(title, body))
    except (discord.Forbidden, discord.HTTPException):
        pass


async def _resolve_report_target(guild: discord.Guild, target_id: int | None):
    if not target_id:
        return None
    target = guild.get_channel_or_thread(target_id)
    if target is None:
        try:
            target = await guild.fetch_channel(target_id)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            return None
    if not isinstance(target, (discord.Thread, discord.TextChannel)):
        return None
    if isinstance(target, discord.Thread) and target.archived:
        try:
            await target.edit(archived=False)
        except (discord.Forbidden, discord.HTTPException):
            return None
    return target


def build_vacation_report_view(
    target_user: discord.abc.User,
    branch: str,
    vacation: dict,
    *,
    staff_number: int | None = None,
    reviewer: discord.abc.User | None = None,
) -> discord.ui.LayoutView:
    meta = BRANCH_META[branch]
    vac_id = int(vacation["id"])
    dur_text = format_duration(int(vacation["duration_seconds"]))
    reason = str(vacation.get("reason") or "—")
    status = str(vacation.get("status") or "pending")
    requested_at = int(vacation.get("requested_at") or 0)

    staff_tag = f" • `{meta['code']} #{staff_number}`" if staff_number else ""
    header_text = (
        f"### Запрос на отпуск • {meta['title']}\n"
        f"• **Сотрудник:** {target_user.mention} (`{target_user.name}`){staff_tag}\n"
        f"• **ID:** `{target_user.id}`\n"
        f"• **Подано:** <t:{requested_at}:f>"
    )

    if status == "pending":
        status_block = "• **Статус:** ⏳ На рассмотрении"
    elif status == "approved":
        ends_at = vacation.get("ends_at")
        ends_text = f" (до <t:{int(ends_at)}:f>)" if ends_at else ""
        rev_text = f" • {reviewer.mention}" if reviewer else (f" • <@{vacation['reviewed_by']}>" if vacation.get("reviewed_by") else "")
        status_block = f"• **Статус:** ✅ Одобрено{ends_text}{rev_text}"
    elif status == "rejected":
        rev_text = f" • {reviewer.mention}" if reviewer else (f" • <@{vacation['reviewed_by']}>" if vacation.get("reviewed_by") else "")
        status_block = f"• **Статус:** ❌ Отклонено{rev_text}"
    else:
        status_block = "• **Статус:** ⚪ Завершён"

    details_text = (
        f"• **Срок отпуска:** `{dur_text}`\n"
        f"• **Причина:** {reason}\n"
        f"{status_block}\n\n"
        f"-# Заявка #{vac_id} • Ветка: {meta['branch_ru']}"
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
                VacationDecisionButton("approve", vac_id),
                VacationDecisionButton("reject", vac_id),
            )
        )
    elif status in ("approved", "rejected"):
        rev_name = reviewer.name if reviewer else str(vacation.get("reviewed_by") or "Куратор")
        btn_label = f"Одобрил {rev_name}" if status == "approved" else f"Отклонил {rev_name}"
        btn_style = discord.ButtonStyle.success if status == "approved" else discord.ButtonStyle.danger
        items.append(discord.ui.Separator())
        items.append(
            discord.ui.ActionRow(
                discord.ui.Button(
                    label=btn_label[:80],
                    style=btn_style,
                    disabled=True,
                    custom_id=f"noris_vac:done:{vac_id}",
                )
            )
        )

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


class VacationDecisionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_vac:(?P<action>approve|reject):(?P<vac_id>\d+)",
):
    def __init__(self, action: str, vac_id: int):
        self.action = action
        self.vac_id = vac_id
        is_approve = action == "approve"
        super().__init__(
            discord.ui.Button(
                label="Одобрить" if is_approve else "Отклонить",
                style=discord.ButtonStyle.success if is_approve else discord.ButtonStyle.danger,
                custom_id=f"noris_vac:{action}:{vac_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ):
        return cls(match["action"], int(match["vac_id"]))

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return

        if not await safe_defer(interaction):
            return

        if await is_user_quarantined(guild.id, interaction.user.id):
            return await send_error_card(
                interaction,
                "Доступ ограничен",
                "Вы находитесь в карантине анти-нюка и не можете рассматривать заявки.",
            )

        vac = await get_vacation_by_id(self.vac_id)
        if not vac or int(vac["guild_id"]) != guild.id:
            return await send_error_card(interaction, "Не найдено", "Заявка на отпуск не найдена.")

        branch = vac["branch"]
        meta = BRANCH_META[branch]
        if not await has_category_access(guild, interaction.user, meta["manage_perm"]):
            return await send_error_card(
                interaction,
                "Нет доступа",
                f"Рассматривать отпуска ветки **{meta['branch_ru']}** могут только пользователи с доступом к категории управления этой веткой (`/permissions`).",
            )

        approve = self.action == "approve"
        updated = await decide_vacation_request(
            self.vac_id,
            approve=approve,
            reviewer_id=interaction.user.id,
        )
        if not updated:
            return await send_error_card(interaction, "Уже рассмотрено", "Эта заявка на отпуск уже обработана.")

        uid = int(updated["user_id"])
        target_user = guild.get_member(uid)
        if target_user is None:
            try:
                target_user = await interaction.client.fetch_user(uid)
            except (discord.NotFound, discord.HTTPException):
                target_user = interaction.user

        profile = await get_staff_profile(guild.id, uid, branch)
        staff_num = int(profile["staff_number"]) if profile else None

        new_view = build_vacation_report_view(
            target_user,
            branch,
            updated,
            staff_number=staff_num,
            reviewer=interaction.user,
        )
        try:
            await interaction.edit_original_response(view=new_view)
        except (discord.NotFound, discord.HTTPException):
            pass

        dur_text = format_duration(int(updated["duration_seconds"]))
        if approve:
            ends_at = int(updated["ends_at"])
            dm_title = f"{guild.name} • Отпуск одобрен ({meta['title']})"
            dm_body = (
                f"Ваш запрос на отпуск по ветке **{meta['title']}** одобрен.\n"
                f"• **Одобрил:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                f"• **Срок:** `{dur_text}` (до <t:{ends_at}:f>)\n"
                f"• **Текущий статус:** 🟡 В отпуске"
            )
        else:
            dm_title = f"{guild.name} • Отпуск отклонён ({meta['title']})"
            dm_body = (
                f"Ваш запрос на отпуск по ветке **{meta['title']}** отклонён.\n"
                f"• **Рассмотрел:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                f"• **Запрошенный срок:** `{dur_text}`"
            )

        spawn_background(_notify_user_dm(target_user, dm_title, dm_body), label="vacation_decision_dm")


async def handle_vacation_command(
    interaction: discord.Interaction,
    branch: str,
    duration: str,
    reason: str,
):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return

    if not await safe_defer(interaction, ephemeral=True):
        return

    guild = interaction.guild
    member = interaction.user
    meta = BRANCH_META[branch]

    if await is_user_quarantined(guild.id, member.id):
        return await send_error_card(
            interaction,
            "Доступ ограничен",
            "Вы находитесь в карантине анти-нюка и не можете запрашивать отпуск.",
        )

    cfg = await get_mod_config(guild.id)
    if not member_has_branch_role(member, cfg, branch):
        return await send_error_card(
            interaction,
            "Нет доступа",
            f"Команда доступна только действующим сотрудникам с ролью **{meta['title']}**.",
        )

    cleaned_reason = reason.strip()
    if not cleaned_reason:
        return await send_error_card(interaction, "Пустая причина", "Укажите причину отпуска.")
    if len(cleaned_reason) > 500:
        return await send_error_card(interaction, "Слишком длинная причина", "Причина не должна превышать 500 символов.")

    ok, seconds = parse_duration(duration, allow_permanent=False)
    if not ok or not seconds:
        return await send_error_card(
            interaction,
            "Неверный формат срока",
            "Укажите длительность в формате `1d`, `3d`, `7d`, `2w` (например: `7d`).",
        )
    if seconds < MIN_VACATION_SECONDS or seconds > MAX_VACATION_SECONDS:
        return await send_error_card(
            interaction,
            "Недопустимый срок",
            "Длительность отпуска должна быть от **1 часа** до **60 дней**.",
        )

    existing = await get_active_or_pending_vacation(guild.id, member.id, branch)
    if existing:
        if existing["status"] == "pending":
            return await send_error_card(
                interaction,
                "Заявка уже отправлена",
                f"У вас уже есть активная заявка на отпуск (`#{existing['id']}`), ожидающая рассмотрения.",
            )
        ends_at = existing.get("ends_at")
        ends_str = f" до <t:{int(ends_at)}:f>" if ends_at else ""
        return await send_error_card(
            interaction,
            "Вы уже в отпуске",
            f"У вас уже активен одобренный отпуск по ветке **{meta['title']}**{ends_str}.",
        )

    report_target_id = cfg.get(meta["vacation_log_col"])
    report_target = await _resolve_report_target(guild, report_target_id)
    if report_target is None:
        return await send_error_card(
            interaction,
            "Канал отчётов не настроен",
            f"Канал или ветка для отчётов на отпуск не заданы (или недоступны). Настройте их в `{meta['setup_cmd']}`.",
        )

    profile = await ensure_staff_profile(guild.id, member.id, branch)
    vac_id = await create_vacation_request(guild.id, member.id, branch, cleaned_reason, seconds)
    vac_row = await get_vacation_by_id(vac_id)

    report_view = build_vacation_report_view(
        member,
        branch,
        vac_row,
        staff_number=int(profile["staff_number"]),
    )

    try:
        msg = await report_target.send(view=report_view)
        await set_vacation_message(vac_id, report_target.id, msg.id)
    except (discord.Forbidden, discord.HTTPException):
        return await send_error_card(
            interaction,
            "Ошибка отправки отчёта",
            f"Не удалось отправить отчёт в {report_target.mention}. Проверьте права бота на отправку сообщений.",
        )

    dur_text = format_duration(seconds)
    confirm_card = noris_card(
        f"Запрос на отпуск отправлен • {meta['title']}",
        (
            f"Ваша заявка `#{vac_id}` отправлена на рассмотрение в {report_target.mention}.\n\n"
            f"• **Срок:** `{dur_text}`\n"
            f"• **Причина:** {cleaned_reason}"
        ),
        member,
    )
    await interaction.followup.send(view=confirm_card, ephemeral=True)
