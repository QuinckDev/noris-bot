import json
import re
import time
import discord
from core.database import get_db
from core.style import safe_defer, send_error_card
from bots.antinuke.constants import ACTIONS
from bots.antinuke.db import DB_NAME, get_config, is_quarantined


async def can_release_quarantine(guild: discord.Guild, member: discord.Member) -> bool:
    if member.id == guild.owner_id:
        return True
    if await is_quarantined(guild.id, member.id):
        return False
    cfg = await get_config(guild.id)
    ping_targets = set(cfg["ping_targets"])
    user_role_ids = {r.id for r in member.roles if not r.is_default()}
    return (member.id in ping_targets) or bool(user_role_ids & ping_targets)


async def release_quarantine_member(
    guild: discord.Guild,
    user_id: int,
    released_by: discord.abc.User,
) -> dict | None:
    """Снимает активный карантин с пользователя, восстанавливает сохранённые роли и возвращает запись."""
    cfg = await get_config(guild.id)
    db = await get_db(DB_NAME)
    async with db.execute(
        "SELECT saved_roles, action_type, group_name, quarantined_at FROM quarantines WHERE guild_id = ? AND user_id = ? AND active = 1",
        (guild.id, user_id),
    ) as cur:
        row = await cur.fetchone()

    if not row:
        await db.close()
        return None

    await db.execute(
        "UPDATE quarantines SET active = 0 WHERE guild_id = ? AND user_id = ?",
        (guild.id, user_id),
    )
    await db.execute(
        "DELETE FROM action_logs WHERE guild_id = ? AND user_id = ?",
        (guild.id, user_id),
    )
    await db.commit()
    await db.close()

    q_role = guild.get_role(cfg["quarantine_role_id"]) if cfg["quarantine_role_id"] else None
    member = guild.get_member(user_id)

    if member:
        saved_ids = json.loads(row["saved_roles"] or "[]")
        roles_to_restore = [
            r for rid in saved_ids
            if (r := guild.get_role(rid)) and r < guild.me.top_role and not r.managed
        ]
        current_managed = [r for r in member.roles if r.managed and not r.is_default()]
        final_roles = list({*roles_to_restore, *current_managed})
        if q_role and q_role in final_roles:
            final_roles.remove(q_role)
        try:
            await member.edit(roles=final_roles, reason=f"Antinuke: карантин снят ({released_by})")
        except discord.Forbidden:
            pass

    return dict(row)


async def enforce_quarantine_roles(
    guild: discord.Guild,
    member: discord.Member,
    reason: str = "Antinuke: защита карантина",
):
    """Снимает с участника в карантине все роли (кроме управляемых) и выдаёт роль карантина."""
    cfg = await get_config(guild.id)
    q_role = guild.get_role(cfg["quarantine_role_id"]) if cfg["quarantine_role_id"] else None

    unremovable = [r for r in member.roles if r.managed and not r.is_default()]
    expected_roles = list(unremovable)
    if q_role and q_role < guild.me.top_role:
        expected_roles.append(q_role)

    current_non_default = {r for r in member.roles if not r.is_default()}
    if current_non_default != set(expected_roles):
        try:
            await member.edit(roles=expected_roles, reason=reason)
        except discord.Forbidden:
            pass


def _build_quarantine_view(
    member: discord.abc.User,
    action_label: str,
    group_name: str,
    guild_id: int,
    pings_text: str = "",
    released_by: str | None = None,
) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)

    if pings_text:
        view.add_item(discord.ui.TextDisplay(pings_text))

    body = (
        f"**┃ Действие:**\n```\n{action_label}\n```\n"
        f"**┃ Пользователь:**\n"
        f"• {member.mention}\n"
        f"• {member.name}\n"
        f"• {member.id}\n\n"
        f"-# Взято из группы: {group_name}"
    )

    section = discord.ui.Section(
        discord.ui.TextDisplay("### Пользователь помещен в карантин"),
        discord.ui.TextDisplay(body),
        accessory=discord.ui.Thumbnail(member.display_avatar.url),
    )
    view.add_item(discord.ui.Container(section, accent_color=None))

    if released_by:
        btn = discord.ui.Button(
            label=f"Снял {released_by}",
            style=discord.ButtonStyle.success,
            disabled=True,
            custom_id=f"noris_an:unq_done:{guild_id}:{member.id}",
        )
        view.add_item(discord.ui.ActionRow(btn))
    else:
        view.add_item(discord.ui.ActionRow(UnquarantineButton(guild_id, member.id)))

    return view


class UnquarantineButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"noris_an:unq:(?P<guild_id>\d+):(?P<user_id>\d+)",
):
    def __init__(self, guild_id: int, user_id: int):
        self.guild_id = guild_id
        self.user_id = user_id
        super().__init__(
            discord.ui.Button(
                label="Снять карантин",
                style=discord.ButtonStyle.secondary,
                custom_id=f"noris_an:unq:{guild_id}:{user_id}",
            )
        )

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button,
        match: re.Match[str],
    ):
        return cls(int(match["guild_id"]), int(match["user_id"]))

    async def callback(self, interaction: discord.Interaction):
        guild = interaction.guild
        if not guild or not isinstance(interaction.user, discord.Member):
            return

        if not await safe_defer(interaction):
            return

        if await is_quarantined(guild.id, interaction.user.id):
            return await send_error_card(
                interaction,
                "Нет доступа",
                "Вы находитесь в карантине и не можете снимать его.",
            )

        if not await can_release_quarantine(guild, interaction.user):
            return await send_error_card(
                interaction,
                "Нет доступа",
                "Снимать карантин могут только пользователи и роли, указанные в пингах при карантине.",
            )

        row = await release_quarantine_member(guild, self.user_id, interaction.user)
        if not row:
            return await send_error_card(interaction, "Информация", "Карантин уже был снят ранее.")

        member = guild.get_member(self.user_id)
        target_user = member or await interaction.client.fetch_user(self.user_id)
        action_label = ACTIONS.get(row["action_type"], row["action_type"])
        updated_view = _build_quarantine_view(
            member=target_user,
            action_label=action_label,
            group_name=row["group_name"],
            guild_id=guild.id,
            released_by=interaction.user.name,
        )
        await interaction.edit_original_response(view=updated_view)


async def send_warning_card(
    guild: discord.Guild,
    member: discord.Member,
    action_type: str,
    current: int,
    limit: int,
    group_name: str,
):
    cfg = await get_config(guild.id)
    channel = guild.get_channel(cfg["log_channel_id"]) if cfg["log_channel_id"] else None
    if not isinstance(channel, discord.TextChannel):
        return

    action_label = ACTIONS.get(action_type, action_type)
    body = (
        f"**┃ Действие:**\n```\n{action_label}\n```\n"
        f"**┃ Кол-во предупреждений:**\n```\n{current}/{limit}\n```\n"
        f"**┃ Пользователь:**\n"
        f"• {member.mention}\n"
        f"• {member.name}\n"
        f"• {member.id}\n\n"
        f"-# Взято из группы: {group_name}"
    )

    view = discord.ui.LayoutView(timeout=None)
    section = discord.ui.Section(
        discord.ui.TextDisplay("### Пользователю выдано предупреждение"),
        discord.ui.TextDisplay(body),
        accessory=discord.ui.Thumbnail(member.display_avatar.url),
    )
    view.add_item(discord.ui.Container(section, accent_color=None))
    await channel.send(view=view)


async def quarantine_member(
    guild: discord.Guild,
    member: discord.Member,
    action_type: str,
    group_name: str,
):
    if await is_quarantined(guild.id, member.id):
        return

    db = await get_db(DB_NAME)
    cfg = await get_config(guild.id)
    q_role = guild.get_role(cfg["quarantine_role_id"]) if cfg["quarantine_role_id"] else None

    removable_roles = [
        r for r in member.roles
        if not r.is_default() and not r.managed and r != q_role and r < guild.me.top_role
    ]
    unremovable_roles = [r for r in member.roles if r.managed and not r.is_default()]
    saved_ids = [r.id for r in removable_roles]
    now = int(time.time())

    await db.execute(
        """
        INSERT OR REPLACE INTO quarantines (guild_id, user_id, saved_roles, action_type, group_name, active, quarantined_at)
        VALUES (?, ?, ?, ?, ?, 1, ?)
        """,
        (guild.id, member.id, json.dumps(saved_ids), action_type, group_name, now),
    )
    await db.commit()
    await db.close()

    new_roles = list(unremovable_roles)
    if q_role and q_role < guild.me.top_role:
        new_roles.append(q_role)

    try:
        await member.edit(roles=new_roles, reason=f"Antinuke: карантин ({action_type})")
    except discord.Forbidden:
        pass

    channel = guild.get_channel(cfg["log_channel_id"]) if cfg["log_channel_id"] else None
    if not isinstance(channel, discord.TextChannel):
        return

    pings = []
    for tid in cfg["ping_targets"]:
        if guild.get_role(tid):
            pings.append(f"<@&{tid}>")
        else:
            pings.append(f"<@{tid}>")

    action_label = ACTIONS.get(action_type, action_type)
    view = _build_quarantine_view(
        member=member,
        action_label=action_label,
        group_name=group_name,
        guild_id=guild.id,
        pings_text=" ".join(pings),
    )
    await channel.send(
        view=view,
        allowed_mentions=discord.AllowedMentions(users=True, roles=True),
    )
