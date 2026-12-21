from pathlib import Path
from io import BytesIO
from unittest import TestCase

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt

from backend.domain.check import SubmittedDocument, DocumentProfile
from backend.infrastructure.docx_analyzer import DocxAnalyzer
from backend.infrastructure.review_rules import extended
from backend.http import create_app
from backend.tests import test_check_results as helper


def pack(doc):
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


def inspect(doc, profile):
    source = SubmittedDocument("test.docx", pack(doc), profile)
    result = extended(source, DocxAnalyzer().analyze(source))
    ids = {b.id for b in result.document_blocks}
    ids.update(c.id for b in result.document_blocks for row in b.rows for c in row)
    assert all(f.block_id in ids for f in result.findings)
    return {f.rule_id for f in result.findings}


class ReviewTests(TestCase):
    check_document = helper.CheckResultsTest.check_document

    def test_sample_inherited_size(self):
        from backend.infrastructure.review_copy import make_copy
        path = Path(__file__).resolve().parents[2] / "samples" / "tech-spec-findings.docx"
        source = SubmittedDocument(path.name, path.read_bytes(), DocumentProfile.TECH_SPEC)
        self.assertIn("R02", inspect(Document(BytesIO(source.content)), source.profile))
        data, _, count = make_copy(source, {"tables": True})
        self.assertGreater(count, 0)
        self.assertNotIn("R02", inspect(Document(BytesIO(data)), source.profile))

    def test_layout_requires_project_settings(self):
        from unittest.mock import patch
        from docx.shared import RGBColor
        doc = Document()
        doc.add_heading("Раздел", 1).runs[0].font.color.rgb = RGBColor(255,0,0)
        p = doc.add_paragraph("Описание")
        p.runs[0].font.size = Pt(18)
        p.paragraph_format.space_after = Pt(12)
        import json
        from tempfile import TemporaryDirectory
        settings = {"tech-spec": {"page_width": 100, "left_margin": 1, "logo_sha256":"abc",
                           "styles":{"Normal":{"size":11, "space_after":2}, "Heading1":{"color":"000000"}}}}
        with TemporaryDirectory() as folder:
            config = Path(folder) / "settings.json"
            config.write_text(json.dumps(settings), encoding="utf8")
            with patch.dict("os.environ", DOCCHECK_REVIEW_CONFIG=str(config)):
                codes = inspect(doc, DocumentProfile.TECH_SPEC)
        self.assertTrue({"R24","R26","R30","R31","R36","R37"} <= codes, codes)

    def test_guide(self):
        doc = Document()
        doc.add_paragraph("Нажмите кнопку.")
        doc.add_paragraph("«Планирование деятельности предприятия»")
        doc.add_paragraph("Форма форма «ВСГ")
        doc.add_paragraph("Состояние ТС и Состояния ТС")
        doc.add_paragraph("Заполняем поле.")
        doc.add_paragraph("Заполнить поле Дата.")
        doc.add_paragraph("АИБ компани мигом")
        doc.add_paragraph("Приложение")
        doc.add_paragraph("Рисунок 1. Окно")
        codes = inspect(doc, DocumentProfile.USER_GUIDE)
        self.assertTrue({"R01","R04","R06","R08","R14","R17","R18","R20","R21",
                         "R23","R32","R34","R40","R41"} <= codes, codes)
        self.assertNotIn("R05", codes)
        doc.add_paragraph("Нажмите кнопку ОК.")
        self.assertNotIn("R34", inspect(doc, DocumentProfile.USER_GUIDE))

    def test_spec(self):
        doc = Document()
        for text in ("Состояние ТС", "1. Один", "2. Два", "1) Три", "См. рисунок 99",
                     "Рисунок 1. А", "Рисунок 1. Б", "Таблица 1. Сумма"):
            doc.add_paragraph(text)
        doc.styles["Normal"].paragraph_format.space_after = Pt(5)
        table = doc.add_table(rows=2, cols=2)
        p = table.cell(0, 0).paragraphs[0]
        p.add_run("123").font.size = Pt(12)
        p.paragraph_format.space_after = Pt(16)
        codes = inspect(doc, DocumentProfile.TECH_SPEC)
        self.assertTrue({"R02","R03","R05","R09","R10","R12","R13","R15","R16","R19","R35"} <= codes, codes)

    def test_valid_references_and_definition(self):
        doc = Document()
        doc.add_heading("Роли", 1)
        doc.add_paragraph("См. рисунок 1. Внешняя сеть группы (ВСГ).")
        doc.add_paragraph("Рисунок 1. Сеть")
        self.assertFalse(inspect(doc, DocumentProfile.TECH_SPEC) & {"R13","R15","R16","R19","R20"})

    def test_export_and_original(self):
        self.client = create_app().test_client()
        doc = Document()
        doc.add_heading("Тема", 1)
        doc.add_paragraph("Текст").alignment = WD_ALIGN_PARAGRAPH.LEFT
        doc.add_table(rows=1, cols=1).cell(0, 0).paragraphs[0].add_run("Итог").font.size = Pt(14)
        doc.add_paragraph("Разные ").add_run("стили").bold = True
        status, _ = self.check_document("a.docx", pack(doc), "tech-spec")
        url = "/api/v1/checks/" + status["checkId"]
        report = self.client.get(url + "/result?review=1").json
        self.assertIn("R07", [f["ruleId"] for f in report["findings"]])
        for bad in [{"edits":{"p4":"x"}}, {"edits":{"p99":"x"}}, {"tables":"yes"}, {}]:
            self.assertEqual(self.client.post(url+"/copy", json=bad).status_code, 422)
        response = self.client.post(url+"/copy", json={
            "edits":{"p2":"Замена","t1-r1-c1":"Сумма"}, "tables":True, "justify":True})
        self.assertEqual(response.status_code, 200)
        out = Document(BytesIO(response.data))
        self.assertEqual(out.paragraphs[1].text, "Замена")
        self.assertEqual(out.paragraphs[1].alignment, WD_ALIGN_PARAGRAPH.JUSTIFY)
        self.assertEqual(out.paragraphs[0].style.name, "Heading 1")
        cell = out.tables[0].cell(0,0)
        self.assertEqual(cell.text, "Сумма")
        self.assertEqual(cell.paragraphs[0].runs[0].font.size.pt, 10)
        self.assertEqual(self.client.get(url+"/result").json["document"]["blocks"][1]["text"], "Текст")
