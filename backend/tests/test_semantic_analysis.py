from unittest import TestCase
from unittest.mock import Mock

from backend.core.semantic_analysis import CombinedAnalyzer, SemanticResult
from backend.domain.check import CheckResult, DocumentBlock, DocumentProfile, Finding, SubmittedDocument


class SemanticIntegrationTest(TestCase):
    def test_allowed_rule_is_appended_and_unknown_rule_degrades_report(self):
        document = SubmittedDocument("guide.docx", b"docx", DocumentProfile.USER_GUIDE)
        baseline = CheckResult(
            "catalog-v1", (), document_blocks=(DocumentBlock("p1", "paragraph", "body", "First paragraph"),),
        )
        deterministic = Mock()
        deterministic.analyze.return_value = baseline
        reader = Mock()
        reader.read.return_value = ("First paragraph",)
        semantic = Mock()
        finding = Finding("Абзац 1", "R06", "Правило", "Проблема", "Рекомендация", block_id="p1")
        semantic.evaluate.return_value = SemanticResult("model-v1", (finding,))
        analyzer = CombinedAnalyzer(deterministic, reader, semantic, {document.profile: frozenset({"R06"})})
        result = analyzer.analyze(document)
        self.assertEqual(result.findings, (finding,))
        self.assertEqual(result.model_version, "model-v1")
        self.assertEqual(semantic.evaluate.call_args.args[0].paragraphs, ("First paragraph",))
        reader.read.assert_not_called()

        for invalid_response in (SemanticResult("model-v1", (Finding("1", "R99", "a", "b", "c"),)), None):
            with self.subTest(invalid_response=invalid_response):
                if invalid_response is None:
                    semantic.evaluate.side_effect = TimeoutError
                else:
                    semantic.evaluate.return_value = invalid_response
                result = analyzer.analyze(document)
                self.assertEqual(result.findings, baseline.findings)
                self.assertTrue(result.unchecked)
