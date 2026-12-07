from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.oxml.ns import qn
from lxml.etree import XMLParser, fromstring, tostring

from backend.core.process_check import DocumentAnalyzer
from backend.domain.check import CheckResult, CorrectionChange, DocumentProfile, SubmittedDocument
from backend.domain.style_rules import TABLE_FONT_HALF_POINTS
from backend.infrastructure.docx import MAIN_DOCUMENT, DocxInspector

WORD_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


def apply_direct_table_font_size(content: bytes) -> tuple[bytes | None, tuple[CorrectionChange, ...]]:
    result = BytesIO()
    with ZipFile(BytesIO(content)) as source:
        if any(name.casefold().startswith("_xmlsignatures/") for name in source.namelist()):
            return None, ()
        root = fromstring(source.read(MAIN_DOCUMENT), parser=XMLParser(resolve_entities=False, no_network=True))
        if root.getroottree().docinfo.doctype:
            return None, ()
        changes = []
        value = qn("w:val")
        expected = str(TABLE_FONT_HALF_POINTS)
        for number, table in enumerate(root.xpath("w:body/w:tbl", namespaces=WORD_NS), 1):
            for size in table.xpath("w:tr/w:tc/w:p/w:r[w:t]/w:rPr/w:sz", namespaces=WORD_NS):
                run = size.getparent().getparent()
                paragraph = run.getparent()
                cell = paragraph.getparent()
                row = cell.getparent()
                if cell.xpath("w:tcPr/w:vMerge | w:tcPr/w:gridSpan", namespaces=WORD_NS) or paragraph.xpath(
                    ".//w:fldChar | .//w:instrText | .//w:fldSimple", namespaces=WORD_NS,
                ) or run.xpath("w:rPr/w:szCs | w:rPr/w:cs | w:rPr/w:rtl", namespaces=WORD_NS):
                    continue
                previous = size.get(value, "")
                text = "".join(run.xpath("w:t/text()", namespaces=WORD_NS))
                if text.strip() and previous.isdecimal() and previous != expected:
                    row_number = len(row.xpath("preceding-sibling::w:tr", namespaces=WORD_NS)) + 1
                    cell_number = len(cell.xpath("preceding-sibling::w:tc", namespaces=WORD_NS)) + 1
                    location = f"Таблица {number} по порядку, строка {row_number}, ячейка {cell_number} по порядку"
                    size.set(value, expected)
                    changes.append(CorrectionChange(location, int(previous), TABLE_FONT_HALF_POINTS))
        if not changes:
            return None, ()
        with ZipFile(result, "w") as target:
            for part in source.infolist():
                payload = tostring(root, encoding="UTF-8", xml_declaration=True) if (
                    part.filename == MAIN_DOCUMENT
                ) else source.read(part)
                target.writestr(part, payload)
    corrected = result.getvalue()
    if not DocxInspector().is_valid(corrected):
        raise ValueError("Corrected package failed validation")
    Document(BytesIO(corrected))
    return corrected, tuple(changes)


class CorrectingAnalyzer:
    def __init__(self, analyzer: DocumentAnalyzer):
        self.analyzer = analyzer

    def analyze(self, document: SubmittedDocument) -> CheckResult:
        result = self.analyzer.analyze(document)
        if document.profile != DocumentProfile.TECH_SPEC or not any(
            finding.rule_id == "R02" for finding in result.findings
        ):
            return result
        try:
            corrected, changes = apply_direct_table_font_size(document.content)
        except Exception:
            return replace(result, correction_failed=True)
        return replace(result, corrected_docx=corrected, correction_changes=changes)
