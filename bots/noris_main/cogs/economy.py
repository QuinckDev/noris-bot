import asyncio
import io
import math
import re
import time
import traceback
from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands, tasks
from core.database import db_session
from core.image_cards import fetch_image_bytes, render_economy_profile_card
from core.economy import (
    ECONOMY_DB,
    add_balance,
    add_online_activity,
    add_shop_item,
    claim_timely,
    delete_shop_item,
    ensure_user_economy,
    format_currency,
    get_economy_config,
    get_transactions,
    list_shop_items,
    purchase_shop_item,
    remove_balance,
    set_balance,
    transfer_balance,
    update_economy_config,
)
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
from core.time_utils import format_duration, format_number, format_voice_short, parse_duration

TX_PER_PAGE = 6


# ==============================================================================
# Transactions Pagination View (/transactions)
# ==============================================================================

class TxPaginationRow(discord.ui.ActionRow["TransactionsView"]):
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


class TransactionsView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, target: discord.abc.User):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.target = target
        self.page = 1
        self.total_pages = 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта история открыта другим пользователем.")
            return False
        return True

    async def build(self):
        self.clear_items()
        cfg = await get_economy_config(self.guild.id)
        rows, total = await get_transactions(
            self.guild.id,
            self.target.id,
            limit=TX_PER_PAGE,
            offset=(self.page - 1) * TX_PER_PAGE,
        )
        self.total_pages = max(1, math.ceil(total / TX_PER_PAGE))
        if self.page > self.total_pages:
            self.page = self.total_pages
            rows, total = await get_transactions(
                self.guild.id,
                self.target.id,
                limit=TX_PER_PAGE,
                offset=(self.page - 1) * TX_PER_PAGE,
            )

        emoji = cfg.get("currency_emoji") or "🪙"
        if not rows:
            body = f"У {self.target.mention} пока нет зафиксированных транзакций."
        else:
            lines = []
            for tx in rows:
                amt = int(tx["amount"])
                sign = "+" if amt >= 0 else ""
                icon = "🟢" if amt >= 0 else "🔴"
                cp = f" (<@{tx['counterparty_id']}>)" if tx.get("counterparty_id") else ""
                lines.append(
                    f"{icon} **{sign}{format_number(amt)} {emoji}** • <t:{int(tx['created_at'])}:f>\n"
                    f"└ {clean_inline(tx['description'])}{cp}"
                )
            body = "\n".join(lines) + f"\n\n-# Страница {self.page}/{self.total_pages} • Всего операций: {total}"

        action_rows = [TxPaginationRow(self.page, self.total_pages)] if self.total_pages > 1 else []
        self.add_item(self.build_container(f"Экономика • Транзакции ({self.target.name})", body, self.target, *action_rows))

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
# Server Shop View (/shop)
# ==============================================================================

class ShopBuySelectRow(discord.ui.ActionRow["ServerShopView"]):
    def __init__(self, items: list[dict], cfg: dict):
        super().__init__()
        emoji = cfg.get("currency_emoji") or "🪙"
        options = []
        for it in items[:25]:
            stock_txt = f" [ост: {it['stock']}]" if it["stock"] is not None else ""
            options.append(
                discord.SelectOption(
                    label=f"{it['name']} — {format_number(it['price'])} {emoji}{stock_txt}"[:100],
                    value=str(it["id"]),
                    description=(it.get("description") or "Приобрести товар")[:100],
                )
            )
        sel = discord.ui.Select(placeholder="Выберите товар для покупки...", options=options)
        sel.callback = self.on_buy
        self.add_item(sel)

    async def on_buy(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        item_id = int(interaction.data["values"][0])
        cfg = await get_economy_config(guild.id)

        res = await purchase_shop_item(guild.id, interaction.user.id, item_id)
        if not res["ok"]:
            self.view.notice = f"❌ {res['error']}"
            return await self.view.refresh(interaction)

        item = res["item"]
        extra = ""
        if item.get("role_id"):
            role = guild.get_role(int(item["role_id"]))
            if role and role < guild.me.top_role:
                try:
                    if role not in interaction.user.roles:
                        await interaction.user.add_roles(role, reason=f"Покупка в магазине: {item['name']}")
                    extra = f" Выдана роль {role.mention}."
                except (discord.Forbidden, discord.HTTPException):
                    extra = " Не удалось выдать роль автоматически — обратитесь к администрации."

        self.view.notice = (
            f"✅ Куплено: **{item['name']}** за `{format_currency(int(item['price']), cfg)}`. "
            f"Остаток: `{format_currency(int(res['balance']), cfg)}`.{extra}"
        )
        await self.view.refresh(interaction)

        spawn_background(
            send_log_card(
                guild,
                cfg.get("log_channel_id"),
                "Экономика • Покупка в магазине",
                f"• **Покупатель:** {interaction.user.mention} (`{interaction.user.id}`)\n• **Товар:** {item['name']}\n• **Цена:** {format_currency(int(item['price']), cfg)}",
                interaction.user,
            ),
            label="shop_buy_log",
        )


class ServerShopView(NorisLayout):
    PER_PAGE = 8

    def __init__(self, guild: discord.Guild, caller: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.page = 1
        self.total_pages = 1
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Этот магазин открыт другим пользователем.")
            return False
        return True

    async def build(self):
        self.clear_items()
        cfg = await get_economy_config(self.guild.id)
        eco = await ensure_user_economy(self.guild.id, self.caller.id)
        items = await list_shop_items(self.guild.id)
        self.total_pages = max(1, math.ceil(len(items) / self.PER_PAGE))
        self.page = min(self.page, self.total_pages)
        start = (self.page - 1) * self.PER_PAGE
        page_items = items[start : start + self.PER_PAGE]

        prefix = f"> {self.notice}\n\n" if self.notice else ""
        bal_line = f"**Ваш баланс:** `{format_currency(int(eco['balance']), cfg)}`"

        if not page_items:
            body = f"{prefix}{bal_line}\n\nМагазин сервера пока пуст. Администраторы могут добавить товары в `/economy-settings`."
            rows: list[discord.ui.ActionRow] = []
        else:
            lines = [bal_line, ""]
            for it in page_items:
                role_txt = f" • Роль: <@&{it['role_id']}>" if it.get("role_id") else ""
                stock_txt = f" • Остаток: `{it['stock']}`" if it["stock"] is not None else ""
                lines.append(
                    f"• **{it['name']}** — `{format_currency(int(it['price']), cfg)}`{role_txt}{stock_txt}\n"
                    f"  -# {clean_inline(it.get('description'))}"
                )
            lines.append(f"\n-# Страница {self.page}/{self.total_pages} • Товаров: {len(items)}")
            body = f"{prefix}" + "\n".join(lines)
            rows = [ShopBuySelectRow(page_items, cfg)]
            if self.total_pages > 1:
                rows.append(ShopPaginationRow(self.page, self.total_pages))

        self.add_item(self.build_container("Noris • Магазин сервера", body, self.caller, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class ShopPaginationRow(discord.ui.ActionRow["ServerShopView"]):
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


# ==============================================================================
# Economy Settings Panel (/economy-settings)
# ==============================================================================

class EcoCurrencyModal(discord.ui.Modal, title="Валюта и временная награда"):
    def __init__(self, panel: "EconomySettingsView", cfg: dict):
        super().__init__()
        self.panel = panel
        self.f_name = discord.ui.TextInput(label="Название валюты", default=str(cfg["currency_name"]), max_length=24)
        self.f_emoji = discord.ui.TextInput(label="Эмодзи валюты", default=str(cfg["currency_emoji"]), max_length=64)
        self.f_timely = discord.ui.TextInput(label="Награда /timely", default=str(cfg["timely_amount"]), max_length=10)
        self.f_cd = discord.ui.TextInput(label="Кулдаун /timely (например: 12h, 1d)", default=f"{int(cfg['timely_cooldown']) // 3600}h", max_length=16)
        for item in (self.f_name, self.f_emoji, self.f_timely, self.f_cd):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        try:
            timely_amt = max(1, int(self.f_timely.value.strip()))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Награда `/timely` должна быть целым числом.")
        ok, cd_sec = parse_duration(self.f_cd.value, allow_permanent=False)
        if not ok or not cd_sec or cd_sec < 60:
            return await send_error_card(interaction, "Ошибка", "Укажите кулдаун в формате `6h`, `12h`, `1d` (минимум `1m`).")
        await update_economy_config(
            interaction.guild.id,
            currency_name=self.f_name.value.strip() or "монет",
            currency_emoji=self.f_emoji.value.strip() or "🪙",
            timely_amount=timely_amt,
            timely_cooldown=cd_sec,
        )
        await self.panel.refresh(interaction)


class EcoPricesModal(discord.ui.Modal, title="Цены ролей, браков и комнат"):
    def __init__(self, panel: "EconomySettingsView", cfg: dict):
        super().__init__()
        self.panel = panel
        self.f_rc = discord.ui.TextInput(label="Создание личной роли / продление (через /)", default=f"{cfg['role_create_price']}/{cfg['role_prolong_price']}", max_length=24)
        self.f_rd = discord.ui.TextInput(label="Срок личной роли и комнат (в днях)", default=str(cfg["role_duration_days"]), max_length=4)
        self.f_mp = discord.ui.TextInput(label="Стоимость брака (/marry)", default=str(cfg["marry_price"]), max_length=10)
        self.f_rm = discord.ui.TextInput(label="Создание комнаты / продление (через /)", default=f"{cfg['room_price']}/{cfg['room_prolong_price']}", max_length=24)
        for item in (self.f_rc, self.f_rd, self.f_mp, self.f_rm):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        try:
            rc_parts = [int(x.strip()) for x in self.f_rc.value.split("/")]
            rm_parts = [int(x.strip()) for x in self.f_rm.value.split("/")]
            role_create = max(0, rc_parts[0])
            role_prolong = max(0, rc_parts[1] if len(rc_parts) > 1 else rc_parts[0])
            room_create = max(0, rm_parts[0])
            room_prolong = max(0, rm_parts[1] if len(rm_parts) > 1 else rm_parts[0])
            days = max(1, min(365, int(self.f_rd.value.strip())))
            marry_p = max(0, int(self.f_mp.value.strip()))
        except (ValueError, IndexError):
            return await send_error_card(interaction, "Ошибка", "Проверьте числовые значения (формат для пар: `5000/2500`).")

        await update_economy_config(
            interaction.guild.id,
            role_create_price=role_create,
            role_prolong_price=role_prolong,
            role_duration_days=days,
            marry_price=marry_p,
            room_price=room_create,
            room_prolong_price=room_prolong,
        )
        await self.panel.refresh(interaction)


class EcoActivityModal(discord.ui.Modal, title="Награды за активность (войс и чат)"):
    def __init__(self, panel: "EconomySettingsView", cfg: dict):
        super().__init__()
        self.panel = panel
        self.f_vc = discord.ui.TextInput(label="Монет за 1 минуту в войсе (0 = выкл)", default=str(cfg["voice_reward_per_min"]), max_length=6)
        self.f_msg = discord.ui.TextInput(label="Монет за сообщение (0 = выкл)", default=str(cfg["msg_reward"]), max_length=6)
        self.f_mcd = discord.ui.TextInput(label="Кулдаун награды за сообщение (сек.)", default=str(cfg["msg_cooldown"]), max_length=6)
        for item in (self.f_vc, self.f_msg, self.f_mcd):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        try:
            vc = max(0, int(self.f_vc.value.strip()))
            msg = max(0, int(self.f_msg.value.strip()))
            mcd = max(5, int(self.f_mcd.value.strip()))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Все поля должны быть целыми числами.")
        await update_economy_config(
            interaction.guild.id,
            voice_reward_per_min=vc,
            msg_reward=msg,
            msg_cooldown=mcd,
        )
        await self.panel.refresh(interaction)


class EcoAddShopItemModal(discord.ui.Modal, title="Добавить товар в магазин сервера"):
    name_in = discord.ui.TextInput(label="Название товара", max_length=64)
    desc_in = discord.ui.TextInput(label="Описание", max_length=200, required=False)
    price_in = discord.ui.TextInput(label="Цена", placeholder="1000", max_length=10)
    role_in = discord.ui.TextInput(label="ID выдаваемой роли (опционально)", required=False, max_length=24)
    stock_in = discord.ui.TextInput(label="Количество в наличии (пусто = ∞)", required=False, max_length=6)

    def __init__(self, panel: "EconomySettingsView"):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        try:
            price = max(1, int(self.price_in.value.strip()))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Цена должна быть целым числом > 0.")

        role_id = None
        if self.role_in.value.strip():
            digits = re.sub(r"\D", "", self.role_in.value)
            role = interaction.guild.get_role(int(digits)) if digits else None
            if not role or role.is_default() or role.managed or role >= interaction.guild.me.top_role:
                return await send_error_card(interaction, "Ошибка роли", "Укажите валидный ID роли ниже роли бота.")
            role_id = role.id

        stock = None
        if self.stock_in.value.strip():
            try:
                stock = max(1, int(self.stock_in.value.strip()))
            except ValueError:
                return await send_error_card(interaction, "Ошибка", "Количество должно быть целым числом > 0.")

        await add_shop_item(
            interaction.guild.id,
            self.name_in.value,
            self.desc_in.value or "Товар магазина сервера",
            price,
            role_id=role_id,
            stock=stock,
        )
        await self.panel.refresh(interaction)


class EcoTabRow(discord.ui.ActionRow["EconomySettingsView"]):
    def __init__(self, tab: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Раздел настроек экономики...",
            options=[
                discord.SelectOption(label="1. Валюта и /timely", value="currency", default=(tab == "currency")),
                discord.SelectOption(label="2. Цены (роли, браки, комнаты) и комиссии", value="prices", default=(tab == "prices")),
                discord.SelectOption(label="3. Активность и канал логов", value="activity", default=(tab == "activity")),
                discord.SelectOption(label="4. Магазин сервера (/shop)", value="shop", default=(tab == "shop")),
            ],
        )
        sel.callback = self.on_tab
        self.add_item(sel)

    async def on_tab(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.tab = interaction.data["values"][0]
        await self.view.refresh(interaction)


class EcoLogChannelRow(discord.ui.ActionRow["EconomySettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Выбрать канал логов экономики...")
    async def on_ch(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_economy_config(interaction.guild.id, log_channel_id=select.values[0].id)
        await self.view.refresh(interaction)


class EcoShopDeleteRow(discord.ui.ActionRow["EconomySettingsView"]):
    def __init__(self, items: list[dict]):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Удалить товар из магазина...",
            options=[
                discord.SelectOption(label=f"#{it['id']} • {it['name']} ({it['price']})"[:100], value=str(it["id"]))
                for it in items[:25]
            ],
        )
        sel.callback = self.on_del
        self.add_item(sel)

    async def on_del(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        await delete_shop_item(interaction.guild.id, int(interaction.data["values"][0]))
        await self.view.refresh(interaction)


class EcoActionBtnRow(discord.ui.ActionRow["EconomySettingsView"]):
    def __init__(self, tab: str):
        super().__init__()
        if tab == "currency":
            b = discord.ui.Button(label="Настроить валюту и /timely", style=discord.ButtonStyle.primary)
            b.callback = self.open_currency
            self.add_item(b)
        elif tab == "prices":
            b = discord.ui.Button(label="Изменить цены", style=discord.ButtonStyle.primary)
            b.callback = self.open_prices
            self.add_item(b)
        elif tab == "activity":
            b = discord.ui.Button(label="Изменить награды за онлайн", style=discord.ButtonStyle.primary)
            b.callback = self.open_activity
            self.add_item(b)
        else:
            b = discord.ui.Button(label="Добавить товар в /shop", style=discord.ButtonStyle.primary)
            b.callback = self.open_add_shop
            self.add_item(b)

    async def open_currency(self, interaction: discord.Interaction):
        cfg = await get_economy_config(interaction.guild.id)
        await interaction.response.send_modal(EcoCurrencyModal(self.view, cfg))

    async def open_prices(self, interaction: discord.Interaction):
        cfg = await get_economy_config(interaction.guild.id)
        await interaction.response.send_modal(EcoPricesModal(self.view, cfg))

    async def open_activity(self, interaction: discord.Interaction):
        cfg = await get_economy_config(interaction.guild.id)
        await interaction.response.send_modal(EcoActivityModal(self.view, cfg))

    async def open_add_shop(self, interaction: discord.Interaction):
        await interaction.response.send_modal(EcoAddShopItemModal(self.view))


class EconomySettingsView(NorisLayout):
    def __init__(self, guild: discord.Guild, author: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.author = author
        self.tab = "currency"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not await has_category_access(interaction.guild, interaction.user, "economy"):
            await send_error_card(interaction, "Нет доступа", "Доступ к настройкам экономики отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        cfg = await get_economy_config(self.guild.id)
        rows: list[discord.ui.ActionRow] = [EcoTabRow(self.tab)]

        if self.tab == "currency":
            body = (
                f"• **Валюта:** {cfg['currency_emoji']} `{cfg['currency_name']}`\n"
                f"• **Награда `/timely`:** `{format_currency(int(cfg['timely_amount']), cfg)}`\n"
                f"• **Кулдаун `/timely`:** `{format_duration(int(cfg['timely_cooldown']))}`"
            )
            rows.append(EcoActionBtnRow(self.tab))
        elif self.tab == "prices":
            body = (
                "**Комиссии** *(меняются в `/commission-set`)*:\n"
                f"• Переводы (`/give`): `{cfg['transfer_commission']}%` • Дуэли: `{cfg['duel_commission']}%` • Coinflip: `{cfg['coinflip_commission']}%`\n\n"
                "**Цены услуг:**\n"
                f"• **Личная роль:** создание `{format_currency(int(cfg['role_create_price']), cfg)}` / продление `{format_currency(int(cfg['role_prolong_price']), cfg)}`\n"
                f"• **Личная комната:** создание `{format_currency(int(cfg['room_price']), cfg)}` / продление `{format_currency(int(cfg['room_prolong_price']), cfg)}`\n"
                f"• **Срок аренды ролей и комнат:** `{cfg['role_duration_days']}` дн.\n"
                f"• **Брак (`/marry`):** `{format_currency(int(cfg['marry_price']), cfg)}`"
            )
            rows.append(EcoActionBtnRow(self.tab))
        elif self.tab == "activity":
            log_ch = f"<#{cfg['log_channel_id']}>" if cfg.get("log_channel_id") else "`Не задан`"
            body = (
                f"• **Награда за 1 мин. в войсе:** `{format_currency(int(cfg['voice_reward_per_min']), cfg)}`\n"
                f"• **Награда за сообщение:** `{format_currency(int(cfg['msg_reward']), cfg)}` (кулдаун `{cfg['msg_cooldown']} сек.`)\n"
                f"• **Канал логов экономики:** {log_ch}"
            )
            rows.extend([EcoLogChannelRow(), EcoActionBtnRow(self.tab)])
        else:
            items = await list_shop_items(self.guild.id)
            if items:
                lines = [
                    f"• `#{it['id']}` **{it['name']}** — `{format_currency(int(it['price']), cfg)}`"
                    + (f" (<@&{it['role_id']}>)" if it.get("role_id") else "")
                    for it in items
                ]
                body = "**Товары магазина `/shop`:**\n" + "\n".join(lines)
            else:
                body = "В магазине сервера пока нет товаров."
            rows.append(EcoActionBtnRow(self.tab))
            if items:
                rows.append(EcoShopDeleteRow(items))

        self.add_item(self.build_container("Экономика • Настройки сервера", body, self.author, *rows))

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
# Economy Cog
# ==============================================================================

class EconomyCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._voice_sessions: dict[tuple[int, int], float] = {}
        self._msg_cooldowns: dict[tuple[int, int], float] = {}
        self._voice_loop.start()

    def cog_unload(self):
        self._voice_loop.cancel()

    @staticmethod
    def _is_trackable_voice(member: discord.Member, vs: discord.VoiceState | None) -> bool:
        if member.bot or vs is None or vs.channel is None:
            return False
        if member.guild.afk_channel and vs.channel.id == member.guild.afk_channel.id:
            return False
        return True

    async def _flush_voice(self, guild: discord.Guild, member: discord.Member, seconds: int):
        if seconds <= 0 or member.bot:
            return
        cfg = await get_economy_config(guild.id)
        per_min = int(cfg.get("voice_reward_per_min") or 0)
        reward = (seconds // 60) * per_min if per_min > 0 else 0
        await add_online_activity(guild.id, member.id, voice_delta=seconds, reward=reward)

    async def flush_member(self, guild: discord.Guild, member: discord.Member):
        key = (guild.id, member.id)
        started = self._voice_sessions.get(key)
        if started is None:
            return
        now = time.time()
        elapsed = int(now - started)
        if elapsed >= 10:
            self._voice_sessions[key] = now
            await self._flush_voice(guild, member, elapsed)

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
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if member.bot:
            return
        key = (member.guild.id, member.id)
        now = time.time()
        was_in = self._is_trackable_voice(member, before)
        is_in = self._is_trackable_voice(member, after)
        if was_in and not is_in:
            started = self._voice_sessions.pop(key, None)
            if started is not None:
                await self._flush_voice(member.guild, member, int(now - started))
        elif not was_in and is_in:
            self._voice_sessions[key] = now
        elif was_in and is_in and key not in self._voice_sessions:
            self._voice_sessions[key] = now

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot:
            return
        key = (message.guild.id, message.author.id)
        now = time.time()
        cfg = await get_economy_config(message.guild.id)
        cd = int(cfg.get("msg_cooldown") or 60)
        reward = 0
        if now - self._msg_cooldowns.get(key, 0.0) >= cd:
            self._msg_cooldowns[key] = now
            reward = int(cfg.get("msg_reward") or 0)
        await add_online_activity(message.guild.id, message.author.id, msg_delta=1, reward=reward)

    @tasks.loop(seconds=60)
    async def _voice_loop(self):
        try:
            now = time.time()
            for key in list(self._voice_sessions.keys()):
                gid, uid = key
                guild = self.bot.get_guild(gid)
                member = guild.get_member(uid) if guild else None
                if not guild or not member or not self._is_trackable_voice(member, member.voice):
                    started = self._voice_sessions.pop(key, None)
                    if guild and member and started is not None:
                        await self._flush_voice(guild, member, int(now - started))
                    continue
                started = self._voice_sessions.get(key)
                if started and int(now - started) >= 60:
                    self._voice_sessions[key] = now
                    await self._flush_voice(guild, member, int(now - started))
        except Exception:
            traceback.print_exc()

    @_voice_loop.before_loop
    async def _before_voice_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="balance", description="Просмотр баланса и экономической статистики")
    @app_commands.describe(user="Пользователь (оставьте пустым, чтобы посмотреть свой баланс)")
    async def balance_cmd(self, interaction: discord.Interaction, user: Optional[discord.Member] = None):
        if not interaction.guild:
            return
        if not await safe_defer(interaction):
            return
        target = user or interaction.user
        if target.bot:
            return await send_error_card(interaction, "Ошибка", "У ботов нет экономического профиля.")

        if isinstance(target, discord.Member):
            await self.flush_member(interaction.guild, target)

        cfg = await get_economy_config(interaction.guild.id)
        eco = await ensure_user_economy(interaction.guild.id, target.id)

        async with db_session(ECONOMY_DB) as db:
            async with db.execute(
                "SELECT COUNT(*) + 1 AS rank FROM user_balances WHERE guild_id = ? AND balance > ?",
                (interaction.guild.id, int(eco["balance"])),
            ) as cur:
                b_rank = int((await cur.fetchone())["rank"])
            async with db.execute(
                "SELECT COUNT(*) + 1 AS rank FROM user_balances WHERE guild_id = ? AND voice_seconds > ?",
                (interaction.guild.id, int(eco["voice_seconds"])),
            ) as cur:
                v_rank = int((await cur.fetchone())["rank"])

        in_voice = (
            f"Сейчас в голосовом канале: {target.voice.channel.name}"
            if isinstance(target, discord.Member) and target.voice and target.voice.channel
            else "Сейчас не в голосовом канале"
        )
        av_bytes = await fetch_image_bytes(target.display_avatar.with_size(256).url)
        plain_bal = f"{format_number(int(eco['balance']))} {cfg.get('currency_name') or 'монет'}"
        png_bytes = await asyncio.to_thread(
            render_economy_profile_card,
            title="Баланс",
            username=target.name,
            display_name=getattr(target, "display_name", target.name),
            user_id=target.id,
            balance_text=plain_bal,
            balance_rank=b_rank,
            voice_str=format_voice_short(int(eco["voice_seconds"])),
            voice_rank=v_rank,
            messages_text=format_number(int(eco["messages_count"])),
            status_note=in_voice,
            avatar_bytes=av_bytes,
        )
        fname = f"balance_{target.id}.png"
        view = NorisLayout(timeout=None)
        view.add_item(discord.ui.Container(discord.ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{fname}")), accent_color=None))
        await interaction.followup.send(view=view, file=discord.File(io.BytesIO(png_bytes), filename=fname))

    @app_commands.command(name="balance-manage", description="Выдать, снять или установить баланс пользователя")
    @app_commands.describe(
        action="Действие с балансом",
        user="Целевой пользователь",
        amount="Сумма",
        reason="Причина изменения",
    )
    @app_commands.choices(
        action=[
            app_commands.Choice(name="Выдать (+)", value="add"),
            app_commands.Choice(name="Снять (-)", value="remove"),
            app_commands.Choice(name="Установить (=)", value="set"),
        ]
    )
    @require_category("economy")
    async def balance_manage_cmd(
        self,
        interaction: discord.Interaction,
        action: app_commands.Choice[str],
        user: discord.Member,
        amount: app_commands.Range[int, 0, 100_000_000],
        reason: Optional[str] = "Корректировка администратором",
    ):
        if not interaction.guild:
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if user.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя менять баланс боту.")

        cfg = await get_economy_config(interaction.guild.id)
        note = clean_inline(reason)
        if action.value == "add":
            new_bal = await add_balance(
                interaction.guild.id,
                user.id,
                amount,
                tx_type="admin_add",
                description=f"Выдача: {note}",
                counterparty_id=interaction.user.id,
            )
            verb = f"Начислено `+{format_currency(amount, cfg)}`"
        elif action.value == "remove":
            _, new_bal = await remove_balance(
                interaction.guild.id,
                user.id,
                amount,
                tx_type="admin_remove",
                description=f"Списание: {note}",
                counterparty_id=interaction.user.id,
                allow_negative=False,
            )
            verb = f"Списано `-{format_currency(amount, cfg)}`"
        else:
            new_bal = await set_balance(
                interaction.guild.id,
                user.id,
                amount,
                actor_id=interaction.user.id,
                description=f"Установка баланса: {note}",
            )
            verb = f"Установлен баланс `{format_currency(amount, cfg)}`"

        body = (
            f"• **Пользователь:** {user.mention} (`{user.id}`)\n"
            f"• **Операция:** {verb}\n"
            f"• **Новый баланс:** `{format_currency(new_bal, cfg)}`\n"
            f"• **Причина:** {note}"
        )
        await interaction.followup.send(view=noris_card("Экономика • Баланс обновлён", body, user), ephemeral=True)

        spawn_background(
            send_log_card(
                interaction.guild,
                cfg.get("log_channel_id"),
                "Экономика • Изменение баланса",
                body + f"\n• **Администратор:** {interaction.user.mention}",
                user,
            ),
            label="balance_manage_log",
        )

    @app_commands.command(name="give", description="Перевести валюту другому участнику сервера")
    @app_commands.describe(user="Получатель перевода", amount="Сумма перевода")
    async def give_cmd(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        amount: app_commands.Range[int, 1, 100_000_000],
    ):
        if not interaction.guild:
            return
        if not await safe_defer(interaction):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        if user.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя переводить валюту боту.")

        cfg = await get_economy_config(interaction.guild.id)
        res = await transfer_balance(interaction.guild.id, interaction.user.id, user.id, amount)
        if not res["ok"]:
            return await send_error_card(interaction, "Перевод отклонён", res["error"])

        body = (
            f"{interaction.user.mention} перевёл(а) валюту пользователю {user.mention}\n\n"
            f"• **Отправлено:** `{format_currency(res['sent'], cfg)}`\n"
            f"• **Комиссия ({res['commission_pct']}%):** `{format_currency(res['fee'], cfg)}`\n"
            f"• **Зачислено получателю:** `{format_currency(res['received'], cfg)}`\n"
            f"• **Ваш остаток:** `{format_currency(res['sender_balance'], cfg)}`"
        )
        await interaction.followup.send(view=noris_card("Экономика • Перевод выполнен", body, interaction.user))

    @app_commands.command(name="timely", description="Получить временную награду")
    async def timely_cmd(self, interaction: discord.Interaction):
        if not interaction.guild:
            return
        if not await safe_defer(interaction):
            return
        cfg = await get_economy_config(interaction.guild.id)
        res = await claim_timely(interaction.guild.id, interaction.user.id)
        if not res["ok"]:
            body = (
                f"Вы уже забирали временную награду.\n"
                f"• **Следующая награда:** <t:{int(res['next_at'])}:R> (<t:{int(res['next_at'])}:f>)"
            )
            return await interaction.followup.send(view=noris_card("Временная награда • Перезарядка", body, interaction.user))

        body = (
            f"Вы получили `{format_currency(int(res['reward']), cfg)}`!\n\n"
            f"• **Текущий баланс:** `{format_currency(int(res['balance']), cfg)}`\n"
            f"• **Следующая награда:** <t:{int(res['next_at'])}:R>"
        )
        await interaction.followup.send(view=noris_card("Временная награда получена", body, interaction.user))

    @app_commands.command(name="transactions", description="История транзакций пользователя")
    @app_commands.describe(user="Пользователь (оставьте пустым для своей истории)")
    async def transactions_cmd(self, interaction: discord.Interaction, user: Optional[discord.User] = None):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        target = user or interaction.user
        if target.id != interaction.user.id and not await has_category_access(interaction.guild, interaction.user, "economy"):
            return await send_error_card(interaction, "Нет доступа", "Просматривать чужую историю транзакций могут только администраторы экономики.")

        view = TransactionsView(interaction.guild, interaction.user, target)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="commission-set", description="Настроить комиссию экономики (переводы, дуэли, coinflip)")
    @app_commands.describe(
        target="Тип операций",
        percent="Размер комиссии в процентах (0–50%)",
    )
    @app_commands.choices(
        target=[
            app_commands.Choice(name="Переводы (/give)", value="transfer_commission"),
            app_commands.Choice(name="Дуэли (/duel)", value="duel_commission"),
            app_commands.Choice(name="Монетка (/coinflip)", value="coinflip_commission"),
            app_commands.Choice(name="Все операции сразу", value="all"),
        ]
    )
    @require_category("economy")
    async def commission_set_cmd(
        self,
        interaction: discord.Interaction,
        target: app_commands.Choice[str],
        percent: app_commands.Range[int, 0, 50],
    ):
        if not interaction.guild:
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if target.value == "all":
            await update_economy_config(
                interaction.guild.id,
                transfer_commission=percent,
                duel_commission=percent,
                coinflip_commission=percent,
            )
        else:
            await update_economy_config(interaction.guild.id, **{target.value: percent})

        await interaction.followup.send(
            view=noris_card(
                "Экономика • Комиссия обновлена",
                f"• **Категория:** {target.name}\n• **Новая комиссия:** `{percent}%`",
                interaction.user,
            ),
            ephemeral=True,
        )

    @app_commands.command(name="economy-settings", description="Панель настроек экономики и магазина сервера")
    @require_category("economy")
    async def economy_settings_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = EconomySettingsView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="shop", description="Магазин сервера")
    async def shop_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = ServerShopView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="online", description="Статистика голосового и текстового онлайна пользователя")
    @app_commands.describe(user="Пользователь (оставьте пустым, чтобы посмотреть свой онлайн)")
    async def online_cmd(self, interaction: discord.Interaction, user: Optional[discord.Member] = None):
        if not interaction.guild:
            return
        if not await safe_defer(interaction):
            return
        target = user or interaction.user
        if target.bot:
            return await send_error_card(interaction, "Ошибка", "У ботов не учитывается онлайн.")

        if isinstance(target, discord.Member):
            await self.flush_member(interaction.guild, target)

        cfg = await get_economy_config(interaction.guild.id)
        eco = await ensure_user_economy(interaction.guild.id, target.id)
        async with db_session(ECONOMY_DB) as db:
            async with db.execute(
                "SELECT COUNT(*) + 1 AS rank FROM user_balances WHERE guild_id = ? AND balance > ?",
                (interaction.guild.id, int(eco["balance"])),
            ) as cur:
                b_rank = int((await cur.fetchone())["rank"])
            async with db.execute(
                "SELECT COUNT(*) + 1 AS rank FROM user_balances WHERE guild_id = ? AND voice_seconds > ?",
                (interaction.guild.id, int(eco["voice_seconds"])),
            ) as cur:
                v_rank = int((await cur.fetchone())["rank"])

        in_voice = (
            f"Сейчас в голосовом канале: {target.voice.channel.name}"
            if isinstance(target, discord.Member) and target.voice and target.voice.channel
            else "Сейчас не в голосовом канале"
        )
        av_bytes = await fetch_image_bytes(target.display_avatar.with_size(256).url)
        plain_bal = f"{format_number(int(eco['balance']))} {cfg.get('currency_name') or 'монет'}"
        png_bytes = await asyncio.to_thread(
            render_economy_profile_card,
            title="Онлайн",
            username=target.name,
            display_name=getattr(target, "display_name", target.name),
            user_id=target.id,
            balance_text=plain_bal,
            balance_rank=b_rank,
            voice_str=format_voice_short(int(eco["voice_seconds"])),
            voice_rank=v_rank,
            messages_text=format_number(int(eco["messages_count"])),
            status_note=in_voice,
            avatar_bytes=av_bytes,
        )
        fname = f"online_{target.id}.png"
        view = NorisLayout(timeout=None)
        view.add_item(discord.ui.Container(discord.ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{fname}")), accent_color=None))
        await interaction.followup.send(view=view, file=discord.File(io.BytesIO(png_bytes), filename=fname))


async def setup(bot: commands.Bot):
    await bot.add_cog(EconomyCog(bot))
