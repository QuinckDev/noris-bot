import re
from typing import Optional
import discord
from discord import app_commands
from discord.ext import commands
from core.permissions import is_user_quarantined, require_category
from core.staff_engine.db import increment_extra_stat
from core.style import noris_card, safe_defer, send_error_card
from bots.creative.db import ensure_mailer_options, get_mailer_option
from bots.creative.utils import is_creative_staff


class MailerToggleButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_mail:sub:(?P<opt_key>[a-z0-9_]+)",
):
    def __init__(self, opt_key: str, label: str | None = None, emoji: str | None = None):
        self.opt_key = opt_key
        super().__init__(
            discord.ui.Button(
                label=(label or opt_key)[:80],
                emoji=emoji or None,
                style=discord.ButtonStyle.secondary,
                custom_id=f"noris_mail:sub:{opt_key}",
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(match["opt_key"], label=item.label, emoji=str(item.emoji) if item.emoji else None)

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return

        opt = await get_mailer_option(guild.id, self.opt_key)
        if not opt or not opt["enabled"] or not opt.get("role_id"):
            return await send_error_card(
                interaction,
                "Подписка не настроена",
                "Роль для этой рассылки ещё не привязана в `/creative-settings`.",
            )

        role = guild.get_role(int(opt["role_id"]))
        if not role or role >= guild.me.top_role:
            return await send_error_card(interaction, "Ошибка роли", "Роль подписки удалена или находится выше роли бота.")

        try:
            if role in interaction.user.roles:
                await interaction.user.remove_roles(role, reason="Noris Mailer: отписка от уведомлений")
                msg = f"Вы **отписались** от рассылки **{opt['label']}** (роль {role.mention} снята)."
            else:
                await interaction.user.add_roles(role, reason="Noris Mailer: подписка на уведомления")
                msg = f"Вы **подписались** на рассылку **{opt['label']}** (выдана роль {role.mention})."
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", "Не удалось обновить роли уведомлений.")

        await interaction.followup.send(view=noris_card("Уведомления сервера", msg, interaction.user), ephemeral=True)


def build_mailer_panel_view(guild: discord.Guild, options: list[dict], intro: str | None = None) -> discord.ui.LayoutView:
    active = [o for o in options if o["enabled"] and o.get("role_id")]
    lines = [
        intro.strip() if intro else "Нажмите на нужные кнопки ниже, чтобы подписаться или отписаться от уведомлений сервера:",
        "",
    ]
    for o in active:
        lines.append(f"• {o['emoji']} **{o['label']}** (<@&{o['role_id']}>) — {o['description']}")

    items: list[discord.ui.Item] = [
        discord.ui.TextDisplay(f"### 📬 Подписка на рассылки • {guild.name}"),
        discord.ui.TextDisplay("\n".join(lines)),
        discord.ui.Separator(),
    ]
    for i in range(0, len(active), 3):
        chunk = active[i : i + 3]
        items.append(
            discord.ui.ActionRow(
                *[MailerToggleButton(o["opt_key"], label=o["label"], emoji=o["emoji"]) for o in chunk]
            )
        )

    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*items, accent_color=None))
    return view


class MailerCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="spawn-mailer", description="Опубликовать интерактивную панель подписок на рассылки сервера")
    @app_commands.describe(
        channel="Канал публикации (пусто = текущий канал)",
        intro="Приветственный текст панели (опционально)",
    )
    async def spawn_mailer_cmd(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        intro: Optional[str] = None,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return
        if not await safe_defer(interaction, ephemeral=True):
            return
        if await is_user_quarantined(interaction.guild.id, interaction.user.id):
            return await send_error_card(interaction, "Доступ ограничен", "Вы находитесь в карантине анти-нюка.")
        if not await is_creative_staff(interaction.user):
            return await send_error_card(interaction, "Нет доступа", "Команда доступна только сотрудникам ветки **Creative** и администраторам.")

        options = await ensure_mailer_options(interaction.guild.id)
        configured = [o for o in options if o["enabled"] and o.get("role_id")]
        if not configured:
            return await send_error_card(
                interaction,
                "Рассылка не настроена",
                "Сначала привяжите роли подписок во вкладке **«3. Рассылка /spawn-mailer»** команды `/creative-settings`.",
            )

        target_ch = channel or interaction.channel
        if not isinstance(target_ch, (discord.TextChannel, discord.Thread)):
            return await send_error_card(interaction, "Ошибка", "Выберите текстовый канал для публикации панели.")

        try:
            await target_ch.send(view=build_mailer_panel_view(interaction.guild, options, intro))
        except (discord.Forbidden, discord.HTTPException):
            return await send_error_card(interaction, "Ошибка прав", f"Не удалось отправить панель в {target_ch.mention}.")

        await increment_extra_stat(interaction.guild.id, interaction.user.id, "creative", "mailings_count", 1, points_bonus=2)
        await interaction.followup.send(
            view=noris_card("Панель рассылки опубликована", f"Интерактивная панель подписок отправлена в {target_ch.mention}.", interaction.user),
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(MailerCog(bot))
