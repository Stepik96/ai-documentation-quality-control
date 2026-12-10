from dataclasses import dataclass
from pathlib import Path
import re

from backend.domain.check import DocumentProfile

CATALOG_PATH = Path(__file__).resolve().parents[2] / "docs" / "ml" / "documentation-rules.md"
VERSION = re.compile(r"^\*\*Версия каталога\*\* — (\S+)$", re.MULTILINE)
HEADING = re.compile(r"^#{2,3} .*?$", re.MULTILINE)
RULE = re.compile(r"^### (R\d{2,}) (.+)$")
FIELD = re.compile(r"^- \*\*(.+?)\*\* — (.+)$", re.MULTILINE)
PROFILE_SCOPE = {
    DocumentProfile.USER_GUIDE: "руководство",
    DocumentProfile.TECH_SPEC: "ЧТЗ",
}
AGENT_V1 = "агент, первая версия"
REQUIRED_FIELDS = {
    "Глава", "Область", "Статус", "Источник", "Условие", "Неправильно",
    "Правильно", "Исключение", "Проверяет", "Действие", "Вопрос",
}
STATUSES = {
    "есть в «Основных замечаниях»", "кандидат по образцам", "нужен ответ заказчика",
}


@dataclass(frozen=True, slots=True)
class RulePassport:
    id: str
    title: str
    fields: dict[str, str]

    def prompt_data(self) -> dict[str, str]:
        return {
            "id": self.id,
            "название": self.title,
            **{name: self.fields[name] for name in (
                "Область", "Условие", "Неправильно", "Правильно", "Исключение", "Действие",
            )},
        }


@dataclass(frozen=True, slots=True)
class RuleCatalog:
    version: str
    rules: dict[str, RulePassport]

    def agent_rules(self, profile: DocumentProfile) -> dict[str, RulePassport]:
        scope = PROFILE_SCOPE.get(profile)
        if scope is None:
            return {}
        return {
            rule_id: rule
            for rule_id, rule in self.rules.items()
            if rule.fields.get("Подключение") == AGENT_V1
            and rule.fields["Область"] in {"все", scope}
            and rule.fields["Статус"] == "есть в «Основных замечаниях»"
            and rule.fields["Действие"] == "предложить правку"
        }


def load_catalog(path: Path = CATALOG_PATH) -> RuleCatalog:
    source = path.read_text(encoding="utf-8")
    versions = VERSION.findall(source)
    if len(versions) != 1:
        raise ValueError("The documentation catalog must have one version")

    rules = {}
    headings = list(HEADING.finditer(source))
    for index, heading in enumerate(headings):
        rule = RULE.fullmatch(heading[0])
        if rule is None:
            continue
        rule_id, title = rule.groups()
        end = headings[index + 1].start() if index + 1 < len(headings) else len(source)
        pairs = FIELD.findall(source[heading.end():end])
        fields = {name: value.strip() for name, value in pairs}
        if (rule_id in rules or len(fields) != len(pairs) or not REQUIRED_FIELDS <= fields.keys()
                or not all(fields.values()) or fields["Статус"] not in STATUSES
                or fields["Область"] not in {"все", *PROFILE_SCOPE.values()}
                or fields["Действие"] not in {"предложить правку", "только показать"}):
            raise ValueError(f"Invalid passport for {rule_id}")
        rules[rule_id] = RulePassport(rule_id, title, fields)
    if not rules:
        raise ValueError("No rules in the documentation catalog")
    return RuleCatalog(versions[0], rules)
