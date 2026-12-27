import re
import time
import traceback
from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands, tasks
from core.permissions import is_user_quarantined
from core.staff_engine.db import increment_extra_stat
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
from core.time_utils import parse_duration
from bots.creative.db import (
    create_afisha,
    get_afisha,
    get_afisha_participants,
    get_creative_config,
    list_active_afishas,
    list_due_afisha_reminders,
    toggle_afisha_participant,
    update_afisha,
)
from bots.creative.utils import is_creative_manager, is_creative_staff


def build_afisha_card(afisha: dict, participants_count: int) -> discord.ui.LayoutView:
    aid = int(afisha["id"])
    status = afisha["status"]
    starts_at = int(afisha["starts_at"])
    vc_id = afisha.get("voice_channel_id")

    if status == "scheduled":
        st_line = f"📅 **Запланировано** • Начало <t:{starts_at}:R> (<t:{starts_at}:f>)"
    elif status == "live":
        st_line = f"🔴 **ИДЁТ ПРЯМО СЕЙЧАС**" + (f" • Заходите в <#{vc_id}>" if vc_id else "")
    elif status == "ended":
        st_line = f"🏁 **Завершено**"
    else:
        st_line = "🚫 **Отменено**"

    vc_line = f"\n• **Канал проведения:** <#{vc_id}>" if vc_id else ""
    body = (
        f"### 🎭 Афиша #{aid} • {clean_inline(afisha['title'])}\n"
        f"-# Формат: {clean_inline(afisha['category_tag'])}\n\n"
        f"{afisha['description']}\n\n"
        f"• **Статус:** {st_line}{vc_line}\n"
        f"• **Ведущий:** <@{afisha['host_id']}>\n"
        f"• **Записалось участников:** `{participants_count}`"
    )

    items: list[discord.ui.Item] = [discord.ui.TextDisplay(body)]
    banner_url = (afisha.get("banner_url") or "").strip()
    if banner_url.startswith(("http://", "https://")):
        items.append(discord.ui.MediaGallery(discord.MediaGalleryItem(media=banner_url)))

    if status in ("scheduled", "live"):
        items.append(discord.ui.Separator())
        items.append(discord.ui.ActionRow(AfishaJoinButton(aid, participants_count)))

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


async def _refresh_afisha_message(guild: discord.Guild, afisha: dict):
    ch = await resolve_sendable_channel(guild, int(afisha["channel_id"]))
    if not ch or not afisha.get("message_id"):
        return
    participants = await get_afisha_participants(int(afisha["id"]))
    try:
        msg = await ch.fetch_message(int(afisha["message_id"]))
        await msg.edit(view=build_afisha_card(afisha, len(participants)))
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass


class AfishaJoinButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_af:join:(?P<aid>\d+)",
):
    def __init__(self, aid: int, count: int = 0):
        self.aid = aid
        super().__init__(
            discord.ui.Button(
                label=f"Записаться ({count})",
                emoji="🎟",
                style=discord.ButtonStyle.primary,
                custom_id=f"noris_af:join:{aid}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(int(match["aid"]))

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")

        afisha = await get_afisha(self.aid)
        if not afisha or afisha["status"] not in ("scheduled", "live"):
            return await send_error_card(interaction, "Недоступно", "Эта афиша уже завершена или отменена.")

        cfg = await get_creative_config(guild.id)
        ban_rid = cfg.get("creative_ban_role_id")
        if ban_rid and any(r.id == int(ban_rid) for r in interaction.user.roles):
            return await send_error_card(interaction, "Доступ ограничен", "У вас активен запрет на участие в творческих мероприятиях.")

        joined, cnt = await toggle_afisha_participant(self.aid, interaction.user.id)
        try:
            await interaction.message.edit(view=build_afisha_card(afisha, cnt))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

        msg = (
            f"Вы записались на афишу **{afisha['title']}**! За 5 минут до начала вам придёт напоминание."
            if joined
            else f"Вы отменили запись на афишу **{afisha['title']}**."
        )
        await interaction.followup.send(view=noris_card(f"Афиша #{self.aid}", msg, interaction.user), ephemeral=True)


# ==============================================================================
# /afisha-host Modal
# ==============================================================================

class AfishaHostModal(discord.ui.Modal, title="Опубликовать афишу"):
    title_in = discord.ui.TextInput(label="Название мероприятия", placeholder="Например: Киноночь — Интерстеллар", max_length=90)
    desc_in = discord.ui.TextInput(
        label="Описание и программа",
        style=discord.TextStyle.paragraph,
        placeholder="Расскажите о программе, правилах и наградах...",
        max_length=900,
    )
    starts_in = discord.ui.TextInput(
        label="Через сколько начало? (например: 30m, 2h, 1d)",
        default="1h",
        max_length=24,
    )
    banner_in = discord.ui.TextInput(
        label="URL баннера / постера (опционально)",
        placeholder="https://...",
        required=False,
        max_length=300,
    )

    def __init__(self, category_tag: str, target_channel: discord.abc.GuildChannel, create_voice: bool):
        super().__init__()
        self.category_tag = category_tag
        self.target_channel = target_channel
        self.create_voice = create_voice

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        guild = interaction.guild
        ok, secs = parse_duration(self.starts_in.value, allow_permanent=False)
        if not ok or not secs or secs < 60:
            return await send_error_card(interaction, "Неверное время", "Укажите время до старта от `1m` (например: `30m`, `2h`, `1d`).")

        cfg = await get_creative_config(guild.id)
        vc_id = None
        if self.create_voice:
            cat_id = cfg.get("afisha_category_id")
            cat = guild.get_channel(cat_id) if cat_id else None
            overwrites = {
                guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True, move_members=True),
                interaction.user: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, mute_members=True, move_members=True),
            }
            try:
                vc = await guild.create_voice_channel(
                    name=f"🎭 {self.title_in.value.strip()[:55]}",
                    category=cat if isinstance(cat, discord.CategoryChannel) else None,
                    user_limit=int(cfg.get("default_afisha_limit") or 0),
                    overwrites=overwrites,
                    reason=f"Афиша от {interaction.user}",
                )
                vc_id = vc.id
            except (discord.Forbidden, discord.HTTPException):
                pass

        starts_at = int(time.time()) + secs
        afisha = await create_afisha(
            guild.id,
            interaction.user.id,
            self.target_channel.id,
            title=self.title_in.value,
            description=self.desc_in.value,
            category_tag=self.category_tag,
            banner_url=self.banner_in.value or "",
            starts_at=starts_at,
            voice_channel_id=vc_id,
        )

        ping_rid = cfg.get("afisha_ping_role_id")
        ping_txt = f"<@&{ping_rid}>" if ping_rid else None
        try:
            msg = await self.target_channel.send(
                content=ping_txt,
                view=build_afisha_card(afisha, 0),
                allowed_mentions=discord.AllowedMentions(roles=True),
            )
            await update_afisha(afisha["id"], message_id=msg.id)
        except (discord.Forbidden, discord.HTTPException):
            await update_afisha(afisha["id"], status="cancelled")
            return await send_error_card(interaction, "Ошибка прав", f"Не удалось опубликовать афишу в {self.target_channel.mention}.")

        await interaction.followup.send(
            view=noris_card(
                f"Афиша #{afisha['id']} опубликована!",
                f"Опубликована в {self.target_channel.mention}.\n• **Начало:** <t:{starts_at}:f>"
                + (f"\n• **Голосовой канал:** <#{vc_id}>" if vc_id else "")
                + "\n• Управлять статусом и стартом можно в `/afisha-manage`.",
                interaction.user,
            ),
            ephemeral=True,
        )
        spawn_background(
            send_log_card(
                guild,
                cfg.get("log_channel_id"),
                f"Creative • Новая афиша #{afisha['id']}",
                f"• **Название:** {afisha['title']}\n• **Формат:** {self.category_tag}\n• **Ведущий:** {interaction.user.mention}\n• **Начало:** <t:{starts_at}:f>",
                interaction.user,
            ),
            label="afisha_create_log",
        )


# ==============================================================================
# /afisha-manage Panel
# ==============================================================================

class AfishaEditModal(discord.ui.Modal, title="Редактировать афишу"):
    title_in = discord.ui.TextInput(label="Название", max_length=90)
    desc_in = discord.ui.TextInput(label="Описание", style=discord.TextStyle.paragraph, max_length=900)
    banner_in = discord.ui.TextInput(label="URL баннера", required=False, max_length=300)

    def __init__(self, panel: "AfishaManageView", afisha: dict):
        super().__init__()
        self.panel = panel
        self.afisha = afisha
        self.title_in.default = afisha["title"][:90]
        self.desc_in.default = afisha["description"][:900]
        self.banner_in.default = (afisha.get("banner_url") or "")[:300]

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        updated = await update_afisha(
            int(self.afisha["id"]),
            title=self.title_in.value.strip(),
            description=self.desc_in.value.strip(),
            banner_url=self.banner_in.value.strip(),
        )
        if updated:
            await _refresh_afisha_message(interaction.guild, updated)
            self.panel.notice = f"Афиша `#{updated['id']}` обновлена."
        await self.panel.refresh(interaction)


class AfishaSelectRow(discord.ui.ActionRow["AfishaManageView"]):
    def __init__(self, afishas: list[dict], selected_id: int | None):
        super().__init__()
        opts = [
            discord.SelectOption(
                label=f"#{a['id']} • {a['title']} ({'LIVE' if a['status'] == 'live' else 'План'})"[:100],
                value=str(a["id"]),
                default=(a["id"] == selected_id),
            )
            for a in afishas[:25]
        ]
        sel = discord.ui.Select(placeholder="Выберите афишу...", options=opts)
        sel.callback = self.on_sel
        self.add_item(sel)

    async def on_sel(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_id = int(interaction.data["values"][0])
        self.view.notice = None
        await self.view.refresh(interaction)


class AfishaActionsRow(discord.ui.ActionRow["AfishaManageView"]):
    def __init__(self, afisha: dict):
        super().__init__()
        is_live = afisha["status"] == "live"
        b_start = discord.ui.Button(label="Начать (LIVE)", style=discord.ButtonStyle.success, disabled=is_live)
        b_start.callback = self.on_start
        b_ping = discord.ui.Button(label="Напомнить участникам", style=discord.ButtonStyle.primary)
        b_ping.callback = self.on_remind
        b_edit = discord.ui.Button(label="Редактировать", style=discord.ButtonStyle.secondary)
        b_edit.callback = self.on_edit
        b_end = discord.ui.Button(label="Завершить", style=discord.ButtonStyle.success)
        b_end.callback = self.on_end
        b_cancel = discord.ui.Button(label="Отменить", style=discord.ButtonStyle.danger)
        b_cancel.callback = self.on_cancel
        for b in (b_start, b_ping, b_edit, b_end, b_cancel):
            self.add_item(b)

    async def _check_owner(self, interaction: discord.Interaction, afisha: dict) -> bool:
        if int(afisha["host_id"]) == interaction.user.id:
            return True
        if await is_creative_manager(interaction.user):
            return True
        await send_error_card(interaction, "Нет доступа", "Управлять чужой афишей могут только её ведущий или кураторы Creative.")
        return False

    async def on_start(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        af = await get_afisha(self.view.selected_id)
        if not af or not await self._check_owner(interaction, af):
            return
        updated = await update_afisha(af["id"], status="live", reminded=1)
        await _refresh_afisha_message(interaction.guild, updated)

        participants = await get_afisha_participants(af["id"])
        ch = await resolve_sendable_channel(interaction.guild, int(updated["channel_id"]))
        if ch:
            vc_txt = f" Заходите в <#{updated['voice_channel_id']}>!" if updated.get("voice_channel_id") else ""
            mentions = " ".join(f"<@{u}>" for u in participants[:40])
            try:
                await ch.send(
                    content=mentions or None,
                    view=noris_card(
                        f"🔴 Афиша #{af['id']} началась!",
                        f"Мероприятие **{updated['title']}** стартовало!{vc_txt}",
                        interaction.user,
                    ),
                )
            except (discord.Forbidden, discord.HTTPException):
                pass
        self.view.notice = f"Афиша `#{af['id']}` переведена в статус **LIVE**."
        await self.view.refresh(interaction)

    async def on_remind(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        af = await get_afisha(self.view.selected_id)
        if not af or not await self._check_owner(interaction, af):
            return
        participants = await get_afisha_participants(af["id"])
        sent = 0
        vc_txt = f"\n• **Канал:** <#{af['voice_channel_id']}>" if af.get("voice_channel_id") else ""
        for uid in participants:
            m = interaction.guild.get_member(uid)
            if await safe_send_dm(
                m,
                f"{interaction.guild.name} • Напоминание об афише",
                f"Скоро начало мероприятия **{af['title']}** (<t:{int(af['starts_at'])}:R>)!{vc_txt}",
            ):
                sent += 1
        self.view.notice = f"Отправлено напоминаний в ЛС: `{sent}/{len(participants)}`."
        await self.view.refresh(interaction)

    async def on_edit(self, interaction: discord.Interaction):
        af = await get_afisha(self.view.selected_id)
        if not af or not await self._check_owner(interaction, af):
            return
        await interaction.response.send_modal(AfishaEditModal(self.view, af))

    async def _finish(self, interaction: discord.Interaction, *, cancel: bool):
        if not await safe_defer(interaction):
            return
        af = await get_afisha(self.view.selected_id)
        if not af or not await self._check_owner(interaction, af):
            return
        new_status = "cancelled" if cancel else "ended"
        updated = await update_afisha(af["id"], status=new_status, ended_at=int(time.time()))
        await _refresh_afisha_message(interaction.guild, updated)

        if af.get("voice_channel_id"):
            vc = interaction.guild.get_channel(int(af["voice_channel_id"]))
            if vc:
                try:
                    await vc.delete(reason=f"Афиша #{af['id']} {new_status}")
                except (discord.Forbidden, discord.HTTPException):
                    pass

        if not cancel:
            await increment_extra_stat(interaction.guild.id, int(af["host_id"]), "creative", "afishas_count", 1, points_bonus=10)

        cfg = await get_creative_config(interaction.guild.id)
        participants = await get_afisha_participants(af["id"])
        spawn_background(
            send_log_card(
                interaction.guild,
                cfg.get("log_channel_id"),
                f"Creative • Афиша #{af['id']} {'отменена' if cancel else 'завершена'}",
                f"• **Название:** {af['title']}\n• **Ведущий:** <@{af['host_id']}>\n• **Закрыл:** {interaction.user.mention}\n• **Записалось:** `{len(participants)}`",
                interaction.user,
            ),
            label="afisha_end_log",
        )
        self.view.notice = f"Афиша `#{af['id']}` {'отменена' if cancel else 'завершена (ведущему начислено +10 баллов)'}."
        self.view.selected_id = None
        await self.view.refresh(interaction)

    async def on_end(self, interaction: discord.Interaction):
        await self._finish(interaction, cancel=False)

    async def on_cancel(self, interaction: discord.Interaction):
        await self._finish(interaction, cancel=True)


class AfishaManageView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.selected_id: int | None = None
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        return True

    async def build(self):
        self.clear_items()
        afishas = await list_active_afishas(self.guild.id)
        if afishas and not any(a["id"] == self.selected_id for a in afishas):
            self.selected_id = afishas[0]["id"]
        elif not afishas:
            self.selected_id = None

        prefix = f"> {self.notice}\n\n" if self.notice else ""
        if not afishas:
            body = f"{prefix}Активных или запланированных афиш сейчас нет. Запустите новую командой `/afisha-host`."
            rows: list[discord.ui.ActionRow] = []
        else:
            sel = next(a for a in afishas if a["id"] == self.selected_id)
            parts = await get_afisha_participants(sel["id"])
            vc_txt = f"<#{sel['voice_channel_id']}>" if sel.get("voice_channel_id") else "`Нет`"
            st_txt = "🔴 LIVE" if sel["status"] == "live" else "📅 Запланировано"
            body = (
                f"{prefix}**Выбрана афиша:** `#{sel['id']}` **{sel['title']}**\n"
                f"• **Формат:** `{sel['category_tag']}` • **Статус:** {st_txt}\n"
                f"• **Ведущий:** <@{sel['host_id']}>\n"
                f"• **Начало:** <t:{int(sel['starts_at'])}:f> (<t:{int(sel['starts_at'])}:R>)\n"
                f"• **Голосовой канал:** {vc_txt}\n"
                f"• **Записалось участников:** `{len(parts)}`"
            )
            rows = [AfishaSelectRow(afishas, self.selected_id), AfishaActionsRow(sel)]

        self.add_item(self.build_container("Creative • Управление афишами", body, self.caller, *rows))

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
# Afisha Cog
# ==============================================================================

class AfishaCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._reminder_loop.start()

    def cog_unload(self):
        self._reminder_loop.cancel()

    @tasks.loop(seconds=30)
    async def _reminder_loop(self):
        try:
            due = await list_due_afisha_reminders(lead_seconds=300)
            for af in due:
                await update_afisha(af["id"], reminded=1)
                guild = self.bot.get_guild(int(af["guild_id"]))
                if not guild:
                    continue
                participants = await get_afisha_participants(af["id"])
                vc_txt = f"\n• **Голосовой канал:** <#{af['voice_channel_id']}>" if af.get("voice_channel_id") else ""
                for uid in participants:
                    m = guild.get_member(uid)
                    spawn_background(
                        safe_send_dm(
                            m,
                            f"{guild.name} • Афиша скоро начнётся!",
                            f"Мероприятие **{af['title']}** начнётся <t:{int(af['starts_at'])}:R>!{vc_txt}",
                        ),
                        label="afisha_auto_remind",
                    )
        except Exception:
            traceback.print_exc()

    @_reminder_loop.before_loop
    async def _before_reminder(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="afisha-host", description="Создать и опубликовать афишу мероприятия")
    @app_commands.describe(
        category="Формат мероприятия",
        channel="Канал публикации (пусто = канал из /creative-settings или текущий)",
        create_voice="Автоматически создать голосовой канал для мероприятия",
    )
    @app_commands.choices(
        category=[
            app_commands.Choice(name="Кинопоказ", value="Кинопоказ"),
            app_commands.Choice(name="Концерт / Музыка", value="Концерт / Музыка"),
            app_commands.Choice(name="Творческий вечер", value="Творческий вечер"),
            app_commands.Choice(name="Стрим / Просмотр", value="Стрим / Просмотр"),
            app_commands.Choice(name="Конкурс / Интерактив", value="Конкурс / Интерактив"),
        ]
    )
    async def afisha_host_cmd(
        self,
        interaction: discord.Interaction,
        category: app_commands.Choice[str],
        channel: Optional[discord.TextChannel] = None,
        create_voice: bool = True,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        if not await is_creative_staff(interaction.user):
            return await send_error_card(interaction, "Нет доступа", "Публиковать афиши могут только сотрудники ветки **Creative**.")

        cfg = await get_creative_config(interaction.guild.id)
        target_ch = channel
        if target_ch is None and cfg.get("afisha_channel_id"):
            target_ch = interaction.guild.get_channel(int(cfg["afisha_channel_id"]))
        if target_ch is None:
            target_ch = interaction.channel
        if not isinstance(target_ch, (discord.TextChannel, discord.Thread)):
            return await send_error_card(interaction, "Ошибка", "Не найден текстовый канал для публикации афиши.")

        await interaction.response.send_modal(AfishaHostModal(category.value, target_ch, create_voice))

    @app_commands.command(name="afisha-manage", description="Управление активными и запланированными афишами")
    async def afisha_manage_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        if not await is_creative_staff(interaction.user):
            return await send_error_card(interaction, "Нет доступа", "Команда доступна только сотрудникам ветки **Creative**.")

        view = AfishaManageView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(AfishaCog(bot))
