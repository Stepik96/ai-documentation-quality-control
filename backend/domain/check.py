from dataclasses import dataclass, field, replace
from hashlib import sha256
from time import time
from enum import StrEnum
from uuid import uuid4


class CheckStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class TextRun:
    text: str
    bold: bool = False


@dataclass(frozen=True, slots=True)
class TableCell:
    id: str
    text: str


@dataclass(frozen=True, slots=True)
class DocumentBlock:
    id: str
    kind: str
    role: str
    text: str
    level: int = 0
    runs: tuple[TextRun, ...] = ()
    rows: tuple[tuple[TableCell, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class Finding:
    location: str
    rule_id: str
    rule: str
    problem: str
    recommendation: str
    category: str = "Структура и ссылки"
    block_id: str = ""


@dataclass(frozen=True, slots=True)
class CorrectionChange:
    location: str
    previous_half_points: int
    current_half_points: int


@dataclass(frozen=True, slots=True)
class CheckResult:
    rules_version: str
    findings: tuple[Finding, ...]
    unchecked: tuple[str, ...] = ()
    model_version: str | None = None
    parser_version: str | None = None
    corrected_docx: bytes | None = field(default=None, repr=False)
    correction_changes: tuple[CorrectionChange, ...] = ()
    correction_failed: bool = False
    document_blocks: tuple[DocumentBlock, ...] = ()


class DocumentProfile(StrEnum):
    HEADING_DEMO = "heading-demo"
    TECH_SPEC = "tech-spec"
    USER_GUIDE = "user-guide"


@dataclass(frozen=True, slots=True)
class SubmittedDocument:
    filename: str
    content: bytes = field(repr=False)
    profile: DocumentProfile = DocumentProfile.HEADING_DEMO


@dataclass(frozen=True, slots=True)
class Check:
    document: SubmittedDocument
    id: str = field(default_factory=lambda: f"chk_{uuid4().hex}")
    status: CheckStatus = CheckStatus.QUEUED
    result: CheckResult | None = None
    owner: str = ""
    created_at: float = field(default_factory=time)
    request_key: str | None = None

    @property
    def source_hash(self) -> str:
        return sha256(self.document.content).hexdigest()

    def start(self) -> "Check":
        if self.status != CheckStatus.QUEUED:
            raise ValueError("Only a queued check can start")
        return replace(self, status=CheckStatus.PROCESSING)

    def finish(self, result: CheckResult | None) -> "Check":
        if self.status != CheckStatus.PROCESSING:
            raise ValueError("Only a processing check can finish")
        status = CheckStatus.COMPLETED if result is not None else CheckStatus.FAILED
        return replace(self, status=status, result=result)
