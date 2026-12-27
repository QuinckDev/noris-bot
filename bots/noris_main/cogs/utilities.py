import io
import json
import math
import re
import sqlite3
from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands
from core.database import DATA_DIR, get_db
from core.permissions import has_category_access, require_category
from core.style import NorisLayout, noris_card, safe_defer, send_error_card
from bots.noris_main.db import get_main_settings

EMOJIS_PER_PAGE = 15


class EmojiPaginationRow(discord.ui.ActionRow["EmojisBrowserView"]):
    def __init__(self, page: int, total_pages: int):
        super().__init__()
        self.btn_prev.disabled = page <= 1
        self.btn_next.disabled = page >= total_pages

    @discord.ui.button(label="‹ Назад", style=discord.ButtonStyle.secondary)
    async def btn_prev(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.page = max(1, self.view.page - 1)
        await self.view.refresh(interaction)

    @discord.ui.button(label="Вперёд ›", style=discord.ButtonStyle.secondary)
    async def btn_next(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await safe_defer(interaction):
            return
        self.view.page = min(self.view.total_pages, self.view.page + 1)
        await self.view.refresh(interaction)


class EmojisBrowserView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, query: str = ""):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.query = query.strip().lower()
        self.page = 1
        self.total_pages = 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта страница открыта другим пользователем.")
            return False
        return True

    def _filtered(self) -> list[discord.Emoji]:
        emojis = list(self.guild.emojis)
        if self.query:
            emojis = [e for e in emojis if self.query in e.name.lower()]
        return emojis

    async def build(self):
        self.clear_items()
        emojis = self._filtered()
        self.total_pages = max(1, math.ceil(len(emojis) / EMOJIS_PER_PAGE))
        self.page = min(self.page, self.total_pages)
        start = (self.page - 1) * EMOJIS_PER_PAGE
        page_items = emojis[start : start + EMOJIS_PER_PAGE]

        if not page_items:
            body = "Подходящие эмодзи на сервере не найдены."
        else:
            lines = [f"{e} — `:{e.name}:` • `{e}`" for e in page_items]
            body = "\n".join(lines) + f"\n\n-# Страница {self.page}/{self.total_pages} • Всего: {len(emojis)}"

        rows = [EmojiPaginationRow(self.page, self.total_pages)] if self.total_pages > 1 else []
        self.add_item(self.build_container(f"Эмодзи сервера ({self.guild.name})", body, self.caller, *rows))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self)
            else:
                await interaction.response.edit_message(view=self)
        except (discord.NotFound, discord.HTTPException):
            pass


class SayModal(discord.ui.Modal, title="Отправить сообщение от имени бота"):
    title_in = discord.ui.TextInput(label="Заголовок карточки (пусто = обычный текст)", required=False, max_length=100)
    content_in = discord.ui.TextInput(
        label="Текст сообщения",
        style=discord.TextStyle.paragraph,
        max_length=2000,
        required=True,
    )

    def __init__(self, target_channel: discord.abc.Messageable):
        super().__init__()
        self.target_channel = target_channel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        title = self.title_in.value.strip()
        text = self.content_in.value
        try:
            if title:
                await self.target_channel.send(view=noris_card(title, text))
            else:
                await self.target_channel.send(content=text)
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка отправки", "У бота нет прав на отправку в этот канал.")

        await interaction.followup.send(
            view=noris_card("Сообщение отправлено", f"Сообщение опубликовано в {getattr(self.target_channel, 'mention', 'канале')}.", interaction.user),
            ephemeral=True,
        )


async def _resolve_verify_roles(guild: discord.Guild) -> tuple[int | None, int | None, int | None]:
    '''Берёт роли верификации из main_guild_settings с фоллбэком на moderation.db.'''
    st = await get_main_settings(guild.id)
    male_id = st.get("verify_male_role_id")
    female_id = st.get("verify_female_role_id")
    unv_id = st.get("verify_unverify_role_id")

    if not (male_id and female_id) and (DATA_DIR / "moderation.db").exists():
        db = None
        try:
            db = await get_db("moderation.db")
            async with db.execute(
                "SELECT male_role_id, female_role_id, unverify_role_id FROM mod_config WHERE guild_id = ?",
                (guild.id,),
            ) as cur:
                row = await cur.fetchone()
            if row:
                male_id = male_id or row["male_role_id"]
                female_id = female_id or row["female_role_id"]
                unv_id = unv_id or row["unverify_role_id"]
        except sqlite3.OperationalError:
            pass
        finally:
            if db is not None:
                await db.close()

    return male_id, female_id, unv_id


class UtilitiesCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._ctx_parse = app_commands.ContextMenu(name="Спарсить сообщение", callback=self.ctx_parse_message)
        self.bot.tree.add_command(self._ctx_parse)

    def cog_unload(self):
        self.bot.tree.remove_command(self._ctx_parse.name, type=self._ctx_parse.type)

    @app_commands.command(name="emojis", description="Список всех эмодзи сервера с кодами")
    @app_commands.describe(search="Фильтр по названию эмодзи (опционально)")
    async def emojis_cmd(self, interaction: discord.Interaction, search: Optional[str] = ""):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = EmojisBrowserView(interaction.guild, interaction.user, search or "")
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)

    @app_commands.command(name="say", description="Отправить сообщение или карточку от имени бота")
    @app_commands.describe(channel="Канал назначения (пусто = текущий канал)")
    @require_category("giveaways")
    async def say_cmd(self, interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
        target = channel or interaction.channel
        if not isinstance(target, (discord.TextChannel, discord.Thread)):
            return await send_error_card(interaction, "Ошибка", "Выберите текстовый канал или ветку.")
        await interaction.response.send_modal(SayModal(target))

    @app_commands.command(name="verify-many", description="Массовая верификация нескольких пользователей по ID или упоминаниям")
    @app_commands.describe(
        gender="Выдаваемый гендер",
        users="Список упоминаний или ID пользователей через пробел/запятую",
    )
    @app_commands.choices(
        gender=[
            app_commands.Choice(name="Парень", value="male"),
            app_commands.Choice(name="Девушка", value="female"),
        ]
    )
    async def verify_many_cmd(
        self,
        interaction: discord.Interaction,
        gender: app_commands.Choice[str],
        users: str,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return

        has_access = (
            await has_category_access(interaction.guild, interaction.user, "giveaways")
            or await has_category_access(interaction.guild, interaction.user, "support")
            or await has_category_access(interaction.guild, interaction.user, "sup_manage")
        )
        if not has_access:
            return await send_error_card(interaction, "Нет доступа", "Требуется доступ `support`, `sup_manage` или `giveaways`.")

        male_id, female_id, unv_id = await _resolve_verify_roles(interaction.guild)
        target_rid = male_id if gender.value == "male" else female_id
        opp_rid = female_id if gender.value == "male" else male_id

        target_role = interaction.guild.get_role(target_rid) if target_rid else None
        if not target_role or target_role >= interaction.guild.me.top_role:
            return await send_error_card(
                interaction,
                "Роли не настроены",
                "Настройте роли верификации в `/staff-settings` (или в боте модерации).",
            )

        opp_role = interaction.guild.get_role(opp_rid) if opp_rid else None
        unv_role = interaction.guild.get_role(unv_id) if unv_id else None

        raw_ids = list(dict.fromkeys(int(x) for x in re.findall(r"\d{15,22}", users)))
        if not raw_ids:
            return await send_error_card(interaction, "Пустой список", "Укажите хотя бы одного пользователя (упоминание или ID).")
        if len(raw_ids) > 30:
            raw_ids = raw_ids[:30]

        verified, skipped = [], []
        for uid in raw_ids:
            member = interaction.guild.get_member(uid)
            if not member or member.bot:
                skipped.append(f"`{uid}`")
                continue
            to_remove = [r for r in (unv_role, opp_role) if r and r in member.roles and r < interaction.guild.me.top_role]
            try:
                if to_remove:
                    await member.remove_roles(*to_remove, reason=f"Массовая верификация от {interaction.user}")
                if target_role not in member.roles:
                    await member.add_roles(target_role, reason=f"Массовая верификация от {interaction.user}")
                verified.append(member.mention)
            except (discord.Forbidden, discord.HTTPException):
                skipped.append(member.mention)

        body = (
            f"• **Выдана роль:** {target_role.mention} ({gender.name})\n"
            f"• **Успешно ({len(verified)}):** {', '.join(verified) or '—'}\n"
            f"• **Пропущено ({len(skipped)}):** {', '.join(skipped) or '—'}"
        )
        await interaction.followup.send(view=noris_card("Массовая верификация завершена", body, interaction.user), ephemeral=True)

    async def ctx_parse_message(self, interaction: discord.Interaction, message: discord.Message):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if not await has_category_access(interaction.guild, interaction.user, "giveaways"):
            return await send_error_card(interaction, "Нет доступа", "Парсинг сообщений доступен по праву `giveaways` (`/permissions`).")

        payload = {
            "id": message.id,
            "channel_id": message.channel.id,
            "author": {"id": message.author.id, "name": message.author.name},
            "created_at": message.created_at.isoformat(),
            "content": message.content,
            "embeds": [e.to_dict() for e in message.embeds],
            "attachments": [{"filename": a.filename, "url": a.url, "size": a.size} for a in message.attachments],
            "components_count": len(message.components),
        }
        dumped = json.dumps(payload, ensure_ascii=False, indent=2)

        if len(dumped) <= 1800:
            body = f"```json\n{dumped}\n```"
            await interaction.followup.send(
                view=noris_card(f"Парсинг сообщения #{message.id}", body, interaction.user),
                ephemeral=True,
            )
        else:
            fp = io.BytesIO(dumped.encode("utf-8"))
            await interaction.followup.send(
                content=f"JSON-данные сообщения `{message.id}` приложены файлом (размер {len(dumped)} символов).",
                file=discord.File(fp, filename=f"message_{message.id}.json"),
                ephemeral=True,
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(UtilitiesCog(bot))
