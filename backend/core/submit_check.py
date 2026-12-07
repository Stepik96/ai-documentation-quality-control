from typing import Protocol

from backend.domain.check import Check, SubmittedDocument


class DocumentInspector(Protocol):
    def is_valid(self, content: bytes) -> bool: ...


class CheckRepository(Protocol):
    def add(self, check: Check) -> Check | None: ...


class DuplicateRequest(ValueError):
    pass


class UnsupportedFileFormat(ValueError):
    pass


class InvalidDocument(ValueError):
    pass


class SubmitCheck:
    def __init__(self, inspector: DocumentInspector, repository: CheckRepository):
        self._inspector = inspector
        self._repository = repository

    def execute(self, document: SubmittedDocument, owner: str = "", request_key: str | None = None) -> Check:
        if not document.filename.lower().endswith(".docx"):
            raise UnsupportedFileFormat
        if not self._inspector.is_valid(document.content):
            raise InvalidDocument

        check = Check(document, owner=owner, request_key=request_key)
        return self._repository.add(check) or check
