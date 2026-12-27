import re
import discord
from discord import app_commands
from discord.ext import commands
from core.database import db_session
from core.permissions import has_category_access, require_category
from core.style import NorisLayout, safe_defer, send_error_card
from bots.antinuke.constants import ACTIONS
from bots.antinuke.db import (
    DB_NAME,
    DEFAULT_GROUP_NAME,
    ensure_everyone_group,
    get_config,
    get_protected_roles,
    remove_members_from_groups,
    update_config,
)


class CreateGroupModal(discord.ui.Modal, title="Создать группу Antinuke"):
    name_input = discord.ui.TextInput(label="Название группы (например: admins)", max_length=32)
    window_input = discord.ui.TextInput(
        label="Окно сброса предупреждений (в минутах)",
        default="60",
        max_length=6,
    )

    def __init__(self, panel: "AntinukePanelView"):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        name = self.name_input.value.strip().lower()
        try:
            minutes = max(1, int(self.window_input.value.strip()))
        except ValueError:
            minutes = 60

        async with db_session(DB_NAME) as db:
            await db.execute(
                "INSERT OR IGNORE INTO groups (guild_id, name, window_seconds) VALUES (?, ?, ?)",
                (interaction.guild.id, name, minutes * 60),
            )
            await db.commit()
        await self.panel.refresh(interaction)


class EditWindowModal(discord.ui.Modal, title="Окно сброса предупреждений"):
    window_input = discord.ui.TextInput(label="Новое окно сброса (в минутах)", placeholder="60", max_length=6)

    def __init__(self, panel: "AntinukePanelView"):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        try:
            minutes = max(1, int(self.window_input.value.strip()))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Введи целое число минут больше 0.")

        async with db_session(DB_NAME) as db:
            await db.execute(
                "UPDATE groups SET window_seconds = ? WHERE id = ?",
                (minutes * 60, self.panel.selected_group_id),
            )
            await db.commit()
        await self.panel.refresh(interaction)


class SetLimitModal(discord.ui.Modal, title="Задать лимит действий"):
    limit_input = discord.ui.TextInput(
        label="Максимум действий до карантина (например: 20)",
        placeholder="20",
        max_length=4,
    )

    def __init__(self, panel: "AntinukePanelView"):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        try:
            limit_val = max(1, int(self.limit_input.value.strip()))
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Введи целое число больше 0.")

        async with db_session(DB_NAME) as db:
            await db.execute(
                """
                INSERT OR REPLACE INTO group_rules (group_id, action_type, mode, limit_count)
                VALUES (?, ?, 'limit', ?)
                """,
                (self.panel.selected_group_id, self.panel.selected_action, limit_val),
            )
            await db.commit()
        await self.panel.refresh(interaction)


class QuarantineRoleModal(discord.ui.Modal, title="Указать роль карантина"):
    role_id_input = discord.ui.TextInput(label="ID роли карантина", placeholder="123456789012345678", max_length=32)

    def __init__(self, panel: "AntinukePanelView"):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        raw = re.sub(r"\D", "", self.role_id_input.value)
        if not raw:
            return await send_error_card(interaction, "Ошибка", "Укажи корректный числовой ID роли.")

        role = interaction.guild.get_role(int(raw))
        if not role:
            return await send_error_card(interaction, "Ошибка", "Роль с таким ID не найдена на сервере.")
        if role.is_default() or role.managed:
            return await send_error_card(interaction, "Ошибка", "Нельзя выбрать @everyone или интеграционную роль.")
        if role >= interaction.guild.me.top_role:
            return await send_error_card(
                interaction,
                "Ошибка иерархии",
                f"Роль {role.mention} находится выше или на одном уровне с ролью бота. Подними роль бота выше неё.",
            )
        await update_config(interaction.guild.id, quarantine_role_id=role.id)
        await self.panel.refresh(interaction)


class TabSelectRow(discord.ui.ActionRow["AntinukePanelView"]):
    @discord.ui.select(
        placeholder="Раздел панели...",
        options=[
            discord.SelectOption(label="1. Группы, участники и роли", value="groups"),
            discord.SelectOption(label="2. Настройка лимитов действий", value="rules"),
            discord.SelectOption(label="3. Запрещённые роли", value="protected"),
            discord.SelectOption(label="4. Карантин и логи", value="settings"),
        ],
    )
    async def change_tab(self, interaction: discord.Interaction, select: discord.ui.Select):
        if not await safe_defer(interaction):
            return
        self.view.tab = select.values[0]
        await self.view.refresh(interaction)


class GroupSelectRow(discord.ui.ActionRow["AntinukePanelView"]):
    def __init__(self, groups: list[dict], current_id: int | None):
        super().__init__()
        options = [
            discord.SelectOption(
                label=f"{g['name']} (окно {g['window_seconds'] // 60} мин.)",
                value=str(g["id"]),
                default=(g["id"] == current_id),
            )
            for g in groups[:25]
        ] or [discord.SelectOption(label="Групп пока нет", value="none")]

        sel = discord.ui.Select(placeholder="Выбрать группу...", options=options, disabled=(not groups))
        sel.callback = self.on_select
        self.add_item(sel)

    async def on_select(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        val = interaction.data["values"][0]
        if val != "none":
            self.view.selected_group_id = int(val)
        await self.view.refresh(interaction)


class GroupMembersRow(discord.ui.ActionRow["AntinukePanelView"]):
    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Добавить / убрать участника из группы...")
    async def toggle_member(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        if not await safe_defer(interaction):
            return
        if not self.view.selected_group_id:
            return

        user = select.values[0]
        if interaction.guild.get_member(user.id) is None:
            await remove_members_from_groups(interaction.guild.id, [user.id])
            return await send_error_card(interaction, "Ошибка", "Этого пользователя нет на сервере.")

        async with db_session(DB_NAME) as db:
            async with db.execute(
                "SELECT group_id FROM group_members WHERE guild_id = ? AND user_id = ?",
                (interaction.guild.id, user.id),
            ) as cur:
                existing = await cur.fetchone()

            if existing and existing["group_id"] == self.view.selected_group_id:
                await db.execute(
                    "DELETE FROM group_members WHERE guild_id = ? AND user_id = ?",
                    (interaction.guild.id, user.id),
                )
            else:
                await db.execute(
                    "INSERT OR REPLACE INTO group_members (guild_id, group_id, user_id) VALUES (?, ?, ?)",
                    (interaction.guild.id, self.view.selected_group_id, user.id),
                )
            await db.commit()
        await self.view.refresh(interaction)


class GroupRolesRow(discord.ui.ActionRow["AntinukePanelView"]):
    @discord.ui.select(
        cls=discord.ui.RoleSelect,
        placeholder="Добавить / убрать роль в группе...",
        min_values=1,
        max_values=10,
    )
    async def toggle_role(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        if not self.view.selected_group_id:
            return

        valid_roles = [r for r in select.values if not r.is_default()]
        if not valid_roles:
            return await send_error_card(
                interaction,
                "Ошибка",
                "Роль `@everyone` нельзя добавить в кастомную группу — для неё уже действует базовая группа `everyone`.",
            )

        async with db_session(DB_NAME) as db:
            for role in valid_roles:
                async with db.execute(
                    "SELECT group_id FROM group_roles WHERE guild_id = ? AND role_id = ?",
                    (interaction.guild.id, role.id),
                ) as cur:
                    existing = await cur.fetchone()

                if existing and existing["group_id"] == self.view.selected_group_id:
                    await db.execute(
                        "DELETE FROM group_roles WHERE guild_id = ? AND role_id = ?",
                        (interaction.guild.id, role.id),
                    )
                else:
                    await db.execute(
                        "INSERT OR REPLACE INTO group_roles (guild_id, group_id, role_id) VALUES (?, ?, ?)",
                        (interaction.guild.id, self.view.selected_group_id, role.id),
                    )
            await db.commit()
        await self.view.refresh(interaction)


class GroupButtonsRow(discord.ui.ActionRow["AntinukePanelView"]):
    def __init__(self, is_everyone: bool = False):
        super().__init__()
        if not is_everyone:
            del_btn = discord.ui.Button(label="Удалить группу", style=discord.ButtonStyle.secondary)
            del_btn.callback = self.delete_btn
            self.add_item(del_btn)

    @discord.ui.button(label="Создать группу", style=discord.ButtonStyle.secondary)
    async def create_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(CreateGroupModal(self.view))

    @discord.ui.button(label="Окно сброса (мин.)", style=discord.ButtonStyle.secondary)
    async def window_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.view.selected_group_id:
            return await safe_defer(interaction)
        await interaction.response.send_modal(EditWindowModal(self.view))

    async def delete_btn(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        if not self.view.selected_group_id:
            return
        async with db_session(DB_NAME) as db:
            async with db.execute("SELECT name FROM groups WHERE id = ?", (self.view.selected_group_id,)) as cur:
                grp = await cur.fetchone()
            if grp and grp["name"] == DEFAULT_GROUP_NAME:
                return await send_error_card(interaction, "Ошибка", "Базовую группу `everyone` нельзя удалить.")

            await db.execute("DELETE FROM group_members WHERE group_id = ?", (self.view.selected_group_id,))
            await db.execute("DELETE FROM group_roles WHERE group_id = ?", (self.view.selected_group_id,))
            await db.execute("DELETE FROM group_rules WHERE group_id = ?", (self.view.selected_group_id,))
            await db.execute("DELETE FROM groups WHERE id = ?", (self.view.selected_group_id,))
            await db.commit()
        self.view.selected_group_id = None
        await self.view.refresh(interaction)


class ActionSelectRow(discord.ui.ActionRow["AntinukePanelView"]):
    def __init__(self, current_action: str):
        super().__init__()
        options = [
            discord.SelectOption(label=label, value=code, default=(code == current_action))
            for code, label in list(ACTIONS.items())[:25]
        ]
        sel = discord.ui.Select(placeholder="Выбрать действие...", options=options)
        sel.callback = self.on_select
        self.add_item(sel)

    async def on_select(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        self.view.selected_action = interaction.data["values"][0]
        await self.view.refresh(interaction)


class RuleButtonsRow(discord.ui.ActionRow["AntinukePanelView"]):
    @discord.ui.button(label="Задать лимит (N)", style=discord.ButtonStyle.secondary)
    async def set_limit(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self.view.selected_group_id:
            return await safe_defer(interaction)
        await interaction.response.send_modal(SetLimitModal(self.view))

    @discord.ui.button(label="Запретить (0)", style=discord.ButtonStyle.secondary)
    async def set_deny(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        if not self.view.selected_group_id:
            return
        async with db_session(DB_NAME) as db:
            await db.execute(
                "INSERT OR REPLACE INTO group_rules (group_id, action_type, mode, limit_count) VALUES (?, ?, 'deny', 0)",
                (self.view.selected_group_id, self.view.selected_action),
            )
            await db.commit()
        await self.view.refresh(interaction)

    @discord.ui.button(label="Разрешить (∞)", style=discord.ButtonStyle.secondary)
    async def set_allow(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        if not self.view.selected_group_id:
            return
        async with db_session(DB_NAME) as db:
            await db.execute(
                "INSERT OR REPLACE INTO group_rules (group_id, action_type, mode, limit_count) VALUES (?, ?, 'allow', 0)",
                (self.view.selected_group_id, self.view.selected_action),
            )
            await db.commit()
        await self.view.refresh(interaction)


class ProtectedRolesRow(discord.ui.ActionRow["AntinukePanelView"]):
    @discord.ui.select(
        cls=discord.ui.RoleSelect,
        placeholder="Добавить / убрать роли из списка запрещённых...",
        min_values=1,
        max_values=10,
    )
    async def toggle_roles(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        existing = await get_protected_roles(interaction.guild.id)
        async with db_session(DB_NAME) as db:
            for role in select.values:
                if role.id in existing:
                    await db.execute(
                        "DELETE FROM protected_roles WHERE guild_id = ? AND role_id = ?",
                        (interaction.guild.id, role.id),
                    )
                else:
                    await db.execute(
                        "INSERT OR IGNORE INTO protected_roles (guild_id, role_id) VALUES (?, ?)",
                        (interaction.guild.id, role.id),
                    )
            await db.commit()
        await self.view.refresh(interaction)


class SettingsChannelRow(discord.ui.ActionRow["AntinukePanelView"]):
    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.text],
        placeholder="Канал логов и алертов карантина...",
    )
    async def set_channel(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_config(interaction.guild.id, log_channel_id=select.values[0].id)
        await self.view.refresh(interaction)


class SettingsPingsRow(discord.ui.ActionRow["AntinukePanelView"]):
    @discord.ui.select(
        cls=discord.ui.MentionableSelect,
        placeholder="Кого пинговать при карантине (роли/люди)...",
        min_values=1,
        max_values=10,
    )
    async def set_pings(self, interaction: discord.Interaction, select: discord.ui.MentionableSelect):
        if not await safe_defer(interaction):
            return
        await update_config(interaction.guild.id, ping_targets=[x.id for x in select.values])
        await self.view.refresh(interaction)


class SettingsButtonsRow(discord.ui.ActionRow["AntinukePanelView"]):
    @discord.ui.button(label="Указать ID роли карантина", style=discord.ButtonStyle.secondary)
    async def set_q_role_id(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(QuarantineRoleModal(self.view))

    @discord.ui.button(label="Автосоздать роль Карантин", style=discord.ButtonStyle.secondary)
    async def create_q_role(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        role = await guild.create_role(name="Quarantine", reason="Antinuke: роль карантина")
        for ch in guild.channels:
            try:
                await ch.set_permissions(role, view_channel=False, send_messages=False, connect=False)
            except (discord.Forbidden, discord.HTTPException):
                pass
        await update_config(guild.id, quarantine_role_id=role.id)
        await self.view.refresh(interaction)


class AntinukePanelView(NorisLayout):
    def __init__(self, guild: discord.Guild, author: discord.abc.User):
        super().__init__(timeout=300)
        self.guild = guild
        self.author = author
        self.tab = "groups"
        self.selected_group_id: int | None = None
        self.selected_action: str = "role_normal"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if not await has_category_access(interaction.guild, interaction.user, "antinuke"):
            await send_error_card(interaction, "Нет доступа", "Ваш доступ к `/antinuke` был отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        await ensure_everyone_group(self.guild.id)

        async with db_session(DB_NAME) as db:
            async with db.execute(
                """
                SELECT * FROM groups
                WHERE guild_id = ?
                ORDER BY CASE WHEN name = 'everyone' THEN 0 ELSE 1 END, id ASC
                """,
                (self.guild.id,),
            ) as cur:
                groups = [dict(r) for r in await cur.fetchall()]

            if groups and not any(g["id"] == self.selected_group_id for g in groups):
                self.selected_group_id = groups[0]["id"]

            selected_group = next((g for g in groups if g["id"] == self.selected_group_id), None)
            is_everyone = bool(selected_group and selected_group["name"] == DEFAULT_GROUP_NAME)
            rows: list[discord.ui.ActionRow] = [TabSelectRow()]

            if self.tab == "groups":
                if is_everyone:
                    body = (
                        f"**Выбрана группа:** `everyone` (базовая группа по умолчанию)\n"
                        f"**Окно сброса:** {selected_group['window_seconds'] // 60} мин.\n\n"
                        "-# Автоматически применяется ко всем пользователям, которые не добавлены в другие группы лично или по роли. "
                        "Лимиты для `everyone` настраиваются во вкладке 2."
                    )
                    rows.extend([GroupSelectRow(groups, self.selected_group_id), GroupButtonsRow(is_everyone=True)])
                else:
                    members_text = "—"
                    roles_text = "—"
                    if self.selected_group_id:
                        async with db.execute(
                            "SELECT user_id FROM group_members WHERE group_id = ?",
                            (self.selected_group_id,),
                        ) as cur:
                            m_rows = await cur.fetchall()

                        absent_ids = [r["user_id"] for r in m_rows if self.guild.get_member(r["user_id"]) is None]
                        if absent_ids:
                            await remove_members_from_groups(self.guild.id, absent_ids)
                            absent_set = set(absent_ids)
                            m_rows = [r for r in m_rows if r["user_id"] not in absent_set]

                        members_text = ", ".join(f"<@{r['user_id']}>" for r in m_rows) or "пусто"

                        async with db.execute(
                            "SELECT role_id FROM group_roles WHERE group_id = ?",
                            (self.selected_group_id,),
                        ) as cur:
                            r_rows = await cur.fetchall()
                        roles_text = ", ".join(f"<@&{r['role_id']}>" for r in r_rows) or "пусто"

                    body = (
                        f"**Группы сервера:** {len(groups)}\n"
                        f"**Участники группы (высший приоритет):** {members_text}\n"
                        f"**Роли группы (автовыдача):** {roles_text}\n\n"
                        "-# При выходе пользователя с сервера он автоматически удаляется из группы. "
                        "Если пользователь добавлен в другую группу лично как участник, её правила выше правил по роли."
                    )
                    rows.extend([
                        GroupSelectRow(groups, self.selected_group_id),
                        GroupMembersRow(),
                        GroupRolesRow(),
                        GroupButtonsRow(is_everyone=False),
                    ])

            elif self.tab == "rules":
                rules_lines = []
                if self.selected_group_id:
                    async with db.execute(
                        "SELECT action_type, mode, limit_count FROM group_rules WHERE group_id = ?",
                        (self.selected_group_id,),
                    ) as cur:
                        r_map = {r["action_type"]: r for r in await cur.fetchall()}

                    for code, label in ACTIONS.items():
                        r = r_map.get(code)
                        if not r or r["mode"] == "deny":
                            status = "`0` (Запрет)"
                        elif r["mode"] == "allow":
                            status = "`∞` (Без лимита)"
                        else:
                            status = f"`{r['limit_count']}`"
                        rules_lines.append(f"• {label}: {status}")

                grp_title = f"**Группа:** `{selected_group['name']}`\n\n" if selected_group else ""
                body = grp_title + ("\n".join(rules_lines) if rules_lines else "Нет доступных групп.")
                rows.extend([GroupSelectRow(groups, self.selected_group_id), ActionSelectRow(self.selected_action), RuleButtonsRow()])

            elif self.tab == "protected":
                p_ids = await get_protected_roles(self.guild.id)
                p_text = ", ".join(f"<@&{rid}>" for rid in p_ids) or "Не заданы"
                body = (
                    "**Запрещённые роли (полная блокировка выдачи/снятия):**\n"
                    f"{p_text}\n\n"
                    "-# При любой попытке выдать или снять эти роли бот мгновенно откатывает действие и применяет правило группы."
                )
                rows.append(ProtectedRolesRow())

            else:
                cfg = await get_config(self.guild.id)
                ch_txt = f"<#{cfg['log_channel_id']}>" if cfg["log_channel_id"] else "Не задан"
                qr_txt = (
                    f"<@&{cfg['quarantine_role_id']}> (`{cfg['quarantine_role_id']}`)"
                    if cfg["quarantine_role_id"]
                    else "Не задана"
                )
                pings_txt = ", ".join(
                    f"<@&{x}>" if self.guild.get_role(x) else f"<@{x}>" for x in cfg["ping_targets"]
                ) or "Не заданы"

                body = (
                    f"• **Канал логов/алертов:** {ch_txt}\n"
                    f"• **Роль карантина:** {qr_txt}\n"
                    f"• **Пинги при карантине:** {pings_txt}"
                )
                rows.extend([SettingsChannelRow(), SettingsPingsRow(), SettingsButtonsRow()])

        self.add_item(self.build_container("Antinuke • Настройка защиты", body, self.author, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class AntinukePanelCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="antinuke", description="Панель управления защитой Antinuke • Noris")
    @require_category("antinuke")
    async def antinuke_cmd(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = AntinukePanelView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(AntinukePanelCog(bot))
