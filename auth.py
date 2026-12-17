import glob
import os
import secrets
import shutil
import signal
from flask import current_app, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from backend.models import ActivityLog, Project, User, UserSession, db, utcnow
from backend.security import (
    get_client_ip,
    hash_token,
    login_rate_limiter,
    validate_password,
    validate_username,
)


def log_activity(user_id: int, action: str, details: str = "", project_id: int | None = None) -> None:
    entry = ActivityLog(
        user_id=user_id,
        project_id=project_id,
        action=action,
        details=details,
        ip_address=get_client_ip(),
    )
    db.session.add(entry)
    db.session.commit()


def create_default_project_for_user(user: User) -> Project:
    project = Project(
        user_id=user.id,
        name=f"{user.username}-app",
        server_name="fire-azim-node-01",
        runtime_type="python",
        runtime_provider="local",
        main_file="main.py",
        status="STOPPED",
    )
    db.session.add(project)
    db.session.commit()

    project_dir = os.path.join(current_app.config["PROJECTS_DIR"], project.project_uid)
    os.makedirs(project_dir, exist_ok=True)

    starter_main = os.path.join(project_dir, "main.py")
    if not os.path.exists(starter_main):
        with open(starter_main, "w", encoding="utf-8") as fh:
            fh.write(
                'import time\n'
                'from datetime import datetime, timezone\n\n'
                'print("[FIRE AZIM] Starter Python service initialized.", flush=True)\n'
                'counter = 0\n'
                'while True:\n'
                '    counter += 1\n'
                '    ts = datetime.now(timezone.utc).isoformat()\n'
                '    print(f"[{ts}] Heartbeat #{counter}", flush=True)\n'
                '    time.sleep(5)\n'
            )
    starter_req = os.path.join(project_dir, "requirements.txt")
    if not os.path.exists(starter_req):
        with open(starter_req, "w", encoding="utf-8") as fh:
            fh.write("# Add Python dependencies here (one per line)\n")

    return project


def _create_user_session(user: User, active_project_id: int | None = None) -> str:
    raw_token = secrets.token_urlsafe(32)
    user_sess = UserSession(
        user_id=user.id,
        session_token_hash=hash_token(raw_token),
        ip_address=get_client_ip(),
        user_agent=(request.headers.get("User-Agent") or "")[:250],
    )
    db.session.add(user_sess)
    user.last_login_at = utcnow()
    db.session.commit()

    session.clear()
    session.permanent = True
    session["_csrf_token"] = secrets.token_urlsafe(32)
    session["user_id"] = user.id
    session["session_token"] = raw_token
    if active_project_id is not None:
        session["active_project_id"] = active_project_id
    elif user.projects:
        session["active_project_id"] = user.projects[0].id
    return raw_token


def register_user(
    username: str,
    password: str,
    confirm_password: str,
    auto_login: bool = False,
) -> tuple[bool, str, User | None]:
    username = (username or "").strip()
    ok, msg = validate_username(username)
    if not ok:
        return False, msg, None

    ok, msg = validate_password(password)
    if not ok:
        return False, msg, None

    if password != confirm_password:
        return False, "Password and Confirm Password do not match.", None

    existing = User.query.filter(db.func.lower(User.username) == username.lower()).first()
    if existing:
        return False, "This username is already taken.", None

    user = User(
        username=username,
        password_hash=generate_password_hash(password),
        role="user",
        is_active=True,
    )
    db.session.add(user)
    db.session.commit()

    project = create_default_project_for_user(user)
    if auto_login:
        _create_user_session(user, active_project_id=project.id)
    log_activity(user.id, "ACCOUNT_CREATED", f"Created account and default project '{project.name}'", project.id)
    return True, "Account created successfully.", user


def authenticate_user(username: str, password: str) -> tuple[bool, str, User | None]:
    ip = get_client_ip()
    rate_key = f"login:{ip}:{(username or '').strip().lower()}"
    allowed, retry_after = login_rate_limiter.is_allowed(
        rate_key,
        max_attempts=current_app.config["LOGIN_RATE_LIMIT_MAX_ATTEMPTS"],
        window_seconds=current_app.config["LOGIN_RATE_LIMIT_WINDOW_SEC"],
    )
    if not allowed:
        return False, f"Too many login attempts. Please wait {retry_after} seconds before trying again.", None

    username = (username or "").strip()
    if not username or not password:
        return False, "Username and password are required.", None

    user = User.query.filter(db.func.lower(User.username) == username.lower()).first()
    if not user or not check_password_hash(user.password_hash, password):
        return False, "Invalid username or password.", None

    if not user.is_active:
        return False, "This account is disabled.", None

    login_rate_limiter.reset(rate_key)
    if not user.projects:
        create_default_project_for_user(user)
    _create_user_session(user)

    log_activity(user.id, "LOGIN", "User signed in")
    return True, "Signed in successfully.", user


def logout_current_session() -> None:
    user_id = session.get("user_id")
    raw_token = session.get("session_token")
    if user_id and raw_token:
        user_sess = UserSession.query.filter_by(
            user_id=user_id,
            session_token_hash=hash_token(raw_token),
        ).first()
        if user_sess:
            user_sess.revoked = True
            db.session.commit()
        log_activity(user_id, "LOGOUT", "User signed out")
    session.clear()


def change_user_password(user: User, current_password: str, new_password: str, confirm_password: str) -> tuple[bool, str]:
    if not check_password_hash(user.password_hash, current_password or ""):
        return False, "Current password is incorrect."
    ok, msg = validate_password(new_password)
    if not ok:
        return False, msg
    if new_password != confirm_password:
        return False, "New password and confirmation do not match."

    user.password_hash = generate_password_hash(new_password)

    current_token = session.get("session_token")
    current_hash = hash_token(current_token) if current_token else ""
    other_sessions = UserSession.query.filter_by(user_id=user.id, revoked=False).all()
    for sess in other_sessions:
        if sess.session_token_hash != current_hash:
            sess.revoked = True

    db.session.commit()
    log_activity(user.id, "PASSWORD_CHANGED", "Account password updated and other sessions revoked")
    return True, "Password updated successfully."


def list_user_sessions(user: User) -> list[dict]:
    current_hash = hash_token(session.get("session_token", "")) if session.get("session_token") else ""
    rows = UserSession.query.filter_by(user_id=user.id, revoked=False).order_by(UserSession.last_seen_at.desc()).all()
    return [
        {
            "id": row.id,
            "ip_address": row.ip_address or "Unknown",
            "user_agent": row.user_agent or "Unknown client",
            "created_at": row.created_at.isoformat(),
            "last_seen_at": row.last_seen_at.isoformat(),
            "is_current": row.session_token_hash == current_hash,
        }
        for row in rows
    ]


def revoke_session(user: User, session_id: int) -> tuple[bool, str]:
    row = UserSession.query.filter_by(id=session_id, user_id=user.id).first()
    if not row:
        return False, "Session not found."
    row.revoked = True
    db.session.commit()
    log_activity(user.id, "SESSION_REVOKED", f"Revoked session #{session_id}")
    return True, "Session revoked."


def _terminate_pid_if_alive(pid: int | None) -> None:
    if not pid:
        return
    try:
        if os.name == "nt":
            os.kill(pid, signal.SIGTERM)
        else:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
    except (OSError, ProcessLookupError):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass


def delete_user_account(user: User, password: str) -> tuple[bool, str]:
    if not check_password_hash(user.password_hash, password or ""):
        return False, "Password confirmation failed."

    projects_dir = current_app.config["PROJECTS_DIR"]
    logs_dir = current_app.config["LOGS_DIR"]

    for proj in list(user.projects):
        _terminate_pid_if_alive(proj.pid)

        proj_path = os.path.join(projects_dir, proj.project_uid)
        if os.path.isdir(proj_path):
            shutil.rmtree(proj_path, ignore_errors=True)

        for backup in list(proj.backups):
            if backup.storage_path and os.path.isfile(backup.storage_path):
                try:
                    os.remove(backup.storage_path)
                except OSError:
                    pass

        for log_file in glob.glob(os.path.join(logs_dir, f"{proj.project_uid}.log*")):
            try:
                os.remove(log_file)
            except OSError:
                pass

    db.session.delete(user)
    db.session.commit()
    session.clear()
    return True, "Account permanently deleted."