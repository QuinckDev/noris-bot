import os
import re
import urllib.parse
from typing import Optional
import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from core.economy import (
    add_balance,
    format_currency,
    get_balance,
    get_economy_config,
    remove_balance,
)
from core.permissions import has_category_access, is_user_quarantined, require_category
from core.style import (
    NorisLayout,
    clean_inline,
    noris_card,
    safe_defer,
    send_error_card,
    send_log_card,
    spawn_background,
)
from bots.events.db import (
    get_active_activity_ban,
    get_valocheck_access,
    get_valorant_config,
    get_valorant_link,
    record_valoduel_result,
    toggle_valocheck_access,
    unblock_valorant_link,
    unlink_valorant_account,
    update_valorant_config,
    upsert_valorant_link,
)
from bots.events.utils import can_use_valocheck, is_branch_host

VALID_REGIONS = {"eu", "na", "ap", "kr", "latam", "br"}


async def fetch_henrik_mmr(name: str, tag: str, region: str = "eu") -> dict | None:
    '''Опциональная проверка аккаунта Valorant через HenrikDev API (если в .env задан HENRIK_API_KEY).'''
    api_key = os.getenv("HENRIK_API_KEY", "").strip()
    if not api_key:
        return None
    reg = region.lower() if region.lower() in VALID_REGIONS else "eu"
    enc_name = urllib.parse.quote(name.strip())
    enc_tag = urllib.parse.quote(tag.strip())
    url = f"https://api.henrikdev.xyz/valorant/v2/mmr/{reg}/{enc_name}/{enc_tag}"
    headers = {"Authorization": api_key, "Accept": "application/json"}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
            async with session.get(url, headers=headers) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
                cur = (data.get("data") or {}).get("current_data") or {}
                tier = cur.get("currenttierpatched") or "Unranked"
                elo = int(cur.get("elo") or 0)
                return {"rank_tier": str(tier), "elo": elo}
    except Exception:
        return None


# ==============================================================================
# Persistent Riot ID Link Button & Modal (/link-message)
# ==============================================================================

class ValoLinkModal(discord.ui.Modal, title="Привязать Riot ID (Valorant)"):
    riot_in = discord.ui.TextInput(label="Riot ID (формат: Name#TAG)", placeholder="Player#EUW", max_length=40)
    region_in = discord.ui.TextInput(label="Регион (eu / na / ap / kr)", default="eu", max_length=8)
    rank_in = discord.ui.TextInput(label="Текущий ранг (если API выключен)", placeholder="Например: Ascendant 2", required=False, max_length=32)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return

        existing = await get_valorant_link(guild.id, interaction.user.id)
        if existing and existing.get("blocked"):
            reason = clean_inline(existing.get("blocked_reason"), fallback="блокировка администрацией")
            return await send_error_card(
                interaction,
                "Привязка заблокирована",
                f"Вам запрещено привязывать Riot ID.\n• **Причина:** {reason}\nОбратитесь к администрации (`/unblock-link`).",
            )

        raw = self.riot_in.value.strip()
        if "#" not in raw:
            return await send_error_card(interaction, "Неверный формат", "Укажите Riot ID строго в формате `Name#TAG` (например `Noris#EUW`).")
        name, tag = [p.strip() for p in raw.split("#", 1)]
        if not name or not tag or len(name) > 24 or len(tag) > 10:
            return await send_error_card(interaction, "Неверный Riot ID", "Проверьте длину имени и тега после `#`.")

        region = self.region_in.value.strip().lower()
        if region not in VALID_REGIONS:
            region = "eu"

        rank_tier = self.rank_in.value.strip() or "Не указан"
        elo = 0
        api_res = await fetch_henrik_mmr(name, tag, region)
        api_note = ""
        if api_res:
            rank_tier = api_res["rank_tier"]
            elo = api_res["elo"]
            api_note = "\n• **Верификация HenrikDev API:** ✅ Подтверждено"

        rec = await upsert_valorant_link(
            guild.id,
            interaction.user.id,
            riot_name=name,
            riot_tag=tag,
            region=region,
            rank_tier=rank_tier,
            elo=elo,
        )

        cfg = await get_valorant_config(guild.id)
        role_id = cfg.get("link_role_id")
        role = guild.get_role(int(role_id)) if role_id else None
        if role and role < guild.me.top_role and role not in interaction.user.roles:
            try:
                await interaction.user.add_roles(role, reason="Привязка Riot ID (Valorant)")
            except (discord.Forbidden, discord.HTTPException):
                pass

        body = (
            f"Аккаунт **`{rec['riot_name']}#{rec['riot_tag']}`** успешно привязан!\n\n"
            f"• **Регион:** `{rec['region'].upper()}`\n"
            f"• **Ранг:** `{rec['rank_tier']}`" + (f" (`{rec['elo']} ELO`)" if rec["elo"] else "")
            + api_note
        )
        await interaction.followup.send(view=noris_card("Valorant • Аккаунт привязан", body, interaction.user), ephemeral=True)
        spawn_background(
            send_log_card(
                guild,
                cfg.get("log_channel_id"),
                "Valorant • Привязка аккаунта",
                f"• **Пользователь:** {interaction.user.mention} (`{interaction.user.id}`)\n• **Riot ID:** `{rec['riot_name']}#{rec['riot_tag']}` (`{rec['region'].upper()}`)\n• **Ранг:** `{rec['rank_tier']}`",
                interaction.user,
            ),
            label="valo_link_log",
        )


class ValoLinkButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_val:link",
):
    def __init__(self):
        super().__init__(
            discord.ui.Button(
                label="Привязать Riot ID",
                emoji="🎯",
                style=discord.ButtonStyle.primary,
                custom_id="noris_val:link",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        if interaction.guild and await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        await interaction.response.send_modal(ValoLinkModal())


# ==============================================================================
# /valocheck-access Panel (access users/roles + Valorant settings)
# ==============================================================================

class ValoAccessUsersRow(discord.ui.ActionRow["ValocheckAccessView"]):
    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Добавить / убрать пользователя доступа /valocheck...", min_values=1, max_values=5)
    async def on_u(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        if not await safe_defer(interaction):
            return
        for u in select.values:
            await toggle_valocheck_access(interaction.guild.id, u.id, "user", interaction.user.id)
        await self.view.refresh(interaction)


class ValoAccessRolesRow(discord.ui.ActionRow["ValocheckAccessView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Добавить / убрать роль доступа /valocheck...", min_values=1, max_values=5)
    async def on_r(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        for r in select.values:
            if not r.is_default():
                await toggle_valocheck_access(interaction.guild.id, r.id, "role", interaction.user.id)
        await self.view.refresh(interaction)


class ValoLinkRoleRow(discord.ui.ActionRow["ValocheckAccessView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Роль, выдаваемая за привязку Riot ID...", min_values=1, max_values=1)
    async def on_lr(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        role = select.values[0]
        if role.is_default() or role.managed or role >= interaction.guild.me.top_role:
            return await send_error_card(interaction, "Ошибка роли", "Выберите обычную роль ниже роли бота.")
        await update_valorant_config(interaction.guild.id, link_role_id=role.id)
        await self.view.refresh(interaction)


class ValoLogChRow(discord.ui.ActionRow["ValocheckAccessView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Канал логов привязок и Valoduel...")
    async def on_ch(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_valorant_config(interaction.guild.id, log_channel_id=select.values[0].id)
        await self.view.refresh(interaction)


class ValocheckAccessView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.caller.id

    async def build(self):
        self.clear_items()
        users, roles = await get_valocheck_access(self.guild.id)
        cfg = await get_valorant_config(self.guild.id)
        u_txt = ", ".join(f"<@{u}>" for u in users) or "пусто"
        r_txt = ", ".join(f"<@&{r}>" for r in roles) or "пусто"
        lr_txt = f"<@&{cfg['link_role_id']}>" if cfg.get("link_role_id") else "`Не задана`"
        lg_txt = f"<#{cfg['log_channel_id']}>" if cfg.get("log_channel_id") else "`Не задан`"
        api_status = "🟢 Подключён (`HENRIK_API_KEY`)" if os.getenv("HENRIK_API_KEY", "").strip() else "🟡 Локальный режим (без API-ключа)"

        body = (
            f"**Доступ к `/valocheck` (помимо Closemod и админов):**\n"
            f"• **Пользователи:** {u_txt}\n"
            f"• **Роли:** {r_txt}\n\n"
            f"**Настройки Valorant-модуля:**\n"
            f"• **Роль за привязку Riot ID:** {lr_txt}\n"
            f"• **Канал логов:** {lg_txt}\n"
            f"• **Статус API:** {api_status}"
        )
        self.add_item(
            self.build_container(
                "Valorant • Доступ к /valocheck и настройки",
                body,
                self.caller,
                ValoAccessUsersRow(),
                ValoAccessRolesRow(),
                ValoLinkRoleRow(),
                ValoLogChRow(),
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


# ==============================================================================
# /valoduel Challenge & Match Result Flow
# ==============================================================================

class ValoDuelMatchView(NorisLayout):
    '''Активная дуэль в Valorant с подтверждением победителя (оба игрока голосуют или судья закрывает).'''

    def __init__(
        self,
        guild: discord.Guild,
        p1: discord.Member,
        p2: discord.Member,
        bet: int,
        map_name: str,
        mode: str,
        eco_cfg: dict,
        comm_pct: int,
    ):
        super().__init__(timeout=3600)
        self.guild = guild
        self.p1 = p1
        self.p2 = p2
        self.bet = bet
        self.map_name = map_name
        self.mode = mode
        self.eco_cfg = eco_cfg
        self.comm_pct = comm_pct
        self.votes: dict[int, int] = {}
        self.finished = False
        self._render()

    def _render(self):
        self.clear_items()
        pot = self.bet * 2
        payout = max(1, pot - (pot * self.comm_pct) // 100) if self.bet > 0 else 0
        pot_line = f"\n• **Банк к выплате (комиссия {self.comm_pct}%):** `{format_currency(payout, self.eco_cfg)}`" if self.bet > 0 else "\n• **Ставка:** Без ставки (дружеская)"

        votes_str = ""
        if self.votes:
            v_lines = [f"<@{uid}> → <@{win_id}>" for uid, win_id in self.votes.items()]
            votes_str = "\n• **Подтверждения:** " + ", ".join(v_lines)

        body = (
            f"🎯 **Матч Valorant 1v1 запущен!**\n\n"
            f"• **Игроки:** {self.p1.mention} vs {self.p2.mention}\n"
            f"• **Карта / Режим:** `{self.map_name}` • `{self.mode}`{pot_line}{votes_str}\n\n"
            "-# После игры оба участника должны выбрать победителя (либо Closemod/админ фиксирует итог в один клик)."
        )
        row = discord.ui.ActionRow()
        b1 = discord.ui.Button(label=f"Победил {self.p1.display_name}"[:80], style=discord.ButtonStyle.success)
        b1.callback = self.win_p1
        b2 = discord.ui.Button(label=f"Победил {self.p2.display_name}"[:80], style=discord.ButtonStyle.success)
        b2.callback = self.win_p2
        b_can = discord.ui.Button(label="Отменить (возврат)", style=discord.ButtonStyle.danger)
        b_can.callback = self.cancel_match
        for b in (b1, b2, b_can):
            row.add_item(b)
        self.add_item(self.build_container("Valoduel • Идёт матч", body, self.p1, row))

    async def _finalize(self, interaction: discord.Interaction, winner: discord.Member, loser: discord.Member, *, by_referee: bool):
        self.finished = True
        await record_valoduel_result(self.guild.id, winner.id, loser.id)
        payout_line = ""
        if self.bet > 0:
            pot = self.bet * 2
            payout = max(1, pot - (pot * self.comm_pct) // 100)
            new_bal = await add_balance(
                self.guild.id,
                winner.id,
                payout,
                tx_type="valoduel_win",
                description=f"Победа в /valoduel над {loser.name} ({self.map_name})",
                counterparty_id=loser.id,
            )
            payout_line = f"\n• **Выигрыш:** `{format_currency(payout, self.eco_cfg)}` (баланс: `{format_currency(new_bal, self.eco_cfg)}`)"

        note = f"\n• **Подтвердил судья:** {interaction.user.mention}" if by_referee else ""
        body = (
            f"🏆 **Победитель:** {winner.mention}\n"
            f"• **Проигравший:** {loser.mention}\n"
            f"• **Карта / Режим:** `{self.map_name}` • `{self.mode}`{payout_line}{note}"
        )
        await interaction.edit_original_response(view=noris_card("Valoduel • Итог матча", body, winner))

        cfg = await get_valorant_config(self.guild.id)
        spawn_background(send_log_card(self.guild, cfg.get("log_channel_id"), "Valoduel • Итог", body, winner), label="valoduel_log")

    async def _vote(self, interaction: discord.Interaction, winner: discord.Member):
        if self.finished:
            return await safe_defer(interaction)
        if not isinstance(interaction.user, discord.Member):
            return
        is_ref = await has_category_access(self.guild, interaction.user, "valorant") or await is_branch_host(interaction.user, "closes")
        is_player = interaction.user.id in (self.p1.id, self.p2.id)
        if not (is_player or is_ref):
            return await send_error_card(interaction, "Нет доступа", "Подтверждать итог могут участники матча или судьи (Closemod).")
        if not await safe_defer(interaction):
            return

        loser = self.p2 if winner.id == self.p1.id else self.p1
        if is_ref and not is_player:
            return await self._finalize(interaction, winner, loser, by_referee=True)

        self.votes[interaction.user.id] = winner.id
        if self.votes.get(self.p1.id) == winner.id and self.votes.get(self.p2.id) == winner.id:
            return await self._finalize(interaction, winner, loser, by_referee=False)

        self._render()
        await interaction.edit_original_response(view=self)

    async def win_p1(self, interaction: discord.Interaction):
        await self._vote(interaction, self.p1)

    async def win_p2(self, interaction: discord.Interaction):
        await self._vote(interaction, self.p2)

    async def cancel_match(self, interaction: discord.Interaction):
        if self.finished:
            return await safe_defer(interaction)
        is_ref = isinstance(interaction.user, discord.Member) and (
            await has_category_access(self.guild, interaction.user, "valorant")
            or await is_branch_host(interaction.user, "closes")
        )
        if not is_ref:
            return await send_error_card(interaction, "Нет доступа", "Отменить активный матч с возвратом ставок может только судья (Closemod / Valorant админ).")
        if not await safe_defer(interaction):
            return
        self.finished = True
        if self.bet > 0:
            for p in (self.p1, self.p2):
                await add_balance(self.guild.id, p.id, self.bet, tx_type="valoduel_refund", description="Отмена /valoduel судьёй")
        await interaction.edit_original_response(
            view=noris_card("Valoduel • Матч отменён", f"Матч между {self.p1.mention} и {self.p2.mention} отменён судьёй {interaction.user.mention}. Ставки возвращены.", interaction.user)
        )


class ValoDuelChallengeView(NorisLayout):
    def __init__(self, guild: discord.Guild, p1: discord.Member, p2: discord.Member, bet: int, map_name: str, mode: str, eco_cfg: dict, comm_pct: int):
        super().__init__(timeout=120)
        self.guild = guild
        self.p1 = p1
        self.p2 = p2
        self.bet = bet
        self.map_name = map_name
        self.mode = mode
        self.eco_cfg = eco_cfg
        self.comm_pct = comm_pct
        self.resolved = False
        self.message: discord.Message | None = None

        bet_txt = f"`{format_currency(bet, eco_cfg)}` (комиссия {comm_pct}%)" if bet > 0 else "`Без ставки`"
        body = (
            f"🎯 {p1.mention} вызывает {p2.mention} на **Valorant-дуэль**!\n\n"
            f"• **Карта:** `{map_name}` • **Режим:** `{mode}`\n"
            f"• **Ставка:** {bet_txt}\n\n"
            "-# Ответить можно в течение 2 минут."
        )
        row = discord.ui.ActionRow()
        b_ok = discord.ui.Button(label="Принять вызов", style=discord.ButtonStyle.success)
        b_ok.callback = self.on_accept
        b_no = discord.ui.Button(label="Отклонить", style=discord.ButtonStyle.danger)
        b_no.callback = self.on_decline
        row.add_item(b_ok)
        row.add_item(b_no)
        self.add_item(self.build_container("Valoduel • Вызов", body, p1, row))

    async def on_accept(self, interaction: discord.Interaction):
        if interaction.user.id != self.p2.id:
            return await send_error_card(interaction, "Нет доступа", "Этот вызов адресован другому игроку.")
        if self.resolved:
            return await safe_defer(interaction)
        if not await safe_defer(interaction):
            return

        if self.bet > 0:
            ok1, _ = await remove_balance(self.guild.id, self.p1.id, self.bet, tx_type="valoduel_bet", description=f"Ставка /valoduel vs {self.p2.name}", counterparty_id=self.p2.id)
            if not ok1:
                self.resolved = True
                return await interaction.edit_original_response(view=noris_card("Дуэль отменена", f"У {self.p1.mention} недостаточно монет.", self.p1))
            ok2, _ = await remove_balance(self.guild.id, self.p2.id, self.bet, tx_type="valoduel_bet", description=f"Ставка /valoduel vs {self.p1.name}", counterparty_id=self.p1.id)
            if not ok2:
                await add_balance(self.guild.id, self.p1.id, self.bet, tx_type="valoduel_refund", description="Возврат ставки /valoduel")
                self.resolved = True
                return await interaction.edit_original_response(view=noris_card("Дуэль отменена", f"У {self.p2.mention} недостаточно монет.", self.p2))

        self.resolved = True
        match_view = ValoDuelMatchView(self.guild, self.p1, self.p2, self.bet, self.map_name, self.mode, self.eco_cfg, self.comm_pct)
        await interaction.edit_original_response(view=match_view)

    async def on_decline(self, interaction: discord.Interaction):
        if interaction.user.id not in (self.p1.id, self.p2.id):
            return await send_error_card(interaction, "Нет доступа", "Вы не участник этого вызова.")
        if self.resolved:
            return await safe_defer(interaction)
        if not await safe_defer(interaction):
            return
        self.resolved = True
        await interaction.edit_original_response(view=noris_card("Valoduel • Отменено", f"{interaction.user.mention} отклонил(а) вызов.", interaction.user))

    async def on_timeout(self):
        if self.resolved or self.message is None:
            return
        self.resolved = True
        try:
            await self.message.edit(view=noris_card("Valoduel • Время вышло", f"{self.p2.mention} не ответил(а) на вызов.", self.p1))
        except (discord.NotFound, discord.HTTPException):
            pass


# ==============================================================================
# Valorant Cog
# ==============================================================================

class ValorantCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="link-message", description="Опубликовать панель привязки Riot ID (Valorant)")
    @app_commands.describe(channel="Канал публикации (пусто = текущий)", text="Дополнительный текст панели")
    @require_category("valorant")
    async def link_message_cmd(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        text: Optional[str] = None,
    ):
        if not interaction.guild:
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        target_ch = channel or interaction.channel
        if not isinstance(target_ch, (discord.TextChannel, discord.Thread)):
            return await send_error_card(interaction, "Ошибка", "Выберите текстовый канал.")

        body = text or (
            "Привяжите свой аккаунт **Valorant (Riot ID)** для участия в клозах, турнирах и дуэлях `/valoduel`.\n"
            "Нажмите кнопку ниже и укажите `Name#TAG` и ваш регион."
        )
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(
            discord.ui.Container(
                discord.ui.TextDisplay(f"### 🎯 Привязка Riot ID • {interaction.guild.name}\n{body}"),
                discord.ui.Separator(),
                discord.ui.ActionRow(ValoLinkButton()),
                accent_color=None,
            )
        )
        try:
            await target_ch.send(view=view)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", f"Не удалось отправить панель в {target_ch.mention}.")
        await interaction.followup.send(
            view=noris_card("Панель привязки опубликована", f"Отправлено в {target_ch.mention}.", interaction.user),
            ephemeral=True,
        )

    @app_commands.command(name="unlink", description="Отвязать Riot ID (свой или другого пользователя для админов)")
    @app_commands.describe(
        user="Пользователь (только для администраторов Valorant)",
        block="Заблокировать повторную привязку (только для админов)",
        reason="Причина блокировки привязки",
    )
    async def unlink_cmd(
        self,
        interaction: discord.Interaction,
        user: Optional[discord.Member] = None,
        block: bool = False,
        reason: Optional[str] = "Нарушение правил привязки",
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return

        is_admin = await has_category_access(interaction.guild, interaction.user, "valorant")
        target = user or interaction.user
        if (target.id != interaction.user.id or block) and not is_admin:
            return await send_error_card(interaction, "Нет доступа", "Отвязывать чужой аккаунт или блокировать привязку могут только администраторы Valorant.")

        ok = await unlink_valorant_account(interaction.guild.id, target.id, block=block, reason=reason or "")
        if not ok:
            return await send_error_card(interaction, "Не привязан", f"У {target.mention} не привязан Riot ID.")

        cfg = await get_valorant_config(interaction.guild.id)
        role = interaction.guild.get_role(int(cfg["link_role_id"])) if cfg.get("link_role_id") else None
        if role and isinstance(target, discord.Member) and role in target.roles and role < interaction.guild.me.top_role:
            try:
                await target.remove_roles(role, reason="Отвязка Riot ID")
            except (discord.Forbidden, discord.HTTPException):
                pass

        extra = f"\n• **Повторная привязка заблокирована:** {clean_inline(reason)}" if block else ""
        await interaction.followup.send(
            view=noris_card("Valorant • Аккаунт отвязан", f"Riot ID пользователя {target.mention} успешно отвязан.{extra}", target),
            ephemeral=True,
        )

    @app_commands.command(name="unblock-link", description="Разблокировать пользователю возможность привязывать Riot ID")
    @app_commands.describe(user="Пользователь сервера")
    @require_category("valorant")
    async def unblock_link_cmd(self, interaction: discord.Interaction, user: discord.Member):
        if not interaction.guild:
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        ok = await unblock_valorant_link(interaction.guild.id, user.id)
        if not ok:
            return await send_error_card(interaction, "Не заблокирован", f"У {user.mention} нет активной блокировки привязки.")
        await interaction.followup.send(
            view=noris_card("Valorant • Привязка разблокирована", f"{user.mention} снова может привязать свой Riot ID.", user),
            ephemeral=True,
        )

    @app_commands.command(name="valocheck-access", description="Настроить доступ к /valocheck и параметры Valorant-модуля")
    @require_category("valorant")
    async def valocheck_access_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = ValocheckAccessView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="valocheck", description="Проверить привязанный Valorant-аккаунт и статистику игрока")
    @app_commands.describe(user="Участник сервера", riot_id="Или прямой Riot ID в формате Name#TAG", region="Регион для прямого поиска (eu/na/ap/kr)")
    async def valocheck_cmd(
        self,
        interaction: discord.Interaction,
        user: Optional[discord.Member] = None,
        riot_id: Optional[str] = None,
        region: str = "eu",
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if not await can_use_valocheck(interaction.user):
            return await send_error_card(interaction, "Нет доступа", "Команда `/valocheck` доступна только пользователям из `/valocheck-access` и Closemod.")

        if riot_id and "#" in riot_id:
            r_name, r_tag = [x.strip() for x in riot_id.split("#", 1)]
            api_res = await fetch_henrik_mmr(r_name, r_tag, region)
            if api_res:
                body = (
                    f"• **Riot ID:** `{r_name}#{r_tag}` (`{region.upper()}`)\n"
                    f"• **Текущий ранг:** `{api_res['rank_tier']}`\n"
                    f"• **ELO:** `{api_res['elo']}`"
                )
            else:
                body = (
                    f"• **Riot ID:** `{r_name}#{r_tag}` (`{region.upper()}`)\n"
                    "• **Статус API:** `HENRIK_API_KEY` не задан или аккаунт не найден в API."
                )
            return await interaction.followup.send(view=noris_card("Valocheck • Прямая проверка", body, interaction.user), ephemeral=True)

        target = user or interaction.user
        link = await get_valorant_link(interaction.guild.id, target.id)
        close_ban = await get_active_activity_ban(interaction.guild.id, "closes", target.id)
        ban_txt = f"🔴 Активен ({clean_inline(close_ban['reason'])})" if close_ban else "🟢 Чист"

        if not link or not link.get("riot_name"):
            bl_note = f"\n• **Блокировка привязки:** 🔴 Да ({clean_inline(link.get('blocked_reason'))})" if (link and link.get("blocked")) else ""
            body = (
                f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                f"• **Riot ID:** `Не привязан`{bl_note}\n"
                f"• **Клоз-бан:** {ban_txt}"
            )
            return await interaction.followup.send(view=noris_card("Valocheck • Профиль игрока", body, target), ephemeral=True)

        # Обновляем ранг через API если ключ задан
        rank_tier = link["rank_tier"]
        elo = int(link["elo"] or 0)
        api_res = await fetch_henrik_mmr(link["riot_name"], link["riot_tag"], link["region"])
        if api_res:
            rank_tier = api_res["rank_tier"]
            elo = api_res["elo"]
            await upsert_valorant_link(
                interaction.guild.id,
                target.id,
                riot_name=link["riot_name"],
                riot_tag=link["riot_tag"],
                region=link["region"],
                rank_tier=rank_tier,
                elo=elo,
            )

        linked_str = f"<t:{int(link['linked_at'])}:D>" if link.get("linked_at") else "—"
        body = (
            f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
            f"• **Riot ID:** `{link['riot_name']}#{link['riot_tag']}` (`{link['region'].upper()}`)\n"
            f"• **Ранг:** `{rank_tier}`" + (f" (`{elo} ELO`)" if elo else "") + "\n"
            f"• **Статистика Valoduel:** Побед `{link['duels_won']}` / Поражений `{link['duels_lost']}`\n"
            f"• **Клоз-бан:** {ban_txt}\n"
            f"• **Привязан:** {linked_str}"
        )
        await interaction.followup.send(view=noris_card("Valocheck • Профиль игрока", body, target), ephemeral=True)

    @app_commands.command(name="valoduel", description="Вызвать игрока на дуэль 1v1 в Valorant (на ставку или без)")
    @app_commands.describe(
        opponent="Соперник",
        map_name="Карта для дуэли",
        mode="Формат дуэли",
        bet="Ставка в серверной валюте (0 = дружеская дуэль)",
    )
    @app_commands.choices(
        map_name=[
            app_commands.Choice(name="Ascent", value="Ascent"),
            app_commands.Choice(name="Bind", value="Bind"),
            app_commands.Choice(name="Haven", value="Haven"),
            app_commands.Choice(name="Split", value="Split"),
            app_commands.Choice(name="Icebox", value="Icebox"),
            app_commands.Choice(name="Lotus", value="Lotus"),
            app_commands.Choice(name="Sunset", value="Sunset"),
            app_commands.Choice(name="Abyss", value="Abyss"),
            app_commands.Choice(name="Skirmish / Любая", value="Любая"),
        ],
        mode=[
            app_commands.Choice(name="Vandal / Phantom (до 13)", value="Vandal/Phantom • FT13"),
            app_commands.Choice(name="Sheriff only (до 7)", value="Sheriff Only • FT7"),
            app_commands.Choice(name="Operator only (до 7)", value="Operator Only • FT7"),
            app_commands.Choice(name="Deathmatch / Свой режим", value="Custom"),
        ],
    )
    async def valoduel_cmd(
        self,
        interaction: discord.Interaction,
        opponent: discord.Member,
        map_name: app_commands.Choice[str],
        mode: app_commands.Choice[str],
        bet: app_commands.Range[int, 0, 10_000_000] = 0,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        if opponent.bot or opponent.id == interaction.user.id:
            return await send_error_card(interaction, "Ошибка", "Выберите реального соперника (не бота и не себя).")

        eco_cfg = await get_economy_config(interaction.guild.id)
        val_cfg = await get_valorant_config(interaction.guild.id)
        comm = int(val_cfg.get("duel_commission") or eco_cfg.get("duel_commission") or 5)

        if bet > 0:
            b1 = await get_balance(interaction.guild.id, interaction.user.id)
            b2 = await get_balance(interaction.guild.id, opponent.id)
            if b1 < bet:
                return await send_error_card(interaction, "Недостаточно средств", f"Ваш баланс: `{format_currency(b1, eco_cfg)}`.")
            if b2 < bet:
                return await send_error_card(interaction, "Недостаточно средств у соперника", f"У {opponent.mention} недостаточно монет для ставки `{format_currency(bet, eco_cfg)}`.")

        view = ValoDuelChallengeView(interaction.guild, interaction.user, opponent, bet, map_name.value, mode.value, eco_cfg, comm)
        msg = await interaction.followup.send(content=opponent.mention, view=view, wait=True)
        view.message = msg


async def setup(bot: commands.Bot):
    await bot.add_cog(ValorantCog(bot))
