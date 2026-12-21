from io import BytesIO
import re
from zipfile import ZipFile

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt
from backend.infrastructure.docx_style_checks import font_size, default_font_size, style_chain

from backend.adapters.docx_view import project_document
from backend.domain.check import DocumentProfile
from backend.infrastructure.docx import DocxInspector
from backend.infrastructure.docx_correction import apply_direct_table_font_size
from backend.infrastructure.review_rules import alignment, body


def simple(p):
    return (len(p.runs) == 1 and all(node.tag in {qn("w:pPr"), qn("w:r")} for node in p._p)
            and all(node.tag in {qn("w:rPr"), qn("w:t")} for node in p.runs[0]._r))


def make_copy(document, payload):
    if not isinstance(payload, dict) or set(payload) - {"edits", "tables", "justify"}:
        raise ValueError
    edits = payload.get("edits", {})
    tables, justify = payload.get("tables", False), payload.get("justify", False)
    if (not isinstance(edits, dict) or len(edits) > 500 or type(tables) is not bool
            or type(justify) is not bool or tables and document.profile != DocumentProfile.TECH_SPEC):
        raise ValueError
    data = document.content
    with ZipFile(BytesIO(data)) as package:
        if any(n.lower().startswith("_xmlsignatures/") for n in package.namelist()):
            raise ValueError("Подписанный документ нельзя изменить.")
    doc = Document(BytesIO(data))
    if doc.settings.element.xpath("./w:trackRevisions | ./w:documentProtection"):
        raise ValueError("Для документа с защитой или записью изменений используйте Word.")
    _, anchors = project_document(doc)
    targets = {anchors[p._p]: p for p in doc.paragraphs}
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                if len(cell.paragraphs) == 1 and not cell.tables:
                    p = cell.paragraphs[0]
                    if p._p in anchors:
                        targets[anchors[p._p]] = p
    for key, value in edits.items():
        p = targets.get(key)
        if p is None or not simple(p):
            raise ValueError(f"Фрагмент {key[:30]} содержит сложную разметку. Исправьте его в Word.")
        if not isinstance(value, str) or len(value) > 20000 or re.search(r"[\x00-\x1f]", value):
            raise ValueError("Введите одну строку до 20 000 символов.")
        p.runs[0].text = value
    aligned = 0
    if justify:
        for p in doc.paragraphs:
            if (body(p) and p.style.style_id in {"Normal", "BodyText"} and simple(p)
                    and not re.match(r"^\s*(?:\d+[.)]|[•–-])\s+", p.text)
                    and alignment(p) in (WD_ALIGN_PARAGRAPH.LEFT, WD_ALIGN_PARAGRAPH.RIGHT)):
                p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                aligned += 1
    inherited = 0
    if tables:
        default = default_font_size(doc)
        for table in doc.tables:
            if any(s.element.xpath(".//w:sz") for s in style_chain(table.style)):
                continue
            for row in table.rows:
                for cell in row.cells:
                    if cell.tables or cell._tc.xpath("./w:tcPr/w:vMerge | ./w:tcPr/w:gridSpan"):
                        continue
                    for p in cell.paragraphs:
                        if not simple(p) or not p.text.strip():
                            continue
                        run = p.runs[0]
                        if run.font.size is not None or run._r.xpath("./w:rPr/w:szCs | ./w:rPr/w:cs | ./w:rPr/w:rtl"):
                            continue
                        if font_size(run, p, default, False) not in (None, 20):
                            run.font.size = Pt(10)
                            inherited += 1
    if edits or aligned or inherited:
        stream = BytesIO()
        doc.save(stream)
        data = stream.getvalue()
    changes = ()
    if tables:
        fixed, changes = apply_direct_table_font_size(data)
        data = fixed or data
    if not (changes or aligned or edits or inherited):
        raise ValueError("Нет подходящих фрагментов для автоматической правки.")
    if not DocxInspector().is_valid(data):
        raise ValueError("Копия не прошла проверку DOCX.")
    Document(BytesIO(data))
    return data, aligned, len(changes) + inherited
