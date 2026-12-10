import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from time import time
from uuid import uuid4

from backend.core.submit_check import DuplicateRequest
from backend.domain.check import (
    Check, CheckResult, CheckStatus, CorrectionChange, DocumentBlock, DocumentProfile,
    Finding, SubmittedDocument, TableCell, TextRun,
)

def _decode_block(item):
    return DocumentBlock(
        item["id"], item["kind"], item["role"], item.get("text", ""), item.get("level", 0),
        tuple(TextRun(run["text"], run.get("bold", False)) for run in item.get("runs", ())),
        tuple(
            tuple(TableCell(cell["id"], cell.get("text", "")) for cell in row)
            for row in item.get("rows", ())
        ),
    )


SCHEMA = """
CREATE TABLE IF NOT EXISTS checks (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, filename TEXT NOT NULL,
    source BLOB NOT NULL, source_hash TEXT NOT NULL, profile TEXT NOT NULL,
    status TEXT NOT NULL, created_at REAL NOT NULL, result TEXT,
    claim TEXT, claimed_until REAL
);
CREATE INDEX IF NOT EXISTS check_history ON checks(owner, created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS check_queue ON checks(status, created_at);
CREATE TABLE IF NOT EXISTS corrections (
    check_id TEXT PRIMARY KEY REFERENCES checks(id) ON DELETE CASCADE, content BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS submission_keys (
    owner TEXT NOT NULL, request_key TEXT NOT NULL,
    check_id TEXT NOT NULL REFERENCES checks(id) ON DELETE CASCADE,
    PRIMARY KEY (owner, request_key)
);
CREATE TABLE IF NOT EXISTS accounts (
    username TEXT PRIMARY KEY, password_hash TEXT NOT NULL,
    display_name TEXT NOT NULL, email TEXT, enabled INTEGER NOT NULL DEFAULT 1,
    session_version INTEGER NOT NULL DEFAULT 1
);
"""


class SQLiteStore:
    def __init__(self, path: Path, retention_seconds: int):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.retention_seconds = retention_seconds
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA secure_delete=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def add(self, check: Check) -> Check | None:
        with self.connection() as db:
            if check.request_key is not None:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    """SELECT checks.* FROM submission_keys JOIN checks ON checks.id = check_id
                       WHERE submission_keys.owner = ? AND request_key = ?""",
                    (check.owner, check.request_key),
                ).fetchone()
                if row and row["created_at"] <= time() - self.retention_seconds:
                    db.execute("DELETE FROM checks WHERE id = ?", (row["id"],))
                elif row:
                    if (row["source_hash"], row["profile"], row["filename"]) != (
                        check.source_hash, check.document.profile, check.document.filename,
                    ):
                        raise DuplicateRequest
                    return self.decode(row)
            db.execute(
                """INSERT INTO checks
                   (id, owner, filename, source, source_hash, profile, status, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (check.id, check.owner, check.document.filename, check.document.content,
                 check.source_hash, check.document.profile, check.status, check.created_at),
            )
            if check.request_key is not None:
                db.execute(
                    "INSERT INTO submission_keys VALUES (?, ?, ?)", (check.owner, check.request_key, check.id),
                )
        return None

    @staticmethod
    def decode(row) -> Check:
        result = None
        if row["result"] is not None:
            data = json.loads(row["result"])
            result = CheckResult(
                data["rules_version"], tuple(Finding(**item) for item in data["findings"]),
                tuple(data["unchecked"]), data.get("model_version"), data.get("parser_version"),
                correction_changes=tuple(CorrectionChange(**item) for item in data.get("correction_changes", ())),
                correction_failed=data.get("correction_failed", False),
                document_blocks=tuple(_decode_block(item) for item in data.get("document_blocks", ())),
            )
        return Check(
            SubmittedDocument(row["filename"], row["source"], DocumentProfile(row["profile"])),
            id=row["id"], status=CheckStatus(row["status"]), result=result,
            owner=row["owner"], created_at=row["created_at"],
        )

    def get_owned(self, check_id: str, owner: str, *, include_source: bool = False) -> Check | None:
        source = "source" if include_source else "X'' AS source"
        with self.connection() as db:
            row = db.execute(
                f"""SELECT id, owner, filename, {source}, profile, status, created_at, result
                    FROM checks WHERE id = ? AND owner = ? AND created_at > ?""",
                (check_id, owner, time() - self.retention_seconds),
            ).fetchone()
        return self.decode(row) if row else None

    def history(self, owner: str, *, limit: int, offset: int):
        with self.connection() as db:
            rows = db.execute(
                """SELECT id, filename, source_hash, profile, status, created_at FROM checks
                   WHERE owner = ? AND created_at > ?
                   ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?""",
                (owner, time() - self.retention_seconds, limit, offset),
            ).fetchall()
        return rows

    def delete(self, check_id: str, owner: str) -> bool:
        with self.connection() as db:
            return bool(db.execute(
                "DELETE FROM checks WHERE id = ? AND owner = ? AND created_at > ?",
                (check_id, owner, time() - self.retention_seconds),
            ).rowcount)

    def corrected_file(self, check_id: str, owner: str):
        with self.connection() as db:
            return db.execute(
                """SELECT checks.filename, corrections.content FROM checks
                   JOIN corrections ON checks.id = corrections.check_id
                   WHERE checks.id = ? AND owner = ? AND created_at > ?""",
                (check_id, owner, time() - self.retention_seconds),
            ).fetchone()

    def purge_expired(self) -> int:
        with self.connection() as db:
            return db.execute(
                "DELETE FROM checks WHERE created_at <= ?", (time() - self.retention_seconds,),
            ).rowcount

    def claim_next(self, lease_seconds: int) -> tuple[Check, str] | None:
        now = time()
        claim = uuid4().hex
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """UPDATE checks SET status = 'failed', claim = NULL, claimed_until = NULL
                   WHERE status = 'processing' AND claimed_until <= ?""", (now,),
            )
            row = db.execute(
                """SELECT * FROM checks WHERE status = 'queued' AND created_at > ?
                   ORDER BY created_at, id LIMIT 1""", (now - self.retention_seconds,),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                "UPDATE checks SET status = 'processing', claim = ?, claimed_until = ? WHERE id = ?",
                (claim, now + lease_seconds, row["id"]),
            )
        return self.decode(row).start(), claim

    def finish_claim(self, check: Check, claim: str) -> bool:
        result = check.result
        payload = None
        if result:
            data = asdict(result)
            del data["corrected_docx"]
            payload = json.dumps(data, ensure_ascii=False)
        with self.connection() as db:
            updated = db.execute(
                """UPDATE checks SET status = ?, result = ?, claim = NULL, claimed_until = NULL
                   WHERE id = ? AND claim = ? AND claimed_until > ?""",
                (check.status, payload, check.id, claim, time()),
            ).rowcount
            if updated and result and result.corrected_docx:
                db.execute("INSERT INTO corrections VALUES (?, ?)", (check.id, result.corrected_docx))
            return bool(updated)

    def add_account(
        self, username: str, password_hash: str, display_name: str | None = None,
        email: str | None = None,
    ) -> None:
        with self.connection() as db:
            db.execute(
                "INSERT INTO accounts (username, password_hash, display_name, email) VALUES (?, ?, ?, ?)",
                (username, password_hash, display_name or username, email),
            )

    def account(self, username: str):
        with self.connection() as db:
            return db.execute("SELECT * FROM accounts WHERE username = ?", (username,)).fetchone()

    def set_account_enabled(self, username: str, enabled: bool) -> bool:
        with self.connection() as db:
            return bool(db.execute(
                """UPDATE accounts SET enabled = ?, session_version = session_version + 1
                   WHERE username = ?""", (enabled, username),
            ).rowcount)

    def reset_password(self, username: str, password_hash: str) -> bool:
        with self.connection() as db:
            return bool(db.execute(
                """UPDATE accounts SET password_hash = ?, session_version = session_version + 1
                   WHERE username = ?""", (password_hash, username),
            ).rowcount)
