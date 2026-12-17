import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

import psutil
from flask import current_app

from backend.auth import log_activity
from backend.console_manager import console_manager
from backend.file_manager import get_project_root
from backend.models import EnvironmentVariable, Project, TermuxDevice, db, ensure_utc, utcnow
from backend.security import get_vault, safe_join_project_path


SAFE_PACKAGE_RE = re.compile(r"^[A-Za-z0-9._\-\[\]<>=!~,@/:+]+$")


def _format_uptime(seconds: int | None) -> str:
    if not seconds or seconds < 0:
        return "0s"
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


class ServerManager:
    """
    Coordinates real runtime lifecycle (Start / Stop / Restart / Status / Addons)
    across Local Isolated Subprocess, Railway Cloud Service, and Termux Remote Agent.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._processes: dict[int, subprocess.Popen] = {}
        self._stopping_ids: set[int] = set()
        self._socketio = None
        self._app = None

    def init_app(self, app, socketio) -> None:
        self._app = app
        self._socketio = socketio

    def _emit_status_update(self, project: Project) -> None:
        if self._socketio is None:
            return
        snapshot = self.get_status_snapshot(project)
        self._socketio.emit(
            "server_status",
            {"project_id": project.id, "status": snapshot},
            room=f"project_{project.id}",
            namespace="/",
        )

    def reconcile_stale_projects(self) -> None:
        """Never show fake RUNNING status after an unexpected server restart."""
        projects = Project.query.filter(
            Project.runtime_provider == "local",
            Project.status.in_(["RUNNING", "STARTING", "RESTARTING"]),
        ).all()
        changed = False
        for proj in projects:
            alive = False
            if proj.pid:
                try:
                    p = psutil.Process(proj.pid)
                    alive = p.is_running() and p.status() != psutil.STATUS_ZOMBIE
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    alive = False
            if not alive:
                proj.status = "STOPPED"
                proj.pid = None
                proj.started_at = None
                changed = True
                console_manager.emit_log(
                    proj.id,
                    proj.project_uid,
                    "Previous local process is no longer active after platform restart. Status reconciled to STOPPED.",
                    level="WARNING",
                    source="system",
                )
        if changed:
            db.session.commit()

    def _build_project_env(self, project: Project) -> dict[str, str]:
        env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": get_project_root(project),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "NODE_ENV": "production",
        }
        vault = get_vault()
        rows = EnvironmentVariable.query.filter_by(project_id=project.id).all()
        for row in rows:
            try:
                env[row.key] = vault.decrypt(row.encrypted_value)
            except ValueError:
                env[row.key] = ""
        return env

    def _is_local_process_alive(self, project: Project) -> tuple[bool, psutil.Process | None]:
        proc = self._processes.get(project.id)
        if proc is not None and proc.poll() is None:
            try:
                return True, psutil.Process(proc.pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                return False, None
        if project.pid:
            try:
                ps = psutil.Process(project.pid)
                if ps.is_running() and ps.status() != psutil.STATUS_ZOMBIE:
                    return True, ps
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
        return False, None

    def get_status_snapshot(self, project: Project, user=None) -> dict:
        provider = project.runtime_provider or "local"
        cpu_percent = None
        memory_mb = None
        health = "STOPPED"

        if provider == "local":
            if project.status in {"RUNNING", "STARTING", "RESTARTING"}:
                alive, ps = self._is_local_process_alive(project)
                if alive and ps is not None:
                    try:
                        cpu_percent = round(ps.cpu_percent(interval=0.0), 1)
                        memory_mb = round(ps.memory_info().rss / (1024 * 1024), 2)
                        health = "HEALTHY"
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        health = "DEGRADED"
                elif project.status == "RUNNING":
                    project.status = "STOPPED"
                    project.pid = None
                    project.started_at = None
                    db.session.commit()
                    health = "STOPPED"
                else:
                    health = "TRANSITIONING"
            elif project.status == "ERROR":
                health = "UNHEALTHY"

        elif provider == "railway":
            if user is not None and project.railway_service_id:
                from backend.railway_manager import sync_project_railway_status
                sync_project_railway_status(project, user)
            health = (
                "HEALTHY"
                if project.status == "RUNNING"
                else "UNHEALTHY"
                if project.status == "ERROR"
                else "TRANSITIONING"
                if project.status in {"STARTING", "RESTARTING", "DEPLOYING"}
                else "STOPPED"
            )

        elif provider == "termux":
            device = TermuxDevice.query.filter_by(project_id=project.id).order_by(TermuxDevice.id.desc()).first()
            if device and device.last_heartbeat:
                age = (utcnow() - ensure_utc(device.last_heartbeat)).total_seconds()
                if age > 60 and device.status in {"CONNECTED", "RUNNING"}:
                    device.status = "DISCONNECTED"
                    if project.status == "RUNNING":
                        project.status = "STOPPED"
                        project.started_at = None
                    db.session.commit()
            health = (
                "HEALTHY"
                if project.status == "RUNNING"
                else "UNHEALTHY"
                if project.status == "ERROR"
                else "STOPPED"
            )

        started_at = ensure_utc(project.started_at)
        uptime_seconds = None
        if project.status == "RUNNING" and started_at is not None:
            uptime_seconds = max(0, int((utcnow() - started_at).total_seconds()))

        return {
            "project_id": project.id,
            "project_uid": project.project_uid,
            "project_name": project.name,
            "server_name": project.server_name,
            "runtime_type": project.runtime_type,
            "runtime_provider": provider,
            "main_file": project.main_file,
            "startup_command": project.startup_command or "",
            "status": project.status,
            "pid": project.pid,
            "started_at": started_at.isoformat() if started_at else None,
            "uptime_seconds": uptime_seconds,
            "uptime_human": _format_uptime(uptime_seconds) if uptime_seconds is not None else "--",
            "cpu_percent": cpu_percent,
            "memory_mb": memory_mb,
            "health": health,
            "last_error": project.last_error or "",
        }

    def _stream_process_output(self, app, project_id: int, project_uid: str, proc: subprocess.Popen) -> None:
        with app.app_context():
            try:
                if proc.stdout is not None:
                    for raw_line in iter(proc.stdout.readline, ""):
                        if not raw_line:
                            break
                        console_manager.emit_log(project_id, project_uid, raw_line, source="runtime")
            except Exception as exc:
                console_manager.emit_log(
                    project_id,
                    project_uid,
                    f"Console stream reader error: {exc}",
                    level="ERROR",
                    source="system",
                )
            finally:
                exit_code = proc.wait()
                with self._lock:
                    intentional = project_id in self._stopping_ids
                    self._stopping_ids.discard(project_id)
                    if self._processes.get(project_id) is proc:
                        self._processes.pop(project_id, None)

                proj = db.session.get(Project, project_id)
                if proj is not None:
                    if intentional:
                        proj.status = "STOPPED"
                        proj.pid = None
                        proj.started_at = None
                        console_manager.emit_log(
                            project_id,
                            project_uid,
                            f"Process stopped gracefully (exit code {exit_code}).",
                            level="INFO",
                            source="system",
                        )
                    elif exit_code == 0:
                        proj.status = "STOPPED"
                        proj.pid = None
                        proj.started_at = None
                        console_manager.emit_log(
                            project_id,
                            project_uid,
                            "Process exited cleanly with status 0.",
                            level="INFO",
                            source="system",
                        )
                    else:
                        proj.status = "ERROR"
                        proj.pid = None
                        proj.started_at = None
                        proj.last_error = f"Process terminated unexpectedly with exit code {exit_code}."
                        console_manager.emit_log(
                            project_id,
                            project_uid,
                            proj.last_error,
                            level="ERROR",
                            source="system",
                        )
                    db.session.commit()
                    self._emit_status_update(proj)

    def start_server(self, project: Project, user) -> tuple[bool, str]:
        if project.status in {"STARTING", "RESTARTING", "DEPLOYING"}:
            return False, f"Server is currently {project.status}. Please wait for the operation to finish."
        if project.status == "RUNNING":
            return False, "Server is already running."

        provider = project.runtime_provider or "local"
        if provider == "railway":
            from backend.railway_manager import deploy_or_start_service
            ok, msg = deploy_or_start_service(project, user)
            self._emit_status_update(project)
            return ok, msg

        if provider == "termux":
            from backend.termux_manager import send_project_command
            ok, msg = send_project_command(project, user, "start")
            self._emit_status_update(project)
            return ok, msg

        return self._start_local_process(project, user)

    def _start_local_process(self, project: Project, user) -> tuple[bool, str]:
        root = get_project_root(project)
        if not project.main_file:
            project.status = "ERROR"
            project.last_error = "No Main File is selected. Select a main file in File Manager or Settings."
            db.session.commit()
            console_manager.emit_log(project.id, project.project_uid, project.last_error, level="ERROR", source="system")
            return False, project.last_error

        try:
            main_path = safe_join_project_path(root, project.main_file)
        except (ValueError, PermissionError) as exc:
            project.status = "ERROR"
            project.last_error = str(exc)
            db.session.commit()
            return False, str(exc)

        if not os.path.isfile(main_path):
            project.status = "ERROR"
            project.last_error = f"Main file '{project.main_file}' does not exist in project workspace."
            db.session.commit()
            console_manager.emit_log(project.id, project.project_uid, project.last_error, level="ERROR", source="system")
            self._emit_status_update(project)
            return False, project.last_error

        runner_script = os.path.join(current_app.config["RUNTIME_DIR"], "runner.py")
        if not os.path.isfile(runner_script):
            return False, "Runtime supervisor script (runtime/runner.py) is missing."

        project.status = "STARTING"
        project.last_error = None
        db.session.commit()
        self._emit_status_update(project)

        console_manager.emit_log(
            project.id,
            project.project_uid,
            f"Starting {project.runtime_type} runtime for '{project.main_file}'...",
            level="INFO",
            source="system",
        )

        cmd = [
            sys.executable,
            runner_script,
            "--runtime", project.runtime_type,
            "--workdir", root,
            "--main-file", project.main_file,
            "--max-mem-mb", str(current_app.config["RUNTIME_MAX_MEMORY_MB"]),
            "--max-cpu-sec", str(current_app.config["RUNTIME_MAX_CPU_SECONDS"]),
        ]
        if project.startup_command:
            cmd.extend(["--command", project.startup_command])

        env = self._build_project_env(project)
        popen_kwargs = {
            "cwd": root,
            "env": env,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "stdin": subprocess.DEVNULL,
            "text": True,
            "bufsize": 1,
        }
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True

        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except OSError as exc:
            project.status = "ERROR"
            project.last_error = f"Failed to spawn runtime process: {exc}"
            db.session.commit()
            console_manager.emit_log(project.id, project.project_uid, project.last_error, level="ERROR", source="system")
            self._emit_status_update(project)
            return False, project.last_error

        with self._lock:
            self._stopping_ids.discard(project.id)
            self._processes[project.id] = proc

        project.status = "RUNNING"
        project.pid = proc.pid
        project.started_at = utcnow()
        project.last_error = None
        db.session.commit()

        console_manager.emit_log(
            project.id,
            project.project_uid,
            f"Server started successfully (PID {proc.pid}).",
            level="SUCCESS",
            source="system",
        )
        log_activity(user.id, "SERVER_STARTED", f"Started '{project.name}' (local PID {proc.pid})", project.id)
        self._emit_status_update(project)

        if self._socketio is not None and self._app is not None:
            self._socketio.start_background_task(
                self._stream_process_output, self._app, project.id, project.project_uid, proc
            )
        else:
            t = threading.Thread(
                target=self._stream_process_output,
                args=(current_app._get_current_object(), project.id, project.project_uid, proc),
                daemon=True,
            )
            t.start()

        return True, "Server started successfully."

    def stop_server(self, project: Project, user) -> tuple[bool, str]:
        if project.status in {"STARTING", "RESTARTING"}:
            return False, f"Cannot stop while server is {project.status}."

        provider = project.runtime_provider or "local"
        if provider == "railway":
            from backend.railway_manager import stop_railway_service
            ok, msg = stop_railway_service(project, user)
            self._emit_status_update(project)
            return ok, msg

        if provider == "termux":
            from backend.termux_manager import send_project_command
            ok, msg = send_project_command(project, user, "stop")
            self._emit_status_update(project)
            return ok, msg

        return self._stop_local_process(project, user)

    def _stop_local_process(self, project: Project, user) -> tuple[bool, str]:
        with self._lock:
            proc = self._processes.get(project.id)
            pid = proc.pid if proc is not None else project.pid
            if not pid and project.status == "STOPPED":
                return False, "Server is already stopped."
            self._stopping_ids.add(project.id)

        console_manager.emit_log(
            project.id,
            project.project_uid,
            "Shutdown requested by user...",
            level="WARNING",
            source="system",
        )

        if pid:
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

            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if proc is not None and proc.poll() is not None:
                    break
                if not psutil.pid_exists(pid):
                    break
                time.sleep(0.15)

            if psutil.pid_exists(pid):
                try:
                    if os.name == "nt":
                        os.kill(pid, signal.SIGKILL)
                    else:
                        os.killpg(os.getpgid(pid), signal.SIGKILL)
                except (OSError, ProcessLookupError):
                    pass

        project.status = "STOPPED"
        project.pid = None
        project.started_at = None
        db.session.commit()

        log_activity(user.id, "SERVER_STOPPED", f"Stopped '{project.name}'", project.id)
        self._emit_status_update(project)
        return True, "Server stopped."

    def restart_server(self, project: Project, user) -> tuple[bool, str]:
        if project.status in {"STARTING", "RESTARTING", "DEPLOYING"}:
            return False, f"Cannot restart while server is {project.status}."

        provider = project.runtime_provider or "local"
        if provider == "railway":
            from backend.railway_manager import restart_railway_service
            ok, msg = restart_railway_service(project, user)
            self._emit_status_update(project)
            return ok, msg

        if provider == "termux":
            from backend.termux_manager import send_project_command
            ok, msg = send_project_command(project, user, "restart")
            self._emit_status_update(project)
            return ok, msg

        project.status = "RESTARTING"
        db.session.commit()
        self._emit_status_update(project)
        console_manager.emit_log(
            project.id,
            project.project_uid,
            "Restarting runtime process...",
            level="WARNING",
            source="system",
        )

        if project.pid or project.id in self._processes:
            self._stop_local_process(project, user)
            time.sleep(0.4)

        ok, msg = self._start_local_process(project, user)
        if ok:
            log_activity(user.id, "SERVER_RESTARTED", f"Restarted '{project.name}'", project.id)
        return ok, msg

    def install_addons(
        self,
        project: Project,
        user,
        runtime_choice: str,
        packages_raw: str = "",
        from_manifest: bool = False,
    ) -> tuple[bool, str, str]:
        root = get_project_root(project)
        runtime_choice = (runtime_choice or project.runtime_type or "python").lower()

        if runtime_choice == "python":
            if from_manifest:
                req_path = os.path.join(root, "requirements.txt")
                if not os.path.isfile(req_path):
                    return False, "requirements.txt does not exist in project root.", ""
                cmd = [sys.executable, "-m", "pip", "install", "--no-input", "-r", req_path]
                desc = "requirements.txt"
            else:
                tokens = shlex.split(packages_raw or "")
                if not tokens:
                    return False, "Enter at least one Python package name.", ""
                for pkg in tokens:
                    if pkg.startswith("-") or not SAFE_PACKAGE_RE.match(pkg):
                        return False, f"Invalid or unsafe package specification: '{pkg}'.", ""
                cmd = [sys.executable, "-m", "pip", "install", "--no-input", *tokens]
                desc = " ".join(tokens)

        elif runtime_choice == "nodejs":
            if from_manifest:
                pkg_path = os.path.join(root, "package.json")
                if not os.path.isfile(pkg_path):
                    return False, "package.json does not exist in project root.", ""
                cmd = ["npm", "install", "--no-audit", "--no-fund"]
                desc = "package.json"
            else:
                tokens = shlex.split(packages_raw or "")
                if not tokens:
                    return False, "Enter at least one npm package name.", ""
                for pkg in tokens:
                    if pkg.startswith("-") or not SAFE_PACKAGE_RE.match(pkg):
                        return False, f"Invalid or unsafe package specification: '{pkg}'.", ""
                cmd = ["npm", "install", "--no-audit", "--no-fund", *tokens]
                desc = " ".join(tokens)
        else:
            return False, "Unsupported runtime for addon installation.", ""

        console_manager.emit_log(
            project.id,
            project.project_uid,
            f"Installing {runtime_choice} dependencies ({desc})...",
            level="INFO",
            source="addons",
        )

        try:
            result = subprocess.run(
                cmd,
                cwd=root,
                capture_output=True,
                text=True,
                timeout=300,
                shell=False,
            )
        except FileNotFoundError as exc:
            err = f"Package manager executable not found: {exc}"
            console_manager.emit_log(project.id, project.project_uid, err, level="ERROR", source="addons")
            return False, err, err
        except subprocess.TimeoutExpired:
            err = "Dependency installation timed out after 300 seconds."
            console_manager.emit_log(project.id, project.project_uid, err, level="ERROR", source="addons")
            return False, err, err

        combined = ((result.stdout or "") + "\n" + (result.stderr or "")).strip()
        for line in combined.splitlines():
            if line.strip():
                console_manager.emit_log(project.id, project.project_uid, line, source="addons")

        if result.returncode != 0:
            return False, f"Installation failed (exit code {result.returncode}).", combined

        log_activity(user.id, "ADDONS_INSTALLED", f"Installed {runtime_choice} packages: {desc}", project.id)
        return True, "Dependencies installed successfully.", combined


server_manager = ServerManager()