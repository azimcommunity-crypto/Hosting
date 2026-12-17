import io
import json
import os
import posixpath
import urllib.parse
import zipfile

import requests
from flask import current_app

from backend.auth import log_activity
from backend.console_manager import console_manager
from backend.file_manager import get_project_root
from backend.models import DeploymentRecord, Project, ProviderCredential, db
from backend.security import get_vault, safe_join_project_path


GITHUB_API_BASE = "https://api.github.com"


def is_github_oauth_configured() -> bool:
    return bool(current_app.config.get("GITHUB_CLIENT_ID") and current_app.config.get("GITHUB_CLIENT_SECRET"))


def get_oauth_authorize_url(state: str, redirect_uri: str) -> str:
    params = urllib.parse.urlencode({
        "client_id": current_app.config["GITHUB_CLIENT_ID"],
        "redirect_uri": redirect_uri,
        "scope": "repo read:user",
        "state": state,
    })
    return f"https://github.com/login/oauth/authorize?{params}"


def exchange_code_for_token(user, code: str) -> tuple[bool, str, dict]:
    if not is_github_oauth_configured():
        return False, "GitHub OAuth is not configured on this server (missing GITHUB_CLIENT_ID / GITHUB_CLIENT_SECRET).", {}

    try:
        token_resp = requests.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            data={
                "client_id": current_app.config["GITHUB_CLIENT_ID"],
                "client_secret": current_app.config["GITHUB_CLIENT_SECRET"],
                "code": code,
            },
            timeout=20,
        )
        token_data = token_resp.json()
    except (requests.RequestException, ValueError) as exc:
        return False, f"Failed to exchange GitHub OAuth code: {exc}", {}

    access_token = token_data.get("access_token")
    if not access_token:
        err_desc = token_data.get("error_description") or token_data.get("error") or "Unknown OAuth error."
        return False, f"GitHub OAuth error: {err_desc}", {}

    try:
        user_resp = requests.get(
            f"{GITHUB_API_BASE}/user",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=15,
        )
        gh_user = user_resp.json() if user_resp.ok else {}
    except requests.RequestException:
        gh_user = {}

    login = gh_user.get("login") or "GitHub User"
    encrypted = get_vault().encrypt(access_token)

    cred = ProviderCredential.query.filter_by(user_id=user.id, provider="github").first()
    if cred:
        cred.encrypted_token = encrypted
        cred.account_label = login
        cred.metadata_json = json.dumps({"login": login, "avatar_url": gh_user.get("avatar_url")})
    else:
        cred = ProviderCredential(
            user_id=user.id,
            provider="github",
            encrypted_token=encrypted,
            account_label=login,
            metadata_json=json.dumps({"login": login, "avatar_url": gh_user.get("avatar_url")}),
        )
        db.session.add(cred)
    db.session.commit()
    log_activity(user.id, "GITHUB_CONNECTED", f"Connected GitHub account @{login}")
    return True, f"Connected GitHub account @{login}.", {"login": login}


def get_github_token(user) -> tuple[ProviderCredential | None, str]:
    cred = ProviderCredential.query.filter_by(user_id=user.id, provider="github").first()
    if not cred:
        return None, ""
    return cred, get_vault().decrypt(cred.encrypted_token)


def disconnect_github(user) -> tuple[bool, str]:
    cred = ProviderCredential.query.filter_by(user_id=user.id, provider="github").first()
    if not cred:
        return False, "No GitHub account connected."
    db.session.delete(cred)
    db.session.commit()
    log_activity(user.id, "GITHUB_DISCONNECTED", "Disconnected GitHub OAuth account")
    return True, "GitHub account disconnected."


def list_repositories(user) -> tuple[bool, str, list[dict]]:
    _, token = get_github_token(user)
    if not token:
        return False, "GitHub is not connected.", []

    try:
        resp = requests.get(
            f"{GITHUB_API_BASE}/user/repos",
            params={"sort": "updated", "per_page": 60, "affiliation": "owner,collaborator,organization_member"},
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=20,
        )
    except requests.RequestException as exc:
        return False, f"GitHub API request failed: {exc}", []

    if resp.status_code == 401:
        return False, "GitHub OAuth token expired or revoked. Reconnect GitHub in Settings.", []
    if not resp.ok:
        return False, f"GitHub API error (HTTP {resp.status_code}).", []

    repos = [
        {
            "full_name": r["full_name"],
            "name": r["name"],
            "private": bool(r.get("private")),
            "default_branch": r.get("default_branch", "main"),
            "description": r.get("description") or "",
            "language": r.get("language") or "",
            "updated_at": r.get("updated_at") or "",
            "html_url": r.get("html_url") or "",
        }
        for r in resp.json()
    ]
    return True, "", repos


def list_branches(user, full_name: str) -> tuple[bool, str, list[str]]:
    _, token = get_github_token(user)
    if not token:
        return False, "GitHub is not connected.", []

    if not full_name or "/" not in full_name:
        return False, "Invalid repository name.", []

    try:
        resp = requests.get(
            f"{GITHUB_API_BASE}/repos/{full_name}/branches",
            params={"per_page": 50},
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=20,
        )
    except requests.RequestException as exc:
        return False, f"GitHub API request failed: {exc}", []

    if not resp.ok:
        return False, f"Unable to fetch branches (HTTP {resp.status_code}).", []

    return True, "", [b["name"] for b in resp.json()]


def import_repository(project: Project, user, full_name: str, branch: str) -> tuple[bool, str]:
    _, token = get_github_token(user)
    if not token:
        return False, "GitHub is not connected."
    if not full_name or "/" not in full_name:
        return False, "Valid repository (owner/repo) is required."

    branch = (branch or "main").strip()
    zip_url = f"{GITHUB_API_BASE}/repos/{full_name}/zipball/{urllib.parse.quote(branch)}"

    try:
        resp = requests.get(
            zip_url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=60,
        )
    except requests.RequestException as exc:
        return False, f"Failed to download repository archive: {exc}"

    if not resp.ok:
        return False, f"GitHub archive download failed (HTTP {resp.status_code}). Check repository and branch."

    if len(resp.content) > 50 * 1024 * 1024:
        return False, "Repository archive exceeds 50 MB import limit."

    root = get_project_root(project)
    extracted_files = 0
    try:
        with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                # Skip symlinks (mode 0120000)
                unix_mode = (info.external_attr >> 16) & 0o170000
                if unix_mode == 0o120000:
                    continue
                parts = info.filename.replace("\\", "/").split("/", 1)
                if len(parts) < 2 or not parts[1]:
                    continue
                rel_path = posixpath.normpath(parts[1]).lstrip("/")
                if rel_path.startswith("..") or rel_path == ".":
                    continue
                dest = safe_join_project_path(root, rel_path)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with zf.open(info, "r") as src_fh, open(dest, "wb") as dst_fh:
                    dst_fh.write(src_fh.read())
                extracted_files += 1
    except (zipfile.BadZipFile, PermissionError, ValueError) as exc:
        return False, f"Archive extraction failed: {exc}"

    project.github_repo = full_name
    project.github_branch = branch

    for candidate, rtype in (("main.py", "python"), ("app.py", "python"), ("index.js", "nodejs"), ("server.js", "nodejs")):
        if os.path.isfile(os.path.join(root, candidate)):
            project.main_file = candidate
            project.runtime_type = rtype
            break

    db.session.add(
        DeploymentRecord(
            project_id=project.id,
            provider="github",
            external_id=full_name,
            status="IMPORTED",
            summary=f"Imported {extracted_files} files from {full_name}@{branch}",
            commit_ref=branch,
        )
    )
    db.session.commit()

    console_manager.emit_log(
        project.id,
        project.project_uid,
        f"Imported {extracted_files} files from GitHub repository '{full_name}' (branch '{branch}').",
        level="SUCCESS",
        source="github",
    )
    log_activity(user.id, "GITHUB_IMPORTED", f"Imported {full_name}@{branch} ({extracted_files} files)", project.id)
    return True, f"Imported {extracted_files} files from {full_name}@{branch}."