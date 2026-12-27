import asyncio
import io
import time
from datetime import datetime
import traceback
from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands, tasks
from core.image_cards import fetch_image_bytes, render_love_profile_card
from core.economy import (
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
    safe_send_dm,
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
    get_marriage_by_room_id,
    get_user_marriage,
    list_active_marriages,
    update_main_settings,
    update_marriage,
)


def _resolve_love_room_title(guild: discord.Guild, marriage: dict) -> str:
    custom = (marriage.get("love_room_name") or "").strip()
    if custom:
        return custom[:64]
    u1 = guild.get_member(int(marriage["user1_id"]))
    u2 = guild.get_member(int(marriage["user2_id"]))
    n1 = u1.display_name if u1 else str(marriage["user1_id"])
    n2 = u2.display_name if u2 else str(marriage["user2_id"])
    return f"💕 {n1[:14]} & {n2[:14]}"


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
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass


# ==============================================================================
# Proposal View (/marry)
# ==============================================================================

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

        settings = await get_main_settings(self.guild.id)
        trig_line = (
            f"\n• Зайти в личную любовную комнату можно через канал <#{settings['marry_trigger_channel_id']}>."
            if settings.get("marry_trigger_channel_id")
            else ""
        )

        body = (
            f"💖 {self.proposer.mention} и {self.target.mention} теперь официально в браке!\n\n"
            f"• **Дата свадьбы:** <t:{int(marriage['married_at'])}:f>\n"
            f"• Управлять профилем и названием лаврумы можно в `/love-profile`.{trig_line}"
        )
        await interaction.edit_original_response(view=noris_card("💍 Брак зарегистрирован!", body, self.target))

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


class LoveRoomNameModal(discord.ui.Modal, title="Название любовной комнаты"):
    name_in = discord.ui.TextInput(
        label="Новое название канала (пусто = по умолчанию)",
        placeholder="Например: Наш уютный уголок",
        max_length=64,
        required=False,
    )

    def __init__(self, panel: "LoveProfileView", current_name: str):
        super().__init__()
        self.panel = panel
        self.name_in.default = current_name[:64]

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        m = await get_user_marriage(guild.id, self.panel.target.id)
        if not m:
            return await send_error_card(interaction, "Ошибка", "Брак уже не активен.")

        new_name = self.name_in.value.strip()[:64]
        updated = await update_marriage(int(m["id"]), love_room_name=new_name)

        # Если лаврума сейчас открыта — сразу переименовываем живой голосовой канал
        if updated and updated.get("love_room_id"):
            vc = guild.get_channel(int(updated["love_room_id"]))
            if isinstance(vc, discord.VoiceChannel):
                try:
                    await vc.edit(
                        name=_resolve_love_room_title(guild, updated),
                        reason=f"Смена названия лаврумы от {interaction.user}",
                    )
                except (discord.Forbidden, discord.HTTPException):
                    pass

        shown = new_name if new_name else "По умолчанию (ники пары)"
        self.panel.notice = f"Название лаврумы обновлено: **{clean_inline(shown)}**."
        await self.panel.refresh(interaction)


class LoveProfileActionsRow(discord.ui.ActionRow["LoveProfileView"]):
    def __init__(self, *, paid_mode: bool, has_active_sub: bool):
        super().__init__()
        b_dep = discord.ui.Button(label="Пополнить банк", style=discord.ButtonStyle.primary)
        b_dep.callback = self.on_deposit
        b_bio = discord.ui.Button(label="Статус", style=discord.ButtonStyle.secondary)
        b_bio.callback = self.on_bio
        b_name = discord.ui.Button(label="Название лаврумы", style=discord.ButtonStyle.secondary)
        b_name.callback = self.on_room_name
        self.add_item(b_dep)
        self.add_item(b_bio)
        self.add_item(b_name)

        if paid_mode:
            b_sub = discord.ui.Button(
                label="Продлить лавруму" if has_active_sub else "Оплатить лавруму",
                style=discord.ButtonStyle.success,
            )
            b_sub.callback = self.on_pay_room
            self.add_item(b_sub)

        b_div = discord.ui.Button(label="Развестись", style=discord.ButtonStyle.danger)
        b_div.callback = self.on_divorce
        self.add_item(b_div)

    async def on_deposit(self, interaction: discord.Interaction):
        await interaction.response.send_modal(LoveDepositModal(self.view))

    async def on_bio(self, interaction: discord.Interaction):
        await interaction.response.send_modal(LoveBioModal(self.view, self.view.marriage.get("bio") or ""))

    async def on_room_name(self, interaction: discord.Interaction):
        await interaction.response.send_modal(LoveRoomNameModal(self.view, self.view.marriage.get("love_room_name") or ""))

    async def on_pay_room(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        m = await get_user_marriage(guild.id, self.view.target.id)
        if not m:
            return await send_error_card(interaction, "Ошибка", "Брак уже не активен.")

        eco_cfg = await get_economy_config(guild.id)
        now = int(time.time())
        has_sub = bool(m.get("love_room_expires_at") and int(m["love_room_expires_at"]) > now)
        price = int(eco_cfg["room_prolong_price"] if has_sub else eco_cfg["room_price"])
        days = int(eco_cfg["role_duration_days"] or 30)

        if int(m["love_balance"]) >= price:
            await update_marriage(int(m["id"]), love_balance=int(m["love_balance"]) - price)
        else:
            ok, _ = await remove_balance(
                guild.id,
                interaction.user.id,
                price,
                tx_type="love_room",
                description="Оплата доступа к любовной комнате",
            )
            if not ok:
                return await send_error_card(
                    interaction,
                    "Недостаточно средств",
                    f"Нужно `{format_currency(price, eco_cfg)}` (в семейном банке или на вашем балансе).",
                )

        base = max(now, int(m.get("love_room_expires_at") or now))
        new_exp = base + days * 86400
        await update_marriage(int(m["id"]), love_room_expires_at=new_exp)
        self.view.notice = f"Доступ к любовной комнате оплачен до <t:{new_exp}:D>!"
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
        self.card_file: discord.File | None = None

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

        settings = await get_main_settings(self.guild.id)
        eco_cfg = await get_economy_config(self.guild.id)
        m = self.marriage
        now = int(time.time())
        days_together = max(0, (now - int(m["married_at"])) // 86400)

        paid_mode = bool(settings.get("marry_room_paid"))
        has_sub = bool(m.get("love_room_expires_at") and int(m["love_room_expires_at"]) > now)

        room_ch = self.guild.get_channel(int(m["love_room_id"])) if m.get("love_room_id") else None
        room_title = _resolve_love_room_title(self.guild, m)
        trig_id = settings.get("marry_trigger_channel_id")

        if room_ch:
            room_status = f"🟢 Открыта сейчас: {room_ch.mention}"
        elif paid_mode and not has_sub:
            room_status = f"🔒 Требуется оплата (`{format_currency(int(eco_cfg['room_price']), eco_cfg)}`)"
        elif trig_id:
            room_status = f"Зайдите в <#{trig_id}>, чтобы открыть комнату"
        else:
            room_status = "Канал входа не настроен в `/marry-manage`"

        sub_line = ""
        if paid_mode:
            sub_line = f"\n• **Подписка на лавруму:** {'до <t:' + str(int(m['love_room_expires_at'])) + ':D>' if has_sub else 'Не оплачена'}"

        bio_line = f"\n> {clean_inline(m.get('bio'))}" if m.get("bio") else ""
        prefix = f"> {self.notice}\n\n" if self.notice else ""

        u1 = self.guild.get_member(int(m["user1_id"]))
        u2 = self.guild.get_member(int(m["user2_id"]))
        n1 = u1.display_name if u1 else f"ID {m['user1_id']}"
        n2 = u2.display_name if u2 else f"ID {m['user2_id']}"
        av1, av2 = await asyncio.gather(
            fetch_image_bytes(u1.display_avatar.with_size(256).url if u1 else None),
            fetch_image_bytes(u2.display_avatar.with_size(256).url if u2 else None),
        )
        married_date = datetime.fromtimestamp(int(m["married_at"])).strftime("%d.%m.%Y")
        plain_room_st = (
            "Открыта сейчас"
            if room_ch
            else ("Требуется оплата" if (paid_mode and not has_sub) else "Зайдите в канал входа")
        )
        plain_bal = f"{int(m['love_balance']):,}".replace(",", " ") + f" {eco_cfg.get('currency_name') or 'монет'}"

        png_bytes = await asyncio.to_thread(
            render_love_profile_card,
            marriage_id=int(m["id"]),
            name1=n1,
            name2=n2,
            days_together=days_together,
            married_date=married_date,
            love_balance=plain_bal,
            voice_str=format_voice_short(int(m["love_voice_seconds"])),
            room_name=room_title,
            room_status=plain_room_st,
            bio=m.get("bio") or "",
            avatar1_bytes=av1,
            avatar2_bytes=av2,
        )
        filename = f"love_profile_{m['id']}.png"
        self.card_file = discord.File(io.BytesIO(png_bytes), filename=filename)

        is_partner = self.caller.id in (int(m["user1_id"]), int(m["user2_id"]))
        rows = [LoveProfileActionsRow(paid_mode=paid_mode, has_active_sub=has_sub)] if is_partner else []

        items: list[discord.ui.Item] = [
            discord.ui.MediaGallery(discord.MediaGalleryItem(media=f"attachment://{filename}"))
        ]
        if self.notice:
            items.append(discord.ui.TextDisplay(f"> {self.notice}"))
        if rows:
            items.append(discord.ui.Separator())
            items.extend(rows)
        self.add_item(discord.ui.Container(*items, accent_color=None))

    async def refresh(self, interaction: discord.Interaction):
        await self.build()
        try:
            attachments = [self.card_file] if self.card_file else []
            if interaction.response.is_done():
                await interaction.edit_original_response(view=self, attachments=attachments)
            else:
                await interaction.response.edit_message(view=self, attachments=attachments)
        except (discord.NotFound, discord.HTTPException):
            pass


# ==============================================================================
# /marry-manage Admin Settings Panel (with Join-to-Create setup)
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
        self.view.notice = f"Роль брака установлена: {role.mention}."
        await self.view.refresh(interaction)


class MarryCatSelectRow(discord.ui.ActionRow["MarryManageView"]):
    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.category],
        placeholder="Выбрать категорию любовных комнат (— · Любовные)...",
    )
    async def on_cat(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        await update_main_settings(interaction.guild.id, marry_category_id=select.values[0].id)
        self.view.notice = f"Категория любовных комнат: <#{select.values[0].id}>."
        await self.view.refresh(interaction)


class MarryTriggerSelectRow(discord.ui.ActionRow["MarryManageView"]):
    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.voice],
        placeholder="Выбрать канал-триггер входа (🤍 · Войти)...",
    )
    async def on_trigger(self, interaction: discord.Interaction, select: discord.ui.ChannelSelect):
        if not await safe_defer(interaction):
            return
        vc = interaction.guild.get_channel(select.values[0].id)
        updates = {"marry_trigger_channel_id": select.values[0].id}
        if vc and vc.category_id:
            updates["marry_category_id"] = vc.category_id
        await update_main_settings(interaction.guild.id, **updates)
        self.view.notice = f"Канал входа в лаврумы: <#{select.values[0].id}>."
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
        self.view.notice = f"Канал логов браков: <#{select.values[0].id}>."
        await self.view.refresh(interaction)


class MarryManageButtonsRow(discord.ui.ActionRow["MarryManageView"]):
    def __init__(self, paid_mode: bool):
        super().__init__()
        b_auto = discord.ui.Button(label="Автосоздать «— · Любовные» и «🤍 · Войти»", style=discord.ButtonStyle.success)
        b_auto.callback = self.on_auto_setup
        b_mode = discord.ui.Button(
            label="Режим: Платная аренда" if paid_mode else "Режим: Бесплатно для пар",
            style=discord.ButtonStyle.secondary,
        )
        b_mode.callback = self.on_toggle_paid
        self.add_item(b_auto)
        self.add_item(b_mode)

    async def on_auto_setup(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        guild = interaction.guild
        st = await get_main_settings(guild.id)
        marry_role = guild.get_role(st["marry_role_id"]) if st.get("marry_role_id") else None

        cat_overwrites = {
            guild.me: discord.PermissionOverwrite(
                view_channel=True, connect=True, manage_channels=True, move_members=True, manage_permissions=True
            ),
        }
        trig_overwrites = {
            guild.me: discord.PermissionOverwrite(
                view_channel=True, connect=True, manage_channels=True, move_members=True, manage_permissions=True
            ),
        }
        if marry_role:
            trig_overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=True, connect=False)
            trig_overwrites[marry_role] = discord.PermissionOverwrite(view_channel=True, connect=True)
        else:
            trig_overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=True, connect=True)

        try:
            cat = await guild.create_category("— · Любовные", overwrites=cat_overwrites, reason="Noris Marry: автонастройка лаврум")
            trig = await guild.create_voice_channel(
                name="🤍 · Войти",
                category=cat,
                user_limit=1,
                overwrites=trig_overwrites,
                reason="Noris Marry: канал-триггер любовных комнат",
            )
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(
                interaction,
                "Ошибка прав",
                "Не удалось создать категорию и голосовой канал. Проверьте права бота («Управление каналами» и «Управление правами»).",
            )

        await update_main_settings(guild.id, marry_category_id=cat.id, marry_trigger_channel_id=trig.id)
        self.view.notice = f"Созданы категория {cat.mention} и канал входа {trig.mention} (`00 / 01`)."
        await self.view.refresh(interaction)

    async def on_toggle_paid(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return
        st = await get_main_settings(interaction.guild.id)
        new_val = 0 if st.get("marry_room_paid") else 1
        await update_main_settings(interaction.guild.id, marry_room_paid=new_val)
        self.view.notice = (
            "Включён платный режим: пары оплачивают доступ к лавруме в `/love-profile`."
            if new_val
            else "Включён бесплатный режим: любая пара в браке может заходить в `🤍 · Войти`."
        )
        await self.view.refresh(interaction)


class MarryManageView(NorisLayout):
    def __init__(self, guild: discord.Guild, caller: discord.Member):
        super().__init__(timeout=300)
        self.guild = guild
        self.caller = caller
        self.notice: str | None = None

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
        trig_txt = f"<#{st['marry_trigger_channel_id']}>" if st.get("marry_trigger_channel_id") else "`Не задан`"
        log_txt = f"<#{st['marry_log_channel_id']}>" if st.get("marry_log_channel_id") else "`Не задан`"
        paid_mode = bool(st.get("marry_room_paid"))
        mode_txt = "💳 Платная подписка (в `/love-profile`)" if paid_mode else "🆓 Бесплатно для всех пар в браке"
        prefix = f"> {self.notice}\n\n" if self.notice else ""

        body = (
            f"{prefix}• **Активных браков:** `{len(marriages)}`\n"
            f"• **Роль брака:** {role_txt}\n"
            f"• **Категория лаврум:** {cat_txt}\n"
            f"• **Канал входа (триггер `00/01`):** {trig_txt}\n"
            f"• **Канал логов браков:** {log_txt}\n"
            f"• **Доступ к лаврумам:** {mode_txt}\n\n"
            "-# Когда партнёр заходит в канал входа, бот создаёт закрытую комнату пары и перекидывает обоих супругов туда. Когда комната пустеет — она автоматически удаляется."
        )
        self.add_item(
            self.build_container(
                "Браки • Настройка системы и лаврум",
                body,
                self.caller,
                MarryRoleSelectRow(),
                MarryCatSelectRow(),
                MarryTriggerSelectRow(),
                MarryLogSelectRow(),
                MarryManageButtonsRow(paid_mode=paid_mode),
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
# Marry Cog (with Join-to-Create Love Rooms)
# ==============================================================================

class MarryCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._room_locks: dict[tuple[int, int], asyncio.Lock] = {}
        self._couple_voice_loop.start()

    def cog_unload(self):
        self._couple_voice_loop.cancel()

    def _get_lock(self, guild_id: int, marriage_id: int) -> asyncio.Lock:
        key = (guild_id, marriage_id)
        if key not in self._room_locks:
            self._room_locks[key] = asyncio.Lock()
        return self._room_locks[key]

    async def _handle_trigger_join(self, member: discord.Member, trigger_ch: discord.VoiceChannel, settings: dict):
        guild = member.guild
        marriage = await get_user_marriage(guild.id, member.id)
        if not marriage:
            try:
                await member.move_to(None, reason="Вход в канал любовных комнат без брака")
            except (discord.Forbidden, discord.HTTPException):
                pass
            spawn_background(
                safe_send_dm(
                    member,
                    f"{guild.name} • Любовные комнаты",
                    f"Канал **{trigger_ch.name}** доступен только участникам, состоящим в браке (`/marry`).",
                ),
                label="loveroom_no_marry_dm",
            )
            return

        now = int(time.time())
        if settings.get("marry_room_paid"):
            exp = marriage.get("love_room_expires_at")
            if not exp or now >= int(exp):
                try:
                    await member.move_to(None, reason="Подписка на любовную комнату не оплачена")
                except (discord.Forbidden, discord.HTTPException):
                    pass
                spawn_background(
                    safe_send_dm(
                        member,
                        f"{guild.name} • Любовная комната не оплачена",
                        "Чтобы заходить в любовную комнату, оплатите или продлите доступ в `/love-profile`.",
                    ),
                    label="loveroom_unpaid_dm",
                )
                return

        lock = self._get_lock(guild.id, int(marriage["id"]))
        async with lock:
            # Перечитываем свежую запись под локом на случай одновременного входа обоих супругов
            fresh = await get_user_marriage(guild.id, member.id)
            if not fresh:
                return

            existing_vc = guild.get_channel(int(fresh["love_room_id"])) if fresh.get("love_room_id") else None
            if isinstance(existing_vc, discord.VoiceChannel):
                try:
                    await member.move_to(existing_vc, reason="Переход в активную любовную комнату пары")
                except (discord.Forbidden, discord.HTTPException):
                    pass
                return

            cat_id = settings.get("marry_category_id")
            cat = guild.get_channel(int(cat_id)) if cat_id else trigger_ch.category
            room_name = _resolve_love_room_title(guild, fresh)

            overwrites: dict[discord.Role | discord.Member, discord.PermissionOverwrite] = {
                guild.default_role: discord.PermissionOverwrite(view_channel=True, connect=False),
                guild.me: discord.PermissionOverwrite(
                    view_channel=True,
                    connect=True,
                    manage_channels=True,
                    move_members=True,
                    manage_permissions=True,
                ),
            }
            for uid in (int(fresh["user1_id"]), int(fresh["user2_id"])):
                partner = guild.get_member(uid)
                if partner:
                    overwrites[partner] = discord.PermissionOverwrite(
                        view_channel=True,
                        connect=True,
                        speak=True,
                        stream=True,
                        use_voice_activation=True,
                    )

            try:
                vc = await guild.create_voice_channel(
                    name=room_name,
                    category=cat if isinstance(cat, discord.CategoryChannel) else None,
                    user_limit=0,
                    overwrites=overwrites,
                    reason=f"Noris Marry: Join-to-Create лаврума пары #{fresh['id']}",
                )
            except (discord.Forbidden, discord.HTTPException):
                return

            await update_marriage(int(fresh["id"]), love_room_id=vc.id)

            try:
                await member.move_to(vc, reason="Перемещение в созданную любовную комнату")
            except (discord.Forbidden, discord.HTTPException):
                # Если участник успел выйти из триггера до перемещения — удаляем пустую комнату
                await update_marriage(int(fresh["id"]), love_room_id=None)
                try:
                    await vc.delete(reason="Участник покинул голосовой канал до перемещения")
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass

    @commands.Cog.listener()
    async def on_ready(self):
        # Очищаем пустые лаврумы, оставшиеся после перезапуска бота
        for guild in list(self.bot.guilds):
            marriages = await list_active_marriages(guild.id)
            for m in marriages:
                if not m.get("love_room_id"):
                    continue
                vc = guild.get_channel(int(m["love_room_id"]))
                if vc is None:
                    await update_marriage(int(m["id"]), love_room_id=None)
                elif isinstance(vc, discord.VoiceChannel) and len([x for x in vc.members if not x.bot]) == 0:
                    await update_marriage(int(m["id"]), love_room_id=None)
                    try:
                        await vc.delete(reason="Noris Marry: очистка пустой лаврумы после запуска")
                    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                        pass

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        if member.bot:
            return
        guild = member.guild
        settings = await get_main_settings(guild.id)
        trig_id = settings.get("marry_trigger_channel_id")

        # 1. Вход в канал-триггер (🤍 · Войти)
        if trig_id and after.channel and after.channel.id == int(trig_id) and (not before.channel or before.channel.id != int(trig_id)):
            await self._handle_trigger_join(member, after.channel, settings)

        # 2. Выход из любовной комнаты — автоудаление, если оба супруга вышли
        if before.channel and before.channel != after.channel:
            m = await get_marriage_by_room_id(guild.id, before.channel.id)
            if m and len([x for x in before.channel.members if not x.bot]) == 0:
                lock = self._get_lock(guild.id, int(m["id"]))
                async with lock:
                    vc = guild.get_channel(before.channel.id)
                    if vc and len([x for x in vc.members if not x.bot]) == 0:
                        await update_marriage(int(m["id"]), love_room_id=None)
                        try:
                            await vc.delete(reason="Noris Marry: любовная комната опустела")
                        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                            pass

    @tasks.loop(seconds=60)
    async def _couple_voice_loop(self):
        try:
            now = int(time.time())
            for guild in list(self.bot.guilds):
                settings = await get_main_settings(guild.id)
                paid_mode = bool(settings.get("marry_room_paid"))
                marriages = await list_active_marriages(guild.id)
                for m in marriages:
                    # 1. Совместный голосовой онлайн пары
                    m1 = guild.get_member(int(m["user1_id"]))
                    m2 = guild.get_member(int(m["user2_id"]))
                    if (
                        m1 and m2
                        and m1.voice and m1.voice.channel
                        and m2.voice and m2.voice.channel
                        and m1.voice.channel.id == m2.voice.channel.id
                    ):
                        await add_marriage_voice(int(m["id"]), 60)

                    # 2. Если включён платный режим и подписка истекла — закрываем комнату
                    if paid_mode and m.get("love_room_id") and m.get("love_room_expires_at") and now >= int(m["love_room_expires_at"]):
                        await _cleanup_love_room(guild, m)
                        await update_marriage(int(m["id"]), love_room_id=None)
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

    @app_commands.command(name="love-profile", description="Показать любовный профиль пары и настроить лавруму")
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
        await interaction.followup.send(view=view, file=view.card_file)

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

    @app_commands.command(name="marry-manage", description="Настройки системы браков и Join-to-Create лаврум")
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
