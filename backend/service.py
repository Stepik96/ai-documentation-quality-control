from datetime import timedelta
from io import BytesIO
from pathlib import Path
from sqlite3 import IntegrityError
from time import monotonic, sleep

import click
from flask import g, jsonify, request, send_file, session
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.security import check_password_hash, generate_password_hash

from backend.core.process_check import DocumentAnalyzer
from backend.infrastructure.sqlite_store import SQLiteStore
from backend.infrastructure.worker_process import run_with_deadline

API = "/api/v1"
DOCX_MIMETYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def error_response(status: int, code: str, message: str):
    return jsonify(error={"code": code, "message": message}), status


def configure_service(app, store: SQLiteStore, analyzer: DocumentAnalyzer) -> None:
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
                      SESSION_REFRESH_EACH_REQUEST=False,
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=8))
    dummy_password_hash = generate_password_hash("unused")

    @app.before_request
    def guard_api():
        if not request.path.startswith(API + "/"):
            return None
        origin = request.headers.get("Origin")
        if request.method in {"POST", "DELETE"} and origin and origin != app.config.get(
            "PUBLIC_ORIGIN", request.host_url.rstrip("/"),
        ):
            return error_response(403, "INVALID_ORIGIN", "Запрос пришёл с другого сайта.")
        if request.path.startswith(API + "/checks") or request.path == API + "/session":
            owner = session.get("owner")
            account = store.account(owner) if isinstance(owner, str) else None
            if account is None or not account["enabled"] or session.get("version") != account["session_version"]:
                session.clear()
                return error_response(401, "AUTH_REQUIRED", "Войдите в систему.")
            g.account = account
        return None

    @app.after_request
    def prevent_caching(response):
        if request.path.startswith(API + "/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.post(API + "/session/login")
    def login():
        request.max_content_length = 4096
        try:
            data = request.get_json(silent=True)
        except RequestEntityTooLarge:
            return error_response(413, "REQUEST_TOO_LARGE", "Запрос входа слишком большой.")
        username = data.get("username") if isinstance(data, dict) else None
        password = data.get("password") if isinstance(data, dict) else None
        if not isinstance(username, str) or not isinstance(password, str) or len(username) > 64 or len(password) > 256:
            return error_response(400, "INVALID_CREDENTIALS", "Передайте имя пользователя и пароль.")
        account = store.account(username)
        valid = check_password_hash(account["password_hash"] if account else dummy_password_hash, password)
        if not valid or account is None or not account["enabled"]:
            return error_response(401, "INVALID_CREDENTIALS", "Проверьте имя пользователя и пароль.")
        session.clear()
        session.permanent = True
        session["owner"] = username
        session["version"] = account["session_version"]
        return jsonify(username=username, displayName=account["display_name"], email=account["email"])

    @app.get(API + "/session")
    def current_session():
        return jsonify(username=g.account["username"], displayName=g.account["display_name"], email=g.account["email"])

    @app.delete(API + "/session")
    def logout():
        session.clear()
        return "", 204

    @app.get(API + "/checks")
    def history():
        try:
            limit = int(request.args.get("limit", "25"))
            offset = int(request.args.get("offset", "0"))
            if not 1 <= limit <= 100 or not 0 <= offset <= 1_000_000:
                raise ValueError
        except ValueError:
            return error_response(400, "INVALID_PAGE", "Проверьте параметры страницы.")
        rows = store.history(session["owner"], limit=limit + 1, offset=offset)
        return jsonify(
            checks=[
                {"checkId": row["id"], "fileName": row["filename"], "profile": row["profile"],
                 "status": row["status"], "createdAt": row["created_at"], "sourceSha256": row["source_hash"]}
                for row in rows[:limit]
            ],
            nextOffset=offset + limit if len(rows) > limit else None,
        )

    @app.get(API + "/checks/<check_id>/source")
    def source(check_id):
        check = store.get_owned(check_id, session["owner"], include_source=True)
        if check is None:
            return error_response(404, "CHECK_NOT_FOUND", "Проверка не найдена.")
        response = send_file(
            BytesIO(check.document.content), mimetype=DOCX_MIMETYPE,
            as_attachment=True, download_name=Path(check.document.filename).name,
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get(API + "/checks/<check_id>/corrected")
    def corrected(check_id):
        row = store.corrected_file(check_id, session["owner"])
        if row is None:
            return error_response(404, "CORRECTION_NOT_FOUND", "Исправленная копия недоступна.")
        response = send_file(
            BytesIO(row["content"]), mimetype=DOCX_MIMETYPE,
            as_attachment=True, download_name=f"{Path(row['filename']).stem}-corrected.docx",
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.delete(API + "/checks/<check_id>")
    def delete(check_id):
        if not store.delete(check_id, session["owner"]):
            return error_response(404, "CHECK_NOT_FOUND", "Проверка не найдена.")
        return "", 204

    @app.cli.command("create-user")
    @click.argument("username")
    @click.option("--name", help="Display name.")
    @click.option("--email", help="Work email.")
    @click.password_option()
    def create_user(username, name, email, password):
        if not 1 <= len(username) <= 64 or not username.strip() or not 12 <= len(password) <= 256:
            raise click.ClickException("Use a username of up to 64 characters and a password of 12–256 characters.")
        try:
            store.add_account(username, generate_password_hash(password), name, email)
        except IntegrityError as exc:
            raise click.ClickException("Username already exists.") from exc
        click.echo("Account created.")

    @app.cli.command("set-user-access")
    @click.argument("username")
    @click.option("--enable/--disable", default=False, help="Enable or block the account.")
    def set_user_access(username, enable):
        if not store.set_account_enabled(username, enable):
            raise click.ClickException("Account not found.")
        click.echo("Account enabled." if enable else "Account disabled.")

    @app.cli.command("reset-password")
    @click.argument("username")
    @click.password_option()
    def reset_password(username, password):
        if not 12 <= len(password) <= 256:
            raise click.ClickException("Use a password of 12–256 characters.")
        if not store.reset_password(username, generate_password_hash(password)):
            raise click.ClickException("Account not found.")
        click.echo("Password reset.")

    @app.cli.command("purge-expired")
    def purge_expired():
        click.echo(f"Deleted checks: {store.purge_expired()}")

    @app.cli.command("check-worker")
    @click.option("--once", is_flag=True, help="Process at most one queued check.")
    def worker(once):
        next_purge = 0
        while True:
            if monotonic() >= next_purge:
                store.purge_expired()
                next_purge = monotonic() + 60
            claim = store.claim_next(300)
            if claim is not None:
                check, token = claim
                started = monotonic()
                try:
                    finished = run_with_deadline(analyzer, check, 120)
                except (OSError, TypeError, AttributeError):
                    app.logger.error("check=%s could not start analyzer process", check.id)
                    finished = check.finish(None)
                saved = store.finish_claim(finished, token)
                app.logger.info("check=%s status=%s saved=%s elapsed_ms=%d",
                                check.id, finished.status, saved, (monotonic() - started) * 1000)
            if once:
                return
            if claim is None:
                sleep(0.5)
