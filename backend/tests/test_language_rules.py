from os import environ
from unittest import TestCase
from unittest.mock import patch

from backend.http import create_app
from backend.infrastructure.language_rules import detect
from backend.infrastructure.local_semantic import OllamaClient
from backend.tests.rule_fixtures import semantic_example
from scripts.ml_acceptance import Case, GUIDE, check_stress, score, upload


class LanguageRulesTest(TestCase):
    def client(self, *, ai=False):
        with patch.dict(environ, {
            "DOCCHECK_DB": "", "DOCCHECK_ENABLE_LOCAL_RULES": "1",
            "DOCCHECK_ENABLE_SEMANTIC": "1" if ai else "0",
        }):
            return create_app().test_client()

    def test_offsets_and_exceptions(self):
        text = "После сообщения «Откройте настройки» выберите строку строку."
        self.assertEqual([(h.rule, text[h.start:h.end]) for h in detect(text)],
                         [("R06", "выберите"), ("R08", "строку строку")])
        self.assertFalse(detect("Если вы видите сообщение, требуется вход."))
        self.assertFalse(detect("Программа вывела «формирование формы»."))
        self.assertIn("не следует", detect("Не забудьте сохранить файл.")[0].reason)

    def test_local_mode_needs_no_model(self):
        with patch.object(OllamaClient, "request") as network:
            client = self.client()
            profiles = {p["id"]: p for p in client.get("/api/v1/profiles").json["profiles"]}
            result = upload(client, Case("mixed", GUIDE, semantic_example("Внеси данные.", formatting_error=True)))
            network.assert_not_called()
        self.assertEqual(result["actual"], ["R01:p1", "R06:p2"])
        self.assertIsNone(result["model"])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(profiles[GUIDE]["rulesVersion"], result["rules"])
        self.assertEqual(profiles[GUIDE]["ruleIds"], ["R01", "R06", "R08"])
        self.assertEqual(profiles["heading-demo"]["ruleIds"], ["DOCX-HEADING-01"])

    def test_offline_keeps_marks_and_reports_partial(self):
        with patch.object(OllamaClient, "request", side_effect=TimeoutError):
            result = upload(self.client(ai=True), Case("down", GUIDE, semantic_example("Нажмите кнопку.")))
        self.assertEqual(result["actual"], ["R06:p1"])
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["model"])

    def test_over_limit(self):
        result = upload(self.client(), Case("long", GUIDE, semantic_example("я" * 2801)))
        self.assertEqual(result["status"], "partial")
        self.assertIn("p1", result["unchecked"][0])

    def test_no_double_count_and_keep_model_only_hypothesis(self):
        findings = [
            {"rule_id": "R06", "anchor": "p1", "quote": "Нажмите", "replacement": "Следует нажать"},
            {"rule_id": "R08", "anchor": "p1", "quote": "начинается начало", "replacement": "начинается"},
        ]
        with patch.object(OllamaClient, "local_version", return_value="test"), patch.object(
            OllamaClient, "review", return_value=findings,
        ):
            result = upload(self.client(ai=True), Case("both", GUIDE, semantic_example(
                "Нажмите кнопку. Затем начинается начало передачи данных.",
            )))
        self.assertCountEqual(result["actual"], ["R06:p1", "R08:p1"])
        self.assertEqual(result["model"], "test")

    def test_stress_regression(self):
        report = check_stress()
        self.assertEqual([report[rule]["TP"] for rule in ("R06", "R08")], [34, 39])
        self.assertEqual(sum(m["FP"] for m in report.values()), 0)
        self.assertEqual(sum(m["FN"] for m in report.values()), 17)

    def test_wrong_anchor_and_zero_denominators(self):
        rows = [{"expected": ["R06:p1"], "on": {"actual": ["R06:p2", "R06:p2"]}}]
        self.assertEqual(score(rows, "R06"), {"TP": 0, "FP": 1, "FN": 1, "precision": 0, "recall": 0})
        self.assertIsNone(score(rows, "R08")["precision"])
        self.assertIsNone(score(rows, "R08")["recall"])
