import math
import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import has_category_access, is_user_quarantined
from core.style import NorisLayout, safe_defer, send_error_card, spawn_background
from bots.moderation.constants import (
    PUNISHMENT_DENIAL,
    PUNISHMENT_LABELS,
    PUNISHMENT_LOG_COLUMNS,
    PUNISHMENT_ROLE_COLUMNS,
)
from bots.moderation.db import (
    delete_punishment_by_id,
    get_mod_config,
    get_user_punishment_history,
    has_active_punishment_of_type,
)
from bots.moderation.logger import send_mod_log
from bots.moderation.utils import can_use_moderator, can_use_support

HISTORY_PER_PAGE = 2


def _resolve_log_thread_id(cfg: dict, ptype: str) -> int | None:
    override_id = cfg.get("log_unpunish_thread_id")
    if override_id:
        return override_id
    col = PUNISHMENT_LOG_COLUMNS.get(ptype)
    return cfg.get(col) if col else None


def _clean_inline(text: str) -> str:
    cleaned = " ".join((text or "—").splitlines()).strip()
    return cleaned.replace("**", r"\*\*") if cleaned else "—"


class HistoryDeleteSelectRow(discord.ui.ActionRow["HistoryView"]):
    def __init__(self, records: list[dict]):
        super().__init__()
        options: list[discord.SelectOption] = []
        for rec in records:
            ptype = rec["punishment_type"]
            label = PUNISHMENT_LABELS.get(ptype, ptype)
            reason_short = " ".join((rec.get("reason") or "—").splitlines()).strip() or "—"
            status_tag = " [Активно]" if rec.get("active") else ""
            opt_label = f"#{rec['id']} • {label}{status_tag}"[:100]
            opt_desc = f"Причина: {reason_short}"[:100]
            options.append(
                discord.SelectOption(
                    label=opt_label,
                    value=str(rec["id"]),
                    description=opt_desc,
                )
            )

        sel = discord.ui.Select(
            placeholder="Выберите наказание для удаления",
            options=options,
            min_values=1,
            max_values=1,
        )
        sel.callback = self.on_delete_select
        self.add_item(sel)

    async def on_delete_select(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return

        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return

        can_del = (
            await has_category_access(guild, interaction.user, "mod_manage")
            or await has_category_access(guild, interaction.user, "moderation")
        )
        if not can_del:
            return await send_error_card(
                interaction,
                "Нет доступа",
                "Удалять записи из истории могут только пользователи с доступом к **Управлению модераторами** (`/permissions`).",
            )

        punishment_id = int(interaction.data["values"][0])
        deleted = await delete_punishment_by_id(guild.id, punishment_id, user_id=self.view.target.id)
        if not deleted:
            await self.view.refresh(interaction)
            return await send_error_card(interaction, "Не найдено", "Эта запись уже была удалена.")

        cfg = await get_mod_config(guild.id)
        ptype = deleted["punishment_type"]
        label = PUNISHMENT_LABELS.get(ptype, ptype)

        if deleted.get("active"):
            role_col = PUNISHMENT_ROLE_COLUMNS.get(ptype)
            role_id = cfg.get(role_col) if role_col else None
            role = guild.get_role(role_id) if role_id else None
            member = guild.get_member(self.view.target.id)

            if member and role and role in member.roles and role < guild.me.top_role:
                still_active = await has_active_punishment_of_type(guild.id, member.id, ptype)
                if not still_active:
                    try:
                        await member.remove_roles(
                            role,
                            reason=f"Удаление записи #{punishment_id} из истории от {interaction.user}",
                        )
                    except (discord.Forbidden, discord.HTTPException):
                        pass

            if member and ptype == PUNISHMENT_DENIAL:
                male_id = cfg.get("male_role_id")
                female_id = cfg.get("female_role_id")
                member_role_ids = {r.id for r in member.roles}
                has_gender = (male_id and male_id in member_role_ids) or (female_id and female_id in member_role_ids)
                unv_id = cfg.get("unverify_role_id")
                unv_role = guild.get_role(unv_id) if unv_id else None
                if not has_gender and unv_role and unv_role not in member.roles and unv_role < guild.me.top_role:
                    try:
                        await member.add_roles(unv_role, reason="Удаление недопуска из истории: возврат Unverify")
                    except (discord.Forbidden, discord.HTTPException):
                        pass

        await self.view.refresh(interaction)

        target = self.view.target
        status_note = "Да (роль снята)" if deleted.get("active") else "Нет (архивная запись)"
        spawn_background(
            send_mod_log(
                guild=guild,
                thread_id=_resolve_log_thread_id(cfg, ptype),
                card_title=f"Модерация • Удалена запись из истории (#{punishment_id})",
                body=(
                    f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                    f"• **Удалил:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                    f"• **Вид наказания:** {label}\n"
                    f"• **Было активно:** {status_note}\n"
                    f"• **Исходная причина:** {_clean_inline(deleted.get('reason', ''))}"
                ),
                target_user=target,
            ),
            label="history_delete_log",
        )


class HistoryPaginationRow(discord.ui.ActionRow["HistoryView"]):
    def __init__(self, page: int, total_pages: int):
        super().__init__()
        self.btn_first.disabled = page <= 1
        self.btn_prev.disabled = page <= 1
        self.btn_next.disabled = page >= total_pages
        self.btn_last.disabled = page >= total_pages

    @discord.ui.button(label="«", style=discord.ButtonStyle.secondary)
    async def btn_first(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.page = 1
        await self.view.refresh(interaction)

    @discord.ui.button(label="‹", style=discord.ButtonStyle.secondary)
    async def btn_prev(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.page = max(1, self.view.page - 1)
        await self.view.refresh(interaction)

    @discord.ui.button(label="›", style=discord.ButtonStyle.secondary)
    async def btn_next(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.page = min(self.view.total_pages, self.view.page + 1)
        await self.view.refresh(interaction)

    @discord.ui.button(label="»", style=discord.ButtonStyle.secondary)
    async def btn_last(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.page = self.view.total_pages
        await self.view.refresh(interaction)


class HistoryView(NorisLayout):
    def __init__(
        self,
        guild: discord.Guild,
        caller: discord.Member,
        target: discord.abc.User,
        *,
        can_delete: bool,
    ):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.target = target
        self.can_delete = can_delete
        self.page = 1
        self.total_pages = 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(
                interaction,
                "Нет доступа",
                "Управлять этой страницей истории может только тот, кто вызвал команду `/history`.",
            )
            return False
        if interaction.guild and await is_user_quarantined(interaction.guild.id, interaction.user.id):
            await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
            return False
        return True

    async def build(self):
        self.clear_items()
        user = self.guild.get_member(self.target.id) or self.target

        records, total = await get_user_punishment_history(
            self.guild.id,
            user.id,
            limit=HISTORY_PER_PAGE,
            offset=(self.page - 1) * HISTORY_PER_PAGE,
        )
        self.total_pages = max(1, math.ceil(total / HISTORY_PER_PAGE))
        if self.page > self.total_pages:
            self.page = self.total_pages
            records, total = await get_user_punishment_history(
                self.guild.id,
                user.id,
                limit=HISTORY_PER_PAGE,
                offset=(self.page - 1) * HISTORY_PER_PAGE,
            )

        header_text = (
            "### Выбранный пользователь:\n"
            f"- {user.mention}\n"
            f"- {user.name}\n"
            f"- {user.id}"
        )

        if not records:
            body_text = (
                "### Нарушения на странице:\n"
                "У пользователя нет зафиксированных нарушений."
            )
        else:
            blocks: list[str] = []
            for rec in records:
                ptype = rec["punishment_type"]
                label = PUNISHMENT_LABELS.get(ptype, ptype)
                issued_at = int(rec["issued_at"])
                expires_at = rec.get("expires_at")
                ends_text = f"<t:{int(expires_at)}:f>" if expires_at else "Навсегда"
                if rec.get("revoked"):
                    ends_text += " *(снято досрочно)*"
                reason_text = _clean_inline(rec.get("reason", ""))

                blocks.append(
                    f"[ <t:{issued_at}:f> ]\n"
                    f"- Модератор: <@{rec['moderator_id']}>\n"
                    f"- Вид: **{label}**\n"
                    f"- Заканчивается: {ends_text}\n"
                    f"- Причина: **{reason_text}**"
                )

            body_text = (
                "### Нарушения на странице:\n\n"
                + "\n\n".join(blocks)
                + f"\n\n-# Страница {self.page}/{self.total_pages} • Всего нарушений: {total}"
            )

        items: list[discord.ui.Item] = [
            discord.ui.Section(
                discord.ui.TextDisplay(header_text),
                accessory=discord.ui.Thumbnail(user.display_avatar.url),
            ),
            discord.ui.Separator(),
            discord.ui.TextDisplay(body_text),
        ]

        rows: list[discord.ui.ActionRow] = []
        if total > 0:
            if self.can_delete and records:
                rows.append(HistoryDeleteSelectRow(records))
            rows.append(HistoryPaginationRow(self.page, self.total_pages))

        if rows:
            items.append(discord.ui.Separator())
            items.extend(rows)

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


class HistoryCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="history", description="История наказаний пользователя")
    @app_commands.describe(user="Пользователь (оставьте пустым, чтобы посмотреть свою историю)")
    async def history_cmd(self, interaction: discord.Interaction, user: discord.User | None = None):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return

        if not await safe_defer(interaction, ephemeral=False):
            return

        target = user or interaction.user
        if target.bot:
            return await send_error_card(interaction, "Ошибка", "У ботов нет истории наказаний.")

        cfg = await get_mod_config(interaction.guild.id)
        is_quarantined = await is_user_quarantined(interaction.guild.id, interaction.user.id)
        can_delete = (not is_quarantined) and (
            await has_category_access(interaction.guild, interaction.user, "mod_manage")
            or await has_category_access(interaction.guild, interaction.user, "moderation")
        )
        is_staff = (not is_quarantined) and (
            can_delete
            or can_use_support(interaction.user, cfg)
            or can_use_moderator(interaction.user, cfg)
        )

        if target.id != interaction.user.id and not is_staff:
            return await send_error_card(
                interaction,
                "Нет доступа",
                "Вы можете просматривать только свою историю нарушений (`/history` без указания пользователя).",
            )

        view = HistoryView(
            interaction.guild,
            interaction.user,
            target,
            can_delete=can_delete,
        )
        await view.build()
        await interaction.followup.send(view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(HistoryCog(bot))
