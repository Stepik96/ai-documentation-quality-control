from dataclasses import dataclass

from backend.domain.check import DocumentProfile


@dataclass(frozen=True, slots=True)
class ProfileDefinition:
    label: str
    rules_version: str
    rule_ids: tuple[str, ...]
    status: str


PROFILES = {
    DocumentProfile.HEADING_DEMO: ProfileDefinition(
        "Демонстрация заголовка", "heading-1", ("DOCX-HEADING-01",), "demo",
    ),
    DocumentProfile.TECH_SPEC: ProfileDefinition(
        "Частное техническое задание", "candidate-r02-r03-v1", ("R02", "R03"), "candidate",
    ),
    DocumentProfile.USER_GUIDE: ProfileDefinition(
        "Руководство пользователя", "candidate-r01-v1", ("R01",), "candidate",
    ),
}
