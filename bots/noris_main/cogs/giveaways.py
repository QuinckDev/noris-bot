import json
import random
import re
import time
import traceback
from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands, tasks
from core.permissions import has_category_access, is_user_quarantined, require_category
from core.style import (
    clean_inline,
    noris_card,
    resolve_sendable_channel,
    safe_defer,
    safe_send_dm,
    send_error_card,
    spawn_background,
)
from core.time_utils import format_duration, parse_duration
from bots.noris_main.db import (
    count_giveaway_entries,
    create_giveaway,
    get_giveaway,
    get_giveaway_by_message,
    get_giveaway_entries,
    list_expired_giveaways,
    set_giveaway_message,
    toggle_giveaway_entry,
    update_giveaway,
)


def build_giveaway_view(gw: dict, entries_count: int) -> discord.ui.LayoutView:
    gw_id = int(gw["id"])
    status = gw["status"]
    req_role = f"\n• **Требуемая роль:** <@&{gw['required_role_id']}>" if gw.get("required_role_id") else ""
    desc_block = f"{gw['description']}\n\n" if gw.get("description") else ""

    if status == "active":
        status_line = f"🎉 **Идёт набор участников** • Итоги <t:{int(gw['ends_at'])}:R> (<t:{int(gw['ends_at'])}:f>)"
        winners_block = ""
    elif status == "ended":
        winner_ids = json.loads(gw.get("winner_ids") or "[]")
        w_str = ", ".join(f"<@{uid}>" for uid in winner_ids) if winner_ids else "Недостаточно участников"
        status_line = f"🏁 **Завершён** (<t:{int(gw['ends_at'])}:f>)"
        winners_block = f"\n🏆 **Победители:** {w_str}"
    else:
        status_line = "🗑 **Удалён**"
        winners_block = ""

    body = (
        f"### 🎁 Розыгрыш • {clean_inline(gw['prize'])}\n"
        f"{desc_block}"
        f"• **Статус:** {status_line}\n"
        f"• **Победителей:** `{gw['winners_count']}` • **Участников:** `{entries_count}`{req_role}\n"
        f"• **Организатор:** <@{gw['host_id']}>{winners_block}\n\n"
        f"-# Розыгрыш #{gw_id}"
    )

    items: list[discord.ui.Item] = [discord.ui.TextDisplay(body)]
    if status == "active":
        items.append(discord.ui.Separator())
        items.append(discord.ui.ActionRow(GiveawayJoinButton(gw_id, entries_count)))

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


class GiveawayJoinButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_gw:join:(?P<gw_id>\d+)",
):
    def __init__(self, gw_id: int, count: int = 0):
        self.gw_id = gw_id
        super().__init__(
            discord.ui.Button(
                label=f"Участвовать ({count})",
                style=discord.ButtonStyle.primary,
                emoji="🎉",
                custom_id=f"noris_gw:join:{gw_id}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(int(match["gw_id"]))

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")

        gw = await get_giveaway(self.gw_id)
        if not gw or gw["status"] != "active":
            return await send_error_card(interaction, "Завершён", "Этот розыгрыш уже завершён или удалён.")
        if int(time.time()) >= int(gw["ends_at"]):
            return await send_error_card(interaction, "Время вышло", "Приём заявок завершён, подводим итоги.")

        req_role_id = gw.get("required_role_id")
        if req_role_id and not any(r.id == int(req_role_id) for r in interaction.user.roles):
            return await send_error_card(
                interaction,
                "Нет требуемой роли",
                f"Для участия в этом розыгрыше требуется роль <@&{req_role_id}>.",
            )

        joined, cnt = await toggle_giveaway_entry(self.gw_id, interaction.user.id)
        updated_view = build_giveaway_view(gw, cnt)
        try:
            await interaction.message.edit(view=updated_view)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

        msg_txt = "Вы участвуете в розыгрыше! Удачи 🍀" if joined else "Вы сняли свою заявку на участие в розыгрыше."
        await interaction.followup.send(
            view=noris_card(f"Розыгрыш #{self.gw_id}", msg_txt, interaction.user),
            ephemeral=True,
        )


async def draw_giveaway_winners(bot: commands.Bot, gw: dict, *, reroll: bool = False) -> list[int]:
    guild = bot.get_guild(int(gw["guild_id"]))
    entries = await get_giveaway_entries(int(gw["id"]))
    valid_ids = entries
    if guild:
        req_rid = gw.get("required_role_id")
        valid_ids = []
        for uid in entries:
            m = guild.get_member(uid)
            if not m or m.bot:
                continue
            if req_rid and not any(r.id == int(req_rid) for r in m.roles):
                continue
            valid_ids.append(uid)

    k = min(int(gw["winners_count"]), len(valid_ids))
    winners = random.sample(valid_ids, k) if k > 0 else []
    updated = await update_giveaway(int(gw["id"]), status="ended", winner_ids=winners)

    if guild and updated:
        ch = await resolve_sendable_channel(guild, int(updated["channel_id"]))
        cnt = len(entries)
        if ch:
            try:
                if updated.get("message_id"):
                    msg = await ch.fetch_message(int(updated["message_id"]))
                    await msg.edit(view=build_giveaway_view(updated, cnt))
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                pass

            if winners:
                mentions = ", ".join(f"<@{uid}>" for uid in winners)
                prefix = "🔄 **Перевыбор победителей!**\n" if reroll else "🎉 **Розыгрыш завершён!**\n"
                try:
                    await ch.send(
                        content=mentions,
                        view=noris_card(
                            f"Итоги розыгрыша #{updated['id']} • {updated['prize']}",
                            f"{prefix}🏆 Победители: {mentions}\n• **Приз:** {updated['prize']}",
                        ),
                    )
                except (discord.Forbidden, discord.HTTPException):
                    pass
                for uid in winners:
                    m = guild.get_member(uid)
                    spawn_background(
                        safe_send_dm(
                            m,
                            f"{guild.name} • Победа в розыгрыше!",
                            f"Вы выиграли приз **{updated['prize']}** в розыгрыше `#{updated['id']}`! Обратитесь к <@{updated['host_id']}>.",
                        ),
                        label="gw_winner_dm",
                    )
            else:
                try:
                    await ch.send(
                        view=noris_card(
                            f"Розыгрыш #{updated['id']} завершён",
                            f"Для приза **{updated['prize']}** не набралось подходящих участников.",
                        )
                    )
                except (discord.Forbidden, discord.HTTPException):
                    pass

    return winners


class ExtendGiveawayModal(discord.ui.Modal, title="Продлить розыгрыш"):
    extra_in = discord.ui.TextInput(
        label="На сколько продлить? (например: 30m, 2h, 1d)",
        placeholder="1h",
        max_length=24,
    )

    def __init__(self, gw: dict, message: discord.Message):
        super().__init__()
        self.gw = gw
        self.message = message

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction, ephemeral=True):
            return
        ok, secs = parse_duration(self.extra_in.value, allow_permanent=False)
        if not ok or not secs or secs < 60:
            return await send_error_card(interaction, "Ошибка", "Укажите длительность от `1m` (например: `30m`, `2h`, `1d`).")

        base = max(int(time.time()), int(self.gw["ends_at"]))
        new_end = base + secs
        updated = await update_giveaway(int(self.gw["id"]), ends_at=new_end, status="active")
        cnt = await count_giveaway_entries(int(self.gw["id"]))
        try:
            await self.message.edit(view=build_giveaway_view(updated, cnt))
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass

        await interaction.followup.send(
            view=noris_card(
                f"Розыгрыш #{self.gw['id']} продлён",
                f"Добавлено `{format_duration(secs)}`. Новое время завершения: <t:{new_end}:f>.",
                interaction.user,
            ),
            ephemeral=True,
        )


class GiveawaysCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._ctx_menus = [
            app_commands.ContextMenu(name="Завершить розыгрыш", callback=self.ctx_end_giveaway),
            app_commands.ContextMenu(name="Перевыбрать победителей", callback=self.ctx_reroll_giveaway),
            app_commands.ContextMenu(name="Продлить розыгрыш", callback=self.ctx_extend_giveaway),
            app_commands.ContextMenu(name="Удалить розыгрыш", callback=self.ctx_delete_giveaway),
        ]
        for menu in self._ctx_menus:
            self.bot.tree.add_command(menu)
        self._gw_loop.start()

    def cog_unload(self):
        self._gw_loop.cancel()
        for menu in self._ctx_menus:
            self.bot.tree.remove_command(menu.name, type=menu.type)

    @tasks.loop(seconds=15)
    async def _gw_loop(self):
        try:
            expired = await list_expired_giveaways()
            for gw in expired:
                try:
                    await draw_giveaway_winners(self.bot, gw, reroll=False)
                except Exception:
                    traceback.print_exc()
        except Exception:
            traceback.print_exc()

    @_gw_loop.before_loop
    async def _before_gw_loop(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="giveaway-create", description="Создать новый розыгрыш на сервере")
    @app_commands.describe(
        prize="Приз розыгрыша",
        duration="Длительность (например: 30m, 2h, 3d)",
        winners="Количество победителей (1–20)",
        channel="Канал публикации (пусто = текущий канал)",
        description="Дополнительное описание / условия",
        required_role="Обязательная роль для участия (опционально)",
    )
    @require_category("giveaways")
    async def giveaway_create_cmd(
        self,
        interaction: discord.Interaction,
        prize: str,
        duration: str,
        winners: app_commands.Range[int, 1, 20] = 1,
        channel: Optional[discord.TextChannel] = None,
        description: Optional[str] = "",
        required_role: Optional[discord.Role] = None,
    ):
        if not interaction.guild:
            return
        if not await safe_defer(interaction, ephemeral=True):
            return

        ok, secs = parse_duration(duration, allow_permanent=False)
        if not ok or not secs or secs < 60:
            return await send_error_card(interaction, "Неверный срок", "Укажите длительность от `1m` (например: `1h`, `2d`).")

        target_ch = channel or interaction.channel
        if not isinstance(target_ch, (discord.TextChannel, discord.Thread)):
            return await send_error_card(interaction, "Ошибка", "Нельзя опубликовать розыгрыш в этом канале.")

        ends_at = int(time.time()) + secs
        gw = await create_giveaway(
            interaction.guild.id,
            target_ch.id,
            interaction.user.id,
            prize=prize,
            description=description or "",
            winners_count=winners,
            ends_at=ends_at,
            required_role_id=required_role.id if required_role else None,
        )

        try:
            msg = await target_ch.send(view=build_giveaway_view(gw, 0))
            await set_giveaway_message(gw["id"], msg.id)
        except (discord.Forbidden, discord.HTTPException):
            await update_giveaway(gw["id"], status="deleted")
            return await send_error_card(interaction, "Ошибка прав", f"Не удалось отправить розыгрыш в {target_ch.mention}.")

        await interaction.followup.send(
            view=noris_card(
                f"Розыгрыш #{gw['id']} запущен",
                f"Опубликован в {target_ch.mention}.\n• **Приз:** {prize}\n• **Завершение:** <t:{ends_at}:f>",
                interaction.user,
            ),
            ephemeral=True,
        )

    async def _check_ctx_giveaway(self, interaction: discord.Interaction, message: discord.Message) -> dict | None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return None
        if not await has_category_access(interaction.guild, interaction.user, "giveaways"):
            await send_error_card(interaction, "Нет доступа", "Управлять розыгрышами могут пользователи с правом `giveaways` (`/permissions`).")
            return None
        gw = await get_giveaway_by_message(interaction.guild.id, message.id)
        if not gw:
            await send_error_card(interaction, "Не розыгрыш", "Выбранное сообщение не является карточкой розыгрыша.")
            return None
        return gw

    async def ctx_end_giveaway(self, interaction: discord.Interaction, message: discord.Message):
        if not await safe_defer(interaction, ephemeral=True):
            return
        gw = await self._check_ctx_giveaway(interaction, message)
        if not gw:
            return
        if gw["status"] != "active":
            return await send_error_card(interaction, "Уже завершён", "Этот розыгрыш уже не активен.")
        winners = await draw_giveaway_winners(self.bot, gw, reroll=False)
        w_txt = ", ".join(f"<@{u}>" for u in winners) if winners else "нет участников"
        await interaction.followup.send(
            view=noris_card(f"Розыгрыш #{gw['id']} завершён досрочно", f"Победители: {w_txt}", interaction.user),
            ephemeral=True,
        )

    async def ctx_reroll_giveaway(self, interaction: discord.Interaction, message: discord.Message):
        if not await safe_defer(interaction, ephemeral=True):
            return
        gw = await self._check_ctx_giveaway(interaction, message)
        if not gw:
            return
        if gw["status"] == "deleted":
            return await send_error_card(interaction, "Удалён", "Нельзя перевыбрать победителей в удалённом розыгрыше.")
        winners = await draw_giveaway_winners(self.bot, gw, reroll=True)
        w_txt = ", ".join(f"<@{u}>" for u in winners) if winners else "нет подходящих участников"
        await interaction.followup.send(
            view=noris_card(f"Перевыбор • Розыгрыш #{gw['id']}", f"Новые победители: {w_txt}", interaction.user),
            ephemeral=True,
        )

    async def ctx_extend_giveaway(self, interaction: discord.Interaction, message: discord.Message):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await has_category_access(interaction.guild, interaction.user, "giveaways"):
            return await send_error_card(interaction, "Нет доступа", "Нет прав управления розыгрышами (`giveaways`).")
        gw = await get_giveaway_by_message(interaction.guild.id, message.id)
        if not gw or gw["status"] == "deleted":
            return await send_error_card(interaction, "Не найдено", "Это сообщение не является активным розыгрышем.")
        await interaction.response.send_modal(ExtendGiveawayModal(gw, message))

    async def ctx_delete_giveaway(self, interaction: discord.Interaction, message: discord.Message):
        if not await safe_defer(interaction, ephemeral=True):
            return
        gw = await self._check_ctx_giveaway(interaction, message)
        if not gw:
            return
        await update_giveaway(int(gw["id"]), status="deleted")
        try:
            await message.delete()
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass
        await interaction.followup.send(
            view=noris_card(f"Розыгрыш #{gw['id']} удалён", "Розыгрыш отменён, сообщение удалено.", interaction.user),
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(GiveawaysCog(bot))
