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
    safe_send_dm,
    send_error_card,
    send_log_card,
    spawn_background,
)
from bots.events.db import (
    add_stage_question,
    create_stage_session,
    get_stage_config,
    get_stage_session,
    list_live_stages,
    list_stage_questions,
    mark_stage_question_answered,
    update_stage_config,
    update_stage_session,
)


def build_stage_card(stage: dict) -> discord.ui.LayoutView:
    sid = int(stage["id"])
    is_live = stage["status"] == "live"
    st_txt = f"🎙 **В эфире** (с <t:{int(stage['started_at'])}:t>)" if is_live else "🏁 **Трибуна завершена**"
    ch_txt = f"<#{stage['channel_id']}>" if stage.get("channel_id") else "—"

    body = (
        f"### 🎙 Трибуна #{sid} • {clean_inline(stage['title'])}\n"
        f"{stage['topic'] or 'Общение со слушателями и спикерами'}\n\n"
        f"• **Статус:** {st_txt}\n"
        f"• **Канал:** {ch_txt}\n"
        f"• **Ведущий:** <@{stage['host_id']}>\n\n"
        "-# Используйте `/stage-interact`, чтобы задать вопрос спикерам или запросить микрофон."
    )
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(discord.ui.TextDisplay(body), accent_color=None))
    return view


class StageSpeakerDecisionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_stg:(?P<act>allow|deny):(?P<sid>\d+):(?P<uid>\d+)",
):
    def __init__(self, act: str, sid: int, uid: int):
        self.act = act
        self.sid = sid
        self.uid = uid
        is_ok = act == "allow"
        super().__init__(
            discord.ui.Button(
                label="Выдать слово" if is_ok else "Отклонить",
                style=discord.ButtonStyle.success if is_ok else discord.ButtonStyle.danger,
                custom_id=f"noris_stg:{act}:{sid}:{uid}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(match["act"], int(match["sid"]), int(match["uid"]))

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return
        stage = await get_stage_session(self.sid)
        if not stage:
            return await send_error_card(interaction, "Не найдено", "Трибуна не найдена.")
        if interaction.user.id != int(stage["host_id"]) and not await has_category_access(guild, interaction.user, "stages"):
            return await send_error_card(interaction, "Нет доступа", "Выдавать слово может только ведущий трибуны или администратор.")

        member = guild.get_member(self.uid)
        ch = guild.get_channel(int(stage["channel_id"])) if stage.get("channel_id") else None
        if self.act == "allow" and member and ch:
            try:
                if isinstance(ch, discord.StageChannel):
                    await member.edit(suppress=False, reason=f"Спикер трибуны #{self.sid}")
                elif isinstance(ch, discord.VoiceChannel):
                    await ch.set_permissions(member, speak=True, connect=True)
            except (discord.Forbidden, discord.HTTPException):
                pass
            res_txt = f"✅ Ведущий {interaction.user.mention} выдал слово {member.mention}."
        else:
            res_txt = f"❌ Запрос на микрофон от <@{self.uid}> отклонён ({interaction.user.mention})."

        try:
            await interaction.edit_original_response(view=noris_card(f"Трибуна #{self.sid} • Запрос спикера", res_txt, member))
        except (discord.NotFound, discord.HTTPException):
            pass


# ==============================================================================
# /stage-host Modal
# ==============================================================================

class StageHostModal(discord.ui.Modal, title="Запустить трибуну"):
    title_in = discord.ui.TextInput(label="Название трибуны", placeholder="Например: Подкаст с администрацией", max_length=80)
    topic_in = discord.ui.TextInput(
        label="Тема и повестка",
        style=discord.TextStyle.paragraph,
        placeholder="О чём будем говорить на трибуне...",
        max_length=400,
    )

    def __init__(self, announce_ch: discord.abc.GuildChannel):
        super().__init__()
        self.announce_ch = announce_ch

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        guild = interaction.guild
        cfg = await get_stage_config(guild.id)
        cat = guild.get_channel(int(cfg["stage_category_id"])) if cfg.get("stage_category_id") else None

        ch = None
        overwrites = {
            guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True, mute_members=True, move_members=True),
            interaction.user: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, mute_members=True, move_members=True, manage_channels=True),
        }
        try:
            if "COMMUNITY" in guild.features:
                ch = await guild.create_stage_channel(
                    name=f"🎙 {self.title_in.value.strip()[:55]}",
                    category=cat if isinstance(cat, discord.CategoryChannel) else None,
                    overwrites=overwrites,
                    reason=f"Трибуна от {interaction.user}",
                )
                try:
                    await ch.create_instance(topic=self.title_in.value.strip()[:120])
                except (discord.Forbidden, discord.HTTPException):
                    pass
            else:
                overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=True, connect=True, speak=False)
                ch = await guild.create_voice_channel(
                    name=f"🎙 {self.title_in.value.strip()[:55]}",
                    category=cat if isinstance(cat, discord.CategoryChannel) else None,
                    overwrites=overwrites,
                    reason=f"Трибуна от {interaction.user}",
                )
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось создать канал трибуны.")

        stage = await create_stage_session(
            guild.id,
            interaction.user.id,
            self.title_in.value,
            self.topic_in.value,
            ch.id,
            self.announce_ch.id,
        )

        ping_rid = cfg.get("ping_role_id")
        ping_txt = f"<@&{ping_rid}>" if ping_rid else None
        try:
            msg = await self.announce_ch.send(
                content=ping_txt,
                view=build_stage_card(stage),
                allowed_mentions=discord.AllowedMentions(roles=True),
            )
            await update_stage_session(stage["id"], message_id=msg.id)
        except (discord.Forbidden, discord.HTTPException):
            pass

        await interaction.followup.send(
            view=noris_card(
                f"Трибуна #{stage['id']} запущена!",
                f"• **Канал:** {ch.mention}\n• **Анонс:** {self.announce_ch.mention}\n• Управление: `/stage-manage`.",
                interaction.user,
            ),
            ephemeral=True,
        )


# ==============================================================================
# /stage-manage Panel
# ==============================================================================

class StageEditTopicModal(discord.ui.Modal, title="Изменить тему трибуны"):
    topic_in = discord.ui.TextInput(label="Новая тема", style=discord.TextStyle.paragraph, max_length=400)

    def __init__(self, panel: "StageManageView", stage: dict):
        super().__init__()
        self.panel = panel
        self.stage = stage
        self.topic_in.default = (stage.get("topic") or "")[:400]

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        updated = await update_stage_session(int(self.stage["id"]), topic=self.topic_in.value.strip())
        if updated and updated.get("announce_channel_id") and updated.get("message_id"):
            ch = await resolve_sendable_channel(interaction.guild, int(updated["announce_channel_id"]))
            if ch:
                try:
                    msg = await ch.fetch_message(int(updated["message_id"]))
                    await msg.edit(view=build_stage_card(updated))
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass
        self.panel.notice = "Тема трибуны обновлена."
        await self.panel.refresh(interaction)


class StageSelectRow(discord.ui.ActionRow["StageManageView"]):
    def __init__(self, stages: list[dict], selected_id: int | None):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Выберите активную трибуну...",
            options=[
                discord.SelectOption(label=f"#{s['id']} • {s['title']}"[:100], value=str(s["id"]), default=(s["id"] == selected_id))
                for s in stages[:25]
            ],
        )
        sel.callback = self.on_sel
        self.add_item(sel)

    async def on_sel(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_id = int(interaction.data["values"][0])
        await self.view.refresh(interaction)


class StageManageButtonsRow(discord.ui.ActionRow["StageManageView"]):
    @discord.ui.button(label="Изменить тему", style=discord.ButtonStyle.secondary)
    async def on_topic(self, interaction: discord.Interaction, button: discord.ui.Button):
        st = await get_stage_session(self.view.selected_id)
        if st:
            await interaction.response.send_modal(StageEditTopicModal(self.view, st))

    @discord.ui.button(label="Вопросы зрителей", style=discord.ButtonStyle.primary)
    async def on_questions(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        qs = await list_stage_questions(self.view.selected_id)
        if not qs:
            self.view.notice = "Новых вопросов от слушателей пока нет."
        else:
            lines = [f"`#{q['id']}` <@{q['user_id']}>: {clean_inline(q['question'])}" for q in qs[:6]]
            self.view.notice = "**Вопросы слушателей:**\n" + "\n".join(lines)
        await self.view.refresh(interaction)

    @discord.ui.button(label="Завершить трибуну", style=discord.ButtonStyle.danger)
    async def on_end(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        st = await get_stage_session(self.view.selected_id)
        if not st:
            return
        updated = await update_stage_session(st["id"], status="ended", ended_at=int(time.time()))
        if st.get("channel_id"):
            ch = interaction.guild.get_channel(int(st["channel_id"]))
            if ch:
                try:
                    await ch.delete(reason=f"Трибуна #{st['id']} завершена {interaction.user}")
                except (discord.Forbidden, discord.HTTPException):
                    pass
        if updated and updated.get("announce_channel_id") and updated.get("message_id"):
            ach = await resolve_sendable_channel(interaction.guild, int(updated["announce_channel_id"]))
            if ach:
                try:
                    msg = await ach.fetch_message(int(updated["message_id"]))
                    await msg.edit(view=build_stage_card(updated))
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass
        cfg = await get_stage_config(interaction.guild.id)
        spawn_background(
            send_log_card(
                interaction.guild,
                cfg.get("log_channel_id"),
                f"Трибуна #{st['id']} завершена",
                f"• **Название:** {st['title']}\n• **Ведущий:** <@{st['host_id']}>\n• **Завершил:** {interaction.user.mention}",
                interaction.user,
            ),
            label="stage_end_log",
        )
        self.view.notice = f"Трибуна `#{st['id']}` завершена и канал удалён."
        self.view.selected_id = None
        await self.view.refresh(interaction)


class StageManageView(NorisLayout):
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
        stages = await list_live_stages(self.guild.id)
        if stages and not any(s["id"] == self.selected_id for s in stages):
            self.selected_id = stages[0]["id"]
        elif not stages:
            self.selected_id = None

        prefix = f"> {self.notice}\n\n" if self.notice else ""
        if not stages:
            body = f"{prefix}Активных трибун сейчас нет. Запустите новую через `/stage-host`."
            rows: list[discord.ui.ActionRow] = []
        else:
            st = next(s for s in stages if s["id"] == self.selected_id)
            qs = await list_stage_questions(st["id"])
            body = (
                f"{prefix}**Трибуна:** `#{st['id']}` **{st['title']}**\n"
                f"• **Канал:** <#{st['channel_id']}>\n"
                f"• **Ведущий:** <@{st['host_id']}> • **Начата:** <t:{int(st['started_at'])}:R>\n"
                f"• **Тема:** {clean_inline(st.get('topic'))}\n"
                f"• **Вопросов в очереди:** `{len(qs)}`"
            )
            rows = [StageSelectRow(stages, self.selected_id), StageManageButtonsRow()]
        self.add_item(self.build_container("Трибуны • Панель управления", body, self.caller, *rows))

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
# /stage-interact (listener interaction: ask question / request mic)
# ==============================================================================

class StageAskQuestionModal(discord.ui.Modal, title="Задать вопрос на трибуне"):
    q_in = discord.ui.TextInput(label="Ваш вопрос спикерам", style=discord.TextStyle.paragraph, max_length=400)

    def __init__(self, stage: dict):
        super().__init__()
        self.stage = stage

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        qid = await add_stage_question(int(self.stage["id"]), interaction.user.id, self.q_in.value)
        await interaction.followup.send(
            view=noris_card(
                f"Вопрос #{qid} отправлен",
                f"Ваш вопрос передан ведущему трибуны **{self.stage['title']}**.",
                interaction.user,
            ),
            ephemeral=True,
        )


class StageInteractView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, stage: dict):
        super().__init__(timeout=180)
        self.guild = guild
        self.caller = caller
        self.stage = stage

        body = (
            f"**Активная трибуна:** `#{stage['id']}` **{stage['title']}** (<#{stage['channel_id']}>)\n"
            f"• **Ведущий:** <@{stage['host_id']}>\n\n"
            "Выберите действие ниже:"
        )
        row = discord.ui.ActionRow()
        b_q = discord.ui.Button(label="Задать вопрос спикерам", emoji="❓", style=discord.ButtonStyle.primary)
        b_q.callback = self.on_ask
        b_mic = discord.ui.Button(label="Попросить микрофон", emoji="🖐", style=discord.ButtonStyle.secondary)
        b_mic.callback = self.on_mic
        row.add_item(b_q)
        row.add_item(b_mic)
        self.add_item(self.build_container("Трибуна • Интерактив слушателя", body, caller, row))

    async def on_ask(self, interaction: discord.Interaction):
        if interaction.user.id != self.caller.id:
            return
        await interaction.response.send_modal(StageAskQuestionModal(self.stage))

    async def on_mic(self, interaction: discord.Interaction):
        if interaction.user.id != self.caller.id:
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        cfg = await get_stage_config(self.guild.id)
        log_ch = await resolve_sendable_channel(self.guild, cfg.get("log_channel_id") or self.stage.get("announce_channel_id"))
        if log_ch:
            card = discord.ui.LayoutView(timeout=None)
            card.add_item(
                discord.ui.Container(
                    discord.ui.TextDisplay(
                        f"### 🖐 Запрос микрофона • Трибуна #{self.stage['id']}\n"
                        f"• **Слушатель:** {interaction.user.mention} (`{interaction.user.id}`)\n"
                        f"• **Ведущий:** <@{self.stage['host_id']}>"
                    ),
                    discord.ui.Separator(),
                    discord.ui.ActionRow(
                        StageSpeakerDecisionButton("allow", int(self.stage["id"]), interaction.user.id),
                        StageSpeakerDecisionButton("deny", int(self.stage["id"]), interaction.user.id),
                    ),
                    accent_color=None,
                )
            )
            try:
                await log_ch.send(view=card)
            except (discord.Forbidden, discord.HTTPException):
                pass
        await interaction.followup.send(
            view=noris_card("Запрос отправлен", "Ваша заявка на выступление передана ведущему трибуны.", interaction.user),
            ephemeral=True,
        )


# ==============================================================================
# /stages-settings Panel
# ==============================================================================

class StageCatPickRow(discord.ui.ActionRow["StagesSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.category], placeholder="Категория каналов трибун...")
    async def on_cat(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_stage_config(interaction.guild.id, stage_category_id=select.values[0].id)
        await self.view.refresh(interaction)


class StageAnnPickRow(discord.ui.ActionRow["StagesSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Канал анонсов трибун...")
    async def on_ann(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_stage_config(interaction.guild.id, announce_channel_id=select.values[0].id)
        await self.view.refresh(interaction)


class StageLogPickRow(discord.ui.ActionRow["StagesSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Канал логов и запросов микрофона...")
    async def on_log(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_stage_config(interaction.guild.id, log_channel_id=select.values[0].id)
        await self.view.refresh(interaction)


class StagePingRolePickRow(discord.ui.ActionRow["StagesSettingsView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Роль-пинг при старте трибуны...", min_values=1, max_values=1)
    async def on_role(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        if not select.values[0].is_default():
            await update_stage_config(interaction.guild.id, ping_role_id=select.values[0].id)
        await self.view.refresh(interaction)



class StageAutoForumRow(discord.ui.ActionRow["StagesSettingsView"]):
    @discord.ui.button(label="Автосоздать форум логов трибун", style=discord.ButtonStyle.success)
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
            forum = await guild.create_forum(name="логи-трибун", overwrites=overwrites, topic="Форум логов и запросов трибун • Noris")
            created = await forum.create_thread(name="Логи трибун и микрофонов", content="Ветка логов запусков, завершений и запросов спикеров.")
            await update_stage_config(guild.id, log_channel_id=created.thread.id)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось создать форум.")
        await self.view.refresh(interaction)


class StagesSettingsView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.caller.id

    async def build(self):
        self.clear_items()
        cfg = await get_stage_config(self.guild.id)
        cat_txt = f"<#{cfg['stage_category_id']}>" if cfg.get("stage_category_id") else "`Не задана`"
        ann_txt = f"<#{cfg['announce_channel_id']}>" if cfg.get("announce_channel_id") else "`Не задан`"
        log_txt = f"<#{cfg['log_channel_id']}>" if cfg.get("log_channel_id") else "`Не задан`"
        ping_txt = f"<@&{cfg['ping_role_id']}>" if cfg.get("ping_role_id") else "`Не задана`"
        body = (
            f"• **Категория трибун:** {cat_txt}\n"
            f"• **Канал анонсов:** {ann_txt}\n"
            f"• **Канал логов/запросов:** {log_txt}\n"
            f"• **Роль-пинг:** {ping_txt}"
        )
        self.add_item(
            self.build_container(
                "Трибуны • Настройки",
                body,
                self.caller,
                StageCatPickRow(),
                StageAnnPickRow(),
                StageLogPickRow(),
                StagePingRolePickRow(),
                StageAutoForumRow(),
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


class StagesCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="stage-host", description="Запустить новую трибуну с анонсом")
    @app_commands.describe(channel="Канал анонса (пусто = из /stages-settings или текущий)")
    @require_category("stages")
    async def stage_host_cmd(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        if not interaction.guild:
            return
        cfg = await get_stage_config(interaction.guild.id)
        target_ch = channel
        if target_ch is None and cfg.get("announce_channel_id"):
            target_ch = interaction.guild.get_channel(int(cfg["announce_channel_id"]))
        if target_ch is None:
            target_ch = interaction.channel
        if not isinstance(target_ch, (discord.TextChannel, discord.Thread)):
            return await send_error_card(interaction, "Ошибка", "Не найден текстовый канал для анонса.")
        await interaction.response.send_modal(StageHostModal(target_ch))

    @app_commands.command(name="stage-manage", description="Управление активными трибунами (тема, вопросы, завершение)")
    @require_category("stages")
    async def stage_manage_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = StageManageView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="stage-interact", description="Интерактив трибуны: задать вопрос спикерам или запросить микрофон")
    async def stage_interact_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        stages = await list_live_stages(interaction.guild.id)
        if not stages:
            return await send_error_card(interaction, "Нет активных трибун", "Сейчас на сервере нет запущенных трибун.")
        view = StageInteractView(interaction.guild, interaction.user, stages[0])
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="stages-settings", description="Настройки категорий, каналов и пингов трибун")
    @require_category("stages")
    async def stages_settings_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = StagesSettingsView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(StagesCog(bot))
