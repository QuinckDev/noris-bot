PUNISHMENT_BAN = "ban"
PUNISHMENT_CMUTE = "c.mute"
PUNISHMENT_VMUTE = "v.mute"
PUNISHMENT_REMARK = "remark"
PUNISHMENT_WARN = "warn"
PUNISHMENT_DENIAL = "denial"

PUNISHMENT_LABELS: dict[str, str] = {
    PUNISHMENT_BAN: "Блокировка",
    PUNISHMENT_CMUTE: "Текстовый мут",
    PUNISHMENT_VMUTE: "Голосовой мут",
    PUNISHMENT_REMARK: "Замечание",
    PUNISHMENT_WARN: "Предупреждение",
    PUNISHMENT_DENIAL: "Недопуск",
}

PUNISHMENT_ROLE_COLUMNS: dict[str, str] = {
    PUNISHMENT_BAN: "ban_role_id",
    PUNISHMENT_CMUTE: "cmute_role_id",
    PUNISHMENT_VMUTE: "vmute_role_id",
    PUNISHMENT_REMARK: "remark_role_id",
    PUNISHMENT_DENIAL: "denial_role_id",
}

PUNISHMENT_LOG_COLUMNS: dict[str, str] = {
    PUNISHMENT_BAN: "log_ban_thread_id",
    PUNISHMENT_CMUTE: "log_cmute_thread_id",
    PUNISHMENT_VMUTE: "log_vmute_thread_id",
    PUNISHMENT_REMARK: "log_remark_thread_id",
    PUNISHMENT_WARN: "log_warn_thread_id",
    PUNISHMENT_DENIAL: "log_denial_thread_id",
}

MOD_STAT_KEYS: dict[str, str] = {
    PUNISHMENT_BAN: "bans_count",
    PUNISHMENT_CMUTE: "text_mutes_count",
    PUNISHMENT_VMUTE: "voice_mutes_count",
    PUNISHMENT_REMARK: "remarks_count",
}

MOD_STAT_POINTS: dict[str, int] = {
    PUNISHMENT_BAN: 5,
    PUNISHMENT_CMUTE: 2,
    PUNISHMENT_VMUTE: 2,
    PUNISHMENT_REMARK: 1,
    PUNISHMENT_WARN: 2,
}

MOD_ROLE_SLOTS: list[tuple[str, str]] = [
    ("moderator_role_id", "Роль Moderator (доступ к /moderation-menu)"),
    ("ban_role_id", "ban (локальная блокировка на сервере)"),
    ("cmute_role_id", "c.mute (текстовый мут)"),
    ("vmute_role_id", "v.mute (голосовой мут)"),
    ("remark_role_id", "замечание (роль замечания)"),
]

VERIFY_ROLE_SLOTS: list[tuple[str, str]] = [
    ("unverify_role_id", "Unverify (выдаётся всем новым участникам)"),
    ("male_role_id", "Парень (гендерная роль верификации)"),
    ("female_role_id", "Девушка (гендерная роль верификации)"),
    ("denial_role_id", "Недопуск (отказ в верификации)"),
    ("support_role_id", "Роль Support (доступ к /verification-menu)"),
]

MOD_LOG_SLOTS: list[tuple[str, str]] = [
    ("log_ban_thread_id", "Блокировки (ban)"),
    ("log_cmute_thread_id", "Текстовые муты (c.mute)"),
    ("log_vmute_thread_id", "Голосовые муты (v.mute)"),
    ("log_remark_thread_id", "Замечания"),
    ("log_warn_thread_id", "Предупреждения"),
    ("log_gender_thread_id", "Смена гендера / никнеймов"),
    ("log_unpunish_thread_id", "Снятие наказаний (опц.)"),
    ("log_suspend_thread_id", "Отстранения от каналов"),
    ("log_reports_channel_id", "Канал жалоб (/report)"),
    ("log_appeals_channel_id", "Канал рассмотрения апелляций (/appeals)"),
    ("log_calls_channel_id", "Канал вызовов модераторов (/spawn-calls)"),
]

VERIFY_LOG_SLOTS: list[tuple[str, str]] = [
    ("log_verify_thread_id", "Верификации (Парень / Девушка)"),
    ("log_denial_thread_id", "Недопуски"),
]

LOG_SLOT_LABELS: dict[str, str] = dict(MOD_LOG_SLOTS + VERIFY_LOG_SLOTS)
