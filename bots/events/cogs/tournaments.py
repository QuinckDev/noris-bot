import json
import random
import re
import time
from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import has_category_access, is_user_quarantined, require_category
from core.style import (
    NorisLayout,
    clean_inline,
    noris_card,
    resolve_sendable_channel,
    safe_defer,
    send_error_card,
    send_log_card,
    spawn_background,
)
from core.time_utils import parse_duration
from bots.events.db import (
    create_tournament,
    get_tournament,
    get_tournament_config,
    get_tournament_entries,
    list_active_tournaments,
    toggle_tournament_entry,
    update_tournament,
    update_tournament_config,
)


def build_tournament_card(t: dict, entries: list[dict]) -> discord.ui.LayoutView:
    tid = int(t["id"])
    st = t["status"]
    max_s = int(t["max_slots"])

    if st == "open":
        st_line = f"🟢 **Регистрация открыта** • Старт <t:{int(t['starts_at'])}:R> (<t:{int(t['starts_at'])}:f>)"
    elif st == "running":
        st_line = "🔥 **Турнир идёт (сетка сформирована)**"
    elif st == "ended":
        st_line = f"🏆 **Завершён** • Победитель: **{clean_inline(t.get('winner_text'))}**"
    else:
        st_line = "🚫 **Отменён**"

    bracket = json.loads(t.get("bracket_json") or "[]")
    if bracket:
        br_lines = [f"• Матч `{i}`: **{p[0]}** vs **{p[1]}**" for i, p in enumerate(bracket, start=1)]
        roster_block = "**Сетка (Раунд 1):**\n" + "\n".join(br_lines[:16])
    else:
        e_lines = [f"`{i}.` **{clean_inline(e['team_name'])}** (<@{e['user_id']}>)" for i, e in enumerate(entries[:20], start=1)]
        roster_block = f"**Зарегистрировано ({len(entries)}/{max_s}):**\n" + ("\n".join(e_lines) if e_lines else "*Пока нет участников*")

    body = (
        f"### 🏆 Турнир #{tid} • {clean_inline(t['title'])}\n"
        f"• **Дисциплина:** `{clean_inline(t['game_name'])}` • **Формат:** `{t['format']}`\n"
        f"• **Призовой фонд:** `{clean_inline(t['prize_pool'])}`\n"
        f"• **Статус:** {st_line}\n"
        f"• **Организатор:** <@{t['host_id']}>\n\n"
        f"{roster_block}"
    )

    items: list[discord.ui.Item] = [discord.ui.TextDisplay(body)]
    if st == "open":
        items.append(discord.ui.Separator())
        items.append(discord.ui.ActionRow(TournamentJoinButton(tid, f"Регистрация ({len(entries)}/{max_s})")))

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


async def _refresh_tournament_msg(guild: discord.Guild, t: dict):
    ch = await resolve_sendable_channel(guild, int(t["channel_id"]))
    if not ch or not t.get("message_id"):
        return
    entries = await get_tournament_entries(int(t["id"]))
    try:
        msg = await ch.fetch_message(int(t["message_id"]))
        await msg.edit(view=build_tournament_card(t, entries))
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass


class TournamentTeamModal(discord.ui.Modal, title="Регистрация на турнир"):
    team_in = discord.ui.TextInput(label="Название команды / ваш игровой ник", placeholder="Например: Team Noris", max_length=40)

    def __init__(self, tid: int):
        super().__init__()
        self.tid = tid

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        t = await get_tournament(self.tid)
        if not t or t["status"] != "open":
            return await send_error_card(interaction, "Регистрация закрыта", "Этот турнир уже начался или завершён.")
        res, cnt = await toggle_tournament_entry(self.tid, interaction.user.id, self.team_in.value, int(t["max_slots"]))
        if res == "full":
            return await send_error_card(interaction, "Нет мест", f"Все слоты заняты (`{cnt}/{t['max_slots']}`).")
        await _refresh_tournament_msg(interaction.guild, t)
        txt = f"Заявка **{clean_inline(self.team_in.value)}** зарегистрирована!" if res == "joined" else "Ваша заявка на турнир отменена."
        await interaction.followup.send(view=noris_card(f"Турнир #{self.tid}", txt, interaction.user), ephemeral=True)


class TournamentJoinButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_trn:join:(?P<tid>\d+)",
):
    def __init__(self, tid: int, label: str = "Регистрация"):
        self.tid = tid
        super().__init__(
            discord.ui.Button(
                label=label[:80],
                emoji="🏆",
                style=discord.ButtonStyle.primary,
                custom_id=f"noris_trn:join:{tid}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(int(match["tid"]), label=item.label or "Регистрация")

    async def callback(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        t = await get_tournament(self.tid)
        if not t or t["status"] != "open":
            return await send_error_card(interaction, "Закрыто", "Регистрация на турнир уже закрыта.")

        entries = await get_tournament_entries(self.tid)
        already = any(int(e["user_id"]) == interaction.user.id for e in entries)
        if already or t["format"] == "1v1":
            if not await safe_defer(interaction, ephemeral=True):
                return
            res, cnt = await toggle_tournament_entry(self.tid, interaction.user.id, interaction.user.display_name, int(t["max_slots"]))
            if res == "full":
                return await send_error_card(interaction, "Нет мест", f"Слоты заполнены (`{cnt}/{t['max_slots']}`).")
            await _refresh_tournament_msg(interaction.guild, t)
            txt = "Вы зарегистрированы на турнир!" if res == "joined" else "Вы отменили регистрацию на турнир."
            return await interaction.followup.send(view=noris_card(f"Турнир #{self.tid}", txt, interaction.user), ephemeral=True)

        await interaction.response.send_modal(TournamentTeamModal(self.tid))


class TournamentHostModal(discord.ui.Modal, title="Создать турнир"):
    title_in = discord.ui.TextInput(label="Название турнира", placeholder="Noris Valorant Cup #1", max_length=80)
    game_in = discord.ui.TextInput(label="Игра / дисциплина", default="Valorant", max_length=50)
    prize_in = discord.ui.TextInput(label="Призовой фонд", default="10 000 монет + роль Чемпиона", max_length=80)
    slots_in = discord.ui.TextInput(label="Макс. участников/команд (2–64)", default="16", max_length=3)
    start_in = discord.ui.TextInput(label="Через сколько старт? (1h, 1d, 3d)", default="24h", max_length=20)

    def __init__(self, fmt: str, target_ch: discord.abc.GuildChannel):
        super().__init__()
        self.fmt = fmt
        self.target_ch = target_ch

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        try:
            slots = max(2, min(64, int(self.slots_in.value.strip())))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Укажите число слотов от 2 до 64.")
        ok, secs = parse_duration(self.start_in.value, allow_permanent=False)
        if not ok or not secs or secs < 60:
            return await send_error_card(interaction, "Неверный срок", "Укажите время до старта от `1m` (например `2h`, `1d`).")

        starts_at = int(time.time()) + secs
        t = await create_tournament(
            interaction.guild.id,
            interaction.user.id,
            self.target_ch.id,
            title=self.title_in.value,
            game_name=self.game_in.value,
            fmt=self.fmt,
            prize_pool=self.prize_in.value,
            max_slots=slots,
            starts_at=starts_at,
        )
        cfg = await get_tournament_config(interaction.guild.id)
        ping_txt = f"<@&{cfg['ping_role_id']}>" if cfg.get("ping_role_id") else None
        try:
            msg = await self.target_ch.send(
                content=ping_txt,
                view=build_tournament_card(t, []),
                allowed_mentions=discord.AllowedMentions(roles=True),
            )
            await update_tournament(t["id"], message_id=msg.id)
        except (discord.Forbidden, discord.HTTPException):
            await update_tournament(t["id"], status="cancelled")
            return await send_error_card(interaction, "Ошибка прав", f"Не удалось отправить анонс в {self.target_ch.mention}.")

        await interaction.followup.send(
            view=noris_card(
                f"Турнир #{t['id']} открыт!",
                f"Анонс опубликован в {self.target_ch.mention}. Управление сеткой и итогами: `/tournament-manage`.",
                interaction.user,
            ),
            ephemeral=True,
        )


class TournamentWinnerModal(discord.ui.Modal, title="Завершить турнир и объявить победителя"):
    winner_in = discord.ui.TextInput(label="Победитель (команда или @участник)", max_length=120)

    def __init__(self, panel: "TournamentManageView", tid: int):
        super().__init__()
        self.panel = panel
        self.tid = tid

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        updated = await update_tournament(self.tid, status="ended", winner_text=self.winner_in.value.strip())
        if updated:
            await _refresh_tournament_msg(interaction.guild, updated)
            ch = await resolve_sendable_channel(interaction.guild, int(updated["channel_id"]))
            if ch:
                try:
                    await ch.send(
                        view=noris_card(
                            f"🏆 Итоги турнира #{self.tid} • {updated['title']}",
                            f"Победитель: **{clean_inline(updated['winner_text'])}**\n• **Приз:** {clean_inline(updated['prize_pool'])}",
                        )
                    )
                except (discord.Forbidden, discord.HTTPException):
                    pass
            cfg = await get_tournament_config(interaction.guild.id)
            spawn_background(
                send_log_card(
                    interaction.guild,
                    cfg.get("log_channel_id"),
                    f"Турнир #{self.tid} завершён",
                    f"• **Название:** {updated['title']}\n• **Победитель:** {clean_inline(updated['winner_text'])}\n• **Закрыл:** {interaction.user.mention}",
                    interaction.user,
                ),
                label="trn_end_log",
            )
        self.panel.notice = f"Турнир `#{self.tid}` завершён! Победитель: **{clean_inline(self.winner_in.value)}**."
        self.panel.selected_id = None
        await self.panel.refresh(interaction)


class TrnSelectRow(discord.ui.ActionRow["TournamentManageView"]):
    def __init__(self, items: list[dict], sel_id: int | None):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Выберите активный турнир...",
            options=[
                discord.SelectOption(label=f"#{t['id']} • {t['title']} ({t['status']})"[:100], value=str(t["id"]), default=(t["id"] == sel_id))
                for t in items[:25]
            ],
        )
        sel.callback = self.on_sel
        self.add_item(sel)

    async def on_sel(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_id = int(interaction.data["values"][0])
        await self.view.refresh(interaction)


class TrnButtonsRow(discord.ui.ActionRow["TournamentManageView"]):
    def __init__(self, status: str):
        super().__init__()
        b_br = discord.ui.Button(label="Сформировать сетку (Раунд 1)", style=discord.ButtonStyle.primary, disabled=(status != "open"))
        b_br.callback = self.on_bracket
        b_win = discord.ui.Button(label="Объявить победителя", style=discord.ButtonStyle.success)
        b_win.callback = self.on_win
        b_can = discord.ui.Button(label="Отменить турнир", style=discord.ButtonStyle.danger)
        b_can.callback = self.on_cancel
        for b in (b_br, b_win, b_can):
            self.add_item(b)

    async def on_bracket(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        t = await get_tournament(self.view.selected_id)
        if not t:
            return
        entries = await get_tournament_entries(t["id"])
        if len(entries) < 2:
            self.view.notice = "Для генерации сетки нужно минимум 2 зарегистрированных участника/команды."
            return await self.view.refresh(interaction)
        names = [e["team_name"] for e in entries]
        random.shuffle(names)
        pairs = []
        for i in range(0, len(names), 2):
            a = names[i]
            b = names[i + 1] if (i + 1) < len(names) else "BYE (автопроход)"
            pairs.append([a, b])
        updated = await update_tournament(t["id"], status="running", bracket_json=pairs)
        await _refresh_tournament_msg(interaction.guild, updated)
        self.view.notice = f"Сетка Раунда 1 ({len(pairs)} матчей) сформирована и опубликована в карточке турнира!"
        await self.view.refresh(interaction)

    async def on_win(self, interaction: discord.Interaction):
        await interaction.response.send_modal(TournamentWinnerModal(self.view, self.view.selected_id))

    async def on_cancel(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        updated = await update_tournament(self.view.selected_id, status="cancelled")
        if updated:
            await _refresh_tournament_msg(interaction.guild, updated)
        self.view.notice = f"Турнир `#{self.view.selected_id}` отменён."
        self.view.selected_id = None
        await self.view.refresh(interaction)


class TournamentManageView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.selected_id: int | None = None
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.caller.id

    async def build(self):
        self.clear_items()
        items = await list_active_tournaments(self.guild.id)
        if items and not any(t["id"] == self.selected_id for t in items):
            self.selected_id = items[0]["id"]
        elif not items:
            self.selected_id = None

        prefix = f"> {self.notice}\n\n" if self.notice else ""
        if not items:
            body = f"{prefix}Активных турниров сейчас нет. Создайте новый командой `/tournament-host`."
            rows: list[discord.ui.ActionRow] = []
        else:
            t = next(x for x in items if x["id"] == self.selected_id)
            entries = await get_tournament_entries(t["id"])
            body = (
                f"{prefix}**Турнир:** `#{t['id']}` **{t['title']}**\n"
                f"• **Игра / Формат:** `{t['game_name']}` ({t['format']})\n"
                f"• **Участников:** `{len(entries)}/{t['max_slots']}` • **Статус:** `{t['status']}`\n"
                f"• **Призовой фонд:** {clean_inline(t['prize_pool'])}"
            )
            rows = [TrnSelectRow(items, self.selected_id), TrnButtonsRow(t["status"])]
        self.add_item(self.build_container("Турниры • Управление", body, self.caller, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class TrnAnnPickRow(discord.ui.ActionRow["TournamentsSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Канал анонсов турниров...")
    async def on_ann(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_tournament_config(interaction.guild.id, announce_channel_id=select.values[0].id)
        await self.view.refresh(interaction)


class TrnCatPickRow(discord.ui.ActionRow["TournamentsSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.category], placeholder="Категория турнирных каналов...")
    async def on_cat(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_tournament_config(interaction.guild.id, category_id=select.values[0].id)
        await self.view.refresh(interaction)


class TrnLogPickRow(discord.ui.ActionRow["TournamentsSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Канал логов турниров...")
    async def on_log(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_tournament_config(interaction.guild.id, log_channel_id=select.values[0].id)
        await self.view.refresh(interaction)


class TrnPingPickRow(discord.ui.ActionRow["TournamentsSettingsView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Роль-пинг при анонсе турнира...", min_values=1, max_values=1)
    async def on_role(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        if not select.values[0].is_default():
            await update_tournament_config(interaction.guild.id, ping_role_id=select.values[0].id)
        await self.view.refresh(interaction)



class TrnAutoForumRow(discord.ui.ActionRow["TournamentsSettingsView"]):
    @discord.ui.button(label="Автосоздать форум логов турниров", style=discord.ButtonStyle.success)
    async def on_auto(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        if "COMMUNITY" not in guild.features:
            return await send_error_card(interaction, "Требуется Сообщество", "Включите режим Сообщества в настройках сервера Discord.")
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, send_messages_in_threads=True,
                create_public_threads=True, manage_threads=True,
            ),
        }
        try:
            forum = await guild.create_forum(name="логи-турниров", overwrites=overwrites, topic="Форум логов турниров • Noris")
            created = await forum.create_thread(name="Итоги и логи турниров", content="Ветка логов завершённых турниров и победителей.")
            await update_tournament_config(guild.id, log_channel_id=created.thread.id)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось создать форум.")
        await self.view.refresh(interaction)


class TournamentsSettingsView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.caller.id

    async def build(self):
        self.clear_items()
        cfg = await get_tournament_config(self.guild.id)
        ann_txt = f"<#{cfg['announce_channel_id']}>" if cfg.get("announce_channel_id") else "`Не задан`"
        cat_txt = f"<#{cfg['category_id']}>" if cfg.get("category_id") else "`Не задана`"
        log_txt = f"<#{cfg['log_channel_id']}>" if cfg.get("log_channel_id") else "`Не задан`"
        ping_txt = f"<@&{cfg['ping_role_id']}>" if cfg.get("ping_role_id") else "`Не задана`"
        body = (
            f"• **Канал анонсов:** {ann_txt}\n"
            f"• **Категория турниров:** {cat_txt}\n"
            f"• **Канал логов:** {log_txt}\n"
            f"• **Роль-пинг:** {ping_txt}"
        )
        self.add_item(
            self.build_container(
                "Турниры • Настройки",
                body,
                self.caller,
                TrnAnnPickRow(),
                TrnCatPickRow(),
                TrnLogPickRow(),
                TrnPingPickRow(),
                TrnAutoForumRow(),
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


class TournamentsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="tournament-host", description="Создать и открыть регистрацию на турнир")
    @app_commands.describe(format="Формат турнира", channel="Канал анонса (пусто = из /tournaments-settings)")
    @app_commands.choices(
        format=[
            app_commands.Choice(name="1v1 (Соло)", value="1v1"),
            app_commands.Choice(name="2v2 (Дуо)", value="2v2"),
            app_commands.Choice(name="5v5 (Командный)", value="5v5"),
        ]
    )
    @require_category("tournaments")
    async def tournament_host_cmd(
        self,
        interaction: discord.Interaction,
        format: app_commands.Choice[str],
        channel: Optional[discord.TextChannel] = None,
    ):
        if not interaction.guild:
            return
        cfg = await get_tournament_config(interaction.guild.id)
        target_ch = channel
        if target_ch is None and cfg.get("announce_channel_id"):
            target_ch = interaction.guild.get_channel(int(cfg["announce_channel_id"]))
        if target_ch is None:
            target_ch = interaction.channel
        if not isinstance(target_ch, (discord.TextChannel, discord.Thread)):
            return await send_error_card(interaction, "Ошибка", "Не найден текстовый канал.")
        await interaction.response.send_modal(TournamentHostModal(format.value, target_ch))

    @app_commands.command(name="tournament-manage", description="Управление турниром (сетка, итоги, отмена)")
    @require_category("tournaments")
    async def tournament_manage_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = TournamentManageView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="tournaments-settings", description="Настройки каналов и пингов турниров")
    @require_category("tournaments")
    async def tournaments_settings_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = TournamentsSettingsView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(TournamentsCog(bot))
