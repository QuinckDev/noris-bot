import re
import time
from typing import Optional, Union
import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import has_category_access, is_user_quarantined, require_category
from core.staff_engine.db import increment_extra_stat
from core.style import (
    clean_inline,
    noris_card,
    resolve_sendable_channel,
    safe_defer,
    safe_send_dm,
    send_error_card,
    spawn_background,
)
from bots.moderation.db import (
    claim_call,
    create_appeal,
    create_call,
    create_report,
    decide_appeal,
    get_appeal,
    get_mod_config,
    get_report,
    set_appeal_message,
    set_call_message,
    set_report_message,
    update_mod_config,
    update_report,
)
from bots.moderation.utils import is_moderator_staff, is_support_staff


# ==============================================================================
# 1. Reports (/report)
# ==============================================================================

def build_report_card(guild: discord.Guild, rep: dict) -> discord.ui.LayoutView:
    rep_id = int(rep["id"])
    status = rep["status"]
    if status == "open":
        st = "🔴 Открыта"
    elif status == "claimed":
        st = f"🟡 В работе у <@{rep['claimed_by']}>"
    elif status == "approved":
        st = f"✅ Одобрена / закрыта (<@{rep['resolved_by']}>)"
    else:
        st = f"❌ Отклонена (<@{rep['resolved_by']}>)"

    ev_line = f"\n• **Доказательства:** {rep['evidence']}" if rep.get("evidence") else ""
    body = (
        f"### Жалоба #{rep_id}\n"
        f"• **Нарушитель:** <@{rep['target_id']}> (`{rep['target_id']}`)\n"
        f"• **Отправитель:** <@{rep['reporter_id']}> (`{rep['reporter_id']}`)\n"
        f"• **Причина:** {clean_inline(rep['reason'])}{ev_line}\n"
        f"• **Подана:** <t:{int(rep['created_at'])}:f>\n"
        f"• **Статус:** {st}"
    )

    items: list[discord.ui.Item] = [discord.ui.TextDisplay(body)]
    if status in ("open", "claimed"):
        btns = []
        if status == "open":
            btns.append(ReportActionButton("claim", rep_id))
        btns.append(ReportActionButton("approve", rep_id))
        btns.append(ReportActionButton("reject", rep_id))
        items.append(discord.ui.Separator())
        items.append(discord.ui.ActionRow(*btns))

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


class ReportActionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_rep:(?P<action>claim|approve|reject):(?P<rep_id>\d+)",
):
    META = {
        "claim": ("Взять в работу", discord.ButtonStyle.primary),
        "approve": ("Закрыть (принято)", discord.ButtonStyle.success),
        "reject": ("Отклонить", discord.ButtonStyle.danger),
    }

    def __init__(self, action: str, rep_id: int):
        self.action = action
        self.rep_id = rep_id
        lbl, style = self.META[action]
        super().__init__(discord.ui.Button(label=lbl, style=style, custom_id=f"noris_rep:{action}:{rep_id}"))

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(match["action"], int(match["rep_id"]))

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return
        cfg = await get_mod_config(guild.id)
        if not await is_moderator_staff(interaction.user, cfg):
            return await send_error_card(interaction, "Нет доступа", "Обрабатывать жалобы могут только модераторы.")

        rep = await get_report(self.rep_id)
        if not rep or rep["status"] in ("approved", "rejected"):
            return await send_error_card(interaction, "Закрыто", "Эта жалоба уже закрыта.")

        now = int(time.time())
        if self.action == "claim":
            updated = await update_report(self.rep_id, status="claimed", claimed_by=interaction.user.id)
        elif self.action == "approve":
            updated = await update_report(self.rep_id, status="approved", resolved_by=interaction.user.id, resolved_at=now)
            await increment_extra_stat(guild.id, interaction.user.id, "moderator", "reports_count", 1, points_bonus=2)
        else:
            updated = await update_report(self.rep_id, status="rejected", resolved_by=interaction.user.id, resolved_at=now)
            await increment_extra_stat(guild.id, interaction.user.id, "moderator", "reports_count", 1, points_bonus=1)

        try:
            await interaction.edit_original_response(view=build_report_card(guild, updated))
        except (discord.NotFound, discord.HTTPException):
            pass

        if self.action in ("approve", "reject"):
            reporter = guild.get_member(int(updated["reporter_id"]))
            res_txt = "одобрена и закрыта" if self.action == "approve" else "отклонена"
            spawn_background(
                safe_send_dm(
                    reporter,
                    f"{guild.name} • Жалоба #{self.rep_id} рассмотрена",
                    f"Ваша жалоба на <@{updated['target_id']}> была **{res_txt}** модератором {interaction.user.mention}.",
                ),
                label="report_dm",
            )


# ==============================================================================
# 2. Appeals (/appeals)
# ==============================================================================

def build_appeal_card(author: discord.abc.User, app_rec: dict) -> discord.ui.LayoutView:
    aid = int(app_rec["id"])
    st = app_rec["status"]
    if st == "pending":
        st_txt = "⏳ На рассмотрении"
    elif st == "approved":
        st_txt = f"✅ Одобрена (<@{app_rec['reviewer_id']}>)"
    else:
        st_txt = f"❌ Отклонена (<@{app_rec['reviewer_id']}>)"

    body = (
        f"### Апелляция #{aid}\n"
        f"• **Пользователь:** {author.mention} (`{author.name}` • `{author.id}`)\n"
        f"• **Обжалуемое наказание:** {clean_inline(app_rec['punishment_info'])}\n"
        f"• **Аргументы:** {app_rec['reason']}\n"
        f"• **Подана:** <t:{int(app_rec['created_at'])}:f>\n"
        f"• **Статус:** {st_txt}"
    )

    items: list[discord.ui.Item] = [
        discord.ui.Section(discord.ui.TextDisplay(body), accessory=discord.ui.Thumbnail(author.display_avatar.url))
    ]
    if st == "pending":
        items.append(discord.ui.Separator())
        items.append(
            discord.ui.ActionRow(
                AppealDecisionButton("approve", aid),
                AppealDecisionButton("reject", aid),
            )
        )
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


class AppealSubmitModal(discord.ui.Modal, title="Подать апелляцию на наказание"):
    pun_in = discord.ui.TextInput(label="Какое наказание вы обжалуете?", placeholder="Например: ban / c.mute / недопуск", max_length=120)
    reason_in = discord.ui.TextInput(
        label="Почему наказание следует снять?",
        style=discord.TextStyle.paragraph,
        max_length=800,
    )

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        guild = interaction.guild
        cfg = await get_mod_config(guild.id)
        target_ch = await resolve_sendable_channel(guild, cfg.get("log_appeals_channel_id") or cfg.get("log_reports_channel_id"))
        if target_ch is None:
            return await send_error_card(
                interaction,
                "Канал апелляций не настроен",
                "Администрация ещё не указала канал рассмотрения апелляций в `/moderation-settings`.",
            )

        rec = await create_appeal(guild.id, interaction.user.id, self.pun_in.value, self.reason_in.value)
        try:
            msg = await target_ch.send(view=build_appeal_card(interaction.user, rec))
            await set_appeal_message(rec["id"], target_ch.id, msg.id)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка отправки", "Не удалось отправить апелляцию.")

        await interaction.followup.send(
            view=noris_card(
                f"Апелляция #{rec['id']} отправлена",
                "Ваша апелляция передана старшей модерации. Ожидайте решения в ЛС.",
                interaction.user,
            ),
            ephemeral=True,
        )


class AppealOpenButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_app:open",
):
    def __init__(self):
        super().__init__(
            discord.ui.Button(
                label="Подать апелляцию",
                style=discord.ButtonStyle.primary,
                emoji="⚖️",
                custom_id="noris_app:open",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(AppealSubmitModal())


class AppealDecisionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_app:(?P<action>approve|reject):(?P<aid>\d+)",
):
    def __init__(self, action: str, aid: int):
        self.action = action
        self.aid = aid
        is_ok = action == "approve"
        super().__init__(
            discord.ui.Button(
                label="Одобрить апелляцию" if is_ok else "Отклонить",
                style=discord.ButtonStyle.success if is_ok else discord.ButtonStyle.danger,
                custom_id=f"noris_app:{action}:{aid}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(match["action"], int(match["aid"]))

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return
        cfg = await get_mod_config(guild.id)
        allowed = (
            await has_category_access(guild, interaction.user, "mod_manage")
            or await has_category_access(guild, interaction.user, "moderation")
            or await is_moderator_staff(interaction.user, cfg)
        )
        if not allowed:
            return await send_error_card(interaction, "Нет доступа", "Рассматривать апелляции могут только модераторы и кураторы.")

        approve = self.action == "approve"
        updated = await decide_appeal(self.aid, approve=approve, reviewer_id=interaction.user.id)
        if not updated:
            return await send_error_card(interaction, "Уже рассмотрено", "Апелляция уже была обработана.")

        if await is_support_staff(interaction.user, cfg):
            await increment_extra_stat(guild.id, interaction.user.id, "support", "tickets_count", 1, points_bonus=2)

        uid = int(updated["user_id"])
        author = guild.get_member(uid) or interaction.user
        try:
            await interaction.edit_original_response(view=build_appeal_card(author, updated))
        except (discord.NotFound, discord.HTTPException):
            pass

        spawn_background(
            safe_send_dm(
                author,
                f"{guild.name} • Решение по апелляции #{self.aid}",
                f"Ваша апелляция ({updated['punishment_info']}) была **{'одобрена' if approve else 'отклонена'}** ({interaction.user.mention}).",
            ),
            label="appeal_dm",
        )


# ==============================================================================
# 3. Moderator Calls (/spawn-calls)
# ==============================================================================

def build_call_card(caller: discord.abc.User, call_rec: dict) -> discord.ui.LayoutView:
    cid = int(call_rec["id"])
    st = call_rec["status"]
    vc_txt = f"<#{call_rec['voice_channel_id']}>" if call_rec.get("voice_channel_id") else "Не в голосовом канале"
    st_txt = "🔴 Ожидает модератора" if st == "open" else f"✅ Принял: <@{call_rec['claimed_by']}>"

    body = (
        f"### 🔔 Вызов модератора #{cid}\n"
        f"• **Вызвал:** {caller.mention} (`{caller.id}`)\n"
        f"• **Голосовой канал:** {vc_txt}\n"
        f"• **Причина вызова:** {clean_inline(call_rec['topic'])}\n"
        f"• **Время:** <t:{int(call_rec['created_at'])}:f>\n"
        f"• **Статус:** {st_txt}"
    )

    items: list[discord.ui.Item] = [
        discord.ui.Section(discord.ui.TextDisplay(body), accessory=discord.ui.Thumbnail(caller.display_avatar.url))
    ]
    if st == "open":
        items.append(discord.ui.Separator())
        items.append(discord.ui.ActionRow(CallClaimButton(cid)))

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


class CallSubmitModal(discord.ui.Modal, title="Вызов модератора / саппорта"):
    topic_in = discord.ui.TextInput(
        label="Опишите проблему или нарушение",
        style=discord.TextStyle.paragraph,
        placeholder="Например: нарушение правил в голосовом канале / нужна помощь",
        max_length=400,
    )

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        guild = interaction.guild
        member = interaction.user
        cfg = await get_mod_config(guild.id)
        target_ch = await resolve_sendable_channel(guild, cfg.get("log_calls_channel_id") or cfg.get("log_reports_channel_id"))
        if target_ch is None:
            return await send_error_card(interaction, "Не настроено", "Канал вызовов не настроен в `/moderation-settings`.")

        vc_id = None
        if isinstance(member, discord.Member) and member.voice and member.voice.channel:
            vc_id = member.voice.channel.id
        elif isinstance(interaction.channel, (discord.VoiceChannel, discord.StageChannel)):
            vc_id = interaction.channel.id
        rec = await create_call(guild.id, member.id, vc_id, self.topic_in.value)
        mod_rid = cfg.get("moderator_role_id")
        ping = f"<@&{mod_rid}>" if mod_rid else None
        try:
            msg = await target_ch.send(
                content=ping,
                view=build_call_card(member, rec),
                allowed_mentions=discord.AllowedMentions(roles=True),
            )
            await set_call_message(rec["id"], target_ch.id, msg.id)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка", "Не удалось отправить вызов модерации.")

        await interaction.followup.send(
            view=noris_card(
                f"Вызов #{rec['id']} отправлен",
                "Свободный модератор скоро подключится и поможет вам.",
                member,
            ),
            ephemeral=True,
        )


class CallSpawnButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_call:open",
):
    def __init__(self):
        super().__init__(
            discord.ui.Button(
                label="Вызвать модераторов",
                style=discord.ButtonStyle.secondary,
                custom_id="noris_call:open",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls()

    async def callback(self, interaction: discord.Interaction):
        if interaction.guild and await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        await interaction.response.send_modal(CallSubmitModal())


class CallClaimButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_call:claim:(?P<cid>\d+)",
):
    def __init__(self, cid: int):
        self.cid = cid
        super().__init__(
            discord.ui.Button(
                label="Принять вызов",
                style=discord.ButtonStyle.success,
                custom_id=f"noris_call:claim:{cid}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(int(match["cid"]))

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return
        cfg = await get_mod_config(guild.id)
        if not await is_moderator_staff(interaction.user, cfg):
            return await send_error_card(interaction, "Нет доступа", "Принимать вызовы могут только модераторы.")

        updated = await claim_call(self.cid, interaction.user.id)
        if not updated:
            return await send_error_card(interaction, "Уже принят", "Этот вызов уже принял другой модератор.")

        await increment_extra_stat(guild.id, interaction.user.id, "moderator", "calls_count", 1, points_bonus=2)
        caller = guild.get_member(int(updated["caller_id"])) or interaction.user
        try:
            await interaction.edit_original_response(view=build_call_card(caller, updated))
        except (discord.NotFound, discord.HTTPException):
            pass

        spawn_background(
            safe_send_dm(
                caller,
                f"{guild.name} • Ваш вызов #{self.cid} принят",
                f"Модератор {interaction.user.mention} принял ваш вызов и уже спешит помочь.",
            ),
            label="call_claim_dm",
        )


# ==============================================================================
# Tickets Cog
# ==============================================================================

class TicketsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="report", description="Пожаловаться на участника сервера")
    @app_commands.describe(
        user="Нарушитель",
        reason="Описание нарушения",
        evidence="Ссылка на сообщение / скриншот (опционально)",
    )
    async def report_cmd(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        reason: str,
        evidence: Optional[str] = "",
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if user.bot or user.id == interaction.user.id:
            return await send_error_card(interaction, "Ошибка", "Нельзя подать жалобу на бота или на самого себя.")

        cfg = await get_mod_config(interaction.guild.id)
        target_ch = await resolve_sendable_channel(interaction.guild, cfg.get("log_reports_channel_id"))
        if target_ch is None:
            return await send_error_card(interaction, "Не настроено", "Канал жалоб не настроен в `/moderation-settings`.")

        rep = await create_report(interaction.guild.id, interaction.user.id, user.id, reason, evidence or "")
        try:
            msg = await target_ch.send(view=build_report_card(interaction.guild, rep))
            await set_report_message(rep["id"], target_ch.id, msg.id)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка", "Не удалось отправить жалобу модераторам.")

        await interaction.followup.send(
            view=noris_card(
                f"Жалоба #{rep['id']} отправлена",
                f"Ваша жалоба на {user.mention} передана модерации. О результатах вы получите уведомление в ЛС.",
                interaction.user,
            ),
            ephemeral=True,
        )

    @app_commands.command(name="appeals", description="Опубликовать панель подачи апелляций на наказания")
    @app_commands.describe(channel="Канал публикации (пусто = текущий канал)", text="Дополнительный текст панели")
    @require_category("moderation")
    async def appeals_cmd(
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
            "Если вы считаете, что наказание было выдано ошибочно или хотите попросить досрочное снятие — "
            "нажмите кнопку ниже и заполните форму апелляции."
        )
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(
            discord.ui.Container(
                discord.ui.TextDisplay(f"### ⚖️ Апелляции наказаний • {interaction.guild.name}\n{body}"),
                discord.ui.Separator(),
                discord.ui.ActionRow(AppealOpenButton()),
                accent_color=None,
            )
        )
        try:
            await target_ch.send(view=view)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", f"Не удалось отправить панель в {target_ch.mention}.")

        await interaction.followup.send(
            view=noris_card("Панель апелляций опубликована", f"Отправлено в {target_ch.mention}.", interaction.user),
            ephemeral=True,
        )

    @staticmethod
    def _build_voice_call_panel(custom_text: str | None = None) -> discord.ui.LayoutView:
        body = custom_text or (
            "Если вашему общению мешает какой-то из участников голосового канала, "
            "позовите модерацию кнопкой ниже или напишите жалобу на пользователя следующей командой:\n"
            "```\n/report <пользователь>\n```\n"
            "> Вызов модерации без причины понесёт за собой наказание"
        )
        view = discord.ui.LayoutView(timeout=None)
        view.add_item(discord.ui.Container(discord.ui.TextDisplay(body), accent_color=None))
        view.add_item(discord.ui.ActionRow(CallSpawnButton()))
        return view

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel):
        if not isinstance(channel, discord.VoiceChannel) or not channel.category_id:
            return
        cfg = await get_mod_config(channel.guild.id)
        if cfg.get("calls_voice_category_id") and int(cfg["calls_voice_category_id"]) == channel.category_id:
            try:
                await channel.send(view=self._build_voice_call_panel())
            except (discord.Forbidden, discord.HTTPException):
                pass

    @app_commands.command(name="spawn-calls", description="Опубликовать панель вызова модерации в канал или во все войсы категории")
    @app_commands.describe(
        category="Категория голосовых каналов (например: — · Общение) — отправит в чат каждого войса",
        channel="Или один конкретный текстовый / голосовой канал",
        text="Свой текст панели (опционально)",
    )
    @require_category("moderation")
    async def spawn_calls_cmd(
        self,
        interaction: discord.Interaction,
        category: Optional[discord.CategoryChannel] = None,
        channel: Optional[Union[discord.TextChannel, discord.VoiceChannel]] = None,
        text: Optional[str] = None,
    ):
        if not interaction.guild:
            return
        if not await safe_defer(interaction, ephemeral=True):
            return

        if category is not None:
            await update_mod_config(interaction.guild.id, calls_voice_category_id=category.id)
            sent = 0
            for vc in category.voice_channels:
                try:
                    await vc.send(view=self._build_voice_call_panel(text))
                    sent += 1
                except (discord.Forbidden, discord.HTTPException):
                    pass
            return await interaction.followup.send(
                view=noris_card(
                    "Панели вызовов опубликованы",
                    f"Отправлено в встроенный чат **{sent}/{len(category.voice_channels)}** голосовых каналов категории **{category.name}**.\n"
                    "-# Новые войсы в этой категории будут получать панель автоматически.",
                    interaction.user,
                ),
                ephemeral=True,
            )

        target_ch = channel or interaction.channel
        if not isinstance(target_ch, (discord.TextChannel, discord.VoiceChannel, discord.Thread)):
            return await send_error_card(interaction, "Ошибка", "Выберите текстовый/голосовой канал или категорию войсов.")

        try:
            await target_ch.send(view=self._build_voice_call_panel(text))
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", f"Не удалось отправить панель в {target_ch.mention}.")

        await interaction.followup.send(
            view=noris_card("Панель вызовов опубликована", f"Отправлено в {target_ch.mention}.", interaction.user),
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(TicketsCog(bot))
