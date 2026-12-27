import time
import traceback
from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands, tasks
from core.permissions import has_category_access, is_user_quarantined
from core.style import (
    noris_card,
    resolve_sendable_channel,
    safe_defer,
    safe_send_dm,
    send_error_card,
    send_log_card,
)
from core.time_utils import format_duration, parse_duration
from core.staff_engine.db import (
    create_leave_request,
    ensure_staff_member,
    get_active_or_pending_leave,
    get_branch_config,
    get_leave_by_id,
    get_staff_member,
    increment_staff_field,
    init_staff_db,
    list_branch_tasks,
    pop_expired_blacklist,
    pop_expired_leaves,
    set_leave_message,
    update_staff_member,
)
from core.staff_engine.spec import BRANCH_SPECS, BranchSpec
from core.staff_engine.views import (
    CreateTaskModal,
    StaffBlacklistView,
    StaffManagePanelView,
    StaffSettingsView,
    StaffShopView,
    StaffTableView,
    build_leave_report_view,
    build_staff_profile_image_payload,
    build_staff_profile_view,
    can_manage_branch,
    member_has_branch_role,
)

MIN_VACATION_SECONDS = 86400        # 1 день
MAX_VACATION_SECONDS = 60 * 86400   # 60 дней
MIN_TIMEOFF_SECONDS = 3600          # 1 час
MAX_TIMEOFF_SECONDS = 3 * 86400     # 3 дня


class StaffBackgroundWatcherCog(commands.Cog):
    """Единый фоновый наблюдатель для всех веток стаффа, зарегистрированных на этом боте."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.branches: set[str] = set()
        self._voice_sessions: dict[tuple[int, int], float] = {}
        self._expiry_loop.start()
        self._voice_flush_loop.start()

    def register_branch_key(self, branch_key: str):
        self.branches.add(branch_key)

    def cog_unload(self):
        self._expiry_loop.cancel()
        self._voice_flush_loop.cancel()

    @staticmethod
    def _is_trackable_voice(member: discord.Member, voice_state: discord.VoiceState | None) -> bool:
        if member.bot or voice_state is None or voice_state.channel is None:
            return False
        if member.guild.afk_channel and voice_state.channel.id == member.guild.afk_channel.id:
            return False
        return True

    async def _flush_member_voice(self, guild: discord.Guild, member: discord.Member, seconds: int):
        if seconds <= 0 or member.bot or not self.branches:
            return
        for branch_key in list(self.branches):
            cfg = await get_branch_config(guild.id, branch_key)
            if member_has_branch_role(member, cfg):
                await increment_staff_field(guild.id, member.id, branch_key, "voice_seconds", seconds)

    async def flush_single_member(self, guild: discord.Guild, member: discord.Member):
        key = (guild.id, member.id)
        started = self._voice_sessions.get(key)
        if started is None:
            return
        now = time.time()
        elapsed = int(now - started)
        if elapsed >= 5:
            self._voice_sessions[key] = now
            await self._flush_member_voice(guild, member, elapsed)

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
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        if member.bot:
            return
        key = (member.guild.id, member.id)
        now = time.time()
        was_in = self._is_trackable_voice(member, before)
        is_in = self._is_trackable_voice(member, after)

        if was_in and not is_in:
            started = self._voice_sessions.pop(key, None)
            if started is not None:
                elapsed = int(now - started)
                if elapsed > 0:
                    await self._flush_member_voice(member.guild, member, elapsed)
        elif not was_in and is_in:
            self._voice_sessions[key] = now
        elif was_in and is_in and key not in self._voice_sessions:
            self._voice_sessions[key] = now

    @tasks.loop(seconds=60)
    async def _voice_flush_loop(self):
        try:
            now = time.time()
            for key in list(self._voice_sessions.keys()):
                guild_id, user_id = key
                guild = self.bot.get_guild(guild_id)
                member = guild.get_member(user_id) if guild else None
                if not guild or not member or not self._is_trackable_voice(member, member.voice):
                    started = self._voice_sessions.pop(key, None)
                    if guild and member and started is not None:
                        elapsed = int(now - started)
                        if elapsed > 0:
                            await self._flush_member_voice(guild, member, elapsed)
                    continue
                started = self._voice_sessions.get(key)
                if started is None:
                    continue
                elapsed = int(now - started)
                if elapsed >= 60:
                    self._voice_sessions[key] = now
                    await self._flush_member_voice(guild, member, elapsed)
        except Exception:
            print("[StaffEngine voice_flush_loop error]")
            traceback.print_exc()

    @_voice_flush_loop.before_loop
    async def _before_voice_flush(self):
        await self.bot.wait_until_ready()

    @tasks.loop(seconds=60)
    async def _expiry_loop(self):
        if not self.branches:
            return
        try:
            branch_list = list(self.branches)

            # 1. Истёкшие отпуска и отгулы
            expired_leaves = await pop_expired_leaves(branch_list)
            for lv in expired_leaves:
                try:
                    guild = self.bot.get_guild(int(lv["guild_id"]))
                    spec = BRANCH_SPECS.get(lv["branch"])
                    if not guild or not spec:
                        continue
                    uid = int(lv["user_id"])
                    cfg = await get_branch_config(guild.id, spec.key)
                    member = guild.get_member(uid)
                    has_role = bool(member and member_has_branch_role(member, cfg))
                    new_status = "Активен" if has_role else "Неактивен"
                    await update_staff_member(guild.id, uid, spec.key, status=new_status)

                    if member and cfg.get("vacation_role_id"):
                        v_role = guild.get_role(cfg["vacation_role_id"])
                        if v_role and v_role in member.roles and v_role < guild.me.top_role:
                            try:
                                await member.remove_roles(v_role, reason=f"Окончание отпуска ({spec.title})")
                            except (discord.Forbidden, discord.HTTPException):
                                pass

                    kind = "Отгул" if lv.get("req_type") == "timeoff" else "Отпуск"
                    log_col = "log_timeoff_channel_id" if lv.get("req_type") == "timeoff" else "log_vacation_channel_id"
                    user_obj = member or self.bot.get_user(uid)
                    mention = member.mention if member else f"<@{uid}>"
                    await send_log_card(
                        guild,
                        cfg.get(log_col) or cfg.get("log_manage_channel_id"),
                        f"{spec.branch_ru} • {kind} завершён (#{lv['id']})",
                        f"• **Сотрудник:** {mention} (`{uid}`)\n• **Новый статус:** `{new_status}`",
                        user_obj,
                    )
                    await safe_send_dm(
                        user_obj,
                        f"{guild.name} • {kind} завершён ({spec.title})",
                        f"Срок вашего документа ({kind.lower()}) по ветке **{spec.title}** истёк.\n• **Текущий статус:** `{new_status}`",
                    )
                except Exception:
                    traceback.print_exc()

            # 2. Истёкший ЧС ветки
            expired_bl = await pop_expired_blacklist(branch_list)
            for bl in expired_bl:
                try:
                    guild = self.bot.get_guild(int(bl["guild_id"]))
                    spec = BRANCH_SPECS.get(bl["branch"])
                    if not guild or not spec:
                        continue
                    uid = int(bl["user_id"])
                    cfg = await get_branch_config(guild.id, spec.key)
                    member = guild.get_member(uid)
                    if member and cfg.get("blacklist_role_id"):
                        bl_role = guild.get_role(cfg["blacklist_role_id"])
                        if bl_role and bl_role in member.roles and bl_role < guild.me.top_role:
                            try:
                                await member.remove_roles(bl_role, reason=f"Истёк срок ЧС ({spec.title})")
                            except (discord.Forbidden, discord.HTTPException):
                                pass
                    await send_log_card(
                        guild,
                        cfg.get("log_blacklist_channel_id") or cfg.get("log_manage_channel_id"),
                        f"{spec.branch_ru} • Истёк срок ЧС",
                        f"• **Пользователь:** <@{uid}> (`{uid}`)\n• **Снято:** Автоматически по истечении срока",
                        member,
                    )
                except Exception:
                    traceback.print_exc()
        except Exception:
            print("[StaffEngine expiry_loop error]")
            traceback.print_exc()

    @_expiry_loop.before_loop
    async def _before_expiry(self):
        await self.bot.wait_until_ready()


async def _handle_leave_cmd(
    interaction: discord.Interaction,
    spec: BranchSpec,
    req_type: str,
    duration: str,
    reason: str,
):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return
    if not await safe_defer(interaction, ephemeral=True):
        return

    guild = interaction.guild
    member = interaction.user
    if await is_user_quarantined(guild.id, member.id):
        return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")

    cfg = await get_branch_config(guild.id, spec.key)
    if not member_has_branch_role(member, cfg):
        return await send_error_card(
            interaction,
            "Нет доступа",
            f"Команда доступна только действующим сотрудникам с ролью **{spec.title}**.",
        )

    cleaned_reason = reason.strip()
    if not cleaned_reason or len(cleaned_reason) > 500:
        return await send_error_card(interaction, "Ошибка причины", "Укажите причину длиной от 1 до 500 символов.")

    is_timeoff = req_type == "timeoff"
    min_s = MIN_TIMEOFF_SECONDS if is_timeoff else MIN_VACATION_SECONDS
    max_s = MAX_TIMEOFF_SECONDS if is_timeoff else MAX_VACATION_SECONDS

    ok, seconds = parse_duration(duration, allow_permanent=False)
    if not ok or not seconds:
        ex = "`6h`, `1d`, `2d`" if is_timeoff else "`3d`, `7d`, `14d`"
        return await send_error_card(interaction, "Неверный формат срока", f"Укажите срок в формате {ex}.")
    if seconds < min_s or seconds > max_s:
        return await send_error_card(
            interaction,
            "Недопустимый срок",
            f"Допустимый срок: от **{format_duration(min_s)}** до **{format_duration(max_s)}**.",
        )

    existing = await get_active_or_pending_leave(guild.id, member.id, spec.key)
    if existing:
        if existing["status"] == "pending":
            return await send_error_card(
                interaction,
                "Заявка уже отправлена",
                f"У вас уже есть заявка `#{existing['id']}`, ожидающая рассмотрения.",
            )
        ends_at = existing.get("ends_at")
        ends_str = f" до <t:{int(ends_at)}:f>" if ends_at else ""
        return await send_error_card(interaction, "Уже активно", f"У вас уже активен одобренный отпуск/отгул{ends_str}.")

    log_col = "log_timeoff_channel_id" if is_timeoff else "log_vacation_channel_id"
    target_id = cfg.get(log_col) or cfg.get("log_vacation_channel_id") or cfg.get("log_manage_channel_id")
    report_ch = await resolve_sendable_channel(guild, target_id)
    if report_ch is None:
        return await send_error_card(
            interaction,
            "Канал заявок не настроен",
            f"Настройте канал для заявок в `/{spec.plural}-settings`.",
        )

    profile = await ensure_staff_member(guild.id, member.id, spec.key)
    leave_id = await create_leave_request(guild.id, member.id, spec.key, req_type, cleaned_reason, seconds)
    leave_row = await get_leave_by_id(leave_id)

    view = build_leave_report_view(member, spec, leave_row, staff_number=int(profile["staff_number"]))
    try:
        msg = await report_ch.send(view=view)
        await set_leave_message(leave_id, report_ch.id, msg.id)
    except (discord.Forbidden, discord.HTTPException):
        return await send_error_card(interaction, "Ошибка отправки", f"Не удалось отправить заявку в {report_ch.mention}.")

    kind = "отгул" if is_timeoff else "отпуск"
    await interaction.followup.send(
        view=noris_card(
            f"Запрос на {kind} отправлен • {spec.title}",
            f"Заявка `#{leave_id}` отправлена в {report_ch.mention}.\n• **Срок:** `{format_duration(seconds)}`\n• **Причина:** {cleaned_reason}",
            member,
        ),
        ephemeral=True,
    )


async def register_staff_branch(bot: commands.Bot, spec: BranchSpec):
    """
    Регистрирует полный набор slash-команд стаффа для ветки spec и подключает фоновый наблюдатель:
      /{singular}-manage
      /{singular}-profile (если enable_profile)
      /{singular}-task
      /{singular}-timeoff
      /{singular}-vacation
      /{plural}-blacklist
      /{plural}-settings
      /{plural}-shop
      /{plural}-table (если enable_table)
    """
    await init_staff_db()

    watcher = bot.get_cog("StaffBackgroundWatcherCog")
    if watcher is None:
        watcher = StaffBackgroundWatcherCog(bot)
        await bot.add_cog(watcher)
    watcher.register_branch_key(spec.key)

    # 1. /<singular>-manage
    async def cmd_manage(interaction: discord.Interaction, user: discord.Member):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if not await can_manage_branch(interaction.guild, interaction.user, spec):
            return await send_error_card(interaction, "Нет доступа", f"Нет доступа к управлению веткой **{spec.branch_ru}**.")
        if user.bot:
            return await send_error_card(interaction, "Ошибка", "Нельзя управлять ботом как сотрудником стаффа.")
        view = StaffManagePanelView(interaction.guild, interaction.user, user, spec)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    app_commands.describe(user="Пользователь сервера")(cmd_manage)
    bot.tree.add_command(
        app_commands.Command(
            name=f"{spec.singular}-manage",
            description=f"Управление сотрудником ветки {spec.title} (должность, баллы, выговоры)",
            callback=cmd_manage,
        )
    )

    # 2. /<singular>-profile
    if spec.enable_profile:
        async def cmd_profile(interaction: discord.Interaction, user: Optional[discord.User] = None):
            if not interaction.guild or not isinstance(interaction.user, discord.Member):
                return
            if not await safe_defer(interaction, ephemeral=False):
                return
            target = user or interaction.user
            if target.bot:
                return await send_error_card(interaction, "Ошибка", "У ботов нет профиля стаффа.")

            guild = interaction.guild
            cfg = await get_branch_config(guild.id, spec.key)
            member = guild.get_member(target.id)
            has_role = bool(member and member_has_branch_role(member, cfg))

            profile = await get_staff_member(guild.id, target.id, spec.key)
            if profile is None:
                if has_role:
                    profile = await ensure_staff_member(guild.id, target.id, spec.key)
                else:
                    return await send_error_card(
                        interaction,
                        "Профиль не найден",
                        f"У пользователя {target.mention} нет роли **{spec.title}** и архивного профиля.",
                    )

            w = bot.get_cog("StaffBackgroundWatcherCog")
            if member and has_role and w is not None:
                await w.flush_single_member(guild, member)
                profile = await ensure_staff_member(guild.id, target.id, spec.key)

            view, img_file = await build_staff_profile_image_payload(guild, member or target, spec, profile, has_role=has_role)
            await interaction.followup.send(view=view, file=img_file)

        app_commands.describe(user="Сотрудник (пусто = ваш профиль)")(cmd_profile)
        bot.tree.add_command(
            app_commands.Command(
                name=f"{spec.singular}-profile",
                description=f"Профиль сотрудника ветки {spec.title}",
                callback=cmd_profile,
            )
        )

    # 3. /<singular>-task
    async def cmd_task(interaction: discord.Interaction, assignee: Optional[discord.Member] = None):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        guild = interaction.guild
        cfg = await get_branch_config(guild.id, spec.key)

        is_manager = await can_manage_branch(guild, interaction.user, spec, cfg)
        if is_manager:
            if assignee and assignee.bot:
                return await send_error_card(interaction, "Ошибка", "Нельзя выдать задание боту.")
            return await interaction.response.send_modal(CreateTaskModal(spec, assignee))

        if not await safe_defer(interaction, ephemeral=True):
            return
        if not member_has_branch_role(interaction.user, cfg):
            return await send_error_card(interaction, "Нет доступа", f"Команда доступна только сотрудникам **{spec.title}**.")

        tasks_list = await list_branch_tasks(guild.id, spec.key, user_id=interaction.user.id, only_active=True)
        if not tasks_list:
            body = f"Активных заданий по ветке **{spec.branch_ru}** для вас сейчас нет."
        else:
            lines = []
            for t in tasks_list[:10]:
                st = "⏳ На проверке" if t["status"] == "submitted" else "📌 Открыто"
                link = f" • [Открыть](https://discord.com/channels/{guild.id}/{t['channel_id']}/{t['message_id']})" if t.get("channel_id") and t.get("message_id") else ""
                lines.append(f"• `#{t['id']}` **{t['title']}** ({t['reward_points']} {spec.currency_name}) — {st}{link}")
            body = "\n".join(lines)

        await interaction.followup.send(
            view=noris_card(f"{spec.branch_ru} • Активные задания", body, interaction.user),
            ephemeral=True,
        )

    app_commands.describe(assignee="Исполнитель задания (для кураторов; пусто = для всей ветки)")(cmd_task)
    bot.tree.add_command(
        app_commands.Command(
            name=f"{spec.singular}-task",
            description=f"Создать задание (кураторы) или посмотреть активные задания ({spec.title})",
            callback=cmd_task,
        )
    )

    # 4. /<singular>-timeoff
    async def cmd_timeoff(interaction: discord.Interaction, duration: str, reason: str):
        await _handle_leave_cmd(interaction, spec, "timeoff", duration, reason)

    app_commands.describe(duration="Срок отгула (например: 6h, 1d, 2d)", reason="Причина отгула")(cmd_timeoff)
    bot.tree.add_command(
        app_commands.Command(
            name=f"{spec.singular}-timeoff",
            description=f"Запросить короткий отгул по ветке {spec.title}",
            callback=cmd_timeoff,
        )
    )

    # 5. /<singular>-vacation
    async def cmd_vacation(interaction: discord.Interaction, duration: str, reason: str):
        await _handle_leave_cmd(interaction, spec, "vacation", duration, reason)

    app_commands.describe(duration="Срок отпуска (например: 3d, 7d, 14d)", reason="Причина отпуска")(cmd_vacation)
    bot.tree.add_command(
        app_commands.Command(
            name=f"{spec.singular}-vacation",
            description=f"Запросить отпуск по ветке {spec.title}",
            callback=cmd_vacation,
        )
    )

    # 6. /<plural>-blacklist
    async def cmd_blacklist(interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if not await can_manage_branch(interaction.guild, interaction.user, spec):
            return await send_error_card(interaction, "Нет доступа", f"Управление ЧС ветки **{spec.branch_ru}** доступно только кураторам.")
        view = StaffBlacklistView(interaction.guild, interaction.user, spec)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    bot.tree.add_command(
        app_commands.Command(
            name=f"{spec.plural}-blacklist",
            description=f"Чёрный список ветки {spec.branch_ru}",
            callback=cmd_blacklist,
        )
    )

    # 7. /<plural>-settings
    async def cmd_settings(interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if not await has_category_access(interaction.guild, interaction.user, spec.setup_perm):
            return await send_error_card(
                interaction,
                "Нет доступа",
                f"Настройка ветки **{spec.branch_ru}** доступна по праву `{spec.setup_perm}` (`/permissions`).",
            )
        view = StaffSettingsView(interaction.guild, interaction.user, spec)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    bot.tree.add_command(
        app_commands.Command(
            name=f"{spec.plural}-settings",
            description=f"Настройки ролей, каналов, норм и магазина ветки {spec.branch_ru}",
            callback=cmd_settings,
        )
    )

    # 8. /<plural>-shop
    async def cmd_shop(interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        cfg = await get_branch_config(interaction.guild.id, spec.key)
        if not member_has_branch_role(interaction.user, cfg) and not await can_manage_branch(interaction.guild, interaction.user, spec, cfg):
            return await send_error_card(interaction, "Нет доступа", f"Магазин доступен только сотрудникам ветки **{spec.title}**.")
        view = StaffShopView(interaction.guild, interaction.user, spec)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    bot.tree.add_command(
        app_commands.Command(
            name=f"{spec.plural}-shop",
            description=f"Магазин стаффа ветки {spec.branch_ru}",
            callback=cmd_shop,
        )
    )

    # 9. /<plural>-table
    if spec.enable_table:
        async def cmd_table(interaction: discord.Interaction):
            if not interaction.guild or not isinstance(interaction.user, discord.Member):
                return
            if not await safe_defer(interaction, ephemeral=False):
                return
            cfg = await get_branch_config(interaction.guild.id, spec.key)
            if not member_has_branch_role(interaction.user, cfg) and not await can_manage_branch(interaction.guild, interaction.user, spec, cfg):
                return await send_error_card(interaction, "Нет доступа", f"Таблица доступна только сотрудникам ветки **{spec.title}**.")
            view = StaffTableView(interaction.guild, interaction.user, spec)
            await view.build()
            await interaction.followup.send(view=view)

        bot.tree.add_command(
            app_commands.Command(
                name=f"{spec.plural}-table",
                description=f"Таблица нормы и активности сотрудников ветки {spec.branch_ru}",
                callback=cmd_table,
            )
        )
