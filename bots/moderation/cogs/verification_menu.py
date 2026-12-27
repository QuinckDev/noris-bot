import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import is_user_quarantined
from core.staff_engine.db import increment_extra_stat
from core.style import NorisLayout, noris_card, safe_defer, safe_send_dm, send_error_card, spawn_background
from bots.moderation.constants import PUNISHMENT_DENIAL
from bots.moderation.db import (
    create_punishment,
    deactivate_punishment_by_type,
    get_mod_config,
)
from bots.moderation.logger import send_mod_log
from bots.moderation.utils import (
    check_target_hierarchy,
    detect_device,
    is_moderator_staff,
    is_support_staff,
)


async def perform_verify_gender(
    guild: discord.Guild,
    actor: discord.Member,
    target: discord.Member,
    gender: str,
) -> tuple[bool, str]:
    cfg = await get_mod_config(guild.id)
    role_key = "male_role_id" if gender == "male" else "female_role_id"
    opp_key = "female_role_id" if gender == "male" else "male_role_id"
    gender_title = "Парень" if gender == "male" else "Девушка"

    target_role_id = cfg.get(role_key)
    target_role = guild.get_role(target_role_id) if target_role_id else None
    if not target_role:
        return False, f"Роль **{gender_title}** не задана в `/verification-settings`."
    if target_role >= guild.me.top_role:
        return False, f"Роль {target_role.mention} выше роли бота."

    to_remove = []
    for k in ("unverify_role_id", "denial_role_id", opp_key):
        rid = cfg.get(k)
        r = guild.get_role(rid) if rid else None
        if r and r in target.roles and r < guild.me.top_role:
            to_remove.append(r)

    try:
        if to_remove:
            await target.remove_roles(*to_remove, reason=f"Верификация ({gender_title}) от {actor}")
        if target_role not in target.roles:
            await target.add_roles(target_role, reason=f"Верификация ({gender_title}) от {actor}")
    except (discord.Forbidden, discord.HTTPException):
        return False, "Не удалось обновить роли верификации. Проверьте права бота."

    await deactivate_punishment_by_type(guild.id, target.id, PUNISHMENT_DENIAL)
    await increment_extra_stat(guild.id, actor.id, "support", "verifications_count", 1, points_bonus=2)

    spawn_background(
        send_mod_log(
            guild=guild,
            thread_id=cfg.get("log_verify_thread_id"),
            card_title="Верификация пройдена",
            body=(
                f"• **Пользователь:** {target.mention} (`{target.id}`)\n"
                f"• **Выданный гендер:** {target_role.mention} ({gender_title})\n"
                f"• **Саппорт:** {actor.mention} (`{actor.id}`)"
            ),
            target_user=target,
        ),
        label="verify_log",
    )
    return True, f"Вы успешно выдали верификацию: **{gender_title}** ({target_role.mention})\n• **Пользователь:** {target.mention} (`{target.id}`)"


async def perform_switch_gender(
    guild: discord.Guild,
    actor: discord.Member,
    target: discord.Member,
) -> tuple[bool, str]:
    cfg = await get_mod_config(guild.id)
    male_role = guild.get_role(cfg.get("male_role_id")) if cfg.get("male_role_id") else None
    female_role = guild.get_role(cfg.get("female_role_id")) if cfg.get("female_role_id") else None
    if not male_role or not female_role:
        return False, "Роли **Парень** и **Девушка** должны быть заданы в `/verification-settings`."

    if male_role in target.roles:
        new_role, old_role, new_label = female_role, male_role, "Девушка"
    elif female_role in target.roles:
        new_role, old_role, new_label = male_role, female_role, "Парень"
    else:
        return False, "У пользователя нет гендерной роли. Сначала проведите верификацию."

    if new_role >= guild.me.top_role or old_role >= guild.me.top_role:
        return False, "Гендерные роли выше роли бота."

    try:
        await target.remove_roles(old_role, reason=f"Смена гендера от {actor}")
        await target.add_roles(new_role, reason=f"Смена гендера от {actor}")
    except (discord.Forbidden, discord.HTTPException):
        return False, "Не удалось сменить гендерные роли."

    spawn_background(
        send_mod_log(
            guild=guild,
            thread_id=cfg.get("log_gender_thread_id") or cfg.get("log_verify_thread_id"),
            card_title="Верификация • Смена гендера",
            body=f"• **Пользователь:** {target.mention} (`{target.id}`)\n• **Новый гендер:** {new_role.mention} ({new_label})\n• **Сотрудник:** {actor.mention}",
            target_user=target,
        ),
        label="switch_gender_log",
    )
    return True, f"Гендер пользователя {target.mention} изменён на **{new_label}** ({new_role.mention})."


async def perform_remove_denial(
    guild: discord.Guild,
    actor: discord.Member,
    target: discord.Member,
    reason: str = "Снятие недопуска",
) -> tuple[bool, str]:
    cfg = await get_mod_config(guild.id)
    denial_role = guild.get_role(cfg.get("denial_role_id")) if cfg.get("denial_role_id") else None
    unv_role = guild.get_role(cfg.get("unverify_role_id")) if cfg.get("unverify_role_id") else None

    if denial_role and denial_role in target.roles and denial_role < guild.me.top_role:
        try:
            await target.remove_roles(denial_role, reason=f"Снятие недопуска от {actor}: {reason}")
        except (discord.Forbidden, discord.HTTPException):
            return False, "Не удалось снять роль недопуска."

    await deactivate_punishment_by_type(guild.id, target.id, PUNISHMENT_DENIAL)
    male_id = cfg.get("male_role_id")
    female_id = cfg.get("female_role_id")
    r_ids = {r.id for r in target.roles}
    has_gender = (male_id and male_id in r_ids) or (female_id and female_id in r_ids)
    if not has_gender and unv_role and unv_role not in target.roles and unv_role < guild.me.top_role:
        try:
            await target.add_roles(unv_role, reason="Снятие недопуска: возврат Unverify")
        except (discord.Forbidden, discord.HTTPException):
            pass

    spawn_background(
        send_mod_log(
            guild=guild,
            thread_id=cfg.get("log_denial_thread_id"),
            card_title="Верификация • Недопуск снят",
            body=f"• **Пользователь:** {target.mention} (`{target.id}`)\n• **Снял:** {actor.mention}\n• **Причина:** {reason}",
            target_user=target,
        ),
        label="remove_denial_log",
    )
    spawn_background(
        safe_send_dm(target, f"{guild.name} • Недопуск снят", f"С вас снят недопуск на верификации.\n• **Снял:** {actor.mention}"),
        label="remove_denial_dm",
    )
    return True, f"С пользователя {target.mention} снят **Недопуск**."


class DenialModal(discord.ui.Modal, title="Выдать недопуск на верификации"):
    reason_input = discord.ui.TextInput(
        label="Причина недопуска",
        style=discord.TextStyle.paragraph,
        placeholder="Укажите причину недопуска...",
        max_length=500,
    )

    def __init__(self, target: discord.Member, panel: "VerificationMenuView | None" = None):
        super().__init__()
        self.target = target
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        guild = interaction.guild
        target = guild.get_member(self.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")
        err = await check_target_hierarchy(interaction.user, target)
        if err:
            return await send_error_card(interaction, "Ошибка иерархии", err)

        reason = self.reason_input.value.strip()
        cfg = await get_mod_config(guild.id)
        denial_role = guild.get_role(cfg.get("denial_role_id")) if cfg.get("denial_role_id") else None
        if not denial_role or denial_role >= guild.me.top_role:
            return await send_error_card(interaction, "Не настроено", "Роль **Недопуск** не задана или выше роли бота (`/verification-settings`).")

        to_remove = []
        for k in ("unverify_role_id", "male_role_id", "female_role_id"):
            r = guild.get_role(cfg.get(k)) if cfg.get(k) else None
            if r and r in target.roles and r < guild.me.top_role:
                to_remove.append(r)

        try:
            if to_remove:
                await target.remove_roles(*to_remove, reason=f"Недопуск от {interaction.user}")
            if denial_role not in target.roles:
                await target.add_roles(denial_role, reason=f"Недопуск от {interaction.user}")
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось обновить роли пользователя.")

        await create_punishment(guild.id, target.id, interaction.user.id, PUNISHMENT_DENIAL, reason, None)
        await increment_extra_stat(guild.id, interaction.user.id, "support", "denials_count", 1, points_bonus=1)

        msg = f"Пользователю {target.mention} выдан **Недопуск**.\n• **Причина:** {reason}"
        if self.panel:
            await self.panel.show_confirmation(interaction, msg)
        else:
            await interaction.followup.send(view=noris_card("Верификация • Недопуск выдан", msg, target), ephemeral=True)

        spawn_background(
            send_mod_log(
                guild,
                cfg.get("log_denial_thread_id"),
                "Верификация • Выдан недопуск",
                f"• **Пользователь:** {target.mention} (`{target.id}`)\n• **Саппорт:** {interaction.user.mention}\n• **Причина:** {reason}",
                target,
            ),
            label="denial_log",
        )
        spawn_background(
            safe_send_dm(target, f"{guild.name} • Недопуск", f"Вам выдан **недопуск** на верификации.\n• **Причина:** {reason}"),
            label="denial_dm",
        )


class BackToVerifyMenuRow(discord.ui.ActionRow["VerificationMenuView"]):
    @discord.ui.button(label="Назад", style=discord.ButtonStyle.secondary)
    async def on_back(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.confirmation_body = None
        await self.view.refresh(interaction)


class VerifyButtonsRow(discord.ui.ActionRow["VerificationMenuView"]):
    def __init__(self, has_denial: bool, is_verified: bool):
        super().__init__()
        b_m = discord.ui.Button(label="Парень", style=discord.ButtonStyle.primary)
        b_m.callback = self.on_male
        b_f = discord.ui.Button(label="Девушка", style=discord.ButtonStyle.primary)
        b_f.callback = self.on_female
        b_sw = discord.ui.Button(label="Сменить гендер", style=discord.ButtonStyle.secondary, disabled=(not is_verified))
        b_sw.callback = self.on_switch
        self.add_item(b_m)
        self.add_item(b_f)
        self.add_item(b_sw)

        if has_denial:
            b_und = discord.ui.Button(label="Снять недопуск", style=discord.ButtonStyle.success)
            b_und.callback = self.on_undenial
            self.add_item(b_und)
        else:
            b_den = discord.ui.Button(label="Выдать недопуск", style=discord.ButtonStyle.danger)
            b_den.callback = self.on_denial
            self.add_item(b_den)

    async def on_male(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        target = interaction.guild.get_member(self.view.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")
        ok, msg = await perform_verify_gender(interaction.guild, interaction.user, target, "male")
        if not ok:
            return await send_error_card(interaction, "Ошибка", msg)
        await self.view.show_confirmation(interaction, msg)

    async def on_female(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        target = interaction.guild.get_member(self.view.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")
        ok, msg = await perform_verify_gender(interaction.guild, interaction.user, target, "female")
        if not ok:
            return await send_error_card(interaction, "Ошибка", msg)
        await self.view.show_confirmation(interaction, msg)

    async def on_switch(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        target = interaction.guild.get_member(self.view.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")
        ok, msg = await perform_switch_gender(interaction.guild, interaction.user, target)
        if not ok:
            return await send_error_card(interaction, "Ошибка", msg)
        await self.view.show_confirmation(interaction, msg)

    async def on_denial(self, interaction: discord.Interaction):
        target = interaction.guild.get_member(self.view.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")
        await interaction.response.send_modal(DenialModal(target, panel=self.view))

    async def on_undenial(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        target = interaction.guild.get_member(self.view.target.id)
        if not target:
            return await send_error_card(interaction, "Ошибка", "Пользователь покинул сервер.")
        ok, msg = await perform_remove_denial(interaction.guild, interaction.user, target)
        if not ok:
            return await send_error_card(interaction, "Ошибка", msg)
        await self.view.show_confirmation(interaction, msg)


class VerificationMenuView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, target: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.target = target
        self.confirmation_body: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        cfg = await get_mod_config(interaction.guild.id)
        if not (await is_support_staff(interaction.user, cfg) or await is_moderator_staff(interaction.user, cfg)):
            await send_error_card(interaction, "Доступ закрыт", "Нет прав верификации.")
            return False
        return True

    async def build(self):
        self.clear_items()
        member = self.guild.get_member(self.target.id) or self.target
        if self.confirmation_body is not None:
            self.add_item(self.build_container("Верификация • Готово", self.confirmation_body, member, BackToVerifyMenuRow()))
            return

        cfg = await get_mod_config(self.guild.id)
        role_ids = {r.id for r in member.roles} if isinstance(member, discord.Member) else set()
        male_id = cfg.get("male_role_id")
        female_id = cfg.get("female_role_id")
        denial_id = cfg.get("denial_role_id")

        is_male = bool(male_id and male_id in role_ids)
        is_female = bool(female_id and female_id in role_ids)
        has_denial = bool(denial_id and denial_id in role_ids)

        if has_denial:
            status_txt = "🔴 Недопуск"
        elif is_male:
            status_txt = "🔵 Верифицирован (Парень)"
        elif is_female:
            status_txt = "🩷 Верифицирована (Девушка)"
        else:
            status_txt = "⚪ Не верифицирован (Unverify)"

        created_ts = int(member.created_at.timestamp())
        joined_ts = int(member.joined_at.timestamp()) if isinstance(member, discord.Member) and member.joined_at else None

        body = (
            f"• **Пользователь:** {member.mention} (`{member.name}` • `{member.id}`)\n"
            f"• **Статус:** {status_txt}\n"
            f"• **Аккаунт создан:** <t:{created_ts}:f>\n"
            f"• **Зашёл на сервер:** {f'<t:{joined_ts}:f>' if joined_ts else 'Неизвестно'}\n"
            f"• **Устройство:** {detect_device(member) if isinstance(member, discord.Member) else '—'}"
        )
        self.add_item(
            self.build_container(
                "Верификация • Панель саппорта",
                body,
                member,
                VerifyButtonsRow(has_denial=has_denial, is_verified=(is_male or is_female)),
            )
        )

    async def show_confirmation(self, interaction: discord.Interaction, body: str):
        self.confirmation_body = body
        await self.refresh(interaction)

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class VerificationMenuCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._ctx_menus = [
            app_commands.ContextMenu(name="Верифицировать", callback=self.ctx_verify),
            app_commands.ContextMenu(name="Выдать недопуск", callback=self.ctx_denial),
            app_commands.ContextMenu(name="Сменить гендер", callback=self.ctx_switch_gender),
            app_commands.ContextMenu(name="Снять недопуск", callback=self.ctx_remove_denial),
        ]
        for m in self._ctx_menus:
            self.bot.tree.add_command(m)

    def cog_unload(self):
        for m in self._ctx_menus:
            self.bot.tree.remove_command(m.name, type=m.type)

    async def _check_staff(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
            return False
        cfg = await get_mod_config(interaction.guild.id)
        if not (await is_support_staff(interaction.user, cfg) or await is_moderator_staff(interaction.user, cfg)):
            await send_error_card(interaction, "Доступ закрыт", "Действие доступно только стаффу веток **Support** и **Moderation**.")
            return False
        return True

    @app_commands.command(name="verification-menu", description="Панель верификации пользователя (Парень / Девушка / Недопуск)")
    @app_commands.describe(user="Пользователь сервера")
    async def verification_menu_cmd(self, interaction: discord.Interaction, user: discord.Member):
        if not await safe_defer(interaction, ephemeral=True):
            return
        if not await self._check_staff(interaction):
            return
        if user.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя верифицировать бота.")
        view = VerificationMenuView(interaction.guild, interaction.user, user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    async def ctx_verify(self, interaction: discord.Interaction, member: discord.Member):
        if not await safe_defer(interaction, ephemeral=True):
            return
        if not await self._check_staff(interaction):
            return
        if member.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя верифицировать бота.")
        view = VerificationMenuView(interaction.guild, interaction.user, member)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    async def ctx_denial(self, interaction: discord.Interaction, member: discord.Member):
        if not await self._check_staff(interaction):
            return
        if member.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя выдать недопуск боту.")
        await interaction.response.send_modal(DenialModal(member))

    async def ctx_switch_gender(self, interaction: discord.Interaction, member: discord.Member):
        if not await safe_defer(interaction, ephemeral=True):
            return
        if not await self._check_staff(interaction):
            return
        if member.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя сменить гендер боту.")
        ok, msg = await perform_switch_gender(interaction.guild, interaction.user, member)
        if not ok:
            return await send_error_card(interaction, "Ошибка", msg)
        await interaction.followup.send(view=noris_card("Верификация • Смена гендера", msg, member), ephemeral=True)

    async def ctx_remove_denial(self, interaction: discord.Interaction, member: discord.Member):
        if not await safe_defer(interaction, ephemeral=True):
            return
        if not await self._check_staff(interaction):
            return
        if member.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя применить к боту.")
        ok, msg = await perform_remove_denial(interaction.guild, interaction.user, member)
        if not ok:
            return await send_error_card(interaction, "Ошибка", msg)
        await interaction.followup.send(view=noris_card("Верификация • Недопуск снят", msg, member), ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(VerificationMenuCog(bot))
