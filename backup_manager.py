import os
import posixpath
import shutil
import zipfile
from datetime import datetime, timezone

from flask import current_app

from backend.auth import log_activity
from backend.console_manager import console_manager
from backend.file_manager import _format_size, get_project_root
from backend.models import BackupRecord, Project, db, ensure_utc
from backend.security import safe_join_project_path


def _project_backup_dir(project: Project) -> str:
    path = os.path.join(current_app.config["BACKUPS_DIR"], project.project_uid)
    os.makedirs(path, exist_ok=True)
    return path


def create_backup(project: Project, user, note: str = "") -> tuple[bool, str, dict]:
    project_root = get_project_root(project)
    backup_dir = _project_backup_dir(project)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filename = f"backup_{project.project_uid[:8]}_{stamp}.zip"
    zip_path = os.path.join(backup_dir, filename)

    file_count = 0
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dirpath, dirnames, filenames in os.walk(project_root):
            dirnames[:] = [d for d in dirnames if d not in {"__pycache__", ".git", "node_modules"}]
            for fname in filenames:
                abs_file = os.path.join(dirpath, fname)
                if os.path.islink(abs_file):
                    continue
                rel_file = os.path.relpath(abs_file, project_root).replace("\\", "/")
                zf.write(abs_file, arcname=rel_file)
                file_count += 1

    size_bytes = os.path.getsize(zip_path) if os.path.isfile(zip_path) else 0
    record = BackupRecord(
        project_id=project.id,
        filename=filename,
        storage_path=zip_path,
        size_bytes=size_bytes,
        note=(note or f"{file_count} files archived")[:250],
    )
    db.session.add(record)
    db.session.commit()

    console_manager.emit_log(
        project.id,
        project.project_uid,
        f"Created backup '{filename}' ({_format_size(size_bytes)}, {file_count} files).",
        level="SUCCESS",
        source="backup",
    )
    log_activity(user.id, "BACKUP_CREATED", f"Created backup '{filename}'", project.id)
    return True, "Backup created successfully.", {
        "id": record.id,
        "filename": record.filename,
        "size_bytes": record.size_bytes,
        "size_human": _format_size(record.size_bytes),
        "note": record.note,
        "created_at": ensure_utc(record.created_at).isoformat(),
    }


def list_backups(project: Project) -> list[dict]:
    rows = BackupRecord.query.filter_by(project_id=project.id).order_by(BackupRecord.created_at.desc()).all()
    return [
        {
            "id": row.id,
            "filename": row.filename,
            "size_bytes": row.size_bytes,
            "size_human": _format_size(row.size_bytes),
            "note": row.note or "",
            "exists": os.path.isfile(row.storage_path),
            "created_at": ensure_utc(row.created_at).isoformat(),
        }
        for row in rows
    ]


def restore_backup(project: Project, user, backup_id: int) -> tuple[bool, str]:
    if project.status in {"RUNNING", "STARTING", "RESTARTING", "DEPLOYING"}:
        return False, "Stop the running server before restoring a backup."

    record = BackupRecord.query.filter_by(id=backup_id, project_id=project.id).first()
    if not record or not os.path.isfile(record.storage_path):
        return False, "Backup archive not found on storage."

    project_root = get_project_root(project)
    try:
        with zipfile.ZipFile(record.storage_path, "r") as zf:
            # Validate all paths before modifying live project directory (zip-slip protection)
            members_to_extract = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                unix_mode = (info.external_attr >> 16) & 0o170000
                if unix_mode == 0o120000:
                    continue
                rel = posixpath.normpath(info.filename.replace("\\", "/")).lstrip("/")
                if rel.startswith("..") or rel == ".":
                    return False, f"Unsafe path detected inside archive: {info.filename}"
                dest = safe_join_project_path(project_root, rel)
                members_to_extract.append((info, dest))

            # Clear existing workspace safely
            for entry in os.scandir(project_root):
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path)
                else:
                    os.remove(entry.path)

            for info, dest in members_to_extract:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with zf.open(info, "r") as src_fh, open(dest, "wb") as dst_fh:
                    dst_fh.write(src_fh.read())
    except (zipfile.BadZipFile, PermissionError, ValueError, OSError) as exc:
        return False, f"Backup restore failed: {exc}"

    console_manager.emit_log(
        project.id,
        project.project_uid,
        f"Restored backup '{record.filename}'.",
        level="SUCCESS",
        source="backup",
    )
    log_activity(user.id, "BACKUP_RESTORED", f"Restored backup '{record.filename}'", project.id)
    return True, f"Backup '{record.filename}' restored successfully."


def resolve_backup_download(project: Project, backup_id: int) -> tuple[bool, str, str, str]:
    record = BackupRecord.query.filter_by(id=backup_id, project_id=project.id).first()
    if not record or not os.path.isfile(record.storage_path):
        return False, "Backup file not found.", "", ""
    return True, "", record.storage_path, record.filename


def delete_backup(project: Project, user, backup_id: int) -> tuple[bool, str]:
    record = BackupRecord.query.filter_by(id=backup_id, project_id=project.id).first()
    if not record:
        return False, "Backup record not found."

    if record.storage_path and os.path.isfile(record.storage_path):
        try:
            os.remove(record.storage_path)
        except OSError as exc:
            return False, f"Failed to delete backup archive: {exc}"

    filename = record.filename
    db.session.delete(record)
    db.session.commit()
    log_activity(user.id, "BACKUP_DELETED", f"Deleted backup '{filename}'", project.id)
    return True, f"Deleted backup '{filename}'."