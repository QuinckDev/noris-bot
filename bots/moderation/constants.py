PUNISHMENT_BAN = "ban"
PUNISHMENT_CMUTE = "c.mute"
PUNISHMENT_VMUTE = "v.mute"
PUNISHMENT_REMARK = "remark"
PUNISHMENT_WARN = "warn"
PUNISHMENT_DENIAL = "denial"

BRANCH_MODERATION = "moderation"
BRANCH_SUPPORT = "support"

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

MOD_STAT_COLUMNS: dict[str, str] = {
    PUNISHMENT_BAN: "bans_count",
    PUNISHMENT_CMUTE: "text_mutes_count",
    PUNISHMENT_VMUTE: "voice_mutes_count",
    PUNISHMENT_REMARK: "remarks_count",
}

SUP_ROLE_SLOT_META: dict[str, tuple[str, str]] = {
    "unverify_role_id": ("Unverify (новички)", "unverify"),
    "male_role_id": ("Парень (гендер)", "Парень"),
    "female_role_id": ("Девушка (гендер)", "Девушка"),
    "denial_role_id": ("Недопуск", "недопуск"),
    "support_role_id": ("Роль Support", "Support"),
}

MOD_ROLE_SLOT_META: dict[str, tuple[str, str]] = {
    "moderator_role_id": ("Роль Moderator", "Moderator"),
    "ban_role_id": ("Блокировка (ban)", "ban"),
    "cmute_role_id": ("Текстовый мут (c.mute)", "c.mute"),
    "vmute_role_id": ("Голосовой мут (v.mute)", "v.mute"),
    "remark_role_id": ("Замечание", "замечание"),
}

ROLE_SLOT_META: dict[str, tuple[str, str]] = {
    **SUP_ROLE_SLOT_META,
    **MOD_ROLE_SLOT_META,
}

MOD_LOG_THREAD_SLOTS: list[tuple[str, str]] = [
    ("log_ban_thread_id", "Блокировки (ban)"),
    ("log_cmute_thread_id", "Текстовые муты (c.mute)"),
    ("log_vmute_thread_id", "Голосовые муты (v.mute)"),
    ("log_remark_thread_id", "Замечания"),
    ("log_warn_thread_id", "Предупреждения"),
    ("log_gender_thread_id", "Смена гендера"),
    ("log_unpunish_thread_id", "Снятие наказаний (опц., иначе в ветку наказания)"),
    ("log_mod_vacation_thread_id", "Отчёты на отпуск (канал / ветка)"),
]

SUP_LOG_THREAD_SLOTS: list[tuple[str, str]] = [
    ("log_verify_thread_id", "Верификации (Парень / Девушка)"),
    ("log_denial_thread_id", "Недопуски"),
    ("log_sup_vacation_thread_id", "Отчёты на отпуск (канал / ветка)"),
]

LOG_THREAD_SLOTS: list[tuple[str, str]] = MOD_LOG_THREAD_SLOTS + SUP_LOG_THREAD_SLOTS
LOG_SLOT_LABELS: dict[str, str] = dict(LOG_THREAD_SLOTS)
