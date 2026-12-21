"""Advisory checks. Never treat missing customer settings as a failure."""
import re
from collections import defaultdict
from dataclasses import replace
from io import BytesIO

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn

from backend.core.rule_catalog import load_catalog
from backend.domain.check import DocumentProfile, Finding
from backend.domain.style_rules import SYSTEM_OBJECTS
from backend.infrastructure.docx_style_checks import style_chain
from backend.infrastructure.review_settings import compare_layout

CAPTION = re.compile(r"^(таблица|рисунок)\s+(\d+(?:[.-]\d+)*)\b", re.I)
LINK = re.compile(r"\b(таблиц[аеуы]|табл\.|рисунк[аеу]|рисунок|рис\.)\s+(\d+(?:[.-]\d+)*)\b", re.I)
OBJECTS = (*SYSTEM_OBJECTS, "Состояние ТС")
MANUAL = {
    11: "Высоту шапки оцените в разметке страницы Word.",
    22: "Сверьте названия с перечнем продуктов проекта.",
    24: "Сверьте титул с фирменным образцом.",
    25: "Сравните пропорции и цвет знака с оригиналом.",
    26: "Сверьте цвета заголовков с палитрой.",
    27: "Сверьте заливку шапок с палитрой.",
    28: "Сверьте цвета ссылок со стилем шаблона.",
    29: "Проверьте допустимость цветовых акцентов.",
    30: "Сверьте шрифты и кегли с шаблоном.",
    31: "Сверьте интервалы с шаблоном.",
    36: "Сверьте формат и ориентацию секций с шаблоном.",
    37: "Сверьте поля секций с шаблоном.",
    39: "Оцените читаемость снимков в масштабе страницы.",
}


def alignment(paragraph):
    if paragraph.alignment is not None:
        return paragraph.alignment
    return next((s.paragraph_format.alignment for s in style_chain(paragraph.style)
                 if s.paragraph_format.alignment is not None), None)


def body(paragraph):
    return (paragraph.text.strip() and paragraph.style is not None
            and paragraph.style.style_id in {"Normal", "BodyText"}
            and not CAPTION.match(paragraph.text.strip())
            and not paragraph._p.xpath("./w:pPr/w:numPr | .//w:drawing | .//w:fldChar"))


def table_checks(doc, emit):
    for n, table in enumerate(doc.tables, 1):
        rows = table.rows
        if len(rows) < 2 or not table.columns:
            continue
        first = [c.text.strip() for c in rows[0].cells]
        if not any(re.search("[а-яА-ЯёЁa-zA-Z]", t) for t in first):
            emit(12, f"t{n}", "В первой строке нет текстовых названий граф.")
        for cell in rows[0].cells:
            if cell.width and cell.width.mm < 20 and len(cell.text.strip()) > 18:
                emit(11, f"t{n}", "Длинная шапка в узкой колонке. Проверьте переносы в Word.")
                break
        for i, row in enumerate(rows, 1):
            for j, cell in enumerate(row.cells, row.grid_cols_before + 1):
                for p in cell.paragraphs:
                    for attr in ("space_before", "space_after", "line_spacing"):
                        given = getattr(p.paragraph_format, attr)
                        if given is None:
                            continue
                        expected = next((getattr(s.paragraph_format, attr) for s in style_chain(p.style)
                                         if getattr(s.paragraph_format, attr) is not None), None)
                        if expected is not None and given != expected:
                            emit(10, f"t{n}-r{i}-c{j}", "Интервал в ячейке отличается от стиля абзаца.")
                            break


def links(doc, paragraphs, guide, emit):
    captions, refs = {}, {}
    last = {}
    bookmarks = {b.get(qn("w:name")) for b in doc.element.xpath(".//w:bookmarkStart")}
    for i, p in enumerate(paragraphs, 1):
        t, anchor = p.text.strip(), f"p{i}"
        if p.style and p.style.style_id.startswith("TOC"):
            continue
        for field in p._p.xpath(".//w:instrText | .//w:fldSimple"):
            match = re.search(r'\bREF\s+"?([\w.-]+)', field.get(qn("w:instr")) or field.text or "", re.I)
            if match and match[1] not in bookmarks:
                emit(15, anchor, "Поле REF ведёт на отсутствующую закладку.")
        caption = CAPTION.match(t)
        if caption:
            kind, num = caption[1].lower()[:3], caption[2]
            series = (kind, re.sub(r"\d+$", "", num))
            part = re.split(r"[.-]", num)[-1]
            if len(part) > 9:
                continue
            if (kind, num) in captions or series in last and int(part) != last[series] + 1:
                emit(16, anchor, "Повтор или пропуск номера подписи " + num)
            last[series] = int(part)
            captions[kind, num] = (anchor, i)
        else:
            for match in LINK.finditer(t):
                refs[match[1].lower()[:3], match[2]] = anchor
    for key in refs.keys() - captions.keys():
        emit(15, refs[key], "Нет подписи для ссылки на " + ("рисунок " if key[0] == "рис" else "таблицу ") + key[1])
    for key, (anchor, i) in captions.items():
        if key[0] == "рис" and key not in refs and (not guide or not nearby(paragraphs, i)):
            emit(34 if guide else 13, anchor, "Не найдена связь рисунка с текстом.")


def nearby(paragraphs, i):
    return any(re.search(r"наж|выбр|заполн|откр|введ|указ|следует|необходимо", p.text, re.I)
               for p in paragraphs[max(0, i-3):i+2])


def extended(document, result):
    if document.profile == DocumentProfile.HEADING_DEMO:
        return result
    doc = Document(BytesIO(document.content))
    guide = document.profile == DocumentProfile.USER_GUIDE
    rules = load_catalog().rules
    found = list(result.findings)
    seen = {(f.rule_id, f.block_id) for f in found}
    pending = [*result.unchecked]
    paragraphs = doc.paragraphs
    images = bool(doc.element.xpath(".//w:drawing | .//w:pict"))
    texts = [b.text for b in result.document_blocks]
    full = "\n".join(texts)
    headings = " ".join(b.text.lower() for b in result.document_blocks if b.role == "heading")

    def emit(number, anchor, reason):
        code = f"R{number:02}"
        if (code, anchor) in seen:
            return
        seen.add((code, anchor))
        rule = rules[code]
        location = "Абзац " + anchor[1:] if anchor.startswith("p") else anchor or "Документ"
        found.append(Finding(location, code, rule.title, reason, rule.fields["Условие"], "На проверку", anchor))

    if not guide:
        table_checks(doc, emit)
    links(doc, paragraphs, guide, emit)
    first = result.document_blocks[0].id if result.document_blocks else ""
    section = "подготовк" if guide else "рол"
    if section not in headings:
        emit(18 if guide else 19, first, "Проверьте наличие раздела «" + ("Подготовка к работе" if guide else "Роли") + "».")
    if "Состояние ТС" in full and "Состояния ТС" in full:
        emit(17, next(b.id for b in result.document_blocks if "Состояния ТС" in b.text),
             "Сверьте варианты «Состояние ТС» и «Состояния ТС».")
    previous = None
    abbreviations = {}
    for i, p in enumerate(paragraphs, 1):
        a, t = f"p{i}", p.text.strip()
        if not t:
            previous = None
            continue
        if t.count("«") != t.count("»") or t.count('"') % 2:
            emit(14, a, "Проверьте границы цитаты и парность кавычек.")
        if re.search("аиб компани", t.replace("АиБ Компани", ""), re.I):
            emit(21, a, "Проверьте написание «АиБ Компани».")
        if re.search(r"1С\s+ЕРП\s+Управление холдингом", t, re.I):
            emit(22, a, "Сверьте вариант названия 1С с паспортом проекта.")
        for name in OBJECTS:
            if guide and any(l + name + r in t for l, r in (("«","»"), ('"','"'), ("“","”"))):
                emit(4, a, "Название в кавычках — " + name)
            if not guide and re.search(r'(?<![«“"\w])' + re.escape(name) + r'(?![\w»”"])', t):
                emit(5, a, "Название без кавычек — " + name)
        if guide and p._p.xpath(".//w:drawing | .//w:pict") and not nearby(paragraphs, i):
            emit(33, a, "Рядом с иллюстрацией не найден текстовый шаг.")
        marker = re.match(r"^(\d{1,6}|[•–-])([.)]?)\s+", t)
        if marker and previous:
            if not guide and marker[1] == "1" and previous[1].isdigit() and int(previous[1]) > 1:
                emit(9, a, "Нумерация соседних пунктов началась заново.")
            if (marker[1].isdigit(), marker[2]) != (previous[1].isdigit(), previous[2]):
                emit(35, a, "В соседних пунктах меняется тип маркера.")
        previous = marker
        if not body(p):
            continue
        if not marker and alignment(p) not in (None, WD_ALIGN_PARAGRAPH.JUSTIFY):
            emit(7, a, "У основного абзаца другое выравнивание.")
        for word in re.findall(r"\b[А-ЯЁ]{3,10}\b", t):
            if word not in {"ООО", "ЧТЗ", "ГОСТ", "РФ"}:
                abbreviations.setdefault(word, a)
        if guide and re.search(r"\b(кнопку|поле|окно|карточку)\s*[.!]?$", t, re.I):
            emit(32, a, "Уточните имя элемента интерфейса.")
        for code, pattern, reason in LANGUAGE:
            if re.search(pattern, t, re.I):
                emit(code, a, reason)
    definitions = set(re.findall(r"\(([А-ЯЁ]{3,10})\)|\b([А-ЯЁ]{3,10})\s*[-–—]\s+\w", full))
    explained = {part for pair in definitions for part in pair}
    for word, anchor in abbreviations.items():
        if word not in explained:
            emit(20, anchor, "Не найдено пояснение сокращения " + word)
    try:
        compare_layout(doc, document.profile.value, emit)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, ZeroDivisionError):
        pending.append("Часть параметров шаблона или изображений не удалось прочитать.")
    for number, note in MANUAL.items():
        if number in (11, 27) and (guide or not doc.tables) or number in (25, 39) and not images:
            continue
        pending.append(f"R{number:02} · {note}")
    return replace(result, findings=tuple(found), unchecked=tuple(pending),
                   rules_version=result.rules_version + "+review-1")


LANGUAGE = (
    (6, r"^(?:\d+[.)]\s*)?(нажмите|выберите|заполните|откройте|введите)\b", "Проверьте обращение к читателю."),
    (8, r"\b(\w{3,})\s+\1\b|формирование формы", "Возможен лишний повтор."),
    (23, r"\b(мигом|супер|крутой|лучший на рынке)\b", "Замените оценку конкретным фактом."),
    (40, r"^(заполняем|активируем|нажимаем|выбираем|открываем)\b", "Первое лицо в инструкции."),
    (41, r"^(заполнить|выбрать|нажать|открыть|ввести)\s+(поле|кнопку|окно|значение)\b", "Уточните форму инструкции."),
)
