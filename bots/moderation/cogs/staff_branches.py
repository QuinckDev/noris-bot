from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import is_user_quarantined
from core.staff_engine import BRANCH_SPECS, register_staff_branch
from core.staff_engine.db import (
    ensure_staff_member,
    get_branch_config,
    get_staff_member,
    update_staff_member,
)
from core.staff_engine.views import can_manage_branch, member_has_branch_role
from core.style import noris_card, safe_defer, send_error_card, send_log_card, spawn_background

SUPPORT_LEVEL_THRESHOLDS = {
    1: 0,
    2: 25,
    3: 75,
    4: 150,
    5: 300,
    6: 500,
}


def _calc_recommended_level(verifications: int) -> int:
    lvl = 1
    for k, req in sorted(SUPPORT_LEVEL_THRESHOLDS.items()):
        if verifications >= req:
            lvl = k
    return lvl


class SupportLevelCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="support-level", description="Просмотр или изменение уровня сотрудника Support")
    @app_commands.describe(
        user="Сотрудник Support (пусто = ваш уровень)",
        new_level="Новый уровень 1–10 (только для кураторов Support)",
    )
    async def support_level_cmd(
        self,
        interaction: discord.Interaction,
        user: Optional[discord.Member] = None,
        new_level: Optional[app_commands.Range[int, 1, 10]] = None,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=(new_level is not None)):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")

        spec = BRANCH_SPECS["support"]
        guild = interaction.guild
        cfg = await get_branch_config(guild.id, "support")
        target = user or interaction.user
        if target.bot:
            return await send_error_card(interaction, "Ошибка", "У ботов нет уровня саппорта.")

        if new_level is not None:
            if not await can_manage_branch(guild, interaction.user, spec, cfg):
                return await send_error_card(
                    interaction,
                    "Нет доступа",
                    "Изменять уровень саппорта могут только кураторы ветки Support (`/permissions` → `sup_manage`).",
                )
            updated = await update_staff_member(guild.id, target.id, "support", level=int(new_level))
            body = (
                f"• **Сотрудник:** {target.mention} (`{target.id}`)\n"
                f"• **Установлен уровень:** `{updated['level']}`\n"
                f"• **Изменил:** {interaction.user.mention}"
            )
            await interaction.followup.send(view=noris_card("Support • Уровень обновлён", body, target), ephemeral=True)
            spawn_background(
                send_log_card(guild, cfg.get("log_manage_channel_id"), "Support • Изменение уровня", body, target),
                label="support_level_log",
            )
            return

        has_role = member_has_branch_role(target, cfg)
        profile = await get_staff_member(guild.id, target.id, "support")
        if profile is None:
            if has_role:
                profile = await ensure_staff_member(guild.id, target.id, "support")
            else:
                return await send_error_card(
                    interaction,
                    "Профиль не найден",
                    f"У {target.mention} нет профиля в ветке **Support**.",
                )

        cur_lvl = int(profile.get("level") or 1)
        extra = profile.get("extra_stats_dict") or {}
        verifs = int(extra.get("verifications_count", 0))
        rec_lvl = _calc_recommended_level(verifs)
        next_req = SUPPORT_LEVEL_THRESHOLDS.get(cur_lvl + 1)
        next_line = f"`{verifs}/{next_req}` верификаций" if next_req is not None else "Максимальный пороговый уровень достигнут"

        body = (
            f"• **Сотрудник:** {target.mention} (`SID #{profile['staff_number']}`)\n"
            f"• **Текущий уровень:** `{cur_lvl}`\n"
            f"• **Рекомендуемый по статистике:** `{rec_lvl}`\n"
            f"• **Проведено верификаций:** `{verifs}`\n"
            f"• **До следующего уровня:** {next_line}"
        )
        await interaction.followup.send(view=noris_card("Support • Уровень сотрудника", body, target))


async def setup(bot: commands.Bot):
    # Подключает 18 команд через единый движок стаффа:
    # /moderator-manage, /moderator-profile, /moderator-task, /moderator-timeoff, /moderator-vacation,
    # /moderators-blacklist, /moderators-settings, /moderators-shop, /moderators-table,
    # /support-manage, /support-profile, /support-task, /support-timeoff, /support-vacation,
    # /supports-blacklist, /supports-settings, /supports-shop, /supports-table
    await register_staff_branch(bot, BRANCH_SPECS["moderator"])
    await register_staff_branch(bot, BRANCH_SPECS["support"])
    await bot.add_cog(SupportLevelCog(bot))
