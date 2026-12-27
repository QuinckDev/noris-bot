import discord
from discord.ext import commands
from bots.antinuke.db import (
    get_active_quarantined_user_ids,
    get_config,
    get_group_member_ids,
    get_protected_roles,
    get_user_rule,
    is_quarantined,
    record_and_count_action,
    remove_members_from_groups,
)
from bots.antinuke.alerts import (
    enforce_quarantine_roles,
    quarantine_member,
    send_warning_card,
)


class AntinukeProtector(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_ready(self):
        for guild in self.bot.guilds:
            member_ids = await get_group_member_ids(guild.id)
            absent = [uid for uid in member_ids if guild.get_member(uid) is None]
            if absent:
                await remove_members_from_groups(guild.id, absent)

            quarantined_ids = await get_active_quarantined_user_ids(guild.id)
            for uid in quarantined_ids:
                member = guild.get_member(uid)
                if member:
                    await enforce_quarantine_roles(
                        guild,
                        member,
                        reason="Antinuke: синхронизация карантина при запуске",
                    )

    async def _find_executor(
        self,
        guild: discord.Guild,
        action: discord.AuditLogAction,
        target_id: int | None = None,
    ) -> discord.Member | None:
        try:
            async for entry in guild.audit_logs(limit=5, action=action):
                if (discord.utils.utcnow() - entry.created_at).total_seconds() > 6:
                    continue
                if target_id is not None and getattr(entry.target, "id", None) != target_id:
                    continue
                if not entry.user or entry.user.id == self.bot.user.id:
                    return None
                if entry.user.id == guild.owner_id:
                    return None
                return guild.get_member(entry.user.id)
        except discord.Forbidden:
            return None
        return None

    async def _process_violation(
        self,
        guild: discord.Guild,
        executor: discord.Member,
        action_type: str,
        rollback_coro=None,
        force_rollback_coro=None,
    ) -> bool:
        ordered_role_ids = [
            r.id
            for r in sorted(executor.roles, key=lambda r: r.position, reverse=True)
            if not r.is_default()
        ]
        rule = await get_user_rule(guild.id, executor.id, action_type, role_ids=ordered_role_ids)
        mode = rule["mode"]

        if mode == "allow":
            if rollback_coro:
                rollback_coro.close()
            if force_rollback_coro:
                force_rollback_coro.close()
            return False

        if mode == "deny":
            if force_rollback_coro:
                force_rollback_coro.close()
            if rollback_coro:
                try:
                    await rollback_coro
                except Exception:
                    pass
            await quarantine_member(guild, executor, action_type, rule["group_name"])
            return True

        count = await record_and_count_action(guild.id, executor.id, action_type, rule["window"])
        limit = rule["limit"]

        if count >= limit:
            if force_rollback_coro:
                force_rollback_coro.close()
            if rollback_coro:
                try:
                    await rollback_coro
                except Exception:
                    pass
            await quarantine_member(guild, executor, action_type, rule["group_name"])
            return True

        if rollback_coro:
            rollback_coro.close()
        if force_rollback_coro:
            try:
                await force_rollback_coro
            except Exception:
                pass

        await send_warning_card(guild, executor, action_type, count, limit, rule["group_name"])
        return False

    # 1. Выдача/снятие ролей + фиксация карантина + перехват тайм-аутов
    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        guild = after.guild

        # 1a. Перехват выдачи тайм-аута (communication_disabled_until)
        if before.timed_out_until != after.timed_out_until and after.timed_out_until is not None:
            executor = await self._find_executor(guild, discord.AuditLogAction.member_update, after.id)
            if executor:
                await self._process_violation(
                    guild,
                    executor,
                    "member_kick",
                    rollback_coro=after.timeout(None, reason="Antinuke: откат тайм-аута"),
                )

        if before.roles == after.roles:
            return

        # 1b. Если пользователь в карантине: жестко возвращаем роль карантина и снимаем лишние
        if await is_quarantined(guild.id, after.id):
            await enforce_quarantine_roles(guild, after, reason="Antinuke: защита карантина")
            return

        cfg = await get_config(guild.id)
        q_role = guild.get_role(cfg["quarantine_role_id"]) if cfg["quarantine_role_id"] else None

        added = set(after.roles) - set(before.roles)
        removed = set(before.roles) - set(after.roles)
        changed = added | removed

        if q_role and all(r.id == q_role.id for r in changed):
            return

        executor = await self._find_executor(guild, discord.AuditLogAction.member_role_update, after.id)
        if not executor:
            return

        protected_ids = await get_protected_roles(guild.id)
        added_protected = {r for r in added if r.id in protected_ids}
        removed_protected = {r for r in removed if r.id in protected_ids}
        has_protected = bool(added_protected or removed_protected)

        action_type = "role_protected" if has_protected else "role_normal"

        async def rollback_all():
            if added:
                await after.remove_roles(*added, reason="Antinuke: откат выдачи ролей")
            if removed:
                await after.add_roles(*removed, reason="Antinuke: откат снятия ролей")

        async def rollback_only_protected():
            if added_protected:
                await after.remove_roles(*added_protected, reason="Antinuke: откат запрещённой роли")
            if removed_protected:
                await after.add_roles(*removed_protected, reason="Antinuke: возврат запрещённой роли")

        await self._process_violation(
            guild,
            executor,
            action_type,
            rollback_coro=rollback_all(),
            force_rollback_coro=rollback_only_protected() if has_protected else None,
        )

    # 2. Роли: создание, удаление, изменение прав
    @commands.Cog.listener()
    async def on_guild_role_create(self, role: discord.Role):
        executor = await self._find_executor(role.guild, discord.AuditLogAction.role_create, role.id)
        if executor:
            await self._process_violation(
                role.guild, executor, "role_create", rollback_coro=role.delete(reason="Antinuke: откат")
            )

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role):
        executor = await self._find_executor(role.guild, discord.AuditLogAction.role_delete, role.id)
        if executor:
            await self._process_violation(role.guild, executor, "role_delete")

    @commands.Cog.listener()
    async def on_guild_role_update(self, before: discord.Role, after: discord.Role):
        if before.permissions == after.permissions and before.name == after.name:
            return
        executor = await self._find_executor(after.guild, discord.AuditLogAction.role_update, after.id)
        if executor:
            await self._process_violation(
                after.guild,
                executor,
                "role_update",
                rollback_coro=after.edit(permissions=before.permissions, name=before.name, reason="Antinuke: откат"),
            )

    # 3. Каналы: создание, удаление, изменение
    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel):
        executor = await self._find_executor(channel.guild, discord.AuditLogAction.channel_create, channel.id)
        if executor:
            await self._process_violation(
                channel.guild, executor, "channel_create", rollback_coro=channel.delete(reason="Antinuke: откат")
            )

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        executor = await self._find_executor(channel.guild, discord.AuditLogAction.channel_delete, channel.id)
        if executor:
            await self._process_violation(channel.guild, executor, "channel_delete")

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel):
        if before.overwrites == after.overwrites and before.name == after.name:
            return
        executor = await self._find_executor(after.guild, discord.AuditLogAction.channel_update, after.id)
        if executor:
            await self._process_violation(
                after.guild,
                executor,
                "channel_update",
                rollback_coro=after.edit(overwrites=before.overwrites, name=before.name, reason="Antinuke: откат"),
            )

    # 4. Баны, кики, возврат в карантин, добавление ботов
    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, user: discord.User):
        executor = await self._find_executor(guild, discord.AuditLogAction.ban, user.id)
        if executor:
            await self._process_violation(
                guild, executor, "member_ban", rollback_coro=guild.unban(user, reason="Antinuke: откат бана")
            )

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        await remove_members_from_groups(member.guild.id, [member.id])
        executor = await self._find_executor(member.guild, discord.AuditLogAction.kick, member.id)
        if executor:
            await self._process_violation(member.guild, executor, "member_kick")

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if await is_quarantined(member.guild.id, member.id):
            await enforce_quarantine_roles(
                member.guild,
                member,
                reason="Antinuke: возврат в карантин при перезаходе на сервер",
            )
            return

        if not member.bot:
            return
        executor = await self._find_executor(member.guild, discord.AuditLogAction.bot_add, member.id)
        if executor:
            await self._process_violation(
                member.guild,
                executor,
                "bot_add",
                rollback_coro=member.kick(reason="Antinuke: неавторизованный бот"),
            )

    # 5. Вебхуки, настройки сервера и эмодзи/стикеры
    @commands.Cog.listener()
    async def on_webhooks_update(self, channel: discord.TextChannel):
        for action in (
            discord.AuditLogAction.webhook_create,
            discord.AuditLogAction.webhook_update,
            discord.AuditLogAction.webhook_delete,
        ):
            executor = await self._find_executor(channel.guild, action)
            if executor:
                await self._process_violation(channel.guild, executor, "webhook_manage")
                break

    @commands.Cog.listener()
    async def on_guild_update(self, before: discord.Guild, after: discord.Guild):
        executor = await self._find_executor(after, discord.AuditLogAction.guild_update, after.id)
        if executor:
            await self._process_violation(
                after,
                executor,
                "guild_update",
                rollback_coro=after.edit(name=before.name, reason="Antinuke: откат настроек"),
            )

    @commands.Cog.listener()
    async def on_guild_emojis_update(self, guild: discord.Guild, before, after):
        if len(after) < len(before):
            executor = await self._find_executor(guild, discord.AuditLogAction.emoji_delete)
            if executor:
                await self._process_violation(guild, executor, "assets_delete")

    @commands.Cog.listener()
    async def on_guild_stickers_update(self, guild: discord.Guild, before, after):
        if len(after) < len(before):
            executor = await self._find_executor(guild, discord.AuditLogAction.sticker_delete)
            if executor:
                await self._process_violation(guild, executor, "assets_delete")

    # 6. Защита от упоминания @everyone / @here
    async def _handle_mass_mention(self, message: discord.Message):
        if not message.guild or not message.mention_everyone:
            return
        if message.author.id == self.bot.user.id or message.author.id == message.guild.owner_id:
            return
        if message.author.bot:
            return

        member = (
            message.author
            if isinstance(message.author, discord.Member)
            else message.guild.get_member(message.author.id)
        )
        if not member:
            return

        if await is_quarantined(message.guild.id, member.id):
            try:
                await message.delete()
            except Exception:
                pass
            await enforce_quarantine_roles(message.guild, member, reason="Antinuke: защита карантина")
            return

        await self._process_violation(
            message.guild,
            member,
            "mass_mention",
            rollback_coro=message.delete(),
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        await self._handle_mass_mention(message)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if not before.mention_everyone and after.mention_everyone:
            await self._handle_mass_mention(after)


async def setup(bot: commands.Bot):
    await bot.add_cog(AntinukeProtector(bot))
