from concurrent.futures import ThreadPoolExecutor
from os import environ
from pathlib import Path

from flask import Flask, jsonify, request, session, Response
from backend.infrastructure.review_rules import extended
from backend.infrastructure.review_copy import make_copy
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge

from backend.core.process_check import DocumentAnalyzer, ProcessCheck
from backend.core.rule_catalog import load_catalog
from backend.core.semantic_analysis import CombinedAnalyzer
from backend.core.submit_check import (
    DuplicateRequest,
    InvalidDocument,
    SubmitCheck,
    UnsupportedFileFormat,
)
from backend.domain.check import CheckStatus, DocumentProfile, SubmittedDocument
from backend.domain.profiles import PROFILES
from backend.infrastructure.check_repository import InMemoryCheckRepository
from backend.infrastructure.docx import DocxInspector
from backend.infrastructure.docx_analyzer import DocxAnalyzer
from backend.infrastructure.docx_correction import CorrectingAnalyzer
from backend.infrastructure.local_semantic import DEFAULT_MODEL, LocalSemanticService, OllamaClient
from backend.infrastructure.sqlite_store import SQLiteStore
from backend.service import configure_service, error_response

MAX_REQUEST_BYTES = 10 * 1024 * 1024
CHECK_FAILED_MESSAGE = "Не удалось проверить документ. Попробуйте ещё раз."


def create_app(
    submit_check: SubmitCheck | None = None, *, analyzer: DocumentAnalyzer | None = None,
) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_BYTES
    process = None
    persistent = None
    semantic_profiles: dict[DocumentProfile, frozenset[str]] = {}
    semantic_version = None
    if submit_check is None:
        if analyzer is None:
            docx = DocxAnalyzer()
            analyzer = docx
            if environ.get("DOCCHECK_ENABLE_SEMANTIC") == "1":
                catalog = load_catalog()
                semantic_version = catalog.version
                semantic_profiles = {
                    profile: frozenset(catalog.agent_rules(profile)) for profile in PROFILES
                }
                model = OllamaClient(environ.get("DOCCHECK_SEMANTIC_MODEL", DEFAULT_MODEL))
                analyzer = CombinedAnalyzer(
                    docx, docx, LocalSemanticService(catalog, model), semantic_profiles,
                    catalog_version=semantic_version,
                )
        database = environ.get("DOCCHECK_DB")
        if database:
            secret = environ.get("DOCCHECK_SECRET_KEY", "")
            if len(secret) < 32:
                raise ValueError("DOCCHECK_SECRET_KEY must contain at least 32 characters")
            days = int(environ.get("DOCCHECK_RETENTION_DAYS", "30"))
            if not 1 <= days <= 365:
                raise ValueError("DOCCHECK_RETENTION_DAYS must be between 1 and 365")
            app.config.update(SECRET_KEY=secret,
                              SESSION_COOKIE_SECURE=environ.get("DOCCHECK_COOKIE_SECURE", "1") == "1")
            if public_origin := environ.get("DOCCHECK_PUBLIC_ORIGIN"):
                app.config["PUBLIC_ORIGIN"] = public_origin.rstrip("/")
            persistent = SQLiteStore(Path(database), days * 86400)
            if environ.get("DOCCHECK_ENABLE_R02_CORRECTION") == "1":
                analyzer = CorrectingAnalyzer(analyzer)
            configure_service(app, persistent, analyzer)
            submit_check = SubmitCheck(DocxInspector(), persistent)
        else:
            store = InMemoryCheckRepository()
            submit_check = SubmitCheck(DocxInspector(), store)
            process = ProcessCheck(store, analyzer)
            executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docx-check")

        def get_check(check_id, source=False):
            if persistent is not None:
                return persistent.get_owned(check_id, session["owner"], include_source=source)
            return store.get(check_id)

        @app.post("/api/v1/checks/<check_id>/copy")
        def export_copy(check_id):
            check = get_check(check_id, True)
            if check is None:
                return error_response(404, "CHECK_NOT_FOUND", "Проверка не найдена.")
            if check.result is None:
                return error_response(409, "CHECK_NOT_READY", "Нет готового отчёта.")
            try:
                data, paragraphs, runs = make_copy(check.document, request.get_json(silent=True))
            except ValueError as exc:
                return error_response(422, "INVALID_EDIT", str(exc) or "Проверьте параметры копии.")
            return Response(data, mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                            headers={"Content-Disposition": "attachment; filename=review.docx",
                                     "Cache-Control": "no-store", "X-Aligned": str(paragraphs),
                                     "X-Resized": str(runs)})

        @app.get("/api/v1/checks/<check_id>")
        def status(check_id):
            check = get_check(check_id)
            if check is None:
                return error_response(404, "CHECK_NOT_FOUND", "Проверка не найдена.")
            payload = {"checkId": check.id, "status": check.status.value}
            if check.status == CheckStatus.FAILED:
                payload["error"] = {"code": "CHECK_FAILED", "message": CHECK_FAILED_MESSAGE}
            return jsonify(payload)

        @app.get("/api/v1/checks/<check_id>/result")
        def report(check_id):
            review = request.args.get("review") == "1"
            check = get_check(check_id, review)
            if check is None:
                return error_response(404, "CHECK_NOT_FOUND", "Проверка не найдена.")
            if check.status == CheckStatus.FAILED:
                return error_response(409, "CHECK_FAILED", CHECK_FAILED_MESSAGE)
            result = check.result
            if result is None:
                return error_response(409, "CHECK_NOT_READY", "Проверка ещё не завершилась.")
            if review:
                result = extended(check.document, result)
            findings = [
                {
                    "location": finding.location,
                    "blockId": finding.block_id,
                    "ruleId": finding.rule_id,
                    "rule": finding.rule,
                    "problem": finding.problem,
                    "recommendation": finding.recommendation,
                    "category": finding.category,
                }
                for finding in result.findings
            ]
            document_blocks = [
                {
                    "id": block.id,
                    "kind": block.kind,
                    "role": block.role,
                    "text": block.text,
                    "level": block.level,
                    "runs": [{"text": run.text, "bold": run.bold} for run in block.runs],
                    "rows": [
                        [{"id": cell.id, "text": cell.text} for cell in row]
                        for row in block.rows
                    ],
                }
                for block in result.document_blocks
            ]
            return jsonify(
                checkId=check.id,
                profile=check.document.profile.value,
                rulesVersion=result.rules_version,
                modelVersion=result.model_version,
                parserVersion=result.parser_version,
                correction={
                    "available": bool(result.correction_changes),
                    "ruleId": "R02" if result.correction_changes else None,
                    "changedRuns": len(result.correction_changes),
                    "changes": [
                        {"location": change.location, "previousPoints": change.previous_half_points / 2,
                         "currentPoints": change.current_half_points / 2}
                        for change in result.correction_changes
                    ],
                    "failed": result.correction_failed,
                },
                completeness="partial" if result.unchecked else "complete",
                summary={"findingCount": len(findings)},
                document={"blocks": document_blocks},
                findings=findings,
                unchecked=list(result.unchecked),
            )

    @app.get("/health")
    def health():
        if persistent is not None:
            with persistent.connection() as db:
                db.execute("SELECT 1 FROM checks LIMIT 1")
        return jsonify(status="ok")

    @app.get("/api/v1/profiles")
    def profiles():
        definitions = []
        for key, value in PROFILES.items():
            semantic_ids = semantic_profiles.get(key)
            definitions.append({
                "id": key.value, "label": value.label, "status": value.status,
                "rulesVersion": semantic_version if semantic_ids else value.rules_version,
                "ruleIds": [*value.rule_ids, *sorted(semantic_ids or ())],
            })
        return jsonify(profiles=definitions)

    @app.errorhandler(BadRequest)
    def bad_request(_error):
        return error_response(400, "INVALID_REQUEST", "Не удалось прочитать запрос загрузки.")

    @app.errorhandler(RequestEntityTooLarge)
    def request_too_large(_error):
        return error_response(413, "FILE_TOO_LARGE", "Размер запроса превышает 10 МиБ.")

    @app.post("/api/v1/checks")
    def submit():
        files = request.files.getlist("file") if request.mimetype == "multipart/form-data" else []
        if not files:
            return error_response(400, "FILE_REQUIRED", "Выберите документ для загрузки.")
        if len(files) != 1 or len(request.files) != 1:
            return error_response(400, "INVALID_REQUEST", "Загрузите один документ за раз.")
        if set(request.form) - {"profile"} or len(request.form.getlist("profile")) > 1:
            return error_response(400, "INVALID_REQUEST", "Передайте только один профиль проверки.")
        (upload,) = files
        if not upload.filename:
            return error_response(400, "FILE_REQUIRED", "Выберите документ для загрузки.")
        filename = upload.filename.replace("\\", "/").rsplit("/", 1)[-1]
        if not filename or len(filename) > 255 or any(ord(char) < 32 or ord(char) == 127 for char in filename):
            return error_response(400, "INVALID_FILENAME", "Имя документа некорректно.")

        try:
            profile = DocumentProfile(request.form.get("profile", DocumentProfile.HEADING_DEMO))
        except ValueError:
            return error_response(400, "INVALID_PROFILE", "Выберите поддерживаемый тип документа.")

        try:
            document = SubmittedDocument(filename, upload.read(), profile)
            if persistent is None:
                check = submit_check.execute(document)
            else:
                request_key = request.headers.get("Idempotency-Key")
                if request_key is not None and (
                    not 1 <= len(request_key) <= 128 or not all(33 <= ord(char) <= 126 for char in request_key)
                ):
                    return error_response(400, "INVALID_REQUEST_KEY", "Некорректный ключ запроса.")
                check = submit_check.execute(document, session["owner"], request_key)
        except UnsupportedFileFormat:
            return error_response(415, "UNSUPPORTED_FILE_FORMAT", "Выберите файл в формате DOCX.")
        except InvalidDocument:
            return error_response(422, "INVALID_DOCUMENT", "Выберите неповреждённый файл DOCX без защиты паролем.")
        except DuplicateRequest:
            return error_response(409, "REQUEST_KEY_REUSED", "Этот ключ уже использован для другой загрузки.")

        if process is not None:
            executor.submit(process.execute, check)
        return jsonify(checkId=check.id, status=CheckStatus.QUEUED.value), 202

    return app


def create_service_app() -> Flask:
    if not environ.get("DOCCHECK_DB"):
        raise ValueError("DOCCHECK_DB must be configured for the authenticated service")
    return create_app()
