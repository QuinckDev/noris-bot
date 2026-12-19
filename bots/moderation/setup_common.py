import re
import discord
from bots.moderation.db import update_mod_config
from bots.moderation.utils import parse_duration
from core.style import safe_defer, send_error_card


def fmt_role(guild: discord.Guild, role_id: int | None, *, warn_hierarchy: bool = False) -> str:
    if not role_id:
        return "`Не задана`"
    role = guild.get_role(role_id)
    if not role:
        return f"`Удалена ({role_id})`"
    if warn_hierarchy and role >= guild.me.top_role:
        return f"{role.mention} *(выше роли бота)*"
    return role.mention


def fmt_thread(guild: discord.Guild, thread_id: int | None, empty_label: str = "`Не задан`") -> str:
    if not thread_id:
        return empty_label
    ch = guild.get_channel_or_thread(thread_id)
    if ch:
        return f"{ch.mention} (`{thread_id}`)"
    return f"<#{thread_id}> (`{thread_id}`)"


class SetPunishmentDurationModal(discord.ui.Modal):
    duration_input = discord.ui.TextInput(
        label="Длительность действия",
        placeholder="Пример: 1h, 12h, 1d, 7d, 30d",
        max_length=32,
    )

    def __init__(self, panel, config_column: str, modal_title: str):
        super().__init__(title=modal_title)
        self.panel = panel
        self.config_column = config_column

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return

        ok, seconds = parse_duration(self.duration_input.value, allow_permanent=False)
        if not ok or not seconds:
            return await send_error_card(
                interaction,
                "Неверный формат длительности",
                "Укажи положительную длительность в формате `30m`, `1h`, `1d`, `7d` (бессрочный срок здесь недоступен).",
            )

        await update_mod_config(interaction.guild.id, **{self.config_column: seconds})
        await self.panel.refresh(interaction)


class SetLogThreadModal(discord.ui.Modal, title="Указать ID канала или ветки"):
    thread_input = discord.ui.TextInput(
        label="ID текстового канала / ветки форума (или ссылка)",
        placeholder="Например: 1312345678901234567",
        max_length=120,
    )

    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction: discord.Interaction):
        if not await safe_defer(interaction):
            return

        matches = re.findall(r"\d{15,22}", self.thread_input.value.strip())
        if not matches:
            return await send_error_card(
                interaction,
                "Неверный ID",
                "Укажи корректный числовой **ID канала или ветки (поста форума)** либо ссылку на них.",
            )

        target_id = int(matches[-1])
        guild = interaction.guild
        channel = guild.get_channel_or_thread(target_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(target_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None

        if channel is None or getattr(channel, "guild", None) != guild:
            return await send_error_card(
                interaction,
                "Канал / ветка не найдены",
                f"Канал или ветка с ID `{target_id}` не найдены на этом сервере, либо у бота нет к ним доступа.",
            )

        if not isinstance(channel, (discord.Thread, discord.TextChannel)):
            return await send_error_card(
                interaction,
                "Неверный тип канала",
                "Укажи **ID текстового канала** или **ID поста (ветки)** внутри форума (не родительский форум-канал).",
            )

        await update_mod_config(guild.id, **{self.panel.selected_log_slot: channel.id})
        await self.panel.refresh(interaction)
