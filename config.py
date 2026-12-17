import os
from datetime import timedelta
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.abspath(os.path.dirname(__file__))


def _normalize_database_url(raw_url: str | None) -> str:
    if not raw_url:
        sqlite_path = os.path.join(BASE_DIR, "storage", "fire_azim.db")
        return f"sqlite:///{sqlite_path}"
    if raw_url.startswith("postgres://"):
        return raw_url.replace("postgres://", "postgresql://", 1)
    return raw_url


class Config:
    APP_NAME = "FIRE AZIM"
    APP_SUBTITLE = "PREMIUM CLOUD HOSTING"
    APP_FOOTER = "FIRE AZIM · BANGLADESH · HOSTING PLATFORM"

    PORT = int(os.environ.get("PORT", os.environ.get("APP_PORT", "8080")))

    HAS_EXPLICIT_SECRET_KEY = bool(os.environ.get("SECRET_KEY"))
    HAS_EXPLICIT_ENCRYPTION_KEY = bool(os.environ.get("CREDENTIAL_ENCRYPTION_KEY"))

    SECRET_KEY = os.environ.get("SECRET_KEY") or os.urandom(32).hex()
    CREDENTIAL_ENCRYPTION_KEY = os.environ.get("CREDENTIAL_ENCRYPTION_KEY", "")

    # Directories
    ASSETS_DIR = os.path.join(BASE_DIR, "assets")
    STORAGE_DIR = os.path.join(BASE_DIR, "storage")
    PROJECTS_DIR = os.path.join(STORAGE_DIR, "projects")
    BACKUPS_DIR = os.path.join(STORAGE_DIR, "backups")
    LOGS_DIR = os.path.join(STORAGE_DIR, "logs")
    RUNTIME_DIR = os.path.join(BASE_DIR, "runtime")
    STATIC_ICONS_DIR = os.path.join(BASE_DIR, "static", "icons")

    LOGO_FILENAME = "fire_azim_logo.png"
    LOGO_PATH = os.path.join(ASSETS_DIR, LOGO_FILENAME)

    # Database
    SQLALCHEMY_DATABASE_URI = _normalize_database_url(os.environ.get("DATABASE_URL"))
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
    }

    # Security & Sessions
    WTF_CSRF_ENABLED = True
    PERMANENT_SESSION_LIFETIME = timedelta(days=7)
    SESSION_COOKIE_NAME = "fire_azim_session"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    _is_railway = bool(os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("RAILWAY_PUBLIC_DOMAIN"))
    SESSION_COOKIE_SECURE = (
        os.environ.get("SESSION_COOKIE_SECURE", "true" if _is_railway else "false").lower() == "true"
    )

    # Uploads & File Safety
    MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "50"))
    MAX_CONTENT_LENGTH = MAX_UPLOAD_MB * 1024 * 1024

    ALLOWED_UPLOAD_EXTENSIONS = {
        ".py", ".js", ".mjs", ".cjs", ".ts", ".json", ".txt", ".md", ".yml", ".yaml",
        ".toml", ".ini", ".cfg", ".conf", ".sh", ".html", ".css", ".scss",
        ".xml", ".csv", ".sql", ".dockerfile", ".log",
        ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".zip"
    }
    ALLOWED_SPECIAL_FILENAMES = {
        "Dockerfile", "Procfile", "requirements.txt", "package.json",
        "package-lock.json", ".env", ".env.example", ".gitignore", "README.md"
    }
    EDITABLE_TEXT_EXTENSIONS = {
        ".py", ".js", ".mjs", ".cjs", ".ts", ".json", ".txt", ".md", ".yml", ".yaml",
        ".toml", ".ini", ".cfg", ".conf", ".env", ".sh", ".html", ".css", ".scss",
        ".xml", ".csv", ".sql", ".log"
    }

    # Runtime Resource Limits
    RUNTIME_MAX_MEMORY_MB = int(os.environ.get("RUNTIME_MAX_MEMORY_MB", "512"))
    RUNTIME_MAX_CPU_SECONDS = int(os.environ.get("RUNTIME_MAX_CPU_SECONDS", "86400"))

    # Integrations
    APP_BASE_URL = os.environ.get("APP_BASE_URL", "").rstrip("/")
    GITHUB_CLIENT_ID = os.environ.get("GITHUB_CLIENT_ID", "")
    GITHUB_CLIENT_SECRET = os.environ.get("GITHUB_CLIENT_SECRET", "")
    GITHUB_OAUTH_REDIRECT_URI = os.environ.get("GITHUB_OAUTH_REDIRECT_URI", "")
    RAILWAY_API_URL = "https://backboard.railway.com/graphql/v2"

    # Rate Limiting
    LOGIN_RATE_LIMIT_MAX_ATTEMPTS = int(os.environ.get("LOGIN_RATE_LIMIT_MAX_ATTEMPTS", "8"))
    LOGIN_RATE_LIMIT_WINDOW_SEC = int(os.environ.get("LOGIN_RATE_LIMIT_WINDOW_SEC", "300"))


class TestConfig(Config):
    TESTING = True
    SQLALCHEMY_DATABASE_URI = "sqlite:///:memory:"
    SESSION_COOKIE_SECURE = False
    WTF_CSRF_ENABLED = False
    SECRET_KEY = "test-secret-key-for-pytest-only"
    CREDENTIAL_ENCRYPTION_KEY = ""
    HAS_EXPLICIT_SECRET_KEY = True
    HAS_EXPLICIT_ENCRYPTION_KEY = False


def ensure_directories(cfg=Config) -> None:
    for directory in (
        cfg.ASSETS_DIR,
        cfg.STORAGE_DIR,
        cfg.PROJECTS_DIR,
        cfg.BACKUPS_DIR,
        cfg.LOGS_DIR,
        cfg.RUNTIME_DIR,
        cfg.STATIC_ICONS_DIR,
    ):
        os.makedirs(directory, exist_ok=True)