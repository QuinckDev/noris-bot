import time
import traceback
from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands, tasks
from core.economy import (
    add_balance,
    format_currency,
    get_balance,
    get_economy_config,
    remove_balance,
)
from core.permissions import has_category_access, is_user_quarantined, require_category
from core.style import (
    NorisLayout,
    clean_inline,
    noris_card,
    safe_defer,
    send_error_card,
    send_log_card,
    spawn_background,
)
from core.time_utils import format_voice_short
from bots.noris_main.db import (
    add_marriage_voice,
    create_marriage,
    delete_marriage,
    get_main_settings,
    get_user_marriage,
    list_active_marriages,
    update_main_settings,
    update_marriage,
)


async def _sync_marry_roles(guild: discord.Guild, u1_id: int, u2_id: int, *, add: bool):
    settings = await get_main_settings(guild.id)
    rid = settings.get("marry_role_id")
    role = guild.get_role(rid) if rid else None
    if not role or role >= guild.me.top_role:
        return
    for uid in (u1_id, u2_id):
        m = guild.get_member(uid)
        if not m:
            continue
        try:
            if add and role not in m.roles:
                await m.add_roles(role, reason="Noris Marry: регистрация брака")
            elif not add and role in m.roles:
                await m.remove_roles(role, reason="Noris Marry: расторжение брака")
        except (discord.Forbidden, discord.HTTPException):
            pass


async def _cleanup_love_room(guild: discord.Guild, marriage: dict):
    room_id = marriage.get("love_room_id")
    if not room_id:
        return
    ch = guild.get_channel(int(room_id))
    if ch is not None:
        try:
            await ch.delete(reason="Noris Marry: удаление любовной комнаты")
        except (discord.Forbidden, discord.HTTPException):
            pass


class MarryProposalView(NorisLayout):
    def __init__(self, guild: discord.Guild, proposer: discord.Member, target: discord.Member, price: int, eco_cfg: dict):
        super().__init__(timeout=120)
        self.guild = guild
        self.proposer = proposer
        self.target = target
        self.price = price
        self.eco_cfg = eco_cfg
        self.resolved = False
        self.message: discord.Message | None = None

        price_line = f"\n• **Стоимость регистрации:** `{format_currency(price, eco_cfg)}` (списывается с {proposer.mention})" if price > 0 else ""
        body = (
            f"💍 {proposer.mention} делает предложение руки и сердца пользователю {target.mention}!{price_line}\n\n"
            "-# Ответить можно в течение 2 минут."
        )
        row = discord.ui.ActionRow()
        b_yes = discord.ui.Button(label="Согласиться 💍", style=discord.ButtonStyle.success)
        b_yes.callback = self.on_accept
        b_no = discord.ui.Button(label="Отказать", style=discord.ButtonStyle.danger)
        b_no.callback = self.on_decline
        row.add_item(b_yes)
        row.add_item(b_no)
        self.add_item(self.build_container("Предложение брака", body, target, row))

    async def on_accept(self, interaction: discord.Interaction):
        if interaction.user.id != self.target.id:
            return await send_error_card(interaction, "Нет доступа", "Это предложение адресовано другому пользователю.")
        if self.resolved:
            return await safe_defer(interaction)
        if not await safe_defer(interaction):
            return

        if await get_user_marriage(self.guild.id, self.proposer.id) or await get_user_marriage(self.guild.id, self.target.id):
            self.resolved = True
            return await interaction.edit_original_response(
                view=noris_card("Ошибка", "Один из пользователей уже состоит в браке.", self.target)
            )

        if self.price > 0:
            ok, _ = await remove_balance(
                self.guild.id,
                self.proposer.id,
                self.price,
                tx_type="marry_fee",
                description=f"Регистрация брака с {self.target.name}",
                counterparty_id=self.target.id,
            )
            if not ok:
                self.resolved = True
                return await interaction.edit_original_response(
                    view=noris_card("Недостаточно средств", f"У {self.proposer.mention} не хватает монет для регистрации брака.", self.proposer)
                )

        self.resolved = True
        marriage = await create_marriage(self.guild.id, self.proposer.id, self.target.id)
        await _sync_marry_roles(self.guild, self.proposer.id, self.target.id, add=True)

        body = (
            f"💖 {self.proposer.mention} и {self.target.mention} теперь официально в браке!\n\n"
            f"• **Дата свадьбы:** <t:{int(marriage['married_at'])}:f>\n"
            "• Посмотреть любовный профиль можно командой `/love-profile`."
        )
        await interaction.edit_original_response(view=noris_card("💍 Брак зарегистрирован!", body, self.target))

        settings = await get_main_settings(self.guild.id)
        spawn_background(
            send_log_card(
                self.guild,
                settings.get("marry_log_channel_id"),
                "Браки • Новая пара",
                f"• **Пара:** {self.proposer.mention} + {self.target.mention}\n• **ID брака:** `#{marriage['id']}`",
            ),
            label="marry_create_log",
        )

    async def on_decline(self, interaction: discord.Interaction):
        if interaction.user.id not in (self.target.id, self.proposer.id):
            return await send_error_card(interaction, "Нет доступа", "Вы не участник этого предложения.")
        if self.resolved:
            return await safe_defer(interaction)
        if not await safe_defer(interaction):
            return
        self.resolved = True
        msg = "отменил(а) предложение." if interaction.user.id == self.proposer.id else "отказался(ась) от предложения."
        await interaction.edit_original_response(
            view=noris_card("Предложение отклонено", f"{interaction.user.mention} {msg}", interaction.user)
        )

    async def on_timeout(self):
        if self.resolved or self.message is None:
            return
        self.resolved = True
        try:
            await self.message.edit(
                view=noris_card("Время вышло", f"{self.target.mention} не ответил(а) на предложение.", self.proposer)
            )
        except (discord.NotFound, discord.HTTPException):
            pass


# ==============================================================================
# Love Profile View (/love-profile)
# ==============================================================================

class LoveDepositModal(discord.ui.Modal, title="Пополнить семейный банк"):
    amount_in = discord.ui.TextInput(label="Сумма пополнения", placeholder="1000", max_length=10)

    def __init__(self, panel: "LoveProfileView"):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        try:
            amt = int(self.amount_in.value.strip().replace(" ", ""))
            if amt <= 0:
                raise ValueError
        except ValueError:
            return await send_error_card(interaction, "Ошибка", "Укажите положительное целое число.")

        ok, _ = await remove_balance(
            interaction.guild.id,
            interaction.user.id,
            amt,
            tx_type="love_deposit",
            description=f"Пополнение любовного банка #{self.panel.marriage['id']}",
        )
        if not ok:
            return await send_error_card(interaction, "Недостаточно средств", "На вашем балансе недостаточно монет.")

        m = await get_user_marriage(interaction.guild.id, self.panel.target.id)
        if m:
            new_lbal = int(m["love_balance"]) + amt
            await update_marriage(int(m["id"]), love_balance=new_lbal)
            self.panel.notice = f"Семейный банк пополнен на `{amt}`."
        await self.panel.refresh(interaction)


class LoveBioModal(discord.ui.Modal, title="Изменить описание пары"):
    bio_in = discord.ui.TextInput(
        label="Описание / статус пары",
        style=discord.TextStyle.paragraph,
        max_length=250,
        required=False,
    )

    def __init__(self, panel: "LoveProfileView", current_bio: str):
        super().__init__()
        self.panel = panel
        self.bio_in.default = current_bio[:250]

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        m = await get_user_marriage(interaction.guild.id, self.panel.target.id)
        if m:
            await update_marriage(int(m["id"]), bio=self.bio_in.value.strip())
            self.panel.notice = "Описание пары обновлено."
        await self.panel.refresh(interaction)


class LoveProfileActionsRow(discord.ui.ActionRow["LoveProfileView"]):
    def __init__(self, has_room: bool):
        super().__init__()
        b_dep = discord.ui.Button(label="Пополнить банк", style=discord.ButtonStyle.primary)
        b_dep.callback = self.on_deposit
        b_bio = discord.ui.Button(label="Изменить статус", style=discord.ButtonStyle.secondary)
        b_bio.callback = self.on_bio
        b_room = discord.ui.Button(
            label="Продлить лаврум" if has_room else "Создать лаврум",
            style=discord.ButtonStyle.success,
        )
        b_room.callback = self.on_room
        b_div = discord.ui.Button(label="Развестись", style=discord.ButtonStyle.danger)
        b_div.callback = self.on_divorce
        for b in (b_dep, b_bio, b_room, b_div):
            self.add_item(b)

    async def on_deposit(self, interaction: discord.Interaction):
        await interaction.response.send_modal(LoveDepositModal(self.view))

    async def on_bio(self, interaction: discord.Interaction):
        await interaction.response.send_modal(LoveBioModal(self.view, self.view.marriage.get("bio") or ""))

    async def on_room(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        m = await get_user_marriage(guild.id, self.view.target.id)
        if not m:
            return await send_error_card(interaction, "Ошибка", "Брак уже не активен.")

        settings = await get_main_settings(guild.id)
        eco_cfg = await get_economy_config(guild.id)
        cat_id = settings.get("marry_category_id") or settings.get("personal_room_category_id")
        cat = guild.get_channel(cat_id) if cat_id else None
        if not isinstance(cat, discord.CategoryChannel):
            return await send_error_card(interaction, "Не настроено", "Категория любовных комнат не настроена в `/marry-manage`.")

        existing_ch = guild.get_channel(int(m["love_room_id"])) if m.get("love_room_id") else None
        price = int(eco_cfg["room_prolong_price"] if existing_ch else eco_cfg["room_price"])
        days = int(eco_cfg["role_duration_days"] or 30)

        if int(m["love_balance"]) >= price:
            await update_marriage(int(m["id"]), love_balance=int(m["love_balance"]) - price)
        else:
            ok, _ = await remove_balance(
                guild.id,
                interaction.user.id,
                price,
                tx_type="love_room",
                description="Оплата любовной комнаты",
            )
            if not ok:
                return await send_error_card(
                    interaction,
                    "Недостаточно средств",
                    f"Нужно `{format_currency(price, eco_cfg)}` (в семейном банке или на вашем балансе).",
                )

        now = int(time.time())
        if existing_ch:
            base = max(now, int(m.get("love_room_expires_at") or now))
            new_exp = base + days * 86400
            await update_marriage(int(m["id"]), love_room_expires_at=new_exp)
            self.view.notice = f"Любовная комната {existing_ch.mention} продлена до <t:{new_exp}:D>."
        else:
            u1 = guild.get_member(int(m["user1_id"]))
            u2 = guild.get_member(int(m["user2_id"]))
            n1 = u1.display_name if u1 else str(m["user1_id"])
            n2 = u2.display_name if u2 else str(m["user2_id"])
            overwrites = {
                guild.default_role: discord.PermissionOverwrite(connect=False, view_channel=True),
                guild.me: discord.PermissionOverwrite(view_channel=True, connect=True, manage_channels=True, move_members=True),
            }
            for member in (u1, u2):
                if member:
                    overwrites[member] = discord.PermissionOverwrite(connect=True, speak=True, view_channel=True, manage_channels=True)
            try:
                vc = await guild.create_voice_channel(
                    name=f"💕 {n1[:14]} & {n2[:14]}",
                    category=cat,
                    user_limit=2,
                    overwrites=overwrites,
                    reason="Noris Marry: создание любовной комнаты",
                )
            except (discord.Forbidden, discord.HTTPException):
                return await send_error_card(interaction, "Ошибка прав", "Не удалось создать голосовой канал. Проверьте права бота.")
            new_exp = now + days * 86400
            await update_marriage(int(m["id"]), love_room_id=vc.id, love_room_expires_at=new_exp)
            self.view.notice = f"Создана любовная комната {vc.mention} до <t:{new_exp}:D>."
        await self.view.refresh(interaction)

    async def on_divorce(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        m = await get_user_marriage(guild.id, self.view.target.id)
        if not m:
            return
        await delete_marriage(int(m["id"]))
        await _sync_marry_roles(guild, int(m["user1_id"]), int(m["user2_id"]), add=False)
        await _cleanup_love_room(guild, m)
        await interaction.edit_original_response(
            view=noris_card(
                "💔 Брак расторгнут",
                f"<@{m['user1_id']}> и <@{m['user2_id']}> развелись по инициативе {interaction.user.mention}.",
                interaction.user,
            )
        )


class LoveProfileView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member, target: discord.abc.User, marriage: dict):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.target = target
        self.marriage = marriage
        self.notice: str | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id not in (int(self.marriage["user1_id"]), int(self.marriage["user2_id"])):
            await send_error_card(interaction, "Нет доступа", "Управлять любовным профилем могут только сами партнёры.")
            return False
        return True

    async def build(self):
        self.clear_items()
        fresh = await get_user_marriage(self.guild.id, self.target.id)
        if fresh:
            self.marriage = fresh
        eco_cfg = await get_economy_config(self.guild.id)
        m = self.marriage
        now = int(time.time())
        days_together = max(0, (now - int(m["married_at"])) // 86400)
        room_ch = self.guild.get_channel(int(m["love_room_id"])) if m.get("love_room_id") else None
        room_line = (
            f"{room_ch.mention} (до <t:{int(m['love_room_expires_at'])}:D>)"
            if room_ch and m.get("love_room_expires_at")
            else "Не создана"
        )
        bio_line = f"\n> {clean_inline(m.get('bio'))}" if m.get("bio") else ""
        prefix = f"> {self.notice}\n\n" if self.notice else ""

        body = (
            f"{prefix}💞 **Пара:** <@{m['user1_id']}> ❤️ <@{m['user2_id']}>{bio_line}\n\n"
            f"• **Вместе:** `{days_together}` дн. (с <t:{int(m['married_at'])}:D>)\n"
            f"• **Семейный банк:** `{format_currency(int(m['love_balance']), eco_cfg)}`\n"
            f"• **Совместный онлайн в войсе:** `{format_voice_short(int(m['love_voice_seconds']))}`\n"
            f"• **Любовная комната:** {room_line}"
        )

        is_partner = self.caller.id in (int(m["user1_id"]), int(m["user2_id"]))
        rows = [LoveProfileActionsRow(has_room=(room_ch is not None))] if is_partner else []
        self.add_item(self.build_container(f"Noris • Любовный профиль #{m['id']}", body, self.target, *rows))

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
# /marry-manage Admin Settings Panel
# ==============================================================================

class MarryRoleSelectRow(discord.ui.ActionRow["MarryManageView"]):
    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Выбрать роль для состоящих в браке...", min_values=1, max_values=1)
    async def on_role(self, interaction: discord.Interaction, select: discord.ui.RoleSelect):
        if not await safe_defer(interaction):
            return
        role = select.values[0]
        if role.is_default() or role.managed or role >= interaction.guild.me.top_role:
            return await send_error_card(interaction, "Ошибка", "Выберите обычную роль ниже роли бота.")
        await update_main_settings(interaction.guild.id, marry_role_id=role.id)
        await self.view.refresh(interaction)


class MarryCatSelectRow(discord.ui.ActionRow["MarryManageView"]):
    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.category],
        placeholder="Выбрать категорию для любовных комнат...",
    )
    async def on_cat(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_main_settings(interaction.guild.id, marry_category_id=select.values[0].id)
        await self.view.refresh(interaction)


class MarryLogSelectRow(discord.ui.ActionRow["MarryManageView"]):
    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.text],
        placeholder="Выбрать канал логов браков...",
    )
    async def on_log(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_main_settings(interaction.guild.id, marry_log_channel_id=select.values[0].id)
        await self.view.refresh(interaction)


class MarryManageView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.caller.id:
            await send_error_card(interaction, "Нет доступа", "Эта панель открыта другим пользователем.")
            return False
        if not await has_category_access(interaction.guild, interaction.user, "marry_manage"):
            await send_error_card(interaction, "Нет доступа", "Нет доступа к управлению браками.")
            return False
        return True

    async def build(self):
        self.clear_items()
        st = await get_main_settings(self.guild.id)
        marriages = await list_active_marriages(self.guild.id)
        role_txt = f"<@&{st['marry_role_id']}>" if st.get("marry_role_id") else "`Не задана`"
        cat_txt = f"<#{st['marry_category_id']}>" if st.get("marry_category_id") else "`Не задана`"
        log_txt = f"<#{st['marry_log_channel_id']}>" if st.get("marry_log_channel_id") else "`Не задан`"

        body = (
            f"• **Активных браков на сервере:** `{len(marriages)}`\n"
            f"• **Роль брака:** {role_txt}\n"
            f"• **Категория любовных комнат:** {cat_txt}\n"
            f"• **Канал логов браков:** {log_txt}\n\n"
            "-# Стоимость брака и любовных комнат настраивается в `/economy-settings`."
        )
        self.add_item(
            self.build_container(
                "Браки • Настройка системы",
                body,
                self.caller,
                MarryRoleSelectRow(),
                MarryCatSelectRow(),
                MarryLogSelectRow(),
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


# ==============================================================================
# Marry Cog
# ==============================================================================

class MarryCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._couple_voice_loop.start()

    def cog_unload(self):
        self._couple_voice_loop.cancel()

    @tasks.loop(seconds=60)
    async def _couple_voice_loop(self):
        try:
            now = int(time.time())
            for guild in list(self.bot.guilds):
                marriages = await list_active_marriages(guild.id)
                for m in marriages:
                    # 1. Начисление совместного войс-онлайна
                    m1 = guild.get_member(int(m["user1_id"]))
                    m2 = guild.get_member(int(m["user2_id"]))
                    if (
                        m1 and m2
                        and m1.voice and m1.voice.channel
                        and m2.voice and m2.voice.channel
                        and m1.voice.channel.id == m2.voice.channel.id
                    ):
                        await add_marriage_voice(int(m["id"]), 60)

                    # 2. Удаление истёкшего лаврума
                    if m.get("love_room_id") and m.get("love_room_expires_at") and now >= int(m["love_room_expires_at"]):
                        await _cleanup_love_room(guild, m)
                        await update_marriage(int(m["id"]), love_room_id=None, love_room_expires_at=None)
        except Exception:
            traceback.print_exc()

    @_couple_voice_loop.before_loop
    async def _before_couple_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="marry", description="Сделать предложение руки и сердца участнику сервера")
    @app_commands.describe(user="Ваша вторая половинка")
    async def marry_cmd(self, interaction: discord.Interaction, user: discord.Member):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        if user.bot or user.id == interaction.user.id:
            return await send_error_card(interaction, "Ошибка", "Нельзя заключить брак с ботом или с самим собой.")

        if await get_user_marriage(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Вы уже в браке", "Сначала расторгните текущий брак в `/love-profile`.")
        if await get_user_marriage(interaction.guild.id, user.id):
            return await send_error_card(interaction, "Пользователь занят", f"{user.mention} уже состоит в браке.")

        eco_cfg = await get_economy_config(interaction.guild.id)
        price = int(eco_cfg.get("marry_price") or 0)
        if price > 0:
            bal = await get_balance(interaction.guild.id, interaction.user.id)
            if bal < price:
                return await send_error_card(
                    interaction,
                    "Недостаточно средств",
                    f"Для регистрации брака нужно `{format_currency(price, eco_cfg)}`, на балансе `{format_currency(bal, eco_cfg)}`.",
                )

        view = MarryProposalView(interaction.guild, interaction.user, user, price, eco_cfg)
        msg = await interaction.followup.send(content=user.mention, view=view, wait=True)
        view.message = msg

    @app_commands.command(name="love-profile", description="Показать любовный профиль пары")
    @app_commands.describe(user="Пользователь (оставьте пустым для вашего профиля)")
    async def love_profile_cmd(self, interaction: discord.Interaction, user: Optional[discord.Member] = None):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction):
            return
        target = user or interaction.user
        m = await get_user_marriage(interaction.guild.id, target.id)
        if not m:
            return await send_error_card(interaction, "Нет брака", f"{target.mention} сейчас не состоит в браке.")

        view = LoveProfileView(interaction.guild, interaction.user, target, m)
        await view.build()
        await interaction.followup.send(view=view)

    @app_commands.command(name="marry-create", description="Принудительно зарегистрировать брак между двумя участниками")
    @app_commands.describe(user1="Первый участник", user2="Второй участник")
    @require_category("marry_manage")
    async def marry_create_cmd(self, interaction: discord.Interaction, user1: discord.Member, user2: discord.Member):
        if not interaction.guild:
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if user1.bot or user2.bot or user1.id == user2.id:
            return await send_error_card(interaction, "Ошибка", "Выберите двух разных реальных участников.")
        if await get_user_marriage(interaction.guild.id, user1.id) or await get_user_marriage(interaction.guild.id, user2.id):
            return await send_error_card(interaction, "Уже в браке", "Один из выбранных пользователей уже состоит в браке.")

        m = await create_marriage(interaction.guild.id, user1.id, user2.id)
        await _sync_marry_roles(interaction.guild, user1.id, user2.id, add=True)
        await interaction.followup.send(
            view=noris_card(
                f"Брак #{m['id']} создан",
                f"Зарегистрирован брак между {user1.mention} и {user2.mention}.",
                interaction.user,
            ),
            ephemeral=True,
        )

    @app_commands.command(name="marry-delete", description="Принудительно расторгнуть брак участника")
    @app_commands.describe(user="Один из партнёров")
    @require_category("marry_manage")
    async def marry_delete_cmd(self, interaction: discord.Interaction, user: discord.Member):
        if not interaction.guild:
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        m = await get_user_marriage(interaction.guild.id, user.id)
        if not m:
            return await send_error_card(interaction, "Не найдено", f"{user.mention} не состоит в активном браке.")

        await delete_marriage(int(m["id"]))
        await _sync_marry_roles(interaction.guild, int(m["user1_id"]), int(m["user2_id"]), add=False)
        await _cleanup_love_room(interaction.guild, m)
        await interaction.followup.send(
            view=noris_card(
                f"Брак #{m['id']} удалён",
                f"Брак между <@{m['user1_id']}> и <@{m['user2_id']}> расторгнут администратором.",
                interaction.user,
            ),
            ephemeral=True,
        )

    @app_commands.command(name="marry-manage", description="Настройки системы браков и любовных комнат")
    @require_category("marry_manage")
    async def marry_manage_cmd(self, interaction: discord.Interaction):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        view = MarryManageView(interaction.guild, interaction.user)
        await view.build()
        await interaction.followup.send(view=view, ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(MarryCog(bot))
