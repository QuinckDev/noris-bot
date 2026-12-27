from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import is_user_quarantined
from core.staff_engine import BRANCH_SPECS, register_staff_branch
from core.staff_engine.db import get_branch_config, get_staff_member, increment_extra_stat, is_blacklisted
from core.style import clean_inline, noris_card, safe_defer, send_error_card
from bots.events.db import (
    get_active_activity_ban,
    get_latest_active_session,
    get_mafia_penalty,
)
from bots.events.utils import is_branch_host, member_has_mafia_priority


class MafiamodsCheckCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="mafiamods-check", description="Проверка игрока перед игрой в Мафию (бан, приоритет, фолы/ППК, ЧС)")
    @app_commands.describe(user="Проверяемый игрок (пусто = проверить вас)")
    async def mafiamods_check_cmd(self, interaction: discord.Interaction, user: Optional[discord.Member] = None):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        if not await is_branch_host(interaction.user, "mafia"):
            return await send_error_card(interaction, "Нет доступа", "Проверка доступна только ведущим и кураторам ветки **Mafiamod**.")

        target = user or interaction.user
        guild = interaction.guild

        ban = await get_active_activity_ban(guild.id, "mafia", target.id)
        if ban:
            exp = f"до <t:{int(ban['expires_at'])}:f>" if ban.get("expires_at") else "Навсегда"
            ban_txt = f"🔴 **Активен мафия-бан** ({exp}) — {clean_inline(ban['reason'])}"
        else:
            ban_txt = "🟢 Чист (бана нет)"

        prio = await member_has_mafia_priority(target)
        bl = await is_blacklisted(guild.id, target.id, "mafiamod")
        bl_txt = f"🔴 В ЧС ветки ({clean_inline(bl['reason'])})" if bl else "🟢 Нет"

        active_sess = await get_latest_active_session(guild.id, "mafia")
        table_txt = "Нет активного стола"
        if active_sess:
            pen = await get_mafia_penalty(int(active_sess["id"]), target.id)
            if pen:
                lifted = " • 🚫 Поднят со стола" if pen["lifted"] else ""
                table_txt = f"Стол `#{active_sess['id']}`: Фолы `{pen['fouls']}/4` • Преды `{pen['warns']}` • ППК `{pen['ppk']}`{lifted}"
            else:
                table_txt = f"Стол `#{active_sess['id']}`: Нарушений нет"

        vc_txt = target.voice.channel.mention if (target.voice and target.voice.channel) else "Не в голосовом канале"
        created_ts = int(target.created_at.timestamp())
        joined_ts = int(target.joined_at.timestamp()) if target.joined_at else None

        await increment_extra_stat(guild.id, interaction.user.id, "mafiamod", "mafia_checks", 1, points_bonus=1)

        body = (
            f"• **Игрок:** {target.mention} (`{target.name}` • `{target.id}`)\n"
            f"• **Мафия-бан:** {ban_txt}\n"
            f"• **Приоритет входа:** {'⭐ Да' if prio else 'Нет'}\n"
            f"• **ЧС Mafiamod:** {bl_txt}\n"
            f"• **Текущий стол:** {table_txt}\n"
            f"• **Голосовой канал:** {vc_txt}\n"
            f"• **Аккаунт создан:** <t:{created_ts}:D> • **На сервере с:** {f'<t:{joined_ts}:D>' if joined_ts else '—'}"
        )
        await interaction.followup.send(view=noris_card("Mafia • Проверка игрока", body, target), ephemeral=True)


async def setup(bot: commands.Bot):
    await register_staff_branch(bot, BRANCH_SPECS["closemod"])
    await register_staff_branch(bot, BRANCH_SPECS["eventsmod"])
    await register_staff_branch(bot, BRANCH_SPECS["mafiamod"])

    # Переименовываем /eventsmods-shop -> /eventsmod-shop для точного совпадения со схемой команд
    old_ev_shop = bot.tree.remove_command("eventsmods-shop")
    if old_ev_shop is not None:
        old_ev_shop.name = "eventsmod-shop"
        bot.tree.add_command(old_ev_shop)

    await bot.add_cog(MafiamodsCheckCog(bot))
