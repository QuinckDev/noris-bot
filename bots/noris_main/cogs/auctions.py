import re
import time
import traceback
import discord
from discord import app_commands
from discord.ext import commands, tasks
from core.economy import (
    add_balance,
    format_currency,
    get_economy_config,
    remove_balance,
)
from core.permissions import has_category_access, is_user_quarantined, require_category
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
from core.time_utils import format_duration, format_number, parse_duration
from bots.noris_main.db import (
    create_auction,
    get_auction,
    list_expired_auctions,
    list_guild_auctions,
    place_auction_bid_record,
    set_auction_message,
    set_auction_status,
)


def build_auction_view(auc: dict, eco_cfg: dict) -> discord.ui.LayoutView:
    auc_id = int(auc["id"])
    status = auc["status"]
    cur_bid = int(auc["current_bid"])
    start_price = int(auc["start_price"])
    step = int(auc["min_step"])
    next_min = start_price if cur_bid == 0 else (cur_bid + step)

    leader_id = auc.get("highest_bidder_id")
    leader_txt = f"<@{leader_id}> (`{format_currency(cur_bid, eco_cfg)}`)" if leader_id else "Ставок пока нет"
    role_txt = f"\n• **Роль-приз:** <@&{auc['role_id']}>" if auc.get("role_id") else ""

    if status == "active":
        status_line = f"🟢 **Активен** • Завершение <t:{int(auc['ends_at'])}:R> (<t:{int(auc['ends_at'])}:f>)"
    elif status == "ended":
        status_line = "🏁 **Завершён**"
    else:
        status_line = "🚫 **Отменён** (ставки возвращены)"

    desc = auc.get("description") or "—"
    body = (
        f"### Аукцион #{auc_id} • {clean_inline(auc['title'])}\n"
        f"{desc}\n\n"
        f"• **Статус:** {status_line}\n"
        f"• **Стартовая цена:** `{format_currency(start_price, eco_cfg)}` • **Мин. шаг:** `{format_currency(step, eco_cfg)}`\n"
        f"• **Текущий лидер:** {leader_txt}{role_txt}\n"
        f"• **Организатор:** <@{auc['host_id']}>"
    )

    items: list[discord.ui.Item] = [discord.ui.TextDisplay(body)]
    if status == "active":
        items.append(discord.ui.Separator())
        items.append(
            discord.ui.ActionRow(
                AuctionBidButton("quick", auc_id, label=f"Ставка ({format_number(next_min)})"),
                AuctionBidButton("custom", auc_id, label="Своя ставка"),
            )
        )

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


async def _process_auction_bid(interaction: discord.Interaction, auc_id: int, bid_amount: int):
    guild = interaction.guild
    if not guild or not isinstance(interaction.user, discord.Member):
        return
    if await is_user_quarantined(guild.id, interaction.user.id):
        return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")

    auc = await get_auction(auc_id)
    if not auc or int(auc["guild_id"]) != guild.id:
        return await send_error_card(interaction, "Не найдено", "Аукцион не найден.")
    if auc["status"] != "active" or int(time.time()) >= int(auc["ends_at"]):
        return await send_error_card(interaction, "Завершён", "Этот аукцион уже завершён.")

    cur_bid = int(auc["current_bid"])
    min_req = int(auc["start_price"]) if cur_bid == 0 else (cur_bid + int(auc["min_step"]))
    eco_cfg = await get_economy_config(guild.id)

    if bid_amount < min_req:
        return await send_error_card(
            interaction,
            "Слишком маленькая ставка",
            f"Минимальная ставка сейчас: `{format_currency(min_req, eco_cfg)}`.",
        )

    if auc.get("highest_bidder_id") == interaction.user.id:
        return await send_error_card(interaction, "Вы уже лидер", "Ваша ставка уже является самой высокой в этом аукционе.")

    ok, cur_bal = await remove_balance(
        guild.id,
        interaction.user.id,
        bid_amount,
        tx_type="auction_bid",
        description=f"Ставка на аукционе #{auc_id}: {auc['title']}",
    )
    if not ok:
        return await send_error_card(
            interaction,
            "Недостаточно средств",
            f"Нужно `{format_currency(bid_amount, eco_cfg)}`, на балансе `{format_currency(cur_bal, eco_cfg)}`.",
        )

    updated, prev_uid, prev_amount = await place_auction_bid_record(auc_id, interaction.user.id, bid_amount)
    if updated is None:
        # Откат эскроу, если кто-то перебил в ту же миллисекунду
        await add_balance(
            guild.id,
            interaction.user.id,
            bid_amount,
            tx_type="auction_refund",
            description=f"Возврат ставки на аукционе #{auc_id}",
        )
        return await send_error_card(interaction, "Ставка не принята", "Кто-то уже перебил вашу ставку или аукцион закрылся. Попробуйте снова.")

    # Возврат средств предыдущему лидеру
    if prev_uid and prev_amount > 0:
        await add_balance(
            guild.id,
            prev_uid,
            prev_amount,
            tx_type="auction_outbid",
            description=f"Вашу ставку перебили на аукционе #{auc_id}",
            counterparty_id=interaction.user.id,
        )
        prev_member = guild.get_member(prev_uid)
        spawn_background(
            safe_send_dm(
                prev_member,
                f"{guild.name} • Вашу ставку перебили",
                f"На аукционе **#{auc_id} ({auc['title']})** {interaction.user.mention} сделал(а) ставку `{format_currency(bid_amount, eco_cfg)}`.\n"
                f"Ваши `{format_currency(prev_amount, eco_cfg)}` возвращены на баланс.",
            ),
            label="auction_outbid_dm",
        )

    new_view = build_auction_view(updated, eco_cfg)
    try:
        ch = await resolve_sendable_channel(guild, int(updated["channel_id"]))
        if ch and updated.get("message_id"):
            msg = await ch.fetch_message(int(updated["message_id"]))
            await msg.edit(view=new_view)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass

    await interaction.followup.send(
        view=noris_card(
            f"Ставка принята • Аукцион #{auc_id}",
            f"Ваша ставка `{format_currency(bid_amount, eco_cfg)}` стала лидирующей!",
            interaction.user,
        ),
        ephemeral=True,
    )


class CustomBidModal(discord.ui.Modal, title="Сделать ставку на аукционе"):
    amount_in = discord.ui.TextInput(label="Сумма ставки", placeholder="Например: 5000", max_length=12)

    def __init__(self, auc_id: int):
        super().__init__()
        self.auc_id = auc_id

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        try:
            amt = int(self.amount_in.value.strip().replace(" ", ""))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Укажите целое число.")
        await _process_auction_bid(interaction, self.auc_id, amt)


class AuctionBidButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_auc:(?P<mode>quick|custom):(?P<auc_id>\d+)",
):
    def __init__(self, mode: str, auc_id: int, label: str | None = None):
        self.mode = mode
        self.auc_id = auc_id
        btn_label = label or ("Повысить ставку" if mode == "quick" else "Своя ставка")
        super().__init__(
            discord.ui.Button(
                label=btn_label[:80],
                style=discord.ButtonStyle.primary if mode == "quick" else discord.ButtonStyle.secondary,
                custom_id=f"noris_auc:{mode}:{auc_id}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(match["mode"], int(match["auc_id"]), label=item.label)

    async def callback(self, interaction: discord.Interaction):
        if self.mode == "custom":
            return await interaction.response.send_modal(CustomBidModal(self.auc_id))
        if not await safe_defer(interaction, ephemeral=True):
            return
        auc = await get_auction(self.auc_id)
        if not auc:
            return await send_error_card(interaction, "Не найдено", "Аукцион не найден.")
        cur = int(auc["current_bid"])
        next_bid = int(auc["start_price"]) if cur == 0 else (cur + int(auc["min_step"]))
        await _process_auction_bid(interaction, self.auc_id, next_bid)


async def finalize_auction(bot: commands.Bot, auc: dict, *, cancel: bool = False) -> dict | None:
    new_status = "cancelled" if cancel else "ended"
    updated = await set_auction_status(int(auc["id"]), new_status)
    if not updated:
        return None

    guild = bot.get_guild(int(auc["guild_id"]))
    if not guild:
        return updated

    eco_cfg = await get_economy_config(guild.id)
    winner_id = updated.get("highest_bidder_id")
    cur_bid = int(updated["current_bid"])

    if cancel and winner_id and cur_bid > 0:
        await add_balance(
            guild.id,
            int(winner_id),
            cur_bid,
            tx_type="auction_cancel_refund",
            description=f"Возврат ставки: аукцион #{auc['id']} отменён",
        )
    elif not cancel and winner_id:
        winner = guild.get_member(int(winner_id))
        if winner and updated.get("role_id"):
            role = guild.get_role(int(updated["role_id"]))
            if role and role < guild.me.top_role and role not in winner.roles:
                try:
                    await winner.add_roles(role, reason=f"Победа в аукционе #{auc['id']}")
                except (discord.Forbidden, discord.HTTPException):
                    pass
        spawn_background(
            safe_send_dm(
                winner,
                f"{guild.name} • Победа в аукционе #{auc['id']}",
                f"Поздравляем! Вы выиграли лот **{updated['title']}** со ставкой `{format_currency(cur_bid, eco_cfg)}`.",
            ),
            label="auction_win_dm",
        )

    ch = await resolve_sendable_channel(guild, int(updated["channel_id"]))
    if ch:
        try:
            if updated.get("message_id"):
                msg = await ch.fetch_message(int(updated["message_id"]))
                await msg.edit(view=build_auction_view(updated, eco_cfg))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

        if not cancel:
            win_txt = (
                f"🏆 Победитель аукциона **#{auc['id']} ({updated['title']})**: <@{winner_id}> со ставкой `{format_currency(cur_bid, eco_cfg)}`!"
                if winner_id
                else f"Аукцион **#{auc['id']} ({updated['title']})** завершён без ставок."
            )
            try:
                await ch.send(view=noris_card("Аукцион завершён", win_txt))
            except (discord.Forbidden, discord.HTTPException):
                pass

    spawn_background(
        send_log_card(
            guild,
            eco_cfg.get("log_channel_id"),
            f"Аукцион #{auc['id']} • {'Отменён' if cancel else 'Завершён'}",
            f"• **Лот:** {updated['title']}\n• **Лидер:** {f'<@{winner_id}>' if winner_id else 'Нет'}\n• **Итоговая ставка:** `{format_currency(cur_bid, eco_cfg)}`",
        ),
        label="auction_end_log",
    )
    return updated


# ==============================================================================
# /auc-manage Panel
# ==============================================================================

class CreateAuctionModal(discord.ui.Modal, title="Создать новый аукцион"):
    title_in = discord.ui.TextInput(label="Название лота", max_length=80)
    desc_in = discord.ui.TextInput(label="Описание лота", style=discord.TextStyle.paragraph, max_length=500, required=False)
    price_in = discord.ui.TextInput(label="Стартовая цена / шаг (например: 1000/100)", default="1000/100", max_length=24)
    dur_in = discord.ui.TextInput(label="Длительность (например: 1h, 12h, 1d)", default="24h", max_length=16)
    role_in = discord.ui.TextInput(label="ID роли-приза (опционально)", required=False, max_length=24)

    def __init__(self, panel: "AucManageView"):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        try:
            parts = [int(x.strip()) for x in self.price_in.value.split("/")]
            start_price = max(1, parts[0])
            min_step = max(1, parts[1] if len(parts) > 1 else 100)
        except (ValueError, IndexError):
            return await send_error_card(interaction, "Ошибка", "Укажите стартовую цену и шаг в формате `1000/100`.")

        ok, secs = parse_duration(self.dur_in.value, allow_permanent=False)
        if not ok or not secs or secs < 60:
            return await send_error_card(interaction, "Ошибка срока", "Укажите длительность от `1m` (например: `2h`, `1d`).")

        role_id = None
        if self.role_in.value.strip():
            digits = re.sub(r"\D", "", self.role_in.value)
            role = guild.get_role(int(digits)) if digits else None
            if not role or role.is_default() or role.managed or role >= guild.me.top_role:
                return await send_error_card(interaction, "Ошибка роли", "Укажите валидный ID роли ниже роли бота.")
            role_id = role.id

        target_ch = self.panel.target_channel or interaction.channel
        if not isinstance(target_ch, (discord.TextChannel, discord.Thread)):
            return await send_error_card(interaction, "Ошибка", "Выберите текстовый канал для публикации аукциона.")

        ends_at = int(time.time()) + secs
        auc = await create_auction(
            guild.id,
            target_ch.id,
            interaction.user.id,
            title=self.title_in.value,
            description=self.desc_in.value or "Без описания",
            start_price=start_price,
            min_step=min_step,
            ends_at=ends_at,
            role_id=role_id,
        )
        eco_cfg = await get_economy_config(guild.id)
        try:
            msg = await target_ch.send(view=build_auction_view(auc, eco_cfg))
            await set_auction_message(auc["id"], msg.id)
        except (discord.Forbidden, discord.HTTPException):
            await set_auction_status(auc["id"], "cancelled")
            return await send_error_card(interaction, "Ошибка прав", f"Не удалось отправить аукцион в {target_ch.mention}.")

        self.panel.notice = f"Аукцион `#{auc['id']}` опубликован в {target_ch.mention}."
        await self.panel.refresh(interaction)


class AucChannelSelectRow(discord.ui.ActionRow["AucManageView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Канал публикации нового аукциона...")
    async def on_ch(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        self.view.target_channel = interaction.guild.get_channel(select.values[0].id)
        await self.view.refresh(interaction)


class AucSelectActiveRow(discord.ui.ActionRow["AucManageView"]):
    def __init__(self, auctions: list[dict], selected_id: int | None):
        super().__init__()
        options = [
            discord.SelectOption(
                label=f"#{a['id']} • {a['title']} (ставка: {a['current_bid']})"[:100],
                value=str(a["id"]),
                default=(a["id"] == selected_id),
            )
            for a in auctions[:25]
        ]
        sel = discord.ui.Select(placeholder="Выбрать активный аукцион...", options=options)
        sel.callback = self.on_sel
        self.add_item(sel)

    async def on_sel(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_auc_id = int(interaction.data["values"][0])
        await self.view.refresh(interaction)


class AucButtonsRow(discord.ui.ActionRow["AucManageView"]):
    def __init__(self, has_selected: bool):
        super().__init__()
        b_create = discord.ui.Button(label="Создать аукцион", style=discord.ButtonStyle.success)
        b_create.callback = self.on_create
        b_end = discord.ui.Button(label="Завершить досрочно", style=discord.ButtonStyle.primary, disabled=(not has_selected))
        b_end.callback = self.on_end
        b_cancel = discord.ui.Button(label="Отменить (возврат)", style=discord.ButtonStyle.danger, disabled=(not has_selected))
        b_cancel.callback = self.on_cancel
        for b in (b_create, b_end, b_cancel):
            self.add_item(b)

    async def on_create(self, interaction: discord.Interaction):
        await interaction.response.send_modal(CreateAuctionModal(self.view))

    async def on_end(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        auc = await get_auction(self.view.selected_auc_id) if self.view.selected_auc_id else None
        if auc and auc["status"] == "active":
            await finalize_auction(self.view.bot, auc, cancel=False)
            self.view.notice = f"Аукцион `#{auc['id']}` завершён досрочно."
        self.view.selected_auc_id = None
        await self.view.refresh(interaction)

    async def on_cancel(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        auc = await get_auction(self.view.selected_auc_id) if self.view.selected_auc_id else None
        if auc and auc["status"] == "active":
            await finalize_auction(self.view.bot, auc, cancel=True)
            self.view.notice = f"Аукцион `#{auc['id']}` отменён, ставка возвращена лидеру."
        self.view.selected_auc_id = None
        await self.view.refresh(interaction)


class AucManageView(NorisLayout):
    def __init__(self, bot: commands.Bot, guild: discord.Guild, caller: discord.Member, default_channel):
        super().__init__(timeout=300)
        self.bot = bot
        self.guild = guild
        self.caller = caller
        self.target_channel = default_channel
        self.selected_auc_id: int | None = None
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not await has_category_access(interaction.guild, interaction.user, "economy"):
            await send_error_card(interaction, "Нет доступа", "Нет прав управления аукционами.")
            return False
        return True

    async def build(self):
        self.clear_items()
        active = await list_guild_auctions(self.guild.id, active_only=True)
        eco_cfg = await get_economy_config(self.guild.id)
        if active and not any(a["id"] == self.selected_auc_id for a in active):
            self.selected_auc_id = active[0]["id"]
        elif not active:
            self.selected_auc_id = None

        prefix = f"> {self.notice}\n\n" if self.notice else ""
        ch_str = self.target_channel.mention if self.target_channel else "`Текущий канал`"
        if not active:
            list_txt = "Активных аукционов сейчас нет."
        else:
            lines = []
            for a in active[:10]:
                leader = f"<@{a['highest_bidder_id']}>" if a.get("highest_bidder_id") else "—"
                lines.append(
                    f"• `#{a['id']}` **{a['title']}** — ставка `{format_currency(int(a['current_bid']), eco_cfg)}` "
                    f"(лидер: {leader}, конец <t:{int(a['ends_at'])}:R>)"
                )
            list_txt = "\n".join(lines)

        body = f"{prefix}**Канал публикации:** {ch_str}\n\n**Активные аукционы:**\n{list_txt}"
        rows: list[discord.ui.ActionRow] = [AucChannelSelectRow()]
        if active:
            rows.append(AucSelectActiveRow(active, self.selected_auc_id))
        rows.append(AucButtonsRow(has_selected=(self.selected_auc_id is not None)))
        self.add_item(self.build_container("Аукционы • Управление", body, self.caller, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class AuctionsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._auc_expiry_loop.start()

    def cog_unload(self):
        self._auc_expiry_loop.cancel()

    @tasks.loop(seconds=20)
    async def _auc_expiry_loop(self):
        try:
            expired = await list_expired_auctions()
            for auc in expired:
                try:
                    await finalize_auction(self.bot, auc, cancel=False)
                except Exception:
                    traceback.print_exc()
        except Exception:
            traceback.print_exc()

    @_auc_expiry_loop.before_loop
    async def _before_auc_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="auc-manage", description="Панель создания и управления аукционами")
    @require_category("economy")
    async def auc_manage_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = AucManageView(self.bot, interaction.guild, interaction.user, interaction.channel)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(AuctionsCog(bot))
