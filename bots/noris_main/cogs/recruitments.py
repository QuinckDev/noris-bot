import json
import re
from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import has_category_access, is_user_quarantined, require_category
from core.staff_engine.db import get_global_staff_config, update_global_staff_config
from core.style import (
    NorisLayout,
    clean_inline,
    noris_card,
    resolve_sendable_channel,
    safe_defer,
    safe_send_dm,
    send_error_card,
    spawn_background,
)
from bots.noris_main.db import (
    create_activity_request,
    create_recruitment_application,
    decide_activity_request,
    decide_application,
    ensure_recruitment_branches,
    get_activity_request,
    get_application,
    get_main_settings,
    get_recruitment_branch,
    list_activity_requests,
    set_activity_request_message,
    set_application_message,
    update_main_settings,
    update_recruitment_branch,
)

ACTIVITY_META = {
    "closes": {
        "title": "Клозы (Closes)",
        "perm": "closes",
        "manage_perm": "closemod_manage",
        "channel_col": "closes_requests_channel_id",
        "placeholder": "Например: Клоз по Valorant 5x5 в 20:00 МСК",
    },
    "events": {
        "title": "Ивенты (Events)",
        "perm": "events",
        "manage_perm": "eventsmod_manage",
        "channel_col": "events_requests_channel_id",
        "placeholder": "Например: Ивент «Бункер» или «Своя игра»",
    },
    "mafia": {
        "title": "Мафия (Mafia)",
        "perm": "mafia",
        "manage_perm": "mafiamod_manage",
        "channel_col": "mafia_requests_channel_id",
        "placeholder": "Например: Классическая Мафия на 10 человек",
    },
}


def build_application_card(
    applicant: discord.abc.User,
    branch: dict,
    app_rec: dict,
    *,
    reviewer: discord.abc.User | None = None,
) -> discord.ui.LayoutView:
    app_id = int(app_rec["id"])
    status = app_rec["status"]
    answers = json.loads(app_rec.get("answers") or "[]")

    ans_lines = []
    for q, a in answers:
        ans_lines.append(f"**{clean_inline(q)}:**\n{a}")
    ans_block = "\n\n".join(ans_lines) or "—"

    if status == "pending":
        st_line = "⏳ **На рассмотрении**"
    elif status == "approved":
        rev = reviewer.mention if reviewer else f"<@{app_rec.get('reviewer_id')}>"
        st_line = f"✅ **Одобрено** ({rev})"
    else:
        rev = reviewer.mention if reviewer else f"<@{app_rec.get('reviewer_id')}>"
        st_line = f"❌ **Отклонено** ({rev})"

    header = (
        f"### Заявка в стафф #{app_id} • {branch['title']}\n"
        f"• **Кандидат:** {applicant.mention} (`{applicant.name}` • `{applicant.id}`)\n"
        f"• **Подана:** <t:{int(app_rec['created_at'])}:f>\n"
        f"• **Статус:** {st_line}"
    )

    items: list[discord.ui.Item] = [
        discord.ui.Section(
            discord.ui.TextDisplay(header),
            accessory=discord.ui.Thumbnail(applicant.display_avatar.url),
        ),
        discord.ui.Separator(),
        discord.ui.TextDisplay(ans_block),
    ]

    if status == "pending":
        items.append(discord.ui.Separator())
        items.append(
            discord.ui.ActionRow(
                RecruitmentDecisionButton("approve", app_id),
                RecruitmentDecisionButton("reject", app_id),
            )
        )

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


class RecruitmentApplyModal(discord.ui.Modal):
    def __init__(self, branch: dict):
        super().__init__(title=f"Заявка на {branch['title']}"[:45])
        self.branch = branch
        self.q_age = discord.ui.TextInput(label="1. Ваше имя и возраст", placeholder="Например: Алексей, 18", max_length=60)
        self.q_tz = discord.ui.TextInput(label="2. Часовой пояс и средний онлайн в день", placeholder="МСК, 3–4 часа в день", max_length=100)
        self.q_exp = discord.ui.TextInput(
            label="3. Есть ли опыт на похожих должностях?",
            style=discord.TextStyle.paragraph,
            max_length=400,
        )
        self.q_why = discord.ui.TextInput(
            label="4. Почему хотите попасть на эту ветку?",
            style=discord.TextStyle.paragraph,
            max_length=400,
        )
        for item in (self.q_age, self.q_tz, self.q_exp, self.q_why):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        guild = interaction.guild
        if not guild:
            return

        fresh = await get_recruitment_branch(guild.id, self.branch["branch_key"])
        if not fresh or not fresh["is_open"]:
            return await send_error_card(interaction, "Набор закрыт", "Набор на эту ветку сейчас закрыт.")

        settings = await get_main_settings(guild.id)
        log_ch_id = fresh.get("log_channel_id") or settings.get("recruitment_log_channel_id")
        target_ch = await resolve_sendable_channel(guild, log_ch_id)
        if target_ch is None:
            return await send_error_card(
                interaction,
                "Канал заявок не настроен",
                "Администрация ещё не указала канал для приёма заявок в `/recruitments-settings`.",
            )

        answers = [
            ("Имя и возраст", self.q_age.value.strip()),
            ("Часовой пояс и онлайн", self.q_tz.value.strip()),
            ("Опыт", self.q_exp.value.strip()),
            ("Мотивация", self.q_why.value.strip()),
        ]
        app_rec = await create_recruitment_application(guild.id, interaction.user.id, fresh["branch_key"], answers)
        card = build_application_card(interaction.user, fresh, app_rec)

        ping_rid = fresh.get("ping_role_id") or settings.get("recruitment_ping_role_id")
        ping_content = f"<@&{ping_rid}>" if ping_rid else None
        try:
            msg = await target_ch.send(
                content=ping_content,
                view=card,
                allowed_mentions=discord.AllowedMentions(roles=True),
            )
            await set_application_message(app_rec["id"], target_ch.id, msg.id)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка отправки", "Не удалось отправить заявку в канал рассмотрения.")

        await interaction.followup.send(
            view=noris_card(
                f"Заявка #{app_rec['id']} отправлена!",
                f"Ваша анкета на ветку **{fresh['title']}** передана кураторам. Ожидайте уведомления в личные сообщения.",
                interaction.user,
            ),
            ephemeral=True,
        )


class RecruitmentApplyButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_rec:apply:(?P<branch>[a-z0-9_]+)",
):
    def __init__(self, branch_key: str, label: str | None = None):
        self.branch_key = branch_key
        super().__init__(
            discord.ui.Button(
                label=(label or branch_key.title())[:80],
                style=discord.ButtonStyle.secondary,
                custom_id=f"noris_rec:apply:{branch_key}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(match["branch"], label=item.label)

    async def callback(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        branch = await get_recruitment_branch(interaction.guild.id, self.branch_key)
        if not branch or not branch["is_open"]:
            return await send_error_card(interaction, "Набор закрыт", "Набор на выбранную ветку временно закрыт.")
        await interaction.response.send_modal(RecruitmentApplyModal(branch))


class RecruitmentDecisionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_rec:(?P<action>approve|reject):(?P<app_id>\d+)",
):
    def __init__(self, action: str, app_id: int):
        self.action = action
        self.app_id = app_id
        is_ok = action == "approve"
        super().__init__(
            discord.ui.Button(
                label="Одобрить" if is_ok else "Отклонить",
                style=discord.ButtonStyle.success if is_ok else discord.ButtonStyle.danger,
                custom_id=f"noris_rec:{action}:{app_id}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(match["action"], int(match["app_id"]))

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return
        if not await has_category_access(guild, interaction.user, "recruitments"):
            return await send_error_card(interaction, "Нет доступа", "Рассматривать анкеты могут пользователи с правом `recruitments`.")

        approve = self.action == "approve"
        updated = await decide_application(self.app_id, approve=approve, reviewer_id=interaction.user.id)
        if not updated:
            return await send_error_card(interaction, "Уже рассмотрено", "Эта заявка уже была обработана.")

        branch = await get_recruitment_branch(guild.id, updated["branch_key"]) or {"title": updated["branch_key"]}
        uid = int(updated["user_id"])
        applicant = guild.get_member(uid)
        if applicant is None:
            try:
                applicant = await interaction.client.fetch_user(uid)
            except (discord.NotFound, discord.HTTPException):
                applicant = interaction.user

        try:
            await interaction.edit_original_response(
                view=build_application_card(applicant, branch, updated, reviewer=interaction.user)
            )
        except (discord.NotFound, discord.HTTPException):
            pass

        dm_title = f"{guild.name} • Заявка #{self.app_id} {'одобрена!' if approve else 'отклонена'}"
        dm_body = (
            f"Ваша анкета на ветку **{branch['title']}** была **{'одобрена' if approve else 'отклонена'}** куратором {interaction.user.mention}."
        )
        spawn_background(safe_send_dm(applicant, dm_title, dm_body), label="recruitment_dm")


def build_recruitment_panel_view(branches: list[dict], custom_text: str | None = None) -> discord.ui.LayoutView:
    open_branches = [b for b in branches if b["is_open"]]
    lines = [custom_text.strip() if custom_text else "Выберите интересующую ветку стаффа и заполните короткую анкету:", ""]
    for b in branches:
        badge = "🟢 Открыт" if b["is_open"] else "🔴 Закрыт"
        lines.append(f"• **{b['title']}** ({badge}) — {b['description']}")

    items: list[discord.ui.Item] = [
        discord.ui.TextDisplay("### 📋 Набор в команду сервера • Noris"),
        discord.ui.TextDisplay("\n".join(lines)),
    ]
    if open_branches:
        items.append(discord.ui.Separator())
        for i in range(0, len(open_branches), 3):
            chunk = open_branches[i : i + 3]
            items.append(
                discord.ui.ActionRow(
                    *[RecruitmentApplyButton(b["branch_key"], label=f"Подать: {b['title']}") for b in chunk]
                )
            )

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


def build_activity_request_card(
    author: discord.abc.User,
    req: dict,
    *,
    reviewer: discord.abc.User | None = None,
) -> discord.ui.LayoutView:
    meta = ACTIVITY_META[req["category"]]
    req_id = int(req["id"])
    status = req["status"]
    if status == "pending":
        st_line = "⏳ **На рассмотрении**"
    elif status == "approved":
        rev = reviewer.mention if reviewer else f"<@{req.get('reviewer_id')}>"
        st_line = f"✅ **Одобрено** ({rev})"
    else:
        rev = reviewer.mention if reviewer else f"<@{req.get('reviewer_id')}>"
        st_line = f"❌ **Отклонено** ({rev})"

    body = (
        f"### Запрос ({meta['title']}) #{req_id}\n"
        f"**{clean_inline(req['title'])}**\n\n"
        f"{req['details']}\n\n"
        f"• **Автор:** {author.mention} (`{author.id}`)\n"
        f"• **Подан:** <t:{int(req['created_at'])}:f>\n"
        f"• **Статус:** {st_line}"
    )

    items: list[discord.ui.Item] = [
        discord.ui.Section(
            discord.ui.TextDisplay(body),
            accessory=discord.ui.Thumbnail(author.display_avatar.url),
        )
    ]
    if status == "pending":
        items.append(discord.ui.Separator())
        items.append(
            discord.ui.ActionRow(
                ActivityRequestDecisionButton("approve", req_id),
                ActivityRequestDecisionButton("reject", req_id),
            )
        )

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


class ActivityRequestDecisionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_req:(?P<action>approve|reject):(?P<req_id>\d+)",
):
    def __init__(self, action: str, req_id: int):
        self.action = action
        self.req_id = req_id
        is_ok = action == "approve"
        super().__init__(
            discord.ui.Button(
                label="Одобрить" if is_ok else "Отклонить",
                style=discord.ButtonStyle.success if is_ok else discord.ButtonStyle.danger,
                custom_id=f"noris_req:{action}:{req_id}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(match["action"], int(match["req_id"]))

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return

        req = await get_activity_request(self.req_id)
        if not req:
            return await send_error_card(interaction, "Не найдено", "Запрос не найден.")
        meta = ACTIVITY_META[req["category"]]
        has_access = (
            await has_category_access(guild, interaction.user, "recruitments")
            or await has_category_access(guild, interaction.user, meta["perm"])
            or await has_category_access(guild, interaction.user, meta["manage_perm"])
        )
        if not has_access:
            return await send_error_card(interaction, "Нет доступа", "Рассматривать запросы могут только кураторы направления.")

        approve = self.action == "approve"
        updated = await decide_activity_request(self.req_id, approve=approve, reviewer_id=interaction.user.id)
        if not updated:
            return await send_error_card(interaction, "Уже обработано", "Этот запрос уже был рассмотрен.")

        author = guild.get_member(int(updated["user_id"])) or interaction.user
        try:
            await interaction.edit_original_response(
                view=build_activity_request_card(author, updated, reviewer=interaction.user)
            )
        except (discord.NotFound, discord.HTTPException):
            pass

        spawn_background(
            safe_send_dm(
                author,
                f"{guild.name} • Запрос #{self.req_id} ({meta['title']})",
                f"Ваш запрос **{updated['title']}** был **{'одобрен' if approve else 'отклонён'}** ({interaction.user.mention}).",
            ),
            label="activity_req_dm",
        )


class SubmitActivityRequestModal(discord.ui.Modal):
    def __init__(self, category: str):
        meta = ACTIVITY_META[category]
        super().__init__(title=f"Запрос: {meta['title']}"[:45])
        self.category = category
        self.title_in = discord.ui.TextInput(label="Тема / игра / формат", placeholder=meta["placeholder"][:100], max_length=100)
        self.details_in = discord.ui.TextInput(
            label="Подробности (время, правила, пожелания)",
            style=discord.TextStyle.paragraph,
            max_length=600,
        )
        self.add_item(self.title_in)
        self.add_item(self.details_in)

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        guild = interaction.guild
        meta = ACTIVITY_META[self.category]
        settings = await get_main_settings(guild.id)
        target_ch = await resolve_sendable_channel(guild, settings.get(meta["channel_col"]))
        if target_ch is None:
            return await send_error_card(
                interaction,
                "Канал запросов не настроен",
                f"Настройте канал запросов **{meta['title']}** в `/staff-settings`.",
            )

        req = await create_activity_request(guild.id, interaction.user.id, self.category, self.title_in.value, self.details_in.value)
        card = build_activity_request_card(interaction.user, req)
        try:
            msg = await target_ch.send(view=card)
            await set_activity_request_message(req["id"], target_ch.id, msg.id)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка отправки", f"Не удалось отправить запрос в {target_ch.mention}.")

        await interaction.followup.send(
            view=noris_card(
                f"Запрос #{req['id']} отправлен",
                f"Ваш запрос по направлению **{meta['title']}** отправлен ведущим в {target_ch.mention}.",
                interaction.user,
            ),
            ephemeral=True,
        )


class RecBranchSelectRow(discord.ui.ActionRow["RecruitmentsSettingsView"]):
    def __init__(self, branches: list[dict], current_key: str):
        super().__init__()
        sel = discord.ui.Select(
            placeholder="Выберите ветку для настройки...",
            options=[
                discord.SelectOption(
                    label=f"{b['title']} ({'Открыт' if b['is_open'] else 'Закрыт'})",
                    value=b["branch_key"],
                    default=(b["branch_key"] == current_key),
                )
                for b in branches[:25]
            ],
        )
        sel.callback = self.on_pick
        self.add_item(sel)

    async def on_pick(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_branch = interaction.data["values"][0]
        await self.view.refresh(interaction)


class RecChannelSelectRow(discord.ui.ActionRow["RecruitmentsSettingsView"]):
    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.text],
        placeholder="Канал анкет для выбранной ветки...",
    )
    async def on_ch(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_recruitment_branch(interaction.guild.id, self.view.selected_branch, log_channel_id=select.values[0].id)
        await self.view.refresh(interaction)


class RecPingRoleSelectRow(discord.ui.ActionRow["RecruitmentsSettingsView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Роль-пинг для выбранной ветки...", min_values=1, max_values=1)
    async def on_role(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        role = select.values[0]
        if role.is_default():
            return await send_error_card(interaction, "Ошибка", "Нельзя выбрать `@everyone`.")
        await update_recruitment_branch(interaction.guild.id, self.view.selected_branch, ping_role_id=role.id)
        await self.view.refresh(interaction)


class RecToggleBtnRow(discord.ui.ActionRow["RecruitmentsSettingsView"]):
    def __init__(self, is_open: bool):
        super().__init__()
        b = discord.ui.Button(
            label="Закрыть набор" if is_open else "Открыть набор",
            style=discord.ButtonStyle.danger if is_open else discord.ButtonStyle.success,
        )
        b.callback = self.on_toggle
        self.add_item(b)

    async def on_toggle(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        br = await get_recruitment_branch(interaction.guild.id, self.view.selected_branch)
        if br:
            await update_recruitment_branch(interaction.guild.id, self.view.selected_branch, is_open=(0 if br["is_open"] else 1))
        await self.view.refresh(interaction)


class RecruitmentsSettingsView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.selected_branch = "moderator"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        return True

    async def build(self):
        self.clear_items()
        branches = await ensure_recruitment_branches(self.guild.id)
        cur = next((b for b in branches if b["branch_key"] == self.selected_branch), branches[0])
        self.selected_branch = cur["branch_key"]

        lines = [f"**Редактируемая ветка:** `{cur['title']}`", ""]
        for b in branches:
            st = "🟢 Открыт" if b["is_open"] else "🔴 Закрыт"
            ch = f"<#{b['log_channel_id']}>" if b.get("log_channel_id") else "`По умолчанию`"
            pr = f"<@&{b['ping_role_id']}>" if b.get("ping_role_id") else "`Нет`"
            lines.append(f"• **{b['title']}** ({st}) • Канал: {ch} • Пинг: {pr}")

        self.add_item(
            self.build_container(
                "Наборы • Настройка веток",
                "\n".join(lines),
                self.caller,
                RecBranchSelectRow(branches, self.selected_branch),
                RecChannelSelectRow(),
                RecPingRoleSelectRow(),
                RecToggleBtnRow(bool(cur["is_open"])),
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


STAFF_GLOBAL_CHANNELS = [
    ("recruitment_log_channel_id", "Общий канал анкет наборов (по умолчанию)"),
    ("closes_requests_channel_id", "Канал запросов на клозы (/closes-requests)"),
    ("events_requests_channel_id", "Канал запросов на ивенты (/events-requests)"),
    ("mafia_requests_channel_id", "Канал запросов на мафию (/mafia-requests)"),
]

STAFF_GLOBAL_ROLES = [
    ("global_staff_role_id", "Общая роль Staff (выдаётся при назначении на любую ветку)"),
    ("verify_male_role_id", "Верификация: Парень (для /verify-many)"),
    ("verify_female_role_id", "Верификация: Девушка (для /verify-many)"),
    ("verify_unverify_role_id", "Верификация: Unverify (снимается в /verify-many)"),
    ("recruitment_ping_role_id", "Общая роль-пинг для анкет наборов"),
]


class StaffGlobalSlotRow(discord.ui.ActionRow["StaffGlobalSettingsView"]):
    def __init__(self, mode: str, selected: str):
        super().__init__()
        opts = STAFF_GLOBAL_CHANNELS if mode == "channels" else STAFF_GLOBAL_ROLES
        sel = discord.ui.Select(
            placeholder="Выберите параметр...",
            options=[discord.SelectOption(label=lbl, value=k, default=(k == selected)) for k, lbl in opts],
        )
        sel.callback = self.on_slot
        self.add_item(sel)

    async def on_slot(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_slot = interaction.data["values"][0]
        await self.view.refresh(interaction)


class StaffGlobalChannelPickRow(discord.ui.ActionRow["StaffGlobalSettingsView"]):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Назначить текстовый канал...")
    async def on_pick(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_main_settings(interaction.guild.id, **{self.view.selected_slot: select.values[0].id})
        await self.view.refresh(interaction)


class StaffGlobalRolePickRow(discord.ui.ActionRow["StaffGlobalSettingsView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Назначить роль...", min_values=1, max_values=1)
    async def on_pick(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        role = select.values[0]
        if role.is_default():
            return await send_error_card(interaction, "Ошибка", "Нельзя выбрать `@everyone`.")
        if self.view.selected_slot == "global_staff_role_id":
            await update_global_staff_config(interaction.guild.id, global_staff_role_id=role.id)
        else:
            await update_main_settings(interaction.guild.id, **{self.view.selected_slot: role.id})
        await self.view.refresh(interaction)


class StaffGlobalSwitchRow(discord.ui.ActionRow["StaffGlobalSettingsView"]):
    def __init__(self, mode: str):
        super().__init__()
        b_ch = discord.ui.Button(label="Каналы заявок", style=discord.ButtonStyle.primary if mode == "channels" else discord.ButtonStyle.secondary)
        b_ch.callback = self.to_ch
        b_rl = discord.ui.Button(label="Роли (/verify-many и пинги)", style=discord.ButtonStyle.primary if mode == "roles" else discord.ButtonStyle.secondary)
        b_rl.callback = self.to_rl
        self.add_item(b_ch)
        self.add_item(b_rl)

    async def to_ch(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.mode = "channels"
        self.view.selected_slot = STAFF_GLOBAL_CHANNELS[0][0]
        await self.view.refresh(interaction)

    async def to_rl(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.mode = "roles"
        self.view.selected_slot = STAFF_GLOBAL_ROLES[0][0]
        await self.view.refresh(interaction)


class StaffGlobalSettingsView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.mode = "channels"
        self.selected_slot = STAFF_GLOBAL_CHANNELS[0][0]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        return True

    async def build(self):
        self.clear_items()
        st = await get_main_settings(self.guild.id)

        if self.mode == "channels":
            lines = [f"**Слот:** `{dict(STAFF_GLOBAL_CHANNELS).get(self.selected_slot, '—')}`", ""]
            for k, lbl in STAFF_GLOBAL_CHANNELS:
                val = f"<#{st[k]}>" if st.get(k) else "`Не задан`"
                lines.append(f"• **{lbl}:** {val}")
            rows = [
                StaffGlobalSwitchRow(self.mode),
                StaffGlobalSlotRow(self.mode, self.selected_slot),
                StaffGlobalChannelPickRow(),
            ]
        else:
            gcfg = await get_global_staff_config(self.guild.id)
            lines = [f"**Слот:** `{dict(STAFF_GLOBAL_ROLES).get(self.selected_slot, '—')}`", ""]
            for k, lbl in STAFF_GLOBAL_ROLES:
                rid = gcfg.get("global_staff_role_id") if k == "global_staff_role_id" else st.get(k)
                val = f"<@&{rid}>" if rid else "`Не задана`"
                lines.append(f"• **{lbl}:** {val}")
            rows = [
                StaffGlobalSwitchRow(self.mode),
                StaffGlobalSlotRow(self.mode, self.selected_slot),
                StaffGlobalRolePickRow(),
            ]

        self.add_item(self.build_container("Noris • Общие настройки стаффа", "\n".join(lines), self.caller, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class RecruitmentsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="recruitments-settings", description="Настройка наборов в стафф по веткам")
    @require_category("recruitments")
    async def recruitments_settings_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = RecruitmentsSettingsView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="recruitments-message", description="Опубликовать интерактивную панель набора в стафф")
    @app_commands.describe(
        channel="Канал публикации (пусто = текущий канал)",
        intro="Приветственный текст панели (опционально)",
    )
    @require_category("recruitments")
    async def recruitments_message_cmd(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        intro: Optional[str] = None,
    ):
        if not interaction.guild:
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        target_ch = channel or interaction.channel
        if not isinstance(target_ch, (discord.TextChannel, discord.Thread)):
            return await send_error_card(interaction, "Ошибка", "Нельзя опубликовать панель в этом канале.")
        branches = await ensure_recruitment_branches(interaction.guild.id)
        view = build_recruitment_panel_view(branches, intro)
        try:
            await target_ch.send(view=view)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", f"Не удалось отправить панель в {target_ch.mention}.")
        await interaction.followup.send(
            view=noris_card("Панель набора опубликована", f"Сообщение с кнопками анкет отправлено в {target_ch.mention}.", interaction.user),
            ephemeral=True,
        )

    @app_commands.command(name="staff-settings", description="Общие настройки стаффа, заявок и ролей верификации")
    @require_category("recruitments")
    async def staff_settings_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = StaffGlobalSettingsView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    async def _handle_activity_request_cmd(self, interaction: discord.Interaction, category: str, mode: str):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")

        if mode == "submit":
            return await interaction.response.send_modal(SubmitActivityRequestModal(category))

        if not await safe_defer(interaction, ephemeral=True):
            return
        meta = ACTIVITY_META[category]
        reqs = await list_activity_requests(interaction.guild.id, category, pending_only=False)
        if not reqs:
            body = f"Запросов по направлению **{meta['title']}** пока нет."
        else:
            st_icons = {"pending": "⏳", "approved": "✅", "rejected": "❌"}
            lines = [
                f"{st_icons.get(r['status'], '•')} `#{r['id']}` **{clean_inline(r['title'])}** — <@{r['user_id']}> (<t:{int(r['created_at'])}:d>)"
                for r in reqs[:12]
            ]
            body = "\n".join(lines)
        await interaction.followup.send(
            view=noris_card(f"Запросы • {meta['title']}", body, interaction.user),
            ephemeral=True,
        )

    @app_commands.command(name="closes-requests", description="Подать или посмотреть запросы на проведение клозов")
    @app_commands.describe(mode="Подать новый запрос или посмотреть список последних запросов")
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="Подать запрос на клоз", value="submit"),
            app_commands.Choice(name="Список последних запросов", value="list"),
        ]
    )
    async def closes_requests_cmd(self, interaction: discord.Interaction, mode: str = "submit"):
        await self._handle_activity_request_cmd(interaction, "closes", mode)

    @app_commands.command(name="events-requests", description="Подать или посмотреть запросы на проведение ивентов")
    @app_commands.describe(mode="Подать новый запрос или посмотреть список последних запросов")
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="Подать запрос на ивент", value="submit"),
            app_commands.Choice(name="Список последних запросов", value="list"),
        ]
    )
    async def events_requests_cmd(self, interaction: discord.Interaction, mode: str = "submit"):
        await self._handle_activity_request_cmd(interaction, "events", mode)

    @app_commands.command(name="mafia-requests", description="Подать или посмотреть запросы на проведение игры в Мафию")
    @app_commands.describe(mode="Подать новый запрос или посмотреть список последних запросов")
    @app_commands.choices(
        mode=[
            app_commands.Choice(name="Подать запрос на Мафию", value="submit"),
            app_commands.Choice(name="Список последних запросов", value="list"),
        ]
    )
    async def mafia_requests_cmd(self, interaction: discord.Interaction, mode: str = "submit"):
        await self._handle_activity_request_cmd(interaction, "mafia", mode)


async def setup(bot: commands.Bot):
    await bot.add_cog(RecruitmentsCog(bot))
