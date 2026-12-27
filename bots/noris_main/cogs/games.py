import random
from typing import Optional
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
from core.permissions import is_user_quarantined
from core.style import NorisLayout, noris_card, safe_defer, send_error_card


class PvPGameChallengeView(NorisLayout):
    def __init__(
        self,
        guild: discord.Guild,
        challenger: discord.Member,
        opponent: discord.Member,
        bet: int,
        game_type: str,  # 'coinflip' | 'duel'
        cfg: dict,
        chosen_side: str | None = None,
    ):
        super().__init__(timeout=90)
        self.guild = guild
        self.challenger = challenger
        self.opponent = opponent
        self.bet = bet
        self.game_type = game_type
        self.cfg = cfg
        self.chosen_side = chosen_side
        self.resolved = False
        self.message: discord.Message | None = None
        self._render_pending()

    def _render_pending(self):
        self.clear_items()
        title = "Монетка (PvP) • Вызов" if self.game_type == "coinflip" else "Дуэль • Вызов"
        comm_key = "coinflip_commission" if self.game_type == "coinflip" else "duel_commission"
        comm = int(self.cfg.get(comm_key) or 0)
        pot = self.bet * 2
        payout = pot - (pot * comm) // 100
        side_line = f"\n• **Сторона инициатора:** `{'Орёл' if self.chosen_side == 'heads' else 'Решка'}`" if self.chosen_side else ""

        body = (
            f"{self.challenger.mention} вызывает {self.opponent.mention}!\n\n"
            f"• **Ставка:** `{format_currency(self.bet, self.cfg)}`\n"
            f"• **Банк к выплате (комиссия {comm}%):** `{format_currency(payout, self.cfg)}`{side_line}\n\n"
            "-# У соперника есть 90 секунд, чтобы принять или отклонить вызов."
        )
        row = discord.ui.ActionRow()
        btn_accept = discord.ui.Button(label="Принять вызов", style=discord.ButtonStyle.success)
        btn_accept.callback = self.on_accept
        btn_decline = discord.ui.Button(label="Отклонить", style=discord.ButtonStyle.danger)
        btn_decline.callback = self.on_decline
        row.add_item(btn_accept)
        row.add_item(btn_decline)
        self.add_item(self.build_container(title, body, self.challenger, row))

    async def on_accept(self, interaction: discord.Interaction):
        if interaction.user.id != self.opponent.id:
            return await send_error_card(interaction, "Нет доступа", "Этот вызов адресован другому пользователю.")
        if self.resolved:
            return await safe_defer(interaction)
        if not await safe_defer(interaction):
            return

        ok1, _ = await remove_balance(
            self.guild.id,
            self.challenger.id,
            self.bet,
            tx_type=f"{self.game_type}_bet",
            description=f"Ставка в {self.game_type} против {self.opponent.name}",
            counterparty_id=self.opponent.id,
        )
        if not ok1:
            self.resolved = True
            return await interaction.edit_original_response(
                view=noris_card("Игра отменена", f"У {self.challenger.mention} недостаточно средств для ставки.", self.challenger)
            )

        ok2, _ = await remove_balance(
            self.guild.id,
            self.opponent.id,
            self.bet,
            tx_type=f"{self.game_type}_bet",
            description=f"Ставка в {self.game_type} против {self.challenger.name}",
            counterparty_id=self.challenger.id,
        )
        if not ok2:
            await add_balance(
                self.guild.id,
                self.challenger.id,
                self.bet,
                tx_type=f"{self.game_type}_refund",
                description=f"Возврат ставки ({self.game_type})",
            )
            self.resolved = True
            return await interaction.edit_original_response(
                view=noris_card("Игра отменена", f"У {self.opponent.mention} недостаточно средств для ставки.", self.opponent)
            )

        self.resolved = True
        comm_key = "coinflip_commission" if self.game_type == "coinflip" else "duel_commission"
        comm = int(self.cfg.get(comm_key) or 0)
        pot = self.bet * 2
        fee = (pot * comm) // 100
        payout = max(1, pot - fee)

        if self.game_type == "coinflip":
            result_side = random.choice(["heads", "tails"])
            winner = self.challenger if result_side == self.chosen_side else self.opponent
            loser = self.opponent if winner.id == self.challenger.id else self.challenger
            side_ru = "Орёл 🦅" if result_side == "heads" else "Решка 🪙"
            flavor = f"Выпал результат: **{side_ru}**"
            title = "Монетка (PvP) • Итог"
        else:
            c_roll = random.randint(1, 100)
            o_roll = random.randint(1, 100)
            while c_roll == o_roll:
                o_roll = random.randint(1, 100)
            winner = self.challenger if c_roll > o_roll else self.opponent
            loser = self.opponent if winner.id == self.challenger.id else self.challenger
            flavor = (
                f"• {self.challenger.mention}: выстрел на `{c_roll}`\n"
                f"• {self.opponent.mention}: выстрел на `{o_roll}`"
            )
            title = "Дуэль • Итог"

        new_bal = await add_balance(
            self.guild.id,
            winner.id,
            payout,
            tx_type=f"{self.game_type}_win",
            description=f"Победа в {self.game_type} над {loser.name}",
            counterparty_id=loser.id,
        )

        body = (
            f"{flavor}\n\n"
            f"🏆 **Победитель:** {winner.mention}\n"
            f"• **Выигрыш:** `{format_currency(payout, self.cfg)}` (комиссия `{format_currency(fee, self.cfg)}`)\n"
            f"• **Баланс победителя:** `{format_currency(new_bal, self.cfg)}`"
        )
        await interaction.edit_original_response(view=noris_card(title, body, winner))

    async def on_decline(self, interaction: discord.Interaction):
        if interaction.user.id not in (self.opponent.id, self.challenger.id):
            return await send_error_card(interaction, "Нет доступа", "Вы не участвуете в этой игре.")
        if self.resolved:
            return await safe_defer(interaction)
        if not await safe_defer(interaction):
            return
        self.resolved = True
        who = "отменил вызов" if interaction.user.id == self.challenger.id else "отклонил вызов"
        await interaction.edit_original_response(
            view=noris_card("Вызов отклонён", f"{interaction.user.mention} {who}.", interaction.user)
        )

    async def on_timeout(self):
        if self.resolved or self.message is None:
            return
        self.resolved = True
        try:
            await self.message.edit(
                view=noris_card("Время вышло", f"{self.opponent.mention} не ответил на вызов в течение 90 секунд.", self.challenger)
            )
        except (discord.NotFound, discord.HTTPException):
            pass


class GamesCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="coinflip", description="Подбросить монетку на ставку (против бота или участника)")
    @app_commands.describe(
        bet="Сумма ставки",
        side="Сторона монеты",
        opponent="Соперник (если не указан — игра против сервера)",
    )
    @app_commands.choices(
        side=[
            app_commands.Choice(name="Орёл", value="heads"),
            app_commands.Choice(name="Решка", value="tails"),
        ]
    )
    async def coinflip_cmd(
        self,
        interaction: discord.Interaction,
        bet: app_commands.Range[int, 10, 10_000_000],
        side: app_commands.Choice[str],
        opponent: Optional[discord.Member] = None,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")

        cfg = await get_economy_config(interaction.guild.id)
        bal = await get_balance(interaction.guild.id, interaction.user.id)
        if bal < bet:
            return await send_error_card(
                interaction,
                "Недостаточно средств",
                f"Ваш баланс: `{format_currency(bal, cfg)}`, требуется `{format_currency(bet, cfg)}`.",
            )

        if opponent is not None:
            if opponent.bot or opponent.id == interaction.user.id:
                return await send_error_card(interaction, "Ошибка", "Выберите другого участника сервера (не бота и не себя).")
            opp_bal = await get_balance(interaction.guild.id, opponent.id)
            if opp_bal < bet:
                return await send_error_card(interaction, "Недостаточно средств у соперника", f"У {opponent.mention} не хватает монет для этой ставки.")
            view = PvPGameChallengeView(interaction.guild, interaction.user, opponent, bet, "coinflip", cfg, chosen_side=side.value)
            msg = await interaction.followup.send(content=opponent.mention, view=view, wait=True)
            view.message = msg
            return

        # Solo vs House
        ok, _ = await remove_balance(
            interaction.guild.id,
            interaction.user.id,
            bet,
            tx_type="coinflip_bet",
            description=f"Ставка в /coinflip ({side.name})",
        )
        if not ok:
            return await send_error_card(interaction, "Недостаточно средств", "Не удалось списать ставку.")

        result = random.choice(["heads", "tails"])
        result_ru = "Орёл 🦅" if result == "heads" else "Решка 🪙"
        comm = int(cfg.get("coinflip_commission") or 0)

        if result == side.value:
            gross = bet * 2
            fee = (gross * comm) // 100
            payout = max(bet, gross - fee)
            new_bal = await add_balance(
                interaction.guild.id,
                interaction.user.id,
                payout,
                tx_type="coinflip_win",
                description="Победа в /coinflip",
            )
            body = (
                f"Выпал результат: **{result_ru}** — вы угадали!\n\n"
                f"• **Выплата:** `{format_currency(payout, cfg)}` (комиссия {comm}%)\n"
                f"• **Новый баланс:** `{format_currency(new_bal, cfg)}`"
            )
            await interaction.followup.send(view=noris_card("Монетка • Победа!", body, interaction.user))
        else:
            new_bal = await get_balance(interaction.guild.id, interaction.user.id)
            body = (
                f"Выпал результат: **{result_ru}** — в этот раз не повезло.\n\n"
                f"• **Проигрыш:** `-{format_currency(bet, cfg)}`\n"
                f"• **Новый баланс:** `{format_currency(new_bal, cfg)}`"
            )
            await interaction.followup.send(view=noris_card("Монетка • Проигрыш", body, interaction.user))

    @app_commands.command(name="duel", description="Вызвать участника на дуэль на валюту")
    @app_commands.describe(opponent="Соперник по дуэли", bet="Сумма ставки")
    async def duel_cmd(
        self,
        interaction: discord.Interaction,
        opponent: discord.Member,
        bet: app_commands.Range[int, 10, 10_000_000],
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        if opponent.bot or opponent.id == interaction.user.id:
            return await send_error_card(interaction, "Ошибка", "Выберите реального соперника (не бота и не себя).")

        cfg = await get_economy_config(interaction.guild.id)
        bal = await get_balance(interaction.guild.id, interaction.user.id)
        if bal < bet:
            return await send_error_card(interaction, "Недостаточно средств", f"Ваш баланс: `{format_currency(bal, cfg)}`.")
        opp_bal = await get_balance(interaction.guild.id, opponent.id)
        if opp_bal < bet:
            return await send_error_card(interaction, "Недостаточно средств у соперника", f"У {opponent.mention} недостаточно монет для ставки `{format_currency(bet, cfg)}`.")

        view = PvPGameChallengeView(interaction.guild, interaction.user, opponent, bet, "duel", cfg)
        msg = await interaction.followup.send(content=opponent.mention, view=view, wait=True)
        view.message = msg


async def setup(bot: commands.Bot):
    await bot.add_cog(GamesCog(bot))
