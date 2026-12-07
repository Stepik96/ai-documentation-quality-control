from io import BytesIO

from docx import Document, __version__
from docx.table import Table

from backend.domain.check import CheckResult, DocumentProfile, SubmittedDocument
from backend.domain.heading_rule import MISSING_HEADING, is_level_one_heading
from backend.domain.profiles import PROFILES
from backend.infrastructure.docx_style_checks import check_object_bold, check_table_font, check_table_references

class DocxAnalyzer:
    def read(self, document: SubmittedDocument) -> tuple[str, ...]:
        return tuple(paragraph.text for paragraph in Document(BytesIO(document.content)).paragraphs)

    def analyze(self, document: SubmittedDocument) -> CheckResult:
        docx = Document(BytesIO(document.content))
        version = PROFILES[document.profile].rules_version
        if document.profile == DocumentProfile.TECH_SPEC:
            blocks = list(docx.iter_inner_content())
            tables = [block for block in blocks if isinstance(block, Table)]
            size_findings, size_unchecked = check_table_font(docx, tables)
            reference_findings, reference_unchecked = check_table_references(blocks)
            return CheckResult(
                version,
                tuple(size_findings + reference_findings),
                tuple(size_unchecked + reference_unchecked),
                parser_version=__version__,
            )
        if document.profile == DocumentProfile.USER_GUIDE:
            return CheckResult(version, tuple(check_object_bold(docx)), parser_version=__version__)
        has_heading = any(
            is_level_one_heading(paragraph.text, paragraph.style.name, paragraph.style.builtin)
            for paragraph in docx.paragraphs
        )
        findings = () if has_heading else (MISSING_HEADING,)
        return CheckResult(version, findings, parser_version=__version__)
