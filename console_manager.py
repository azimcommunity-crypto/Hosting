import os
import threading
from collections import defaultdict, deque
from datetime import datetime, timezone

from flask import current_app


class ConsoleManager:
    """
    Manages real-time runtime console output per project:
    - Thread-safe ring buffer of structured log entries
    - Persistent log file storage in storage/logs/<project_uid>.log
    - Real-time SocketIO broadcast to authenticated dashboard viewers
    """

    MAX_BUFFER_LINES = 1000
    MAX_LOG_FILE_BYTES = 5 * 1024 * 1024

    def __init__(self):
        self._lock = threading.Lock()
        self._buffers: dict[int, deque[dict]] = defaultdict(lambda: deque(maxlen=self.MAX_BUFFER_LINES))
        self._socketio = None
        self._logs_dir: str | None = None

    def init_app(self, socketio, logs_dir: str) -> None:
        self._socketio = socketio
        self._logs_dir = logs_dir
        os.makedirs(logs_dir, exist_ok=True)

    def _detect_level(self, message: str, explicit_level: str | None = None) -> str:
        if explicit_level and explicit_level.upper() in {"INFO", "SUCCESS", "WARNING", "ERROR"}:
            return explicit_level.upper()
        lower = message.lower()
        if any(k in lower for k in ("error", "exception", "traceback", "failed", "fatal", "critical", "errno")):
            return "ERROR"
        if any(k in lower for k in ("warn", "deprecated", "retry", "timeout")):
            return "WARNING"
        if any(k in lower for k in ("started", "listening", "connected", "ready", "success", "deployed", "running")):
            return "SUCCESS"
        return "INFO"

    def _log_file_path(self, project_uid: str) -> str | None:
        base_dir = self._logs_dir
        if not base_dir:
            try:
                base_dir = current_app.config["LOGS_DIR"]
            except RuntimeError:
                return None
        os.makedirs(base_dir, exist_ok=True)
        return os.path.join(base_dir, f"{project_uid}.log")

    def _append_to_file(self, project_uid: str, formatted_line: str) -> None:
        path = self._log_file_path(project_uid)
        if not path:
            return
        try:
            if os.path.exists(path) and os.path.getsize(path) > self.MAX_LOG_FILE_BYTES:
                rotated = path + ".1"
                if os.path.exists(rotated):
                    os.remove(rotated)
                os.replace(path, rotated)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(formatted_line + "\n")
        except OSError:
            pass

    def emit_log(
        self,
        project_id: int,
        project_uid: str,
        message: str,
        level: str | None = None,
        source: str = "runtime",
        timestamp: str | None = None,
    ) -> dict:
        clean_msg = (message or "").rstrip("\r\n")
        ts = timestamp or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        detected_level = self._detect_level(clean_msg, level)

        entry = {
            "timestamp": ts,
            "level": detected_level,
            "source": source,
            "message": clean_msg,
        }

        with self._lock:
            self._buffers[project_id].append(entry)
            self._append_to_file(project_uid, f"[{ts}] [{detected_level}] [{source}] {clean_msg}")

        if self._socketio is not None:
            self._socketio.emit(
                "console_log",
                {"project_id": project_id, "entry": entry},
                room=f"project_{project_id}",
                namespace="/",
            )
        return entry

    def get_logs(self, project_id: int, project_uid: str | None = None, limit: int = 300) -> list[dict]:
        with self._lock:
            buf = self._buffers[project_id]
            if not buf and project_uid:
                disk_entries = self._load_tail_from_disk(project_uid, limit)
                for item in disk_entries:
                    buf.append(item)
            return list(buf)[-limit:]

    def _load_tail_from_disk(self, project_uid: str, limit: int) -> list[dict]:
        path = self._log_file_path(project_uid)
        if not path or not os.path.exists(path):
            return []
        entries = []
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()[-limit:]
            for line in lines:
                raw = line.rstrip("\r\n")
                if raw.startswith("[") and "] [" in raw:
                    parts = raw.split("] ", 3)
                    if len(parts) == 4:
                        entries.append({
                            "timestamp": parts[0].lstrip("["),
                            "level": parts[1].lstrip("["),
                            "source": parts[2].lstrip("["),
                            "message": parts[3],
                        })
                        continue
                entries.append({
                    "timestamp": "",
                    "level": self._detect_level(raw),
                    "source": "disk",
                    "message": raw,
                })
        except OSError:
            pass
        return entries

    def clear_logs(self, project_id: int, project_uid: str) -> None:
        with self._lock:
            self._buffers[project_id].clear()
            path = self._log_file_path(project_uid)
            if path:
                for candidate in (path, path + ".1"):
                    if os.path.exists(candidate):
                        try:
                            os.remove(candidate)
                        except OSError:
                            pass
        if self._socketio is not None:
            self._socketio.emit("console_cleared", {"project_id": project_id}, room=f"project_{project_id}", namespace="/")

    def export_logs_text(self, project_id: int, project_uid: str) -> str:
        entries = self.get_logs(project_id, project_uid, limit=self.MAX_BUFFER_LINES)
        return "\n".join(
            f"[{e['timestamp']}] [{e['level']}] [{e['source']}] {e['message']}" for e in entries
        )


console_manager = ConsoleManager()