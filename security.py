import base64
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from functools import wraps

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app, g, jsonify, redirect, request, session, url_for


USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,32}$")
PROJECT_NAME_RE = re.compile(r"^[a-zA-Z0-9 _.-]{2,64}$")
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


class CryptoVault:
    """Encrypts and decrypts sensitive tokens & secrets at rest using Fernet."""

    def __init__(self, secret_key: str, explicit_fernet_key: str = ""):
        if explicit_fernet_key:
            key_bytes = explicit_fernet_key.strip().encode("utf-8")
        else:
            digest = hashlib.sha256(secret_key.encode("utf-8")).digest()
            key_bytes = base64.urlsafe_b64encode(digest)
        try:
            self._fernet = Fernet(key_bytes)
        except Exception as exc:
            raise ValueError(
                "Invalid CREDENTIAL_ENCRYPTION_KEY. Generate one with: "
                "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
            ) from exc

    def encrypt(self, plaintext: str) -> str:
        if plaintext is None:
            plaintext = ""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext:
            return ""
        try:
            return self._fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError("Unable to decrypt stored credential. Check CREDENTIAL_ENCRYPTION_KEY.") from exc


def get_vault() -> CryptoVault:
    return CryptoVault(
        secret_key=current_app.config["SECRET_KEY"],
        explicit_fernet_key=current_app.config.get("CREDENTIAL_ENCRYPTION_KEY", ""),
    )


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


class SlidingWindowRateLimiter:
    """Thread-safe bounded in-process rate limiter for authentication endpoints."""

    MAX_TRACKED_KEYS = 10000

    def __init__(self):
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def _evict_stale(self, now: float, window_seconds: int) -> None:
        cutoff = now - window_seconds
        stale_keys = [k for k, dq in self._buckets.items() if not dq or dq[-1] < cutoff]
        for k in stale_keys:
            del self._buckets[k]
        while len(self._buckets) >= self.MAX_TRACKED_KEYS:
            oldest_key = next(iter(self._buckets))
            del self._buckets[oldest_key]

    def is_allowed(self, key: str, max_attempts: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            if len(self._buckets) >= self.MAX_TRACKED_KEYS and key not in self._buckets:
                self._evict_stale(now, window_seconds)
            dq = self._buckets[key]
            cutoff = now - window_seconds
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= max_attempts:
                retry_after = max(1, int(dq[0] + window_seconds - now))
                return False, retry_after
            dq.append(now)
            return True, 0

    def reset(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)


login_rate_limiter = SlidingWindowRateLimiter()


def get_client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


def get_csrf_token() -> str:
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def validate_csrf_token(submitted_token: str | None) -> bool:
    expected = session.get("_csrf_token")
    if not expected or not submitted_token:
        return False
    return hmac.compare_digest(expected, submitted_token)


def csrf_protected(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if current_app.config.get("TESTING") and not current_app.config.get("WTF_CSRF_ENABLED", True):
            return fn(*args, **kwargs)
        token = request.headers.get("X-CSRF-Token")
        if not token and request.is_json:
            payload = request.get_json(silent=True) or {}
            token = payload.get("csrf_token")
        if not token:
            token = request.form.get("csrf_token")
        if not validate_csrf_token(token):
            return jsonify({"ok": False, "error": "Invalid or missing CSRF token. Please refresh the page."}), 403
        return fn(*args, **kwargs)

    return wrapper


def _load_authenticated_user():
    from backend.models import User, UserSession, db, ensure_utc, utcnow

    user_id = session.get("user_id")
    session_token = session.get("session_token")
    if not user_id or not session_token:
        return None, None

    token_hash = hash_token(session_token)
    user_sess = UserSession.query.filter_by(
        user_id=user_id,
        session_token_hash=token_hash,
        revoked=False,
    ).first()
    if not user_sess:
        return None, None

    user = User.query.filter_by(id=user_id, is_active=True).first()
    if not user:
        return None, None

    now = utcnow()
    last_seen = ensure_utc(user_sess.last_seen_at)
    if last_seen is None or (now - last_seen).total_seconds() >= 60:
        user_sess.last_seen_at = now
        db.session.commit()

    return user, user_sess


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user, user_sess = _load_authenticated_user()
        if not user:
            session.clear()
            return redirect(url_for("login_page"))
        g.current_user = user
        g.current_session = user_sess
        return fn(*args, **kwargs)

    return wrapper


def api_login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user, user_sess = _load_authenticated_user()
        if not user:
            session.clear()
            return jsonify({"ok": False, "error": "Authentication required."}), 401
        g.current_user = user
        g.current_session = user_sess
        return fn(*args, **kwargs)

    return wrapper


def safe_join_project_path(base_dir: str, relative_path: str = "") -> str:
    """
    Strictly resolves relative_path inside base_dir, blocking path traversal,
    null bytes, absolute path overrides, and symlink escapes.
    """
    if "\x00" in (relative_path or ""):
        raise ValueError("Invalid null byte in file path.")

    cleaned = (relative_path or "").replace("\\", "/").lstrip("/")
    base_real = os.path.realpath(base_dir)
    target_real = os.path.realpath(os.path.join(base_real, cleaned))

    if target_real != base_real and not target_real.startswith(base_real + os.sep):
        raise PermissionError("Path traversal blocked: path escapes project sandbox.")
    return target_real


def validate_username(username: str) -> tuple[bool, str]:
    if not username or not USERNAME_RE.match(username):
        return False, "Username must be 3-32 characters using letters, numbers, '_', '.', or '-'."
    return True, ""


def validate_password(password: str) -> tuple[bool, str]:
    if not password or len(password) < 8:
        return False, "Password must be at least 8 characters long."
    if len(password) > 128:
        return False, "Password cannot exceed 128 characters."
    return True, ""


def validate_project_name(name: str) -> tuple[bool, str]:
    if not name or not PROJECT_NAME_RE.match(name.strip()):
        return False, "Name must be 2-64 characters using letters, numbers, spaces, '_', '.', or '-'."
    return True, ""


def validate_env_key(key: str) -> tuple[bool, str]:
    if not key or not ENV_KEY_RE.match(key):
        return False, "Environment variable key must start with a letter or '_' and contain only letters, digits, or '_'."
    return True, ""


def is_allowed_upload_filename(filename: str) -> bool:
    if not filename or "/" in filename or "\\" in filename or "\x00" in filename:
        return False
    base = os.path.basename(filename)
    if base in current_app.config["ALLOWED_SPECIAL_FILENAMES"]:
        return True
    _, ext = os.path.splitext(base)
    return ext.lower() in current_app.config["ALLOWED_UPLOAD_EXTENSIONS"]