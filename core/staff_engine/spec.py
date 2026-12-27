from dataclasses import dataclass, field


@dataclass(frozen=True)
class BranchSpec:
    key: str
    singular: str
    plural: str
    title: str
    branch_ru: str
    code: str
    currency_name: str
    setup_perm: str
    manage_perm: str
    norm_metric: str = "points"  # 'points' | 'voice_seconds' | 'actions_count'
    stat_fields: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    enable_profile: bool = True
    enable_table: bool = True


BRANCH_SPECS: dict[str, BranchSpec] = {
    "moderator": BranchSpec(
        key="moderator",
        singular="moderator",
        plural="moderators",
        title="Moderator",
        branch_ru="Модерация",
        code="MID",
        currency_name="Поинты",
        setup_perm="moderation",
        manage_perm="mod_manage",
        norm_metric="points",
        stat_fields=(
            ("bans_count", "Выдано банов"),
            ("voice_mutes_count", "Голосовые муты"),
            ("text_mutes_count", "Текстовые муты"),
            ("remarks_count", "Замечания"),
            ("suspensions_count", "Отстранения"),
            ("calls_count", "Принято вызовов"),
            ("reports_count", "Принято репортов"),
        ),
    ),
    "support": BranchSpec(
        key="support",
        singular="support",
        plural="supports",
        title="Support",
        branch_ru="Саппорты",
        code="SID",
        currency_name="SupCoins",
        setup_perm="support",
        manage_perm="sup_manage",
        norm_metric="voice_seconds",
        stat_fields=(
            ("verifications_count", "Верификации"),
            ("denials_count", "Недопуски"),
            ("tickets_count", "Тикеты / апелляции"),
        ),
    ),
    "creative": BranchSpec(
        key="creative",
        singular="creative",
        plural="creatives",
        title="Creative",
        branch_ru="Креативы",
        code="CRID",
        currency_name="Креатив-баллы",
        setup_perm="creative",
        manage_perm="creative_manage",
        norm_metric="points",
        stat_fields=(
            ("afishas_count", "Проведено афиш"),
            ("actions_count", "Выдано действий"),
            ("mailings_count", "Запусков рассылки"),
        ),
    ),
    "closemod": BranchSpec(
        key="closemod",
        singular="closemod",
        plural="closemods",
        title="Closemod",
        branch_ru="Клозмоды",
        code="CLID",
        currency_name="Клоз-баллы",
        setup_perm="closes",
        manage_perm="closemod_manage",
        norm_metric="points",
        stat_fields=(
            ("closes_hosted", "Проведено клозов"),
            ("close_bans", "Выдано клоз-банов"),
        ),
    ),
    "eventsmod": BranchSpec(
        key="eventsmod",
        singular="eventsmod",
        plural="eventsmods",
        title="Eventsmod",
        branch_ru="Ивентмоды",
        code="EVID",
        currency_name="Ивент-баллы",
        setup_perm="events",
        manage_perm="eventsmod_manage",
        norm_metric="points",
        stat_fields=(
            ("events_hosted", "Проведено ивентов"),
            ("event_bans", "Выдано ивент-банов"),
        ),
    ),
    "mafiamod": BranchSpec(
        key="mafiamod",
        singular="mafiamod",
        plural="mafiamods",
        title="Mafiamod",
        branch_ru="Мафиямоды",
        code="MFID",
        currency_name="Мафия-баллы",
        setup_perm="mafia",
        manage_perm="mafiamod_manage",
        norm_metric="points",
        stat_fields=(
            ("mafia_hosted", "Проведено игр мафии"),
            ("mafia_bans", "Выдано мафия-банов"),
            ("mafia_checks", "Проверок игроков"),
        ),
        enable_profile=True,
        enable_table=True,
    ),
}
