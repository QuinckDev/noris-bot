from collections.abc import Sequence
import sqlite3
import discord
from discord import app_commands
from discord.ext import commands
from core.database import DATA_DIR, db_session, get_db
from core.style import NorisLayout, safe_defer, send_error_card

PERMISSIONS_DB = "permissions.db"

PERMISSION_CATEGORIES: dict[str, dict[str, str]] = {
    "permissions": {
        "label": "Управление правами (/permissions)",
        "description": "Доступ к команде /permissions и выдаче прав другим участникам",
    },
    "antinuke": {
        "label": "Анти-нюк (/antinuke, /quarantines)",
        "description": "Управление защитой сервера, панелью /antinuke и карантином",
    },
    "economy": {
        "label": "Экономика (/balance-manage, настройки, аукционы)",
        "description": "Управление балансами, комиссией, магазином сервера и аукционами",
    },
    "giveaways": {
        "label": "Розыгрыши и утилиты (/giveaway-create, /say)",
        "description": "Создание/управление розыгрышами, /say, парсинг и массовая верификация",
    },
    "marry_manage": {
        "label": "Браки и комнаты (/marry-manage, /room-manage)",
        "description": "Администрирование браков, любовных профилей и личных комнат",
    },
    "recruitments": {
        "label": "Наборы и заявки (/recruitments-*, /*-requests)",
        "description": "Настройка наборов в стафф, публикация панелей и рассмотрение заявок",
    },
    "moderation": {
        "label": "Настройка модерации (/moderation-settings)",
        "description": "Настройка ролей, сроков, логов, вайтлиста, приваток и /clear",
    },
    "mod_manage": {
        "label": "Управление модераторами (/moderator-manage)",
        "description": "Управление составом модерации, отпусками, заданиями, ЧС и историей",
    },
    "support": {
        "label": "Настройка саппортов (/verification-settings)",
        "description": "Настройка верификации, ролей и параметров ветки Support",
    },
    "sup_manage": {
        "label": "Управление саппортами (/support-manage)",
        "description": "Управление саппортами, уровнями, отпусками, заданиями и ЧС",
    },
    "creative": {
        "label": "Настройка креативов (/creative-settings)",
        "description": "Настройка ветки Creative, афиш и панели рассылки (/spawn-mailer)",
    },
    "creative_manage": {
        "label": "Управление креативами (/creative-manage)",
        "description": "Управление креативами, афишами, заданиями, отпусками и ЧС",
    },
    "closes": {
        "label": "Настройка клозов (/closes-settings)",
        "description": "Настройка каналов, логов и правил ветки Closes",
    },
    "closemod_manage": {
        "label": "Управление клозмодами (/closemod-manage)",
        "description": "Управление составом Closemod, заданиями, отпусками и ЧС",
    },
    "events": {
        "label": "Настройка ивентов (/events-settings)",
        "description": "Настройка каналов, логов и правил ветки Events",
    },
    "eventsmod_manage": {
        "label": "Управление ивентмодами (/eventsmod-manage)",
        "description": "Управление составом Eventsmod, заданиями, отпусками и ЧС",
    },
    "mafia": {
        "label": "Настройка мафии (/mafia-settings, приоритеты)",
        "description": "Настройка мафии, каналов, логов и приоритетов входа",
    },
    "mafiamod_manage": {
        "label": "Управление мафиямодами (/mafiamod-manage)",
        "description": "Управление составом Mafiamod, проверками, заданиями, отпусками и ЧС",
    },
    "stages": {
        "label": "Трибуны (/stage-host, /stage-manage)",
        "description": "Проведение, управление и настройка трибун сервера",
    },
    "tournaments": {
        "label": "Турниры (/tournament-host, /tournament-manage)",
        "description": "Организация, управление и настройка турниров",
    },
    "valorant": {
        "label": "Valorant (/link-message, /valocheck-access)",
        "description": "Управление привязкой Riot ID, разблокировками и доступом к Valocheck",
    },
}


async def init_permissions_db():
    async with db_session(PERMISSIONS_DB) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS permission_users (
                guild_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, category, user_id)
            );

            CREATE TABLE IF NOT EXISTS permission_roles (
                guild_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                role_id INTEGER NOT NULL,
                PRIMARY KEY (guild_id, category, role_id)
            );
        """)
        await db.commit()


async def is_user_quarantined(guild_id: int, user_id: int) -> bool:
    if not (DATA_DIR / "antinuke.db").exists():
        return False
    db = None
    try:
        db = await get_db("antinuke.db")
        async with db.execute(
            "SELECT 1 FROM quarantines WHERE guild_id = ? AND user_id = ? AND active = 1",
            (guild_id, user_id),
        ) as cur:
            row = await cur.fetchone()
        return row is not None
    except sqlite3.OperationalError:
        return False
    finally:
        if db is not None:
            await db.close()


_is_user_quarantined = is_user_quarantined


async def get_category_permissions(guild_id: int, category: str) -> tuple[list[int], list[int]]:
    await init_permissions_db()
    async with db_session(PERMISSIONS_DB) as db:
        async with db.execute(
            "SELECT user_id FROM permission_users WHERE guild_id = ? AND category = ?",
            (guild_id, category),
        ) as cur:
            users = [r["user_id"] for r in await cur.fetchall()]

        async with db.execute(
            "SELECT role_id FROM permission_roles WHERE guild_id = ? AND category = ?",
            (guild_id, category),
        ) as cur:
            roles = [r["role_id"] for r in await cur.fetchall()]
    return users, roles


async def remove_user_from_all_permissions(guild_id: int, user_ids: Sequence[int]):
    if not user_ids:
        return
    await init_permissions_db()
    async with db_session(PERMISSIONS_DB) as db:
        placeholders = ",".join("?" for _ in user_ids)
        await db.execute(
            f"DELETE FROM permission_users WHERE guild_id = ? AND user_id IN ({placeholders})",
            (guild_id, *user_ids),
        )
        await db.commit()


async def has_category_access(guild: discord.Guild, member: discord.Member, category: str) -> bool:
    if member.id == guild.owner_id:
        return True

    if await _is_user_quarantined(guild.id, member.id):
        return False

    users, roles = await get_category_permissions(guild.id, category)
    if member.id in users:
        return True

    role_set = set(roles)
    return any(r.id in role_set for r in member.roles if not r.is_default())


def require_category(category: str):
    async def predicate(interaction: discord.Interaction) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False

        if await has_category_access(interaction.guild, interaction.user, category):
            return True

        cat_meta = PERMISSION_CATEGORIES.get(category, {"label": category})
        await send_error_card(
            interaction,
            "Нет доступа",
            f"У тебя нет доступа к категории **{cat_meta['label']}** (настраивается в `/permissions`).",
        )
        return False

    return app_commands.check(predicate)


class PermissionUsersRow(discord.ui.ActionRow["PermissionsPanelView"]):
    @discord.ui.select(
        cls=discord.ui.UserSelect,
        placeholder="Добавить / убрать пользователей...",
        min_values=1,
        max_values=10,
    )
    async def toggle_users(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        if not await safe_defer(interaction):
            return

        changed = False
        async with db_session(PERMISSIONS_DB) as db:
            for user in select.values:
                if interaction.guild.get_member(user.id) is None:
                    continue
                changed = True
                async with db.execute(
                    "SELECT 1 FROM permission_users WHERE guild_id = ? AND category = ? AND user_id = ?",
                    (interaction.guild.id, self.view.category, user.id),
                ) as cur:
                    exists = await cur.fetchone()

                if exists:
                    await db.execute(
                        "DELETE FROM permission_users WHERE guild_id = ? AND category = ? AND user_id = ?",
                        (interaction.guild.id, self.view.category, user.id),
                    )
                else:
                    await db.execute(
                        "INSERT OR IGNORE INTO permission_users (guild_id, category, user_id) VALUES (?, ?, ?)",
                        (interaction.guild.id, self.view.category, user.id),
                    )
            await db.commit()

        if not changed:
            return await send_error_card(interaction, "Ошибка", "Выбранных пользователей нет на сервере.")
        await self.view.refresh(interaction)


class PermissionRolesRow(discord.ui.ActionRow["PermissionsPanelView"]):
    @discord.ui.select(
        cls=discord.ui.RoleSelect,
        placeholder="Добавить / убрать роли...",
        min_values=1,
        max_values=10,
    )
    async def toggle_roles(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return

        valid_roles = [r for r in select.values if not r.is_default()]
        if not valid_roles:
            return await send_error_card(
                interaction,
                "Ошибка",
                "Роль `@everyone` нельзя добавить в закрытую категорию.",
            )

        async with db_session(PERMISSIONS_DB) as db:
            for role in valid_roles:
                async with db.execute(
                    "SELECT 1 FROM permission_roles WHERE guild_id = ? AND category = ? AND role_id = ?",
                    (interaction.guild.id, self.view.category, role.id),
                ) as cur:
                    exists = await cur.fetchone()

                if exists:
                    await db.execute(
                        "DELETE FROM permission_roles WHERE guild_id = ? AND category = ? AND role_id = ?",
                        (interaction.guild.id, self.view.category, role.id),
                    )
                else:
                    await db.execute(
                        "INSERT OR IGNORE INTO permission_roles (guild_id, category, role_id) VALUES (?, ?, ?)",
                        (interaction.guild.id, self.view.category, role.id),
                    )
            await db.commit()
        await self.view.refresh(interaction)


class PermissionActionsRow(discord.ui.ActionRow["PermissionsPanelView"]):
    @discord.ui.button(label="Сбросить доступ категории", style=discord.ButtonStyle.secondary)
    async def clear_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return

        async with db_session(PERMISSIONS_DB) as db:
            await db.execute(
                "DELETE FROM permission_users WHERE guild_id = ? AND category = ?",
                (interaction.guild.id, self.view.category),
            )
            await db.execute(
                "DELETE FROM permission_roles WHERE guild_id = ? AND category = ?",
                (interaction.guild.id, self.view.category),
            )
            await db.commit()
        await self.view.refresh(interaction)


class PermissionsPanelView(NorisLayout):
    def __init__(self, guild: discord.Guild, author: discord.abc.User, category: str):
        super().__init__(timeout=300)
        self.guild = guild
        self.author = author
        self.category = category

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return False
        if not await has_category_access(interaction.guild, interaction.user, "permissions"):
            await send_error_card(interaction, "Нет доступа", "Ваш доступ к `/permissions` был отозван.")
            return False
        return True

    async def build(self):
        self.clear_items()
        users, roles = await get_category_permissions(self.guild.id, self.category)

        absent = [uid for uid in users if self.guild.get_member(uid) is None]
        if absent:
            await remove_user_from_all_permissions(self.guild.id, absent)
            absent_set = set(absent)
            users = [uid for uid in users if uid not in absent_set]

        cat_meta = PERMISSION_CATEGORIES.get(
            self.category,
            {"label": self.category, "description": "Закрытая категория команд"},
        )
        users_text = ", ".join(f"<@{uid}>" for uid in users) or "пусто"
        roles_text = ", ".join(f"<@&{rid}>" for rid in roles) or "пусто"

        body = (
            f"**Категория:** {cat_meta['label']} (`{self.category}`)\n"
            f"**Описание:** {cat_meta['description']}\n\n"
            f"**Пользователи с доступом:** {users_text}\n"
            f"**Роли с доступом:** {roles_text}\n\n"
            "-# Доступ к этой категории не выдаётся автоматически ролям с правом «Администратор». "
            "Владелец сервера имеет доступ всегда."
        )

        rows: list[discord.ui.ActionRow] = [
            PermissionUsersRow(),
            PermissionRolesRow(),
            PermissionActionsRow(),
        ]
        self.add_item(self.build_container("Permissions • Управление доступом", body, self.author, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class PermissionsCog(commands.Cog):
    def __init__(self, bot: commands.Bot, categories: Sequence[str]):
        self.bot = bot
        self.categories = list(categories)
        self.permissions_cmd._params["category"].choices = [
            app_commands.Choice(
                name=PERMISSION_CATEGORIES.get(cat, {"label": cat})["label"][:100],
                value=cat,
            )
            for cat in self.categories[:25]
        ]

    @commands.Cog.listener()
    async def on_ready(self):
        for guild in self.bot.guilds:
            async with db_session(PERMISSIONS_DB) as db:
                async with db.execute(
                    "SELECT DISTINCT user_id FROM permission_users WHERE guild_id = ?",
                    (guild.id,),
                ) as cur:
                    user_ids = [r["user_id"] for r in await cur.fetchall()]

            absent = [uid for uid in user_ids if guild.get_member(uid) is None]
            if absent:
                await remove_user_from_all_permissions(guild.id, absent)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        await remove_user_from_all_permissions(member.guild.id, [member.id])

    @app_commands.command(name="permissions", description="Настройка доступа к закрытым категориям команд • Noris")
    @app_commands.describe(category="Категория команд для настройки доступа")
    async def permissions_cmd(self, interaction: discord.Interaction, category: str):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return

        if not await safe_defer(interaction, ephemeral=True):
            return

        if not await has_category_access(interaction.guild, interaction.user, "permissions"):
            return await send_error_card(
                interaction,
                "Нет доступа",
                "У тебя нет доступа к управлению правами (настраивается владельцем в `/permissions`).",
            )

        if category not in self.categories:
            return await send_error_card(interaction, "Ошибка", "Неизвестная категория прав.")

        view = PermissionsPanelView(interaction.guild, interaction.user, category)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup_permissions(bot: commands.Bot, categories: Sequence[str] | None = None):
    await init_permissions_db()
    target_categories = list(categories) if categories is not None else list(PERMISSION_CATEGORIES.keys())
    await bot.add_cog(PermissionsCog(bot, target_categories))
