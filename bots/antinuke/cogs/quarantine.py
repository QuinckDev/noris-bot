import json
import math
import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import has_category_access
from core.style import NorisLayout, safe_defer, send_error_card
from bots.antinuke.alerts import can_release_quarantine, release_quarantine_member
from bots.antinuke.constants import ACTIONS
from bots.antinuke.db import get_active_quarantines, is_quarantined

QUARANTINES_PER_PAGE = 5


class QuarantineReleaseSelectRow(discord.ui.ActionRow["QuarantineListView"]):
    def __init__(self, guild: discord.Guild, page_records: list[dict]):
        super().__init__()
        options: list[discord.SelectOption] = []
        for rec in page_records:
            uid = int(rec["user_id"])
            member = guild.get_member(uid)
            display_name = member.name if member else f"ID {uid}"
            action_label = ACTIONS.get(rec["action_type"], rec["action_type"])
            options.append(
                discord.SelectOption(
                    label=f"Снять карантин: {display_name}"[:100],
                    value=str(uid),
                    description=f"Группа: {rec['group_name']} • {action_label}"[:100],
                )
            )

        sel = discord.ui.Select(
            placeholder="Выберите пользователя для снятия карантина...",
            options=options,
            min_values=1,
            max_values=1,
        )
        sel.callback = self.on_release
        self.add_item(sel)

    async def on_release(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return

        if not await can_release_quarantine(guild, interaction.user):
            return await send_error_card(
                interaction,
                "Нет доступа",
                "Снимать карантин могут только владелец сервера и пользователи/роли из пингов при карантине.",
            )

        target_uid = int(interaction.data["values"][0])
        released = await release_quarantine_member(guild, target_uid, interaction.user)
        if not released:
            self.view.notice = f"Карантин с <@{target_uid}> уже был снят ранее."
        else:
            self.view.notice = f"Карантин снят с <@{target_uid}> (`{target_uid}`), сохранённые роли восстановлены."
        await self.view.refresh(interaction)


class QuarantinePaginationRow(discord.ui.ActionRow["QuarantineListView"]):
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
        self.view.notice = None
        await self.view.refresh(interaction)

    @discord.ui.button(label="‹", style=discord.ButtonStyle.secondary)
    async def btn_prev(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.page = max(1, self.view.page - 1)
        self.view.notice = None
        await self.view.refresh(interaction)

    @discord.ui.button(label="›", style=discord.ButtonStyle.secondary)
    async def btn_next(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.page = min(self.view.total_pages, self.view.page + 1)
        self.view.notice = None
        await self.view.refresh(interaction)

    @discord.ui.button(label="»", style=discord.ButtonStyle.secondary)
    async def btn_last(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.page = self.view.total_pages
        self.view.notice = None
        await self.view.refresh(interaction)


class QuarantineListView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, *, can_release: bool):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.can_release = can_release
        self.page = 1
        self.total_pages = 1
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if interaction.guild and await is_quarantined(interaction.guild.id, interaction.user.id):
            await send_error_card(interaction, "Нет доступа", "Вы находитесь в карантине.")
            return False
        return True

    async def build(self):
        self.clear_items()
        records = await get_active_quarantines(self.guild.id)
        total = len(records)
        self.total_pages = max(1, math.ceil(total / QUARANTINES_PER_PAGE))
        if self.page > self.total_pages:
            self.page = self.total_pages

        start = (self.page - 1) * QUARANTINES_PER_PAGE
        page_records = records[start:start + QUARANTINES_PER_PAGE]

        notice_prefix = f"> {self.notice}\n\n" if self.notice else ""

        if not page_records:
            body = (
                f"{notice_prefix}"
                "На сервере сейчас нет пользователей в активном карантине."
            )
        else:
            blocks: list[str] = []
            for idx, rec in enumerate(page_records, start=start + 1):
                uid = int(rec["user_id"])
                member = self.guild.get_member(uid)
                user_line = (
                    f"{member.mention} (`{member.name}` • `{uid}`)"
                    if member
                    else f"<@{uid}> (`{uid}` • *не на сервере*)"
                )
                action_label = ACTIONS.get(rec["action_type"], rec["action_type"])
                saved_roles = json.loads(rec.get("saved_roles") or "[]")
                q_at = rec.get("quarantined_at")
                time_line = f"\n• **Помещён:** <t:{int(q_at)}:f>" if q_at else ""

                blocks.append(
                    f"**{idx}.** {user_line}\n"
                    f"• **Причина:** {action_label}\n"
                    f"• **Группа:** `{rec['group_name']}` • **Сохранённых ролей:** `{len(saved_roles)}`"
                    f"{time_line}"
                )

            body = (
                f"{notice_prefix}"
                + "\n\n".join(blocks)
                + f"\n\n-# Страница {self.page}/{self.total_pages} • Активных в карантине: {total}"
            )

        rows: list[discord.ui.ActionRow] = []
        if page_records and self.can_release:
            rows.append(QuarantineReleaseSelectRow(self.guild, page_records))
        if self.total_pages > 1:
            rows.append(QuarantinePaginationRow(self.page, self.total_pages))

        self.add_item(
            self.build_container(
                "Antinuke • Активные пользователи в карантине",
                body,
                self.caller,
                *rows,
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


class QuarantineCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="quarantine", description="Список активных пользователей в карантине Antinuke")
    async def quarantine_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return

        if not await safe_defer(interaction, ephemeral=True):
            return

        guild = interaction.guild
        if await is_quarantined(guild.id, interaction.user.id):
            return await send_error_card(
                interaction,
                "Нет доступа",
                "Вы находитесь в карантине и не можете использовать эту команду.",
            )

        has_an = await has_category_access(guild, interaction.user, "antinuke")
        can_release = await can_release_quarantine(guild, interaction.user)
        if not (has_an or can_release):
            return await send_error_card(
                interaction,
                "Нет доступа",
                "Команда `/quarantine` доступна пользователям с доступом к **Анти-нюку** (`/permissions`) или из списка пингов карантина.",
            )

        view = QuarantineListView(guild, interaction.user, can_release=can_release)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(QuarantineCog(bot))
