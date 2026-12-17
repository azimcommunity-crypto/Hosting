import os
import posixpath
import shutil
from datetime import datetime, timezone
from flask import current_app
from werkzeug.utils import secure_filename

from backend.models import Project, db
from backend.security import is_allowed_upload_filename, safe_join_project_path


def get_project_root(project: Project) -> str:
    root = os.path.join(current_app.config["PROJECTS_DIR"], project.project_uid)
    os.makedirs(root, exist_ok=True)
    return root


def _format_size(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0:
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024.0
    return f"{value:.1f} TB"


def list_directory(project: Project, rel_path: str = "") -> tuple[bool, str, dict]:
    root = get_project_root(project)
    try:
        target = safe_join_project_path(root, rel_path)
    except (ValueError, PermissionError) as exc:
        return False, str(exc), {}

    if not os.path.exists(target) or not os.path.isdir(target):
        return False, "Folder does not exist.", {}

    items = []
    for entry in os.scandir(target):
        if entry.name in {"__pycache__", ".git"}:
            continue
        stat = entry.stat(follow_symlinks=False)
        rel = os.path.relpath(entry.path, root).replace("\\", "/")
        is_dir = entry.is_dir(follow_symlinks=False)
        _, ext = os.path.splitext(entry.name)
        items.append({
            "name": entry.name,
            "path": rel,
            "is_dir": is_dir,
            "size_bytes": 0 if is_dir else stat.st_size,
            "size_human": "--" if is_dir else _format_size(stat.st_size),
            "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "is_main_file": (not is_dir and bool(project.main_file) and rel == project.main_file),
            "editable": (
                not is_dir
                and (
                    ext.lower() in current_app.config["EDITABLE_TEXT_EXTENSIONS"]
                    or entry.name in current_app.config["ALLOWED_SPECIAL_FILENAMES"]
                )
            ),
        })

    items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
    current_rel = os.path.relpath(target, root).replace("\\", "/")
    if current_rel == ".":
        current_rel = ""

    return True, "", {
        "current_path": current_rel,
        "main_file": project.main_file,
        "items": items,
    }


def read_file_content(project: Project, rel_path: str) -> tuple[bool, str, dict]:
    root = get_project_root(project)
    try:
        target = safe_join_project_path(root, rel_path)
    except (ValueError, PermissionError) as exc:
        return False, str(exc), {}

    if not os.path.isfile(target):
        return False, "File not found.", {}

    size = os.path.getsize(target)
    if size > 2 * 1024 * 1024:
        return False, "File is larger than 2 MB; download it instead of opening in the inline editor.", {}

    try:
        with open(target, "r", encoding="utf-8") as fh:
            content = fh.read()
    except UnicodeDecodeError:
        return False, "Binary files cannot be opened in the text editor.", {}

    return True, "", {
        "path": os.path.relpath(target, root).replace("\\", "/"),
        "name": os.path.basename(target),
        "size_bytes": size,
        "size_human": _format_size(size),
        "content": content,
    }


def save_file_content(project: Project, rel_path: str, content: str) -> tuple[bool, str]:
    root = get_project_root(project)
    try:
        target = safe_join_project_path(root, rel_path)
    except (ValueError, PermissionError) as exc:
        return False, str(exc)

    if not os.path.isfile(target):
        return False, "Target file does not exist."

    with open(target, "w", encoding="utf-8") as fh:
        fh.write(content if content is not None else "")
    return True, "File saved successfully."


def create_file(project: Project, parent_rel_path: str, filename: str, content: str = "") -> tuple[bool, str]:
    filename = (filename or "").strip()
    if not is_allowed_upload_filename(filename):
        return False, "Filename is invalid or extension is not permitted."

    root = get_project_root(project)
    parent_clean = (parent_rel_path or "").replace("\\", "/").strip("/")
    rel = f"{parent_clean}/{filename}".strip("/") if parent_clean else filename
    try:
        target = safe_join_project_path(root, rel)
    except (ValueError, PermissionError) as exc:
        return False, str(exc)

    if os.path.exists(target):
        return False, "A file or folder with that name already exists."

    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w", encoding="utf-8") as fh:
        fh.write(content)
    return True, f"Created file '{filename}'."


def create_folder(project: Project, parent_rel_path: str, folder_name: str) -> tuple[bool, str]:
    safe_name = secure_filename((folder_name or "").strip())
    if not safe_name:
        return False, "Invalid folder name."

    root = get_project_root(project)
    parent_clean = (parent_rel_path or "").replace("\\", "/").strip("/")
    rel = f"{parent_clean}/{safe_name}".strip("/") if parent_clean else safe_name
    try:
        target = safe_join_project_path(root, rel)
    except (ValueError, PermissionError) as exc:
        return False, str(exc)

    if os.path.exists(target):
        return False, "Folder already exists."

    os.makedirs(target, exist_ok=True)
    return True, f"Created folder '{safe_name}'."


def rename_entry(project: Project, rel_path: str, new_name: str) -> tuple[bool, str]:
    new_name = (new_name or "").strip()
    if not new_name or "/" in new_name or "\\" in new_name or new_name in {".", ".."}:
        return False, "Invalid new name."

    root = get_project_root(project)
    try:
        src = safe_join_project_path(root, rel_path)
    except (ValueError, PermissionError) as exc:
        return False, str(exc)

    if not os.path.exists(src) or src == os.path.realpath(root):
        return False, "Source item not found."

    if os.path.isfile(src) and not is_allowed_upload_filename(new_name):
        return False, "Target file extension is not permitted."

    old_rel = os.path.relpath(src, root).replace("\\", "/")
    parent_rel = posixpath.dirname(old_rel)
    dest_rel = f"{parent_rel}/{new_name}".strip("/") if parent_rel else new_name
    try:
        dest = safe_join_project_path(root, dest_rel)
    except (ValueError, PermissionError) as exc:
        return False, str(exc)

    if os.path.exists(dest):
        return False, "Destination name already exists."

    os.rename(src, dest)
    if project.main_file == old_rel:
        project.main_file = dest_rel
        db.session.commit()
    elif project.main_file and project.main_file.startswith(old_rel + "/"):
        suffix = project.main_file[len(old_rel):]
        project.main_file = dest_rel + suffix
        db.session.commit()
    return True, f"Renamed to '{new_name}'."


def delete_entry(project: Project, rel_path: str) -> tuple[bool, str]:
    root = get_project_root(project)
    try:
        target = safe_join_project_path(root, rel_path)
    except (ValueError, PermissionError) as exc:
        return False, str(exc)

    if not os.path.exists(target) or target == os.path.realpath(root):
        return False, "Item not found."

    target_rel = os.path.relpath(target, root).replace("\\", "/")
    affects_main = bool(project.main_file) and (
        project.main_file == target_rel or project.main_file.startswith(target_rel + "/")
    )
    if affects_main and project.status in {"RUNNING", "STARTING", "RESTARTING"}:
        return False, "Stop the running server before deleting the active main file or its parent folder."

    if os.path.isdir(target):
        shutil.rmtree(target)
    else:
        os.remove(target)

    if affects_main:
        project.main_file = ""
        db.session.commit()
    return True, "Deleted successfully."


def save_uploaded_file(project: Project, parent_rel_path: str, file_storage) -> tuple[bool, str]:
    if not file_storage or not file_storage.filename:
        return False, "No file selected."

    raw_name = file_storage.filename.strip().replace("\\", "/").split("/")[-1]
    if not is_allowed_upload_filename(raw_name):
        return False, f"File type not permitted for '{raw_name}'."

    root = get_project_root(project)
    parent_clean = (parent_rel_path or "").replace("\\", "/").strip("/")
    rel = f"{parent_clean}/{raw_name}".strip("/") if parent_clean else raw_name
    try:
        target = safe_join_project_path(root, rel)
    except (ValueError, PermissionError) as exc:
        return False, str(exc)

    os.makedirs(os.path.dirname(target), exist_ok=True)
    file_storage.save(target)
    return True, f"Uploaded '{raw_name}'."


def resolve_download_path(project: Project, rel_path: str) -> tuple[bool, str, str]:
    root = get_project_root(project)
    try:
        target = safe_join_project_path(root, rel_path)
    except (ValueError, PermissionError) as exc:
        return False, str(exc), ""

    if not os.path.isfile(target):
        return False, "File not found.", ""
    return True, "", target


def set_main_file(project: Project, rel_path: str) -> tuple[bool, str]:
    root = get_project_root(project)
    try:
        target = safe_join_project_path(root, rel_path)
    except (ValueError, PermissionError) as exc:
        return False, str(exc)

    if not os.path.isfile(target):
        return False, "Main file must exist inside the project directory."

    normalized = os.path.relpath(target, root).replace("\\", "/")
    project.main_file = normalized
    if normalized.endswith((".js", ".mjs", ".cjs", ".ts")):
        project.runtime_type = "nodejs"
    elif normalized.endswith(".py"):
        project.runtime_type = "python"
    db.session.commit()
    return True, f"Main file set to '{normalized}'."