import time
import traceback
import discord
from discord import app_commands
from discord.ext import commands, tasks
from core.economy import add_balance, format_currency, get_economy_config
from core.permissions import is_user_quarantined
from core.staff_engine.db import increment_extra_stat
from core.style import (
    NorisLayout,
    clean_inline,
    noris_card,
    safe_defer,
    safe_send_dm,
    send_error_card,
    send_log_card,
    spawn_background,
)
from core.time_utils import format_duration, parse_duration
from bots.creative.db import (
    create_creative_restriction,
    get_active_creative_restriction,
    get_creative_config,
    pop_expired_creative_restrictions,
    remove_creative_restriction,
)
from bots.creative.utils import is_creative_staff


class CreativeBanModal(discord.ui.Modal, title="Ограничить доступ к креативу"):
    reason_in = discord.ui.TextInput(label="Причина ограничения", style=discord.TextStyle.paragraph, max_length=400)
    dur_in = discord.ui.TextInput(label="Срок (1h, 1d, 7d; пусто = навсегда)", default="3d", required=False, max_length=24)

    def __init__(self, panel: "CreativeActionView"):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        target = guild.get_member(self.panel.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")

        secs = None
        if self.dur_in.value.strip():
            ok, secs = parse_duration(self.dur_in.value, allow_permanent=True)
            if not ok:
                return await send_error_card(interaction, "Неверный срок", "Укажите срок вида `2h`, `3d`, `7d` или оставьте пустым.")

        cfg = await get_creative_config(guild.id)
        ban_role = guild.get_role(cfg.get("creative_ban_role_id")) if cfg.get("creative_ban_role_id") else None
        if not ban_role or ban_role >= guild.me.top_role:
            return await send_error_card(interaction, "Не настроено", "Роль креатив-бана не задана или выше роли бота (`/creative-settings`).")

        try:
            if ban_role not in target.roles:
                await target.add_roles(ban_role, reason=f"Creative Ban от {interaction.user}: {self.reason_in.value}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось выдать роль ограничения.")

        expires_at = (int(time.time()) + secs) if secs else None
        await create_creative_restriction(guild.id, target.id, interaction.user.id, self.reason_in.value, expires_at)
        await increment_extra_stat(guild.id, interaction.user.id, "creative", "actions_count", 1, points_bonus=2)

        dur_txt = format_duration(secs)
        self.panel.notice = f"Выдано ограничение Creative ({dur_txt}) пользователю {target.mention}."
        await self.panel.refresh(interaction)

        spawn_background(
            send_log_card(
                guild,
                cfg.get("log_channel_id"),
                "Creative • Выдан креатив-бан",
                f"• **Пользователь:** {target.mention} (`{target.id}`)\n• **Креатив:** {interaction.user.mention}\n• **Срок:** {dur_txt}\n• **Причина:** {clean_inline(self.reason_in.value)}",
                target,
            ),
            label="cr_ban_log",
        )
        spawn_background(
            safe_send_dm(
                target,
                f"{guild.name} • Ограничение Creative",
                f"Вам ограничен доступ к творческим мероприятиям и афишам на `{dur_txt}`.\n• **Причина:** {clean_inline(self.reason_in.value)}",
            ),
            label="cr_ban_dm",
        )


class CreativeRewardModal(discord.ui.Modal, title="Выдать награду за участие"):
    amount_in = discord.ui.TextInput(label="Сумма серверной валюты", placeholder="500", max_length=8)
    reason_in = discord.ui.TextInput(label="За что награда?", placeholder="Победа в творческом конкурсе", max_length=200)

    def __init__(self, panel: "CreativeActionView", max_reward: int):
        super().__init__()
        self.panel = panel
        self.max_reward = max_reward
        self.amount_in.label = f"Сумма валюты (макс. {max_reward})"

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        try:
            amt = int(self.amount_in.value.strip().replace(" ", ""))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Укажите целое число.")
        if amt <= 0 or amt > self.max_reward:
            return await send_error_card(interaction, "Лимит награды", f"Сумма должна быть от `1` до `{self.max_reward}`.")

        guild = interaction.guild
        target = self.panel.target
        eco_cfg = await get_economy_config(guild.id)
        cfg = await get_creative_config(guild.id)

        new_bal = await add_balance(
            guild.id,
            target.id,
            amt,
            tx_type="creative_reward",
            description=f"Награда Creative: {clean_inline(self.reason_in.value)}",
            counterparty_id=interaction.user.id,
        )
        await increment_extra_stat(guild.id, interaction.user.id, "creative", "actions_count", 1, points_bonus=2)

        self.panel.notice = f"Выдано `{format_currency(amt, eco_cfg)}` пользователю {target.mention} (баланс: `{format_currency(new_bal, eco_cfg)}`)."
        await self.panel.refresh(interaction)

        spawn_background(
            send_log_card(
                guild,
                cfg.get("log_channel_id"),
                "Creative • Выдана награда",
                f"• **Получатель:** {target.mention} (`{target.id}`)\n• **Выдал:** {interaction.user.mention}\n• **Сумма:** `{format_currency(amt, eco_cfg)}`\n• **Повод:** {clean_inline(self.reason_in.value)}",
                target,
            ),
            label="cr_reward_log",
        )


class CreativeActionButtonsRow(discord.ui.ActionRow["CreativeActionView"]):
    def __init__(self, has_ban: bool, has_reward_role: bool, reward_role_configured: bool):
        super().__init__()
        b_rew = discord.ui.Button(label="Наградить валютой", style=discord.ButtonStyle.success)
        b_rew.callback = self.on_reward
        self.add_item(b_rew)

        if reward_role_configured:
            b_rl = discord.ui.Button(
                label="Снять призовую роль" if has_reward_role else "Выдать призовую роль",
                style=discord.ButtonStyle.primary,
            )
            b_rl.callback = self.on_toggle_reward_role
            self.add_item(b_rl)

        if has_ban:
            b_unb = discord.ui.Button(label="Снять креатив-бан", style=discord.ButtonStyle.secondary)
            b_unb.callback = self.on_unban
            self.add_item(b_unb)
        else:
            b_ban = discord.ui.Button(label="Выдать креатив-бан", style=discord.ButtonStyle.danger)
            b_ban.callback = self.on_ban
            self.add_item(b_ban)

    async def on_reward(self, interaction: discord.Interaction):
        cfg = await get_creative_config(interaction.guild.id)
        await interaction.response.send_modal(CreativeRewardModal(self.view, int(cfg.get("max_coin_reward") or 2500)))

    async def on_toggle_reward_role(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        target = guild.get_member(self.view.target.id)
        cfg = await get_creative_config(guild.id)
        role = guild.get_role(cfg.get("creative_reward_role_id")) if cfg.get("creative_reward_role_id") else None
        if not target or not role or role >= guild.me.top_role:
            return await send_error_card(interaction, "Ошибка", "Призовая роль не настроена или выше роли бота.")
        try:
            if role in target.roles:
                await target.remove_roles(role, reason=f"Creative Action от {interaction.user}")
                self.view.notice = f"Роль {role.mention} снята с {target.mention}."
            else:
                await target.add_roles(role, reason=f"Creative Action от {interaction.user}")
                self.view.notice = f"Роль {role.mention} выдана {target.mention}."
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось изменить роли участника.")
        await increment_extra_stat(guild.id, interaction.user.id, "creative", "actions_count", 1, points_bonus=1)
        await self.view.refresh(interaction)

    async def on_ban(self, interaction: discord.Interaction):
        await interaction.response.send_modal(CreativeBanModal(self.view))

    async def on_unban(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        target = guild.get_member(self.view.target.id)
        cfg = await get_creative_config(guild.id)
        ban_role = guild.get_role(cfg.get("creative_ban_role_id")) if cfg.get("creative_ban_role_id") else None
        if target and ban_role and ban_role in target.roles and ban_role < guild.me.top_role:
            try:
                await target.remove_roles(ban_role, reason=f"Снятие Creative Ban от {interaction.user}")
            except (discord.Forbidden, discord.HTTPException):
                pass
        await remove_creative_restriction(guild.id, self.view.target.id)
        self.view.notice = f"Креатив-бан снят с {self.view.target.mention}."
        await self.view.refresh(interaction)


class CreativeActionView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, target: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.target = target
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not await is_creative_staff(interaction.user):
            await send_error_card(interaction, "Нет доступа", "Доступ Creative отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        member = self.guild.get_member(self.target.id) or self.target
        cfg = await get_creative_config(self.guild.id)
        restr = await get_active_creative_restriction(self.guild.id, member.id)
        ban_rid = cfg.get("creative_ban_role_id")
        rew_rid = cfg.get("creative_reward_role_id")
        role_ids = {r.id for r in member.roles} if isinstance(member, discord.Member) else set()

        has_ban = bool(restr or (ban_rid and int(ban_rid) in role_ids))
        has_rew = bool(rew_rid and int(rew_rid) in role_ids)

        if restr:
            exp = f"до <t:{int(restr['expires_at'])}:f>" if restr.get("expires_at") else "Навсегда"
            ban_txt = f"🔴 Активен ({exp}) — {clean_inline(restr['reason'])}"
        elif has_ban:
            ban_txt = "🔴 Выдана роль ограничения"
        else:
            ban_txt = "🟢 Нет ограничений"

        prefix = f"> {self.notice}\n\n" if self.notice else ""
        body = (
            f"{prefix}• **Пользователь:** {member.mention} (`{member.name}` • `{member.id}`)\n"
            f"• **Статус Creative:** {ban_txt}\n"
            f"• **Призовая роль:** {'✅ Есть' if has_rew else 'Нет'}\n"
            f"• **Макс. награда за раз:** `{cfg.get('max_coin_reward', 2500)}` монет"
        )
        self.add_item(
            self.build_container(
                "Creative • Действия с участником",
                body,
                member,
                CreativeActionButtonsRow(has_ban=has_ban, has_reward_role=has_rew, reward_role_configured=bool(rew_rid)),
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


class CreativeActionsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._ban_expiry_loop.start()

    def cog_unload(self):
        self._ban_expiry_loop.cancel()

    @tasks.loop(seconds=30)
    async def _ban_expiry_loop(self):
        try:
            expired = await pop_expired_creative_restrictions()
            for r in expired:
                guild = self.bot.get_guild(int(r["guild_id"]))
                if not guild:
                    continue
                cfg = await get_creative_config(guild.id)
                ban_role = guild.get_role(cfg.get("creative_ban_role_id")) if cfg.get("creative_ban_role_id") else None
                member = guild.get_member(int(r["user_id"]))
                if member and ban_role and ban_role in member.roles and ban_role < guild.me.top_role:
                    try:
                        await member.remove_roles(ban_role, reason="Creative: истёк срок ограничения")
                    except (discord.Forbidden, discord.HTTPException):
                        pass
        except Exception:
            traceback.print_exc()

    @_ban_expiry_loop.before_loop
    async def _before_ban_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="creative-action", description="Панель действий Creative с участником (награда, роль, креатив-бан)")
    @app_commands.describe(user="Пользователь сервера")
    async def creative_action_cmd(self, interaction: discord.Interaction, user: discord.Member):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        if not await is_creative_staff(interaction.user):
            return await send_error_card(interaction, "Нет доступа", "Команда доступна только сотрудникам ветки **Creative**.")
        if user.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя применить к боту.")

        view = CreativeActionView(interaction.guild, interaction.user, user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(CreativeActionsCog(bot))
