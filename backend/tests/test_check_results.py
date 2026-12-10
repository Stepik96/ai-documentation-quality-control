from io import BytesIO
import json
from os import environ
from pathlib import Path
from time import monotonic, sleep
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZipFile

from backend.http import create_app
from backend.infrastructure.local_semantic import DEFAULT_MODEL, OllamaClient
from backend.tests.fixtures import sample_docx
from backend.tests.rule_fixtures import SEMANTIC_EXAMPLES, semantic_example, tech_spec, user_guide

FIXTURES = Path(__file__).resolve().parents[2] / "scripts" / "fixtures"
CHECKS_URL = "/api/v1/checks"
SEMANTIC_FINDINGS = {
    "semantic-tone.docx": [("R06", "p1")],
    "semantic-tautology.docx": [("R08", "p1")],
    "semantic-neutral.docx": [],
    "semantic-mixed.docx": [("R01", "p1"), ("R06", "p2")],
}


class CheckResultsTest(TestCase):
    def setUp(self):
        self.client = create_app().test_client()

    def check_document(self, filename, content, profile=None, *, timeout=3):
        fields = {"file": (BytesIO(content), filename)}
        if profile is not None:
            fields["profile"] = profile
        accepted = self.client.post(CHECKS_URL, data=fields)
        self.assertEqual(accepted.status_code, 202)
        self.assertEqual(accepted.json["status"], "queued")
        url = f"{CHECKS_URL}/{accepted.json['checkId']}"
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            status = self.client.get(url)
            self.assertEqual(status.status_code, 200)
            if status.json["status"] in {"completed", "failed"}:
                return status.json, self.client.get(f"{url}/result")
            sleep(0.01)
        self.fail(f"Check did not finish: {url}")

    def test_reports_actual_heading_style(self):
        for filename, count in (("with-heading.docx", 0), ("with-bold-text.docx", 1)):
            with self.subTest(filename=filename):
                status, result = self.check_document(filename, (FIXTURES / filename).read_bytes())
                self.assertEqual(status["status"], "completed")
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.json["checkId"], status["checkId"])
                self.assertEqual(result.json["summary"]["findingCount"], count)
                self.assertEqual(len(result.json["findings"]), count)
                if count:
                    self.assertEqual(result.json["findings"][0]["ruleId"], "DOCX-HEADING-01")

    def test_reports_processing_failure_for_malformed_document_xml(self):
        output = BytesIO()
        with ZipFile(BytesIO(sample_docx())) as original, ZipFile(output, "w") as damaged:
            for name in original.namelist():
                damaged.writestr(name, b"<broken" if name == "word/document.xml" else original.read(name))
        status, result = self.check_document("damaged.docx", output.getvalue())
        self.assertEqual(status["status"], "failed")
        self.assertEqual(status["error"]["code"], "CHECK_FAILED")
        self.assertEqual(result.status_code, 409)
        self.assertEqual(result.json["error"]["code"], "CHECK_FAILED")

    def test_unknown_check_returns_structured_not_found(self):
        for suffix in ("", "/result"):
            response = self.client.get(f"{CHECKS_URL}/unknown{suffix}")
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json["error"]["code"], "CHECK_NOT_FOUND")

    def test_technical_spec_checks_size_and_references_independently(self):
        for size, referenced, expected in (
            (10, True, []),
            (12, True, ["R02"]),
            (10, False, ["R03"]),
            (12, False, ["R02", "R03"]),
        ):
            with self.subTest(size=size, referenced=referenced):
                status, result = self.check_document(
                    "technical.docx", tech_spec(size=size, referenced=referenced), "tech-spec",
                )
                self.assertEqual(status["status"], "completed")
                self.assertEqual(result.json["profile"], "tech-spec")
                self.assertEqual(result.json["completeness"], "complete")
                self.assertEqual([item["ruleId"] for item in result.json["findings"]], expected)

    def test_user_guide_requires_bold_across_runs(self):
        for fully_bold, expected in ((True, []), (False, ["R01"])):
            with self.subTest(fully_bold=fully_bold):
                status, result = self.check_document(
                    "guide.docx", user_guide(fully_bold=fully_bold), "user-guide",
                )
                self.assertEqual(status["status"], "completed")
                self.assertEqual([item["ruleId"] for item in result.json["findings"]], expected)

    def test_findings_point_at_document_blocks(self):
        _, technical = self.check_document(
            "technical.docx", tech_spec(size=12, referenced=False), "tech-spec",
        )
        _, guide = self.check_document("guide.docx", user_guide(fully_bold=False), "user-guide")
        for result, expected_prefix in ((technical, "t"), (guide, "p")):
            body = result.json
            anchors = []
            for block in body["document"]["blocks"]:
                anchors.append(block["id"])
                anchors.extend(cell["id"] for row in block["rows"] for cell in row)
            self.assertGreater(len(body["document"]["blocks"]), 0)
            for finding in body["findings"]:
                self.assertIn(finding["blockId"], anchors)
                self.assertTrue(finding["blockId"].startswith(expected_prefix))

    def check_semantic_example(self, filename, *, timeout=3):
        source, formatting_error = SEMANTIC_EXAMPLES[filename]
        _, response = self.check_document(
            filename, semantic_example(source, formatting_error=formatting_error), "user-guide",
            timeout=timeout,
        )
        self.assertEqual(response.status_code, 200)
        return response.json

    def assert_semantic_example(self, filename, *, timeout=3):
        result = self.check_semantic_example(filename, timeout=timeout)
        self.assertEqual(result["completeness"], "complete", result["unchecked"])
        self.assertTrue(result["modelVersion"])
        findings = [(f["ruleId"], f["blockId"]) for f in result["findings"]]
        self.assertEqual(findings, SEMANTIC_FINDINGS[filename])
        blocks = {block["id"]: block["text"] for block in result["document"]["blocks"]}
        for rule_id, anchor in findings:
            expected_text = "Планирование деятельности предприятия" if rule_id == "R01" else SEMANTIC_EXAMPLES[filename][0]
            self.assertIn(expected_text, blocks[anchor])

    def test_agent_findings_survive_upload_and_point_to_preview(self):
        fragments = {
            "R06": ("Нажмите", "Следует нажать"),
            "R08": ("формирование формы", "создание формы"),
        }
        with patch.dict(environ, {
            "DOCCHECK_DB": "", "DOCCHECK_ENABLE_SEMANTIC": "1", "DOCCHECK_SEMANTIC_MODEL": DEFAULT_MODEL,
        }):
            self.client = create_app().test_client()
            profiles = {profile["id"]: profile for profile in self.client.get("/api/v1/profiles").json["profiles"]}
            self.assertEqual(profiles["user-guide"]["ruleIds"], ["R01", "R06", "R08"])
            self.assertEqual(profiles["tech-spec"]["ruleIds"], ["R02", "R03", "R06", "R08"])
            self.assertEqual(profiles["heading-demo"]["ruleIds"], ["DOCX-HEADING-01"])
            for filename, expected in SEMANTIC_FINDINGS.items():
                with self.subTest(filename=filename):
                    response = [
                        {"rule_id": rule_id, "anchor": anchor, "quote": fragments[rule_id][0],
                         "replacement": fragments[rule_id][1]}
                        for rule_id, anchor in expected if rule_id in fragments
                    ]
                    with patch.object(OllamaClient, "request", side_effect=[
                        {"models": [{"name": DEFAULT_MODEL, "digest": "a" * 64, "size": 1}]},
                        {"done": True, "done_reason": "stop", "message": {"content": json.dumps(response)}},
                    ]):
                        self.assert_semantic_example(filename)

    def test_unavailable_model_keeps_programmatic_finding_and_its_preview(self):
        with (
            patch.dict(environ, {"DOCCHECK_DB": "", "DOCCHECK_ENABLE_SEMANTIC": "1"}),
            patch.object(OllamaClient, "request", side_effect=TimeoutError),
        ):
            self.client = create_app().test_client()
            result = self.check_semantic_example("semantic-mixed.docx")
        self.assertEqual(result["completeness"], "partial")
        self.assertEqual([(f["ruleId"], f["blockId"]) for f in result["findings"]], [("R01", "p1")])
        self.assertEqual(result["document"]["blocks"][0]["id"], "p1")

    def test_disabled_agent_preserves_rules_without_model_requests(self):
        with (
            patch.dict(environ, {"DOCCHECK_DB": "", "DOCCHECK_ENABLE_SEMANTIC": "0"}),
            patch.object(OllamaClient, "request") as local_request,
        ):
            self.client = create_app().test_client()
            guide = self.check_semantic_example("semantic-mixed.docx")
            _, spec = self.check_document(
                "spec.docx", tech_spec(size=12, referenced=False), "tech-spec",
            )
            local_request.assert_not_called()
        self.assertEqual(guide["completeness"], "complete")
        self.assertEqual(spec.json["completeness"], "complete")
        self.assertEqual([(f["ruleId"], f["blockId"]) for f in guide["findings"]], [("R01", "p1")])
        self.assertEqual([(f["ruleId"], f["blockId"]) for f in spec.json["findings"]],
                         [("R02", "t1-r1-c1"), ("R03", "t1")])

    @skipUnless(environ.get("DOCCHECK_LIVE_SEMANTIC_TEST") == "1", "Requires running local Ollama")
    def test_live_agent_uploads(self):
        with patch.dict(environ, {"DOCCHECK_DB": "", "DOCCHECK_ENABLE_SEMANTIC": "1"}):
            self.client = create_app().test_client()
            for filename in SEMANTIC_FINDINGS:
                with self.subTest(filename=filename):
                    self.assert_semantic_example(filename, timeout=95)

    def test_rejects_unknown_profile(self):
        response = self.client.post(CHECKS_URL, data={
            "file": (BytesIO(sample_docx()), "sample.docx"),
            "profile": "unknown",
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json["error"]["code"], "INVALID_PROFILE")
