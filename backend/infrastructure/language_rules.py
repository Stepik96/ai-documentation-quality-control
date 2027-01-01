"""Local language rules v3. Suggestions for the reviewer, never automatic edits."""
from dataclasses import dataclass, replace
import re

from backend.core.process_check import DocumentAnalyzer
from backend.core.rule_catalog import RuleCatalog
from backend.domain.check import CheckResult, Finding, SubmittedDocument

VERSION = "local-rules-v3"
RULES = frozenset({"R06", "R08"})
MAX_LENGTH = 2800

_VERBS = dict(pair.split(":") for pair in """
введите:ввести вернитесь:вернуться включите:включить внесите:внести
войдите:войти выберите:выбрать выгрузите:выгрузить выйдите:выйти
выключите:выключить выполните:выполнить добавьте:добавить дождитесь:дождаться
допишите:дописать забудьте:забыть загрузите:загрузить задайте:задать
закройте:закрыть замените:заменить запишите:записать заполните:заполнить
запустите:запустить зафиксируйте:зафиксировать измените:изменить используйте:использовать
кликните:кликнуть нажимайте:нажимать нажмите:нажать назначьте:назначить
направьте:направить настройте:настроить обновите:обновить обратите:обратить
обратитесь:обратиться ознакомьтесь:ознакомиться опишите:описать определите:определить
опубликуйте:опубликовать откройте:открыть отмените:отменить отметьте:отметить
отправьте:отправить очистите:очистить перейдите:перейти переключите:переключить
перенесите:перенести пересчитайте:пересчитать перетащите:перетащить перечислите:перечислить
повторите:повторить подпишите:подписать подтвердите:подтвердить посмотрите:посмотреть
поставьте:поставить прикрепите:прикрепить присвойте:присвоить проведите:провести
проверьте:проверить продублируйте:продублировать прочитайте:прочитать прочтите:прочесть
разверните:развернуть разрешите:разрешить раскройте:раскрыть распечатайте:распечатать
свяжитесь:связаться скопируйте:скопировать снимите:снять создайте:создать
сохраните:сохранить убедитесь:убедиться уберите:убрать удалите:удалить
укажите:указать установите:установить уточните:уточнить щёлкните:щёлкнуть
""".split())
for verb, infinitive in list(_VERBS.items()):
    if verb.endswith("те"):
        _VERBS[verb[:-2]] = infinitive
    elif verb.endswith("тесь"):
        stem = verb[:-4]
        _VERBS[stem + ("ся" if stem.endswith(("й", "ь")) else "сь")] = infinitive

_QUOTES = re.compile(r'«[^»]*»|“[^”]*”|„[^“]*“|"[^"]*"|<[^>]*>')
_TOKEN = re.compile(r"\b[а-яё]+\b", re.I)
_COMMAND = re.compile(r"(?:йте|ьте|ните|рите|жите|дите|шите|зите|пите|лите|ите|йтесь|ьтесь|итесь)$")
_NOUNS = frozenset("""
сайте защите лимите кредите реквизите визите аудите транзите депозите алфавите дефиците развитие
утилите элите композите щите бите аппетите габарите магните тарифе отчёте счёте
""".split())
_CONTEXT = re.compile(
    r"\b(?:в|на|по|о|об|при|из|от|к|под|над|для|у|без|внутри|после|кнопк[аиеу]|кнопке|команд[ауые]|"
    r"пункт|поле|полю|режим|действие|вкладк[аиуе]|надпись|сообщение|клавиш[ауые])\s+$", re.I,
)
_NARRATION = re.compile(
    r"\bвы(?:\s+(?:не|уже|ещё|еще|снова|также|сейчас|здесь|там|теперь|впервые|всё|все)){0,3}\s+$", re.I,
)
_DUPLICATE = re.compile(r"\b([а-яё]{2,}|[вкс])(?:[ \t\u00a0]+\1\b)+", re.I)
_SAME_ROOT = re.compile(
    r"\b(?:форм[уаеы]\s+форм(?:у|а|ой|е|ы)|формой\s+форм(?:у|а|ой|е|ы)|"
    r"формировани[еяю]\s+форм(?:у|ы|ой|е|а)|осуществ(?:ить|ляется|ляет)\s+осуществлени[ея]|"
    r"обеспеч(?:ить|ивает|ивается)\s+обеспечени[ея]|выполн(?:ить|яет|яется|ите|и)\s+выполнени[ея]|"
    r"отобража(?:ть|ет|ется)\s+отображени[ея]|доступн\w*\s+доступн\w*|произвести\s+производство|"
    r"пров(?:ести|одить|одится|одит)\s+проведени[ея]|отображени[ея]\s+отображаем(?:ых|ой|ого|ому|ую|ые)|"
    r"разрешается\s+разрешать|повторить\s+повторение|создать\s+создание|описать\s+описание|"
    r"изменить\s+изменение|проверить\s+проверку)\b", re.I,
)


@dataclass(frozen=True)
class Hit:
    rule: str
    start: int
    end: int
    reason: str


def detect(text: str) -> list[Hit]:
    # Preserve offsets, including when a quoted command precedes an actual instruction.
    body = _QUOTES.sub(lambda m: "#" * len(m[0]), text)
    hits = []
    for match in _TOKEN.finditer(body):
        word = match[0].lower()
        if word in _NOUNS or not (word in _VERBS or (len(word) > 4 and _COMMAND.search(word))):
            continue
        before = body[:match.start()]
        if _CONTEXT.search(before) or _NARRATION.search(before):
            continue
        reason = "Возможная команда читателю. Проверить безличную форму."
        if word in _VERBS:
            prefix = "не следует" if re.search(r"\bне\s+$", before, re.I) else "следует"
            reason = f"Проверить безличную форму «{prefix} {_VERBS[word]}» с сохранением смысла."
        hits.append(Hit("R06", *match.span(), reason))
    duplicates = [Hit("R08", *m.span(), "Проверить, можно ли оставить одно вхождение слова.")
                  for m in _DUPLICATE.finditer(body)]
    hits.extend(duplicates)
    for match in _SAME_ROOT.finditer(body):
        if not any(h.start < match.end() and h.end > match.start() for h in duplicates):
            hits.append(Hit("R08", *match.span(), "Возможна тавтология. Проверить термин и смысл операции."))
    return sorted(hits, key=lambda hit: hit.start)


@dataclass(frozen=True)
class LanguageAnalyzer:
    base: DocumentAnalyzer
    catalog: RuleCatalog

    def analyze(self, document: SubmittedDocument) -> CheckResult:
        result = self.base.analyze(document)
        active = RULES & self.catalog.agent_rules(document.profile).keys()
        if not active:
            return result
        checks = []
        unchecked = list(result.unchecked)
        for block in result.document_blocks:
            if block.kind != "paragraph" or not block.text.strip():
                continue
            if len(block.text) > MAX_LENGTH:
                unchecked.append(f"{VERSION}: абзац {block.id} длиннее {MAX_LENGTH} символов.")
                continue
            for hit in detect(block.text):
                if hit.rule not in active:
                    continue
                quote = block.text[hit.start:hit.end]
                checks.append(Finding(
                    location=f"Абзац {block.id[1:]}, символы {hit.start + 1}–{hit.end}",
                    rule_id=hit.rule, rule=self.catalog.rules[hit.rule].title, category="Язык",
                    problem=f"Проверить «{quote}» (правила v3).", recommendation=hit.reason, block_id=block.id,
                ))
        # Keep all exact spans from v3. Model-only hypotheses remain visible for other rule/block pairs.
        covered = {(f.rule_id, f.block_id) for f in checks}
        remaining = tuple(f for f in result.findings if (f.rule_id, f.block_id) not in covered)
        return replace(result, findings=remaining + tuple(checks), unchecked=tuple(unchecked),
                       rules_version=f"{self.catalog.version}+{VERSION}")
