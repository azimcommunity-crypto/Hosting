import hmac
import secrets
import threading
from collections import defaultdict, deque
from datetime import timedelta

from flask import current_app

from backend.auth import log_activity
from backend.console_manager import console_manager
from backend.models import Project, TermuxDevice, db, ensure_utc, utcnow
from backend.security import hash_token


class TermuxManager:
    """
    Coordinates paired Android Termux companion agents:
    - Generates one-time pairing tokens (15-minute expiry, hashed in DB)
    - Exchanges pairing token for long-lived device bearer token (hashed in DB)
    - Queues and pushes Start/Stop/Restart commands over SocketIO + HTTPS polling
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._command_queues: dict[str, deque[dict]] = defaultdict(deque)
        self._socketio = None

    def init_app(self, socketio) -> None:
        self._socketio = socketio

    def generate_pairing_token(self, user, project: Project, device_name: str = "Android Termux Node") -> tuple[bool, str, dict]:
        clean_name = (device_name or "Android Termux Node").strip()[:80] or "Android Termux Node"
        raw_pairing = secrets.token_urlsafe(18)

        device = TermuxDevice(
            user_id=user.id,
            project_id=project.id,
            device_name=clean_name,
            pairing_code_hash=hash_token(raw_pairing),
            pairing_expires_at=utcnow() + timedelta(minutes=15),
            status="PENDING",
        )
        db.session.add(device)
        db.session.commit()

        log_activity(user.id, "TERMUX_PAIR_TOKEN", f"Generated pairing token for '{clean_name}'", project.id)
        return True, "One-time pairing token generated (valid for 15 minutes).", {
            "device_uid": device.device_uid,
            "device_name": device.device_name,
            "pairing_token": raw_pairing,
            "expires_at": device.pairing_expires_at.isoformat(),
        }

    def complete_pairing(self, pairing_token: str, device_name: str = "", platform_info: str = "") -> tuple[bool, str, dict]:
        token = (pairing_token or "").strip()
        if not token:
            return False, "Pairing token is required.", {}

        hashed = hash_token(token)
        device = TermuxDevice.query.filter_by(pairing_code_hash=hashed).first()
        if not device:
            return False, "Invalid or already-used pairing token.", {}

        expires_at = ensure_utc(device.pairing_expires_at)
        if expires_at is None or expires_at < utcnow():
            return False, "Pairing token has expired. Generate a new one in FIRE AZIM Settings.", {}

        raw_agent_token = secrets.token_urlsafe(36)
        device.pairing_code_hash = None
        device.pairing_expires_at = None
        device.agent_token_hash = hash_token(raw_agent_token)
        if device_name.strip():
            device.device_name = device_name.strip()[:80]
        if platform_info:
            device.platform_info = platform_info[:250]
        device.status = "CONNECTED"
        device.last_heartbeat = utcnow()
        db.session.commit()

        project = db.session.get(Project, device.project_id)
        if project:
            console_manager.emit_log(
                project.id,
                project.project_uid,
                f"Termux device '{device.device_name}' paired and connected.",
                level="SUCCESS",
                source="termux",
            )

        return True, "Device paired successfully.", {
            "device_uid": device.device_uid,
            "device_name": device.device_name,
            "agent_token": raw_agent_token,
            "project_id": device.project_id,
            "project_uid": project.project_uid if project else "",
            "main_file": project.main_file if project else "main.py",
            "runtime_type": project.runtime_type if project else "python",
        }

    def authenticate_agent(self, device_uid: str, bearer_token: str) -> TermuxDevice | None:
        if not device_uid or not bearer_token:
            return None
        device = TermuxDevice.query.filter_by(device_uid=device_uid).first()
        if not device or not device.agent_token_hash:
            return None
        candidate_hash = hash_token(bearer_token.strip())
        if not hmac.compare_digest(device.agent_token_hash, candidate_hash):
            return None
        return device

    def send_project_command(self, project: Project, user, action: str) -> tuple[bool, str]:
        device = (
            TermuxDevice.query.filter_by(project_id=project.id)
            .filter(TermuxDevice.status.in_(["CONNECTED", "RUNNING", "STOPPED", "ERROR"]))
            .order_by(TermuxDevice.id.desc())
            .first()
        )
        if not device:
            return False, "No connected Termux device is paired to this project."

        cmd_payload = {
            "command": action,
            "project_id": project.id,
            "main_file": project.main_file,
            "runtime_type": project.runtime_type,
            "startup_command": project.startup_command or "",
            "issued_at": utcnow().isoformat(),
        }
        with self._lock:
            self._command_queues[device.device_uid].append(cmd_payload)

        if action == "start":
            project.status = "STARTING"
        elif action == "restart":
            project.status = "RESTARTING"
        db.session.commit()

        if self._socketio is not None:
            self._socketio.emit(
                "termux_command",
                cmd_payload,
                room=f"termux_{device.device_uid}",
                namespace="/",
            )

        console_manager.emit_log(
            project.id,
            project.project_uid,
            f"Dispatched '{action}' command to Termux device '{device.device_name}'.",
            level="INFO",
            source="termux",
        )
        log_activity(user.id, f"TERMUX_{action.upper()}", f"Sent {action} to {device.device_name}", project.id)
        return True, f"Sent '{action}' command to Termux device '{device.device_name}'."

    def pop_pending_commands(self, device: TermuxDevice) -> list[dict]:
        with self._lock:
            q = self._command_queues[device.device_uid]
            items = list(q)
            q.clear()
            return items

    def record_heartbeat(
        self,
        device: TermuxDevice,
        runtime_status: str = "CONNECTED",
        platform_info: str = "",
    ) -> dict:
        allowed = {"CONNECTED", "RUNNING", "STOPPED", "ERROR"}
        clean_status = runtime_status.upper() if runtime_status.upper() in allowed else "CONNECTED"
        device.status = clean_status
        device.last_heartbeat = utcnow()
        if platform_info:
            device.platform_info = platform_info[:250]

        project = db.session.get(Project, device.project_id)
        if project and project.runtime_provider == "termux":
            if clean_status == "RUNNING":
                if project.status != "RUNNING":
                    project.started_at = utcnow()
                project.status = "RUNNING"
            elif clean_status == "ERROR":
                project.status = "ERROR"
                project.started_at = None
            elif clean_status in {"STOPPED", "CONNECTED"}:
                project.status = "STOPPED"
                project.started_at = None
        db.session.commit()
        return {"commands": self.pop_pending_commands(device)}

    def disconnect_device(self, user, device_id: int) -> tuple[bool, str]:
        device = TermuxDevice.query.filter_by(id=device_id, user_id=user.id).first()
        if not device:
            return False, "Termux device not found."

        with self._lock:
            self._command_queues[device.device_uid].append({"command": "disconnect"})

        if self._socketio is not None:
            self._socketio.emit(
                "termux_command",
                {"command": "disconnect"},
                room=f"termux_{device.device_uid}",
                namespace="/",
            )

        device.agent_token_hash = None
        device.pairing_code_hash = None
        device.status = "DISCONNECTED"
        project = db.session.get(Project, device.project_id)
        if project and project.runtime_provider == "termux":
            project.status = "STOPPED"
            project.started_at = None
        db.session.commit()

        log_activity(user.id, "TERMUX_DISCONNECTED", f"Disconnected Termux device '{device.device_name}'", device.project_id)
        return True, f"Disconnected '{device.device_name}'."

    def list_devices(self, user, project_id: int | None = None) -> list[dict]:
        query = TermuxDevice.query.filter_by(user_id=user.id)
        if project_id is not None:
            query = query.filter_by(project_id=project_id)
        rows = query.order_by(TermuxDevice.created_at.desc()).all()
        now = utcnow()
        out = []
        for row in rows:
            hb = ensure_utc(row.last_heartbeat)
            online = bool(hb and (now - hb).total_seconds() <= 60 and row.status in {"CONNECTED", "RUNNING", "STOPPED", "ERROR"})
            out.append({
                "id": row.id,
                "device_uid": row.device_uid,
                "device_name": row.device_name,
                "project_id": row.project_id,
                "status": "DISCONNECTED" if (row.status in {"CONNECTED", "RUNNING"} and not online and hb) else row.status,
                "online": online,
                "platform_info": row.platform_info or "",
                "last_heartbeat": hb.isoformat() if hb else None,
                "created_at": ensure_utc(row.created_at).isoformat(),
            })
        return out


termux_manager = TermuxManager()