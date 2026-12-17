import glob
import hmac
import logging
import os
import secrets
import shutil

from flask import (
    Flask,
    Response,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from flask_socketio import SocketIO, join_room
from PIL import Image, ImageDraw
from sqlalchemy import text
from werkzeug.middleware.proxy_fix import ProxyFix

from config import Config, ensure_directories
from backend.auth import (
    authenticate_user,
    change_user_password,
    create_default_project_for_user,
    delete_user_account,
    list_user_sessions,
    log_activity,
    logout_current_session,
    register_user,
    revoke_session,
)
from backend.backup_manager import (
    create_backup,
    delete_backup,
    list_backups,
    resolve_backup_download,
    restore_backup,
)
from backend.console_manager import console_manager
from backend.file_manager import (
    create_file,
    create_folder,
    delete_entry,
    get_project_root,
    list_directory,
    read_file_content,
    rename_entry,
    resolve_download_path,
    save_file_content,
    save_uploaded_file,
    set_main_file,
)
from backend.github_manager import (
    disconnect_github,
    exchange_code_for_token,
    get_oauth_authorize_url,
    import_repository,
    is_github_oauth_configured,
    list_branches,
    list_repositories,
)
from backend.models import ActivityLog, EnvironmentVariable, Project, ProviderCredential, db, ensure_utc
from backend.railway_manager import (
    connect_railway,
    deploy_or_start_service,
    disconnect_railway,
    fetch_railway_logs,
    link_project_to_railway,
    list_railway_projects,
)
from backend.security import (
    _load_authenticated_user,
    api_login_required,
    csrf_protected,
    get_csrf_token,
    get_vault,
    is_allowed_upload_filename,
    login_required,
    safe_join_project_path,
    validate_env_key,
    validate_project_name,
)
from backend.server_manager import server_manager
from backend.termux_manager import termux_manager


socketio = SocketIO()
logger = logging.getLogger("fire_azim")


def _ensure_placeholder_logo(assets_dir: str, logo_filename: str) -> None:
    logo_path = os.path.join(assets_dir, logo_filename)
    if os.path.isfile(logo_path):
        return
    try:
        size = 512
        img = Image.new("RGBA", (size, size), (0, 0, 0, 255))
        draw = ImageDraw.Draw(img)
        draw.ellipse((24, 24, size - 24, size - 24), outline=(255, 30, 60, 255), width=16)
        draw.ellipse((58, 58, size - 58, size - 58), outline=(224, 17, 45, 160), width=6)
        flame_outer = [(256, 98), (356, 232), (334, 344), (256, 408), (178, 344), (156, 232)]
        flame_inner = [(256, 176), (312, 260), (294, 340), (256, 376), (218, 340), (200, 260)]
        draw.polygon(flame_outer, fill=(255, 30, 60, 255))
        draw.polygon(flame_inner, fill=(10, 10, 10, 255))
        img.save(logo_path, "PNG")
    except Exception:
        pass


def _get_active_project(user) -> Project:
    active_id = session.get("active_project_id")
    project = None
    if active_id:
        project = Project.query.filter_by(id=active_id, user_id=user.id).first()
    if not project:
        project = Project.query.filter_by(user_id=user.id).order_by(Project.id.asc()).first()
    if not project:
        project = create_default_project_for_user(user)
    session["active_project_id"] = project.id
    return project


def _get_user_project_by_id(user, project_id: int | None) -> Project:
    if project_id:
        proj = Project.query.filter_by(id=project_id, user_id=user.id).first()
        if proj:
            return proj
    return _get_active_project(user)


def create_app(config_class=Config) -> Flask:
    ensure_directories(config_class)
    _ensure_placeholder_logo(config_class.ASSETS_DIR, config_class.LOGO_FILENAME)

    app = Flask(__name__)
    app.config.from_object(config_class)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    if not app.config.get("TESTING"):
        if not app.config.get("HAS_EXPLICIT_SECRET_KEY"):
            logger.warning("SECRET_KEY is not set; using ephemeral key (sessions reset on restart).")
        if not app.config.get("HAS_EXPLICIT_ENCRYPTION_KEY"):
            logger.warning("CREDENTIAL_ENCRYPTION_KEY is not set; deriving vault key from SECRET_KEY.")

    db.init_app(app)
    socketio.init_app(app, cors_allowed_origins="*")
    console_manager.init_app(socketio, app.config["LOGS_DIR"])
    server_manager.init_app(app, socketio)
    termux_manager.init_app(socketio)

    with app.app_context():
        db.create_all()
        if not app.config.get("TESTING"):
            server_manager.reconcile_stale_projects()

    @app.context_processor
    def inject_globals():
        user = getattr(g, "current_user", None)
        if user is None:
            user, _ = _load_authenticated_user()
            if user is not None:
                g.current_user = user

        projects = []
        active_project = None
        if user is not None:
            projects = Project.query.filter_by(user_id=user.id).order_by(Project.id.asc()).all()
            if projects:
                active_id = session.get("active_project_id")
                active_project = next((p for p in projects if p.id == active_id), projects[0])
                session["active_project_id"] = active_project.id

        return {
            "app_name": app.config["APP_NAME"],
            "app_subtitle": app.config["APP_SUBTITLE"],
            "app_footer": app.config["APP_FOOTER"],
            "csrf_token": get_csrf_token(),
            "current_user": user,
            "user_projects": projects,
            "active_project": active_project,
        }

    @app.route("/assets/<path:filename>")
    def serve_assets(filename):
        return send_from_directory(app.config["ASSETS_DIR"], filename)

    @app.route("/favicon.ico")
    def favicon():
        return send_from_directory(app.config["ASSETS_DIR"], app.config["LOGO_FILENAME"], mimetype="image/png")

    @app.route("/health")
    def healthcheck():
        try:
            db.session.execute(text("SELECT 1"))
            return jsonify({"status": "ok", "database": "connected", "service": app.config["APP_NAME"]}), 200
        except Exception as exc:
            return jsonify({"status": "error", "database": "disconnected", "error": str(exc)}), 503

    # ------------------------------------------------------------------
    # Page Routes
    # ------------------------------------------------------------------
    @app.route("/")
    def index():
        user, _ = _load_authenticated_user()
        if user:
            return redirect(url_for("dashboard_page"))
        return redirect(url_for("login_page"))

    @app.route("/login")
    def login_page():
        user, _ = _load_authenticated_user()
        if user:
            return redirect(url_for("dashboard_page"))
        return render_template("login.html")

    @app.route("/dashboard")
    @login_required
    def dashboard_page():
        project = _get_active_project(g.current_user)
        status_snapshot = server_manager.get_status_snapshot(project, g.current_user)
        initial_logs = console_manager.get_logs(project.id, project.project_uid, limit=250)
        activities = (
            ActivityLog.query.filter_by(user_id=g.current_user.id)
            .order_by(ActivityLog.created_at.desc())
            .limit(8)
            .all()
        )
        return render_template(
            "dashboard.html",
            active_page="overview",
            project=project,
            status_snapshot=status_snapshot,
            initial_logs=initial_logs,
            activities=activities,
        )

    @app.route("/manage")
    @login_required
    def manage_page():
        project = _get_active_project(g.current_user)
        status_snapshot = server_manager.get_status_snapshot(project, g.current_user)
        activities = (
            ActivityLog.query.filter_by(user_id=g.current_user.id, project_id=project.id)
            .order_by(ActivityLog.created_at.desc())
            .limit(15)
            .all()
        )
        return render_template(
            "manage.html",
            active_page="manage",
            project=project,
            status_snapshot=status_snapshot,
            activities=activities,
        )

    @app.route("/files")
    @login_required
    def files_page():
        project = _get_active_project(g.current_user)
        status_snapshot = server_manager.get_status_snapshot(project, g.current_user)
        return render_template(
            "files.html",
            active_page="files",
            project=project,
            status_snapshot=status_snapshot,
        )

    @app.route("/addons")
    @login_required
    def addons_page():
        project = _get_active_project(g.current_user)
        status_snapshot = server_manager.get_status_snapshot(project, g.current_user)
        root = get_project_root(project)
        req_exists = os.path.isfile(os.path.join(root, "requirements.txt"))
        pkg_exists = os.path.isfile(os.path.join(root, "package.json"))
        req_content = ""
        pkg_content = ""
        if req_exists:
            with open(os.path.join(root, "requirements.txt"), "r", encoding="utf-8", errors="replace") as fh:
                req_content = fh.read()
        if pkg_exists:
            with open(os.path.join(root, "package.json"), "r", encoding="utf-8", errors="replace") as fh:
                pkg_content = fh.read()

        return render_template(
            "addons.html",
            active_page="addons",
            project=project,
            status_snapshot=status_snapshot,
            req_exists=req_exists,
            pkg_exists=pkg_exists,
            req_content=req_content,
            pkg_content=pkg_content,
        )

    @app.route("/backups")
    @login_required
    def backups_page():
        project = _get_active_project(g.current_user)
        status_snapshot = server_manager.get_status_snapshot(project, g.current_user)
        backups = list_backups(project)
        return render_template(
            "backups.html",
            active_page="backups",
            project=project,
            status_snapshot=status_snapshot,
            backups=backups,
        )

    @app.route("/settings")
    @login_required
    def settings_page():
        project = _get_active_project(g.current_user)
        status_snapshot = server_manager.get_status_snapshot(project, g.current_user)
        gh_cred = ProviderCredential.query.filter_by(user_id=g.current_user.id, provider="github").first()
        rw_cred = ProviderCredential.query.filter_by(user_id=g.current_user.id, provider="railway").first()
        env_rows = EnvironmentVariable.query.filter_by(project_id=project.id).order_by(EnvironmentVariable.key.asc()).all()
        sessions = list_user_sessions(g.current_user)
        termux_devices = termux_manager.list_devices(g.current_user, project.id)
        base_url = app.config.get("APP_BASE_URL") or request.url_root.rstrip("/")
        return render_template(
            "settings.html",
            active_page="settings",
            project=project,
            status_snapshot=status_snapshot,
            github_configured=is_github_oauth_configured(),
            github_account=gh_cred.account_label if gh_cred else None,
            railway_account=rw_cred.account_label if rw_cred else None,
            env_vars=env_rows,
            sessions=sessions,
            termux_devices=termux_devices,
            server_base_url=base_url,
        )

    # ------------------------------------------------------------------
    # Auth & Account APIs
    # ------------------------------------------------------------------
    @app.route("/api/auth/login", methods=["POST"])
    @csrf_protected
    def api_login():
        data = request.get_json(silent=True) or {}
        ok, msg, _ = authenticate_user(data.get("username", ""), data.get("password", ""))
        if not ok:
            return jsonify({"ok": False, "error": msg}), 401
        return jsonify({"ok": True, "message": msg, "redirect": url_for("dashboard_page")})

    @app.route("/api/auth/register", methods=["POST"])
    @csrf_protected
    def api_register():
        data = request.get_json(silent=True) or {}
        ok, msg, _ = register_user(
            data.get("username", ""),
            data.get("password", ""),
            data.get("confirm_password", ""),
            auto_login=True,
        )
        if not ok:
            return jsonify({"ok": False, "error": msg}), 400
        return jsonify({"ok": True, "message": msg, "redirect": url_for("dashboard_page")})

    @app.route("/api/auth/logout", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_logout():
        logout_current_session()
        return jsonify({"ok": True, "redirect": url_for("login_page")})

    @app.route("/api/account/password", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_change_password():
        data = request.get_json(silent=True) or {}
        ok, msg = change_user_password(
            g.current_user,
            data.get("current_password", ""),
            data.get("new_password", ""),
            data.get("confirm_password", ""),
        )
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    @app.route("/api/account/sessions", methods=["GET"])
    @api_login_required
    def api_sessions():
        return jsonify({"ok": True, "sessions": list_user_sessions(g.current_user)})

    @app.route("/api/account/sessions/<int:session_id>/revoke", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_revoke_session(session_id: int):
        ok, msg = revoke_session(g.current_user, session_id)
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 404)

    @app.route("/api/account/delete", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_delete_account():
        data = request.get_json(silent=True) or {}
        ok, msg = delete_user_account(g.current_user, data.get("password", ""))
        if not ok:
            return jsonify({"ok": False, "error": msg}), 400
        return jsonify({"ok": True, "message": msg, "redirect": url_for("login_page")})

    # ------------------------------------------------------------------
    # Project & Server Control APIs
    # ------------------------------------------------------------------
    @app.route("/api/projects", methods=["GET"])
    @api_login_required
    def api_list_projects():
        projects = Project.query.filter_by(user_id=g.current_user.id).order_by(Project.id.asc()).all()
        return jsonify({
            "ok": True,
            "active_project_id": session.get("active_project_id"),
            "projects": [server_manager.get_status_snapshot(p) for p in projects],
        })

    @app.route("/api/projects", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_create_project():
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        ok, msg = validate_project_name(name)
        if not ok:
            return jsonify({"ok": False, "error": msg}), 400

        runtime_type = (data.get("runtime_type") or "python").lower()
        if runtime_type not in {"python", "nodejs"}:
            return jsonify({"ok": False, "error": "Runtime must be 'python' or 'nodejs'."}), 400

        runtime_provider = (data.get("runtime_provider") or "local").lower()
        if runtime_provider not in {"local", "railway", "termux"}:
            return jsonify({"ok": False, "error": "Provider must be local, railway, or termux."}), 400

        default_main = "index.js" if runtime_type == "nodejs" else "main.py"
        raw_main = (data.get("main_file") or default_main).strip().replace("\\", "/").lstrip("/") or default_main
        base_main = os.path.basename(raw_main)
        if ".." in raw_main.split("/") or not is_allowed_upload_filename(base_main):
            return jsonify({"ok": False, "error": "Invalid main file name."}), 400

        proj = Project(
            user_id=g.current_user.id,
            name=name,
            server_name=(data.get("server_name") or f"{name.lower().replace(' ', '-')}-node")[:90],
            runtime_type=runtime_type,
            runtime_provider=runtime_provider,
            main_file=raw_main,
            status="STOPPED",
        )
        db.session.add(proj)
        db.session.commit()

        root = get_project_root(proj)
        starter_path = safe_join_project_path(root, raw_main)
        os.makedirs(os.path.dirname(starter_path), exist_ok=True)
        if not os.path.exists(starter_path):
            with open(starter_path, "w", encoding="utf-8") as fh:
                if runtime_type == "nodejs":
                    fh.write(
                        'console.log("[FIRE AZIM] Starter Node.js service initialized.");\n'
                        'setInterval(() => {\n'
                        '  console.log(`[${new Date().toISOString()}] Node heartbeat`);\n'
                        '}, 5000);\n'
                    )
                else:
                    fh.write(
                        'import time\n'
                        'from datetime import datetime, timezone\n\n'
                        'print("[FIRE AZIM] Starter Python service initialized.", flush=True)\n'
                        'while True:\n'
                        '    print(f"[{datetime.now(timezone.utc).isoformat()}] Python heartbeat", flush=True)\n'
                        '    time.sleep(5)\n'
                    )

        session["active_project_id"] = proj.id
        log_activity(g.current_user.id, "PROJECT_CREATED", f"Created project '{proj.name}'", proj.id)
        return jsonify({"ok": True, "message": f"Created project '{proj.name}'.", "project": server_manager.get_status_snapshot(proj)})

    @app.route("/api/projects/select", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_select_project():
        data = request.get_json(silent=True) or {}
        project_id = data.get("project_id")
        proj = Project.query.filter_by(id=project_id, user_id=g.current_user.id).first()
        if not proj:
            return jsonify({"ok": False, "error": "Project not found."}), 404
        session["active_project_id"] = proj.id
        return jsonify({"ok": True, "project": server_manager.get_status_snapshot(proj)})

    @app.route("/api/projects/settings", methods=["PATCH"])
    @api_login_required
    @csrf_protected
    def api_update_project_settings():
        data = request.get_json(silent=True) or {}
        project = _get_user_project_by_id(g.current_user, data.get("project_id"))

        if "name" in data:
            ok, msg = validate_project_name(data["name"])
            if not ok:
                return jsonify({"ok": False, "error": msg}), 400
            project.name = data["name"].strip()

        if "server_name" in data:
            ok, msg = validate_project_name(data["server_name"])
            if not ok:
                return jsonify({"ok": False, "error": msg}), 400
            project.server_name = data["server_name"].strip()

        if "runtime_type" in data:
            rt = (data["runtime_type"] or "").lower()
            if rt not in {"python", "nodejs"}:
                return jsonify({"ok": False, "error": "Invalid runtime type."}), 400
            project.runtime_type = rt

        if "runtime_provider" in data:
            rp = (data["runtime_provider"] or "").lower()
            if rp not in {"local", "railway", "termux"}:
                return jsonify({"ok": False, "error": "Invalid runtime provider."}), 400
            project.runtime_provider = rp

        if "main_file" in data:
            mf = (data["main_file"] or "").strip().replace("\\", "/").lstrip("/")
            try:
                safe_join_project_path(get_project_root(project), mf)
            except (ValueError, PermissionError) as exc:
                return jsonify({"ok": False, "error": str(exc)}), 400
            project.main_file = mf

        if "startup_command" in data:
            project.startup_command = (data["startup_command"] or "").strip()[:240]

        db.session.commit()
        log_activity(g.current_user.id, "PROJECT_UPDATED", f"Updated settings for '{project.name}'", project.id)
        return jsonify({"ok": True, "message": "Project settings saved.", "project": server_manager.get_status_snapshot(project)})

    @app.route("/api/projects/<int:project_id>", methods=["DELETE"])
    @api_login_required
    @csrf_protected
    def api_delete_project(project_id: int):
        project = Project.query.filter_by(id=project_id, user_id=g.current_user.id).first()
        if not project:
            return jsonify({"ok": False, "error": "Project not found."}), 404

        if project.status in {"RUNNING", "STARTING", "RESTARTING"}:
            server_manager.stop_server(project, g.current_user)

        proj_dir = os.path.join(app.config["PROJECTS_DIR"], project.project_uid)
        if os.path.isdir(proj_dir):
            shutil.rmtree(proj_dir, ignore_errors=True)
        backup_dir = os.path.join(app.config["BACKUPS_DIR"], project.project_uid)
        if os.path.isdir(backup_dir):
            shutil.rmtree(backup_dir, ignore_errors=True)
        for log_file in glob.glob(os.path.join(app.config["LOGS_DIR"], f"{project.project_uid}.log*")):
            try:
                os.remove(log_file)
            except OSError:
                pass

        deleted_name = project.name
        db.session.delete(project)
        db.session.commit()

        remaining = Project.query.filter_by(user_id=g.current_user.id).order_by(Project.id.asc()).first()
        if not remaining:
            remaining = create_default_project_for_user(g.current_user)
        session["active_project_id"] = remaining.id
        log_activity(g.current_user.id, "PROJECT_DELETED", f"Deleted project '{deleted_name}'")
        return jsonify({"ok": True, "message": f"Deleted project '{deleted_name}'.", "active_project_id": remaining.id})

    @app.route("/api/server/status", methods=["GET"])
    @api_login_required
    def api_server_status():
        project = _get_active_project(g.current_user)
        return jsonify({"ok": True, "status": server_manager.get_status_snapshot(project, g.current_user)})

    @app.route("/api/server/start", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_server_start():
        project = _get_active_project(g.current_user)
        ok, msg = server_manager.start_server(project, g.current_user)
        return jsonify({
            "ok": ok,
            "message": msg if ok else None,
            "error": None if ok else msg,
            "status": server_manager.get_status_snapshot(project),
        }), (200 if ok else 400)

    @app.route("/api/server/stop", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_server_stop():
        project = _get_active_project(g.current_user)
        ok, msg = server_manager.stop_server(project, g.current_user)
        return jsonify({
            "ok": ok,
            "message": msg if ok else None,
            "error": None if ok else msg,
            "status": server_manager.get_status_snapshot(project),
        }), (200 if ok else 400)

    @app.route("/api/server/restart", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_server_restart():
        project = _get_active_project(g.current_user)
        ok, msg = server_manager.restart_server(project, g.current_user)
        return jsonify({
            "ok": ok,
            "message": msg if ok else None,
            "error": None if ok else msg,
            "status": server_manager.get_status_snapshot(project),
        }), (200 if ok else 400)

    @app.route("/api/activity", methods=["GET"])
    @api_login_required
    def api_activity():
        rows = (
            ActivityLog.query.filter_by(user_id=g.current_user.id)
            .order_by(ActivityLog.created_at.desc())
            .limit(20)
            .all()
        )
        return jsonify({
            "ok": True,
            "activities": [
                {
                    "id": r.id,
                    "action": r.action,
                    "details": r.details or "",
                    "created_at": ensure_utc(r.created_at).isoformat(),
                }
                for r in rows
            ],
        })

    # ------------------------------------------------------------------
    # Environment Variables APIs
    # ------------------------------------------------------------------
    @app.route("/api/env", methods=["GET"])
    @api_login_required
    def api_list_env():
        project = _get_active_project(g.current_user)
        rows = EnvironmentVariable.query.filter_by(project_id=project.id).order_by(EnvironmentVariable.key.asc()).all()
        vault = get_vault()
        items = []
        for r in rows:
            preview = "••••••••"
            if not r.is_secret:
                try:
                    preview = vault.decrypt(r.encrypted_value)
                except ValueError:
                    preview = ""
            items.append({
                "id": r.id,
                "key": r.key,
                "is_secret": r.is_secret,
                "preview": preview,
            })
        return jsonify({"ok": True, "env_vars": items})

    @app.route("/api/env", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_save_env():
        project = _get_active_project(g.current_user)
        data = request.get_json(silent=True) or {}
        key = (data.get("key") or "").strip()
        value = data.get("value", "")
        is_secret = bool(data.get("is_secret", True))

        ok, msg = validate_env_key(key)
        if not ok:
            return jsonify({"ok": False, "error": msg}), 400

        encrypted = get_vault().encrypt(str(value))
        existing = EnvironmentVariable.query.filter_by(project_id=project.id, key=key).first()
        if existing:
            existing.encrypted_value = encrypted
            existing.is_secret = is_secret
        else:
            existing = EnvironmentVariable(
                project_id=project.id,
                key=key,
                encrypted_value=encrypted,
                is_secret=is_secret,
            )
            db.session.add(existing)
        db.session.commit()
        log_activity(g.current_user.id, "ENV_UPDATED", f"Updated env var '{key}'", project.id)
        return jsonify({"ok": True, "message": f"Saved environment variable '{key}'."})

    @app.route("/api/env/<int:env_id>", methods=["DELETE"])
    @api_login_required
    @csrf_protected
    def api_delete_env(env_id: int):
        project = _get_active_project(g.current_user)
        row = EnvironmentVariable.query.filter_by(id=env_id, project_id=project.id).first()
        if not row:
            return jsonify({"ok": False, "error": "Environment variable not found."}), 404
        key = row.key
        db.session.delete(row)
        db.session.commit()
        log_activity(g.current_user.id, "ENV_DELETED", f"Deleted env var '{key}'", project.id)
        return jsonify({"ok": True, "message": f"Deleted '{key}'."})

    # ------------------------------------------------------------------
    # Console APIs
    # ------------------------------------------------------------------
    @app.route("/api/console/logs", methods=["GET"])
    @api_login_required
    def api_console_logs():
        project = _get_active_project(g.current_user)
        logs = console_manager.get_logs(project.id, project.project_uid, limit=300)
        return jsonify({"ok": True, "project_id": project.id, "logs": logs})

    @app.route("/api/console/clear", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_console_clear():
        project = _get_active_project(g.current_user)
        console_manager.clear_logs(project.id, project.project_uid)
        return jsonify({"ok": True, "message": "Console cleared."})

    @app.route("/api/console/download", methods=["GET"])
    @api_login_required
    def api_console_download():
        project = _get_active_project(g.current_user)
        text_data = console_manager.export_logs_text(project.id, project.project_uid)
        filename = f"{project.name.replace(' ', '_')}_console.log"
        return Response(
            text_data,
            mimetype="text/plain",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ------------------------------------------------------------------
    # File Manager APIs
    # ------------------------------------------------------------------
    @app.route("/api/files/list", methods=["GET"])
    @api_login_required
    def api_files_list():
        project = _get_active_project(g.current_user)
        rel_path = request.args.get("path", "")
        ok, err, payload = list_directory(project, rel_path)
        return jsonify({"ok": ok, "error": None if ok else err, **payload}), (200 if ok else 400)

    @app.route("/api/files/read", methods=["GET"])
    @api_login_required
    def api_files_read():
        project = _get_active_project(g.current_user)
        rel_path = request.args.get("path", "")
        ok, err, payload = read_file_content(project, rel_path)
        return jsonify({"ok": ok, "error": None if ok else err, **payload}), (200 if ok else 400)

    @app.route("/api/files/save", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_files_save():
        project = _get_active_project(g.current_user)
        data = request.get_json(silent=True) or {}
        ok, msg = save_file_content(project, data.get("path", ""), data.get("content", ""))
        if ok:
            log_activity(g.current_user.id, "FILE_SAVED", f"Saved '{data.get('path', '')}'", project.id)
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    @app.route("/api/files/create", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_files_create():
        project = _get_active_project(g.current_user)
        data = request.get_json(silent=True) or {}
        ok, msg = create_file(project, data.get("parent_path", ""), data.get("filename", ""), data.get("content", ""))
        if ok:
            log_activity(g.current_user.id, "FILE_CREATED", f"Created '{data.get('filename', '')}'", project.id)
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    @app.route("/api/files/folder", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_files_folder():
        project = _get_active_project(g.current_user)
        data = request.get_json(silent=True) or {}
        ok, msg = create_folder(project, data.get("parent_path", ""), data.get("folder_name", ""))
        if ok:
            log_activity(g.current_user.id, "FOLDER_CREATED", f"Created folder '{data.get('folder_name', '')}'", project.id)
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    @app.route("/api/files/rename", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_files_rename():
        project = _get_active_project(g.current_user)
        data = request.get_json(silent=True) or {}
        ok, msg = rename_entry(project, data.get("path", ""), data.get("new_name", ""))
        if ok:
            log_activity(g.current_user.id, "FILE_RENAMED", f"Renamed '{data.get('path', '')}' -> '{data.get('new_name', '')}'", project.id)
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    @app.route("/api/files/delete", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_files_delete():
        project = _get_active_project(g.current_user)
        data = request.get_json(silent=True) or {}
        ok, msg = delete_entry(project, data.get("path", ""))
        if ok:
            log_activity(g.current_user.id, "FILE_DELETED", f"Deleted '{data.get('path', '')}'", project.id)
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    @app.route("/api/files/upload", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_files_upload():
        project = _get_active_project(g.current_user)
        parent_path = request.form.get("parent_path", "")
        files = request.files.getlist("files") or ([request.files["file"]] if "file" in request.files else [])
        if not files:
            return jsonify({"ok": False, "error": "No file uploaded."}), 400

        uploaded = []
        for f in files:
            ok, msg = save_uploaded_file(project, parent_path, f)
            if not ok:
                return jsonify({"ok": False, "error": msg}), 400
            uploaded.append(f.filename)
        log_activity(g.current_user.id, "FILE_UPLOADED", f"Uploaded {', '.join(uploaded)}", project.id)
        return jsonify({"ok": True, "message": f"Uploaded {len(uploaded)} file(s)."})

    @app.route("/api/files/download", methods=["GET"])
    @api_login_required
    def api_files_download():
        project = _get_active_project(g.current_user)
        rel_path = request.args.get("path", "")
        ok, err, abs_path = resolve_download_path(project, rel_path)
        if not ok:
            return jsonify({"ok": False, "error": err}), 404
        return send_file(abs_path, as_attachment=True, download_name=os.path.basename(abs_path))

    @app.route("/api/files/main", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_files_set_main():
        project = _get_active_project(g.current_user)
        data = request.get_json(silent=True) or {}
        ok, msg = set_main_file(project, data.get("path", ""))
        if ok:
            log_activity(g.current_user.id, "MAIN_FILE_SET", f"Set main file '{data.get('path', '')}'", project.id)
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg, "main_file": project.main_file}), (200 if ok else 400)

    # ------------------------------------------------------------------
    # Addons & Backups APIs
    # ------------------------------------------------------------------
    @app.route("/api/addons/install", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_addons_install():
        project = _get_active_project(g.current_user)
        data = request.get_json(silent=True) or {}
        ok, msg, output = server_manager.install_addons(
            project,
            g.current_user,
            runtime_choice=data.get("runtime", project.runtime_type),
            packages_raw=data.get("packages", ""),
            from_manifest=bool(data.get("from_manifest", False)),
        )
        return jsonify({
            "ok": ok,
            "message": msg if ok else None,
            "error": None if ok else msg,
            "output": output,
        }), (200 if ok else 400)

    @app.route("/api/backups", methods=["GET"])
    @api_login_required
    def api_list_backups():
        project = _get_active_project(g.current_user)
        return jsonify({"ok": True, "backups": list_backups(project)})

    @app.route("/api/backups/create", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_create_backup():
        project = _get_active_project(g.current_user)
        data = request.get_json(silent=True) or {}
        ok, msg, record = create_backup(project, g.current_user, note=data.get("note", ""))
        return jsonify({"ok": ok, "message": msg, "backup": record}), 200

    @app.route("/api/backups/<int:backup_id>/restore", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_restore_backup(backup_id: int):
        project = _get_active_project(g.current_user)
        ok, msg = restore_backup(project, g.current_user, backup_id)
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    @app.route("/api/backups/<int:backup_id>/download", methods=["GET"])
    @api_login_required
    def api_download_backup(backup_id: int):
        project = _get_active_project(g.current_user)
        ok, err, path, fname = resolve_backup_download(project, backup_id)
        if not ok:
            return jsonify({"ok": False, "error": err}), 404
        return send_file(path, as_attachment=True, download_name=fname)

    @app.route("/api/backups/<int:backup_id>", methods=["DELETE"])
    @api_login_required
    @csrf_protected
    def api_delete_backup(backup_id: int):
        project = _get_active_project(g.current_user)
        ok, msg = delete_backup(project, g.current_user, backup_id)
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    # ------------------------------------------------------------------
    # GitHub OAuth & Repository APIs
    # ------------------------------------------------------------------
    @app.route("/api/github/connect", methods=["GET"])
    @login_required
    def api_github_connect():
        if not is_github_oauth_configured():
            return redirect(url_for("settings_page", tab="github", gh_error="GitHub OAuth credentials are not configured on the server."))
        state = secrets.token_urlsafe(24)
        session["github_oauth_state"] = state
        redirect_uri = app.config.get("GITHUB_OAUTH_REDIRECT_URI") or url_for("api_github_callback", _external=True)
        return redirect(get_oauth_authorize_url(state, redirect_uri))

    @app.route("/api/github/callback", methods=["GET"])
    @login_required
    def api_github_callback():
        expected_state = session.pop("github_oauth_state", None)
        submitted_state = request.args.get("state", "")
        code = request.args.get("code", "")
        if not expected_state or not hmac.compare_digest(expected_state, submitted_state):
            return redirect(url_for("settings_page", tab="github", gh_error="Invalid OAuth state. Please try connecting again."))
        if not code:
            return redirect(url_for("settings_page", tab="github", gh_error="GitHub authorization was cancelled."))
        ok, msg, _ = exchange_code_for_token(g.current_user, code)
        if not ok:
            return redirect(url_for("settings_page", tab="github", gh_error=msg))
        return redirect(url_for("settings_page", tab="github", gh_success=msg))

    @app.route("/api/github/disconnect", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_github_disconnect():
        ok, msg = disconnect_github(g.current_user)
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    @app.route("/api/github/repos", methods=["GET"])
    @api_login_required
    def api_github_repos():
        ok, err, repos = list_repositories(g.current_user)
        return jsonify({"ok": ok, "error": None if ok else err, "repos": repos}), (200 if ok else 400)

    @app.route("/api/github/branches", methods=["GET"])
    @api_login_required
    def api_github_branches():
        repo = request.args.get("repo", "")
        ok, err, branches = list_branches(g.current_user, repo)
        return jsonify({"ok": ok, "error": None if ok else err, "branches": branches}), (200 if ok else 400)

    @app.route("/api/github/import", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_github_import():
        project = _get_active_project(g.current_user)
        data = request.get_json(silent=True) or {}
        ok, msg = import_repository(project, g.current_user, data.get("repo", ""), data.get("branch", "main"))
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    # ------------------------------------------------------------------
    # Railway Integration APIs
    # ------------------------------------------------------------------
    @app.route("/api/railway/connect", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_railway_connect():
        data = request.get_json(silent=True) or {}
        ok, msg, info = connect_railway(g.current_user, data.get("api_token", ""))
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg, **info}), (200 if ok else 400)

    @app.route("/api/railway/disconnect", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_railway_disconnect():
        ok, msg = disconnect_railway(g.current_user)
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    @app.route("/api/railway/projects", methods=["GET"])
    @api_login_required
    def api_railway_projects():
        ok, err, projects = list_railway_projects(g.current_user)
        return jsonify({"ok": ok, "error": None if ok else err, "projects": projects}), (200 if ok else 400)

    @app.route("/api/railway/select", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_railway_select():
        project = _get_active_project(g.current_user)
        data = request.get_json(silent=True) or {}
        ok, msg = link_project_to_railway(
            project,
            g.current_user,
            data.get("railway_project_id", ""),
            data.get("railway_project_name", ""),
            data.get("railway_service_id", ""),
            data.get("railway_service_name", ""),
            data.get("railway_environment_id", ""),
        )
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    @app.route("/api/railway/deploy", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_railway_deploy():
        project = _get_active_project(g.current_user)
        ok, msg = deploy_or_start_service(project, g.current_user)
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    @app.route("/api/railway/logs", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_railway_logs():
        project = _get_active_project(g.current_user)
        ok, err, logs = fetch_railway_logs(project, g.current_user, limit=100)
        return jsonify({"ok": ok, "error": None if ok else err, "count": len(logs)}), (200 if ok else 400)

    # ------------------------------------------------------------------
    # Termux Connection APIs (Dashboard + Companion Agent)
    # ------------------------------------------------------------------
    @app.route("/api/termux/pair-token", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_termux_pair_token():
        project = _get_active_project(g.current_user)
        data = request.get_json(silent=True) or {}
        ok, msg, payload = termux_manager.generate_pairing_token(
            g.current_user,
            project,
            device_name=data.get("device_name", "Android Termux Node"),
        )
        return jsonify({"ok": ok, "message": msg, **payload})

    @app.route("/api/termux/devices", methods=["GET"])
    @api_login_required
    def api_termux_devices():
        project = _get_active_project(g.current_user)
        return jsonify({"ok": True, "devices": termux_manager.list_devices(g.current_user, project.id)})

    @app.route("/api/termux/devices/<int:device_id>/disconnect", methods=["POST"])
    @api_login_required
    @csrf_protected
    def api_termux_disconnect(device_id: int):
        ok, msg = termux_manager.disconnect_device(g.current_user, device_id)
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg}), (200 if ok else 400)

    @app.route("/api/termux/agent-script", methods=["GET"])
    @login_required
    def api_termux_agent_download():
        agent_path = os.path.join(app.config["RUNTIME_DIR"], "termux_agent.py")
        if not os.path.isfile(agent_path):
            return jsonify({"ok": False, "error": "termux_agent.py not found."}), 404
        return send_file(agent_path, as_attachment=True, download_name="termux_agent.py")

    @app.route("/api/termux/pair", methods=["POST"])
    def api_termux_agent_pair():
        data = request.get_json(silent=True) or {}
        ok, msg, payload = termux_manager.complete_pairing(
            data.get("pairing_token", ""),
            data.get("device_name", ""),
            data.get("platform_info", ""),
        )
        return jsonify({"ok": ok, "message": msg if ok else None, "error": None if ok else msg, **payload}), (200 if ok else 400)

    def _authenticate_termux_request():
        auth_header = request.headers.get("Authorization", "")
        bearer = auth_header[7:].strip() if auth_header.startswith("Bearer ") else ""
        device_uid = request.headers.get("X-Device-UID", "").strip()
        return termux_manager.authenticate_agent(device_uid, bearer)

    @app.route("/api/termux/heartbeat", methods=["POST"])
    def api_termux_agent_heartbeat():
        device = _authenticate_termux_request()
        if not device:
            return jsonify({"ok": False, "error": "Invalid or revoked agent credentials."}), 401
        data = request.get_json(silent=True) or {}
        res = termux_manager.record_heartbeat(
            device,
            runtime_status=data.get("status", "CONNECTED"),
            platform_info=data.get("platform_info", ""),
        )
        return jsonify({"ok": True, **res})

    @app.route("/api/termux/logs", methods=["POST"])
    def api_termux_agent_logs():
        device = _authenticate_termux_request()
        if not device:
            return jsonify({"ok": False, "error": "Invalid or revoked agent credentials."}), 401
        project = db.session.get(Project, device.project_id)
        if not project:
            return jsonify({"ok": False, "error": "Linked project not found."}), 404
        data = request.get_json(silent=True) or {}
        for line in data.get("lines", [])[:100]:
            console_manager.emit_log(project.id, project.project_uid, str(line), source="termux")
        return jsonify({"ok": True})

    # ------------------------------------------------------------------
    # Error Handlers
    # ------------------------------------------------------------------
    def _render_error(code: int, title: str, message: str):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": message}), code
        return render_template("error.html", code=code, title=title, message=message), code

    @app.errorhandler(403)
    def err_403(e):
        return _render_error(403, "Access Denied", "You do not have permission to access this resource.")

    @app.errorhandler(404)
    def err_404(e):
        return _render_error(404, "Page Not Found", "The requested page or endpoint does not exist.")

    @app.errorhandler(413)
    def err_413(e):
        return _render_error(413, "Upload Too Large", f"Uploaded file exceeds the {app.config['MAX_UPLOAD_MB']} MB limit.")

    @app.errorhandler(500)
    def err_500(e):
        return _render_error(500, "Server Error", "An unexpected internal error occurred. Please check server logs.")

    # ------------------------------------------------------------------
    # SocketIO Events
    # ------------------------------------------------------------------
    @socketio.on("connect")
    def on_socket_connect():
        user, _ = _load_authenticated_user()
        if not user:
            return False
        return True

    @socketio.on("join_project")
    def on_join_project(data):
        user, _ = _load_authenticated_user()
        if not user:
            return
        project_id = (data or {}).get("project_id")
        project = Project.query.filter_by(id=project_id, user_id=user.id).first()
        if project:
            join_room(f"project_{project.id}")

    return app


app = create_app()


if __name__ == "__main__":
    socketio.run(
        app,
        host="0.0.0.0",
        port=app.config["PORT"],
        debug=os.environ.get("FLASK_DEBUG", "0") == "1",
        allow_unsafe_werkzeug=True,
    )