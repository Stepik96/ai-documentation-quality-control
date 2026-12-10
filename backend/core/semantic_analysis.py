from dataclasses import dataclass, replace
from typing import Protocol

from backend.core.process_check import DocumentAnalyzer
from backend.domain.check import CheckResult, DocumentProfile, Finding, SubmittedDocument


@dataclass(frozen=True, slots=True)
class SemanticRequest:
    profile: DocumentProfile
    rules_version: str
    rule_ids: frozenset[str]
    paragraphs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SemanticResult:
    model_version: str
    findings: tuple[Finding, ...]
    unchecked: tuple[str, ...] = ()


class SemanticService(Protocol):
    def evaluate(self, request: SemanticRequest) -> SemanticResult: ...


class ParagraphReader(Protocol):
    def read(self, document: SubmittedDocument) -> tuple[str, ...]: ...


class CombinedAnalyzer:
    def __init__(
        self, deterministic: DocumentAnalyzer, reader: ParagraphReader,
        semantic: SemanticService, profiles: dict[DocumentProfile, frozenset[str]],
        *, catalog_version: str | None = None,
    ):
        self.deterministic = deterministic
        self.reader = reader
        self.semantic = semantic
        self.profiles = profiles.copy()
        self.catalog_version = catalog_version

    def analyze(self, document: SubmittedDocument) -> CheckResult:
        result = self.deterministic.analyze(document)
        rule_ids = self.profiles.get(document.profile)
        if not rule_ids:
            return result
        if self.catalog_version is not None:
            result = replace(result, rules_version=self.catalog_version)
        try:
            blocks = tuple(block for block in result.document_blocks if block.kind == "paragraph")
            paragraphs = tuple(block.text for block in blocks) if result.document_blocks else self.reader.read(document)
            anchors = {block.id for block in blocks if block.text.strip()}
            request = SemanticRequest(
                document.profile, result.rules_version, rule_ids, paragraphs,
            )
            supplement = self.semantic.evaluate(request)
            if not supplement.model_version.strip() or any(
                finding.rule_id not in rule_ids or finding.block_id not in anchors
                for finding in supplement.findings
            ):
                raise ValueError("Unexpected semantic response")
        except Exception:
            return replace(result, unchecked=(*result.unchecked, "Смысловая проверка недоступна."))
        return replace(
            result,
            model_version=supplement.model_version,
            findings=result.findings + supplement.findings,
            unchecked=result.unchecked + supplement.unchecked,
        )
