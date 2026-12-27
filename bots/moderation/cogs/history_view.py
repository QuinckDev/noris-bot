import math
from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import has_category_access, is_user_quarantined
from core.style import NorisLayout, clean_inline, safe_defer, send_error_card, spawn_background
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
from bots.moderation.utils import is_moderator_staff, is_support_staff

HISTORY_PER_PAGE = 3


def _resolve_log_thread_id(cfg: dict, ptype: str) -> int | None:
    if cfg.get("log_unpunish_thread_id"):
        return cfg["log_unpunish_thread_id"]
    col = PUNISHMENT_LOG_COLUMNS.get(ptype)
    return cfg.get(col) if col else None


class HistoryDeleteSelectRow(discord.ui.ActionRow["HistoryView"]):
    def __init__(self, records: list[dict]):
        super().__init__()
        options = []
        for rec in records:
            ptype = rec["punishment_type"]
            label = PUNISHMENT_LABELS.get(ptype, ptype)
            reason_short = clean_inline(rec.get("reason"))
            tag = " [Активно]" if rec.get("active") else ""
            options.append(
                discord.SelectOption(
                    label=f"#{rec['id']} • {label}{tag}"[:100],
                    value=str(rec["id"]),
                    description=f"Причина: {reason_short}"[:100],
                )
            )
        sel = discord.ui.Select(placeholder="Удалить запись из истории...", options=options)
        sel.callback = self.on_del
        self.add_item(sel)

    async def on_del(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        can_del = (
            await has_category_access(guild, interaction.user, "mod_manage")
            or await has_category_access(guild, interaction.user, "moderation")
        )
        if not can_del:
            return await send_error_card(interaction, "Нет доступа", "Удалять историю могут только кураторы модерации.")

        pid = int(interaction.data["values"][0])
        deleted = await delete_punishment_by_id(guild.id, pid, user_id=self.view.target.id)
        if not deleted:
            await self.view.refresh(interaction)
            return await send_error_card(interaction, "Не найдено", "Эта запись уже была удалена.")

        cfg = await get_mod_config(guild.id)
        ptype = deleted["punishment_type"]
        label = PUNISHMENT_LABELS.get(ptype, ptype)

        if deleted.get("active"):
            rc = PUNISHMENT_ROLE_COLUMNS.get(ptype)
            role = guild.get_role(cfg.get(rc)) if (rc and cfg.get(rc)) else None
            member = guild.get_member(self.view.target.id)
            if member and role and role in member.roles and role < guild.me.top_role:
                if not await has_active_punishment_of_type(guild.id, member.id, ptype):
                    try:
                        await member.remove_roles(role, reason=f"Удаление записи #{pid} из истории")
                    except (discord.Forbidden, discord.HTTPException):
                        pass

            if member and ptype == PUNISHMENT_DENIAL:
                r_ids = {r.id for r in member.roles}
                has_g = (cfg.get("male_role_id") in r_ids) or (cfg.get("female_role_id") in r_ids)
                unv = guild.get_role(cfg.get("unverify_role_id")) if cfg.get("unverify_role_id") else None
                if not has_g and unv and unv not in member.roles and unv < guild.me.top_role:
                    try:
                        await member.add_roles(unv, reason="Удаление недопуска из истории")
                    except (discord.Forbidden, discord.HTTPException):
                        pass

        await self.view.refresh(interaction)
        spawn_background(
            send_mod_log(
                guild,
                _resolve_log_thread_id(cfg, ptype),
                f"Модерация • Удалена запись из истории (#{pid})",
                f"• **Пользователь:** {self.view.target.mention} (`{self.view.target.id}`)\n• **Удалил:** {interaction.user.mention}\n• **Вид:** {label}\n• **Причина:** {clean_inline(deleted.get('reason'))}",
                self.view.target,
            ),
            label="history_del_log",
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
    def __init__(self, guild: discord.Guild, caller: discord.Member, target: discord.abc.User, *, can_delete: bool):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.target = target
        self.can_delete = can_delete
        self.page = 1
        self.total_pages = 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта история открыта другим пользователем.")
            return False
        return True

    async def build(self):
        self.clear_items()
        user = self.guild.get_member(self.target.id) or self.target
        records, total = await get_user_punishment_history(
            self.guild.id, user.id, limit=HISTORY_PER_PAGE, offset=(self.page - 1) * HISTORY_PER_PAGE
        )
        self.total_pages = max(1, math.ceil(total / HISTORY_PER_PAGE))
        if self.page > self.total_pages:
            self.page = self.total_pages
            records, total = await get_user_punishment_history(
                self.guild.id, user.id, limit=HISTORY_PER_PAGE, offset=(self.page - 1) * HISTORY_PER_PAGE
            )

        header = f"### История наказаний\n- {user.mention} (`{user.name}`)\n- ID: `{user.id}`"
        if not records:
            body = "У пользователя нет зафиксированных нарушений."
        else:
            blocks = []
            for rec in records:
                label = PUNISHMENT_LABELS.get(rec["punishment_type"], rec["punishment_type"])
                ends = f"<t:{int(rec['expires_at'])}:f>" if rec.get("expires_at") else "Навсегда"
                if rec.get("revoked"):
                    ends += " *(снято досрочно)*"
                blocks.append(
                    f"[ <t:{int(rec['issued_at'])}:f> ] • `#{rec['id']}`\n"
                    f"- Модератор: <@{rec['moderator_id']}>\n"
                    f"- Вид: **{label}** • До: {ends}\n"
                    f"- Причина: **{clean_inline(rec.get('reason'))}**"
                )
            body = "\n\n".join(blocks) + f"\n\n-# Страница {self.page}/{self.total_pages} • Всего: {total}"

        rows: list[discord.ui.ActionRow] = []
        if total > 0:
            if self.can_delete and records:
                rows.append(HistoryDeleteSelectRow(records))
            if self.total_pages > 1:
                rows.append(HistoryPaginationRow(self.page, self.total_pages))

        items: list[discord.ui.Item] = [
            discord.ui.Section(discord.ui.TextDisplay(header), accessory=discord.ui.Thumbnail(user.display_avatar.url)),
            discord.ui.Separator(),
            discord.ui.TextDisplay(body),
        ]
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
    @app_commands.describe(user="Пользователь (пусто = ваша история)")
    async def history_cmd(self, interaction: discord.Interaction, user: Optional[discord.User] = None):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return
        target = user or interaction.user
        if target.bot:
            return await send_error_card(interaction, "Ошибка", "У ботов нет истории наказаний.")

        cfg = await get_mod_config(interaction.guild.id)
        is_q = await is_user_quarantined(interaction.guild.id, interaction.user.id)
        can_del = (not is_q) and (
            await has_category_access(interaction.guild, interaction.user, "mod_manage")
            or await has_category_access(interaction.guild, interaction.user, "moderation")
        )
        is_staff = (not is_q) and (
            can_del
            or await is_support_staff(interaction.user, cfg)
            or await is_moderator_staff(interaction.user, cfg)
        )
        if target.id != interaction.user.id and not is_staff:
            return await send_error_card(interaction, "Нет доступа", "Вы можете просматривать только свою историю (`/history`).")

        view = HistoryView(interaction.guild, interaction.user, target, can_delete=can_del)
        await view.build()
        await interaction.followup.send(view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(HistoryCog(bot))
