import traceback
import discord
from discord.ext import commands, tasks
from core.style import noris_card
from bots.moderation.db import (
    get_mod_config,
    pop_expired_approved_vacations,
    update_staff_profile_fields,
)
from bots.moderation.logger import send_mod_log
from bots.moderation.staff_common import BRANCH_META, member_has_branch_role


class VacationWatcherCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._vacation_expiry_loop.start()

    def cog_unload(self):
        self._vacation_expiry_loop.cancel()

    @tasks.loop(seconds=60)
    async def _vacation_expiry_loop(self):
        try:
            expired = await pop_expired_approved_vacations()
            if not expired:
                return

            for vac in expired:
                try:
                    guild = self.bot.get_guild(int(vac["guild_id"]))
                    if not guild:
                        continue
                    branch = vac["branch"]
                    meta = BRANCH_META[branch]
                    uid = int(vac["user_id"])
                    cfg = await get_mod_config(guild.id)

                    member = guild.get_member(uid)
                    has_role = bool(member and member_has_branch_role(member, cfg, branch))
                    new_status = "Активен" if has_role else "Неактивен"
                    await update_staff_profile_fields(guild.id, uid, branch, status=new_status)

                    user_obj = member or self.bot.get_user(uid)
                    mention = member.mention if member else f"<@{uid}>"

                    await send_mod_log(
                        guild=guild,
                        thread_id=cfg.get(meta["vacation_log_col"]),
                        card_title=f"{meta['branch_ru']} • Отпуск завершён (#{vac['id']})",
                        body=(
                            f"• **Сотрудник:** {mention} (`{uid}`)\n"
                            f"• **Новый статус:** `{new_status}`"
                        ),
                        target_user=user_obj,
                    )

                    if user_obj is not None:
                        try:
                            await user_obj.send(
                                view=noris_card(
                                    f"{guild.name} • Отпуск завершён ({meta['title']})",
                                    f"Срок вашего отпуска по ветке **{meta['title']}** истёк.\n• **Текущий статус:** `{new_status}`",
                                )
                            )
                        except (discord.Forbidden, discord.HTTPException):
                            pass
                except Exception:
                    print(f"[Moderation vacation_expiry_loop row error: id={vac.get('id')}]")
                    traceback.print_exc()
        except Exception:
            print("[Moderation vacation_expiry_loop fatal error]")
            traceback.print_exc()

    @_vacation_expiry_loop.before_loop
    async def _before_vacation_expiry(self):
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot):
    await bot.add_cog(VacationWatcherCog(bot))
