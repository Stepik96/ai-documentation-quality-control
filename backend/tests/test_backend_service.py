from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document
from werkzeug.security import generate_password_hash

from backend.http import create_app
from backend.infrastructure.sqlite_store import SQLiteStore
from backend.tests.rule_fixtures import tech_spec

SESSION = "/api/v1/session"
CHECKS = "/api/v1/checks"


class BackendServiceTest(TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.database = Path(temp) / "checks.sqlite3"
        self.enterContext(patch.dict("os.environ", {
            "DOCCHECK_DB": str(self.database),
            "DOCCHECK_SECRET_KEY": "test-secret-key-with-at-least-thirty-two-characters",
            "DOCCHECK_COOKIE_SECURE": "0",
        }))
        self.store = SQLiteStore(self.database, 86400)
        self.password = "test-password-for-local-accounts"
        for owner in ("sasha", "dima"):
            self.store.add_account(owner, generate_password_hash(self.password))

    def login(self, client, owner):
        response = client.post(SESSION + "/login", json={"username": owner, "password": self.password})
        self.assertEqual(response.status_code, 200)

    def test_persistent_check_runs_in_worker_and_is_private(self):
        web = create_app()
        alice = web.test_client()
        other = web.test_client()
        self.assertEqual(alice.get(CHECKS).status_code, 401)
        self.login(alice, "sasha")
        self.login(other, "dima")
        contents = tech_spec(size=12, referenced=False)
        response = alice.post(CHECKS, data={
            "file": (BytesIO(contents), "Тест.docx"),
            "profile": "tech-spec",
        })
        self.assertEqual(response.status_code, 202)
        url = CHECKS + "/" + response.json["checkId"]
        self.assertEqual(alice.get(url + "/result").json["error"]["code"], "CHECK_NOT_READY")
        for suffix in ("", "/source", "/result"):
            self.assertEqual(other.get(url + suffix).status_code, 404)
        self.assertEqual(other.delete(url).status_code, 404)
        self.assertEqual(other.get(CHECKS).json["checks"], [])

        recreated_app = create_app()
        worker = recreated_app.test_cli_runner().invoke(args=["check-worker", "--once"])
        self.assertEqual(worker.exit_code, 0, worker.output or repr(worker.exception))
        client = recreated_app.test_client()
        self.login(client, "sasha")
        self.assertEqual(client.get(url).json["status"], "completed")
        result = client.get(url + "/result").json
        self.assertEqual([item["ruleId"] for item in result["findings"]], ["R02", "R03"])
        self.assertTrue(result["parserVersion"])
        downloaded = client.get(url + "/source")
        self.assertEqual(downloaded.data, contents)
        self.assertIn("attachment", downloaded.headers["Content-Disposition"])
        self.assertEqual(len(client.get(CHECKS).json["checks"]), 1)
        self.assertEqual(client.delete(url).status_code, 204)
        self.assertEqual(client.get(url + "/source").status_code, 404)
        self.assertEqual(client.delete(SESSION).status_code, 204)
        self.assertEqual(client.get(CHECKS).status_code, 401)

    def test_worker_does_not_publish_deleted_or_expired_claims(self):
        from backend.domain.check import Check, CheckResult, SubmittedDocument

        check = Check(SubmittedDocument("test.docx", b"source"), owner="sasha")
        self.store.add(check)
        busy, token = self.store.claim_next(300)
        self.assertIsNone(self.store.claim_next(300))
        self.assertTrue(self.store.delete(check.id, "sasha"))
        self.assertFalse(self.store.finish_claim(busy.finish(CheckResult("test", ())), token))
        expired = Check(SubmittedDocument("old.docx", b"source"), owner="sasha", created_at=1)
        self.store.add(expired)
        self.assertIsNone(self.store.get_owned(expired.id, "sasha"))
        self.assertEqual(self.store.purge_expired(), 1)

    def test_rejects_cross_origin_login(self):
        response = create_app().test_client().post(
            SESSION + "/login", json={"username": "sasha", "password": self.password},
            headers={"Origin": "https://other.example"},
        )
        self.assertEqual(response.status_code, 403)

    def test_account_block_revokes_existing_cookie(self):
        app = create_app()
        client = app.test_client()
        self.login(client, "sasha")
        response = app.test_cli_runner().invoke(args=["set-user-access", "sasha", "--disable"])
        self.assertEqual(response.exit_code, 0)
        self.assertEqual(client.get(SESSION).status_code, 401)

    def test_idempotency_key_reuses_only_the_same_submission(self):
        client = create_app().test_client()
        self.login(client, "sasha")
        contents = tech_spec(size=10, referenced=True)
        headers = {"Idempotency-Key": "same-browser-submit"}
        accepted = client.post(CHECKS, data={"file": (BytesIO(contents), "test.docx")}, headers=headers)
        retried = client.post(CHECKS, data={"file": (BytesIO(contents), "test.docx")}, headers=headers)
        conflict = client.post(CHECKS, data={"file": (BytesIO(contents), "other.docx")}, headers=headers)
        self.assertEqual(accepted.status_code, 202)
        self.assertEqual(retried.json, accepted.json)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(len(client.get(CHECKS).json["checks"]), 1)

    def test_opt_in_correction_preserves_source_and_other_package_parts(self):
        with patch.dict("os.environ", {"DOCCHECK_ENABLE_R02_CORRECTION": "1"}):
            app = create_app()
        client = app.test_client()
        other = app.test_client()
        self.login(client, "sasha")
        self.login(other, "dima")
        source = tech_spec(size=12, referenced=True, direct=True)
        check = client.post(CHECKS, data={"file": (BytesIO(source), "test.docx"), "profile": "tech-spec"})
        url = CHECKS + "/" + check.json["checkId"]
        worker = app.test_cli_runner().invoke(args=["check-worker", "--once"])
        self.assertEqual(worker.exit_code, 0, worker.output or repr(worker.exception))
        self.assertEqual(client.get(url + "/result").json["correction"]["changedRuns"], 1)
        response = client.get(url + "/corrected")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(other.get(url + "/corrected").status_code, 404)
        self.assertEqual(client.get(url + "/source").data, source)
        document = Document(BytesIO(response.data))
        self.assertEqual(document.tables[0].cell(0, 0).paragraphs[0].runs[0].font.size.pt, 10)
        with ZipFile(BytesIO(source)) as original, ZipFile(BytesIO(response.data)) as corrected:
            self.assertEqual(original.namelist(), corrected.namelist())
            for part in original.namelist():
                if part != "word/document.xml":
                    self.assertEqual(original.read(part), corrected.read(part))
        self.assertEqual(client.delete(url).status_code, 204)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM corrections").fetchone()[0], 0)
