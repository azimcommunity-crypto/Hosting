import uuid
from datetime import datetime, timezone
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.types import DateTime, TypeDecorator

db = SQLAlchemy()


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Stores timezone-aware UTC datetimes and restores tzinfo=UTC even on SQLite."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


@event.listens_for(Engine, "connect")
def _set_sqlite_foreign_keys(dbapi_connection, connection_record):
    if type(dbapi_connection).__module__.startswith("sqlite3"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(32), default="user", nullable=False)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(UTCDateTime, default=utcnow, nullable=False)
    last_login_at = db.Column(UTCDateTime, nullable=True)

    projects = db.relationship("Project", backref="owner", lazy=True, cascade="all, delete-orphan")
    credentials = db.relationship("ProviderCredential", backref="user", lazy=True, cascade="all, delete-orphan")
    sessions = db.relationship("UserSession", backref="user", lazy=True, cascade="all, delete-orphan")
    termux_devices = db.relationship("TermuxDevice", backref="user", lazy=True, passive_deletes=True)
    activities = db.relationship("ActivityLog", backref="user", lazy=True, cascade="all, delete-orphan")


class UserSession(db.Model):
    __tablename__ = "user_sessions"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    session_token_hash = db.Column(db.String(128), unique=True, nullable=False, index=True)
    ip_address = db.Column(db.String(64), nullable=True)
    user_agent = db.Column(db.String(256), nullable=True)
    created_at = db.Column(UTCDateTime, default=utcnow, nullable=False)
    last_seen_at = db.Column(UTCDateTime, default=utcnow, nullable=False)
    revoked = db.Column(db.Boolean, default=False, nullable=False)


class ProviderCredential(db.Model):
    __tablename__ = "provider_credentials"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    provider = db.Column(db.String(32), nullable=False)
    encrypted_token = db.Column(db.Text, nullable=False)
    account_label = db.Column(db.String(128), nullable=True)
    metadata_json = db.Column(db.Text, nullable=True)
    updated_at = db.Column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        db.UniqueConstraint("user_id", "provider", name="uq_user_provider"),
    )


class Project(db.Model):
    __tablename__ = "projects"

    id = db.Column(db.Integer, primary_key=True)
    project_uid = db.Column(db.String(36), unique=True, default=lambda: str(uuid.uuid4()), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)

    name = db.Column(db.String(100), nullable=False)
    server_name = db.Column(db.String(100), default="fire-azim-node-01", nullable=False)
    runtime_type = db.Column(db.String(32), default="python", nullable=False)
    runtime_provider = db.Column(db.String(32), default="local", nullable=False)

    main_file = db.Column(db.String(255), default="main.py", nullable=False)
    startup_command = db.Column(db.String(255), default="", nullable=True)

    status = db.Column(db.String(32), default="STOPPED", nullable=False)
    pid = db.Column(db.Integer, nullable=True)
    started_at = db.Column(UTCDateTime, nullable=True)
    last_error = db.Column(db.Text, nullable=True)

    railway_project_id = db.Column(db.String(128), nullable=True)
    railway_project_name = db.Column(db.String(128), nullable=True)
    railway_service_id = db.Column(db.String(128), nullable=True)
    railway_service_name = db.Column(db.String(128), nullable=True)
    railway_environment_id = db.Column(db.String(128), nullable=True)
    railway_deployment_id = db.Column(db.String(128), nullable=True)

    github_repo = db.Column(db.String(255), nullable=True)
    github_branch = db.Column(db.String(128), nullable=True)

    created_at = db.Column(UTCDateTime, default=utcnow, nullable=False)
    updated_at = db.Column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)

    env_vars = db.relationship("EnvironmentVariable", backref="project", lazy=True, cascade="all, delete-orphan")
    deployments = db.relationship("DeploymentRecord", backref="project", lazy=True, cascade="all, delete-orphan")
    backups = db.relationship("BackupRecord", backref="project", lazy=True, cascade="all, delete-orphan")
    termux_devices = db.relationship("TermuxDevice", backref="project", lazy=True, cascade="all, delete-orphan")


class EnvironmentVariable(db.Model):
    __tablename__ = "environment_variables"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    key = db.Column(db.String(128), nullable=False)
    encrypted_value = db.Column(db.Text, nullable=False)
    is_secret = db.Column(db.Boolean, default=True, nullable=False)
    updated_at = db.Column(UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False)

    __table_args__ = (
        db.UniqueConstraint("project_id", "key", name="uq_project_env_key"),
    )


class DeploymentRecord(db.Model):
    __tablename__ = "deployment_records"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    provider = db.Column(db.String(32), nullable=False)
    external_id = db.Column(db.String(128), nullable=True)
    status = db.Column(db.String(64), nullable=False)
    summary = db.Column(db.Text, nullable=True)
    commit_ref = db.Column(db.String(128), nullable=True)
    created_at = db.Column(UTCDateTime, default=utcnow, nullable=False)


class BackupRecord(db.Model):
    __tablename__ = "backup_records"

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    filename = db.Column(db.String(255), nullable=False)
    storage_path = db.Column(db.String(512), nullable=False)
    size_bytes = db.Column(db.BigInteger, default=0, nullable=False)
    note = db.Column(db.String(255), nullable=True)
    created_at = db.Column(UTCDateTime, default=utcnow, nullable=False)


class TermuxDevice(db.Model):
    __tablename__ = "termux_devices"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    device_uid = db.Column(db.String(36), unique=True, default=lambda: str(uuid.uuid4()), nullable=False, index=True)
    device_name = db.Column(db.String(100), default="Android Termux Node", nullable=False)
    pairing_code_hash = db.Column(db.String(128), nullable=True)
    pairing_expires_at = db.Column(UTCDateTime, nullable=True)
    agent_token_hash = db.Column(db.String(128), nullable=True, index=True)
    status = db.Column(db.String(32), default="PENDING", nullable=False)
    platform_info = db.Column(db.String(255), nullable=True)
    last_heartbeat = db.Column(UTCDateTime, nullable=True)
    created_at = db.Column(UTCDateTime, default=utcnow, nullable=False)


class ActivityLog(db.Model):
    __tablename__ = "activity_logs"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True)
    action = db.Column(db.String(64), nullable=False)
    details = db.Column(db.Text, nullable=True)
    ip_address = db.Column(db.String(64), nullable=True)
    created_at = db.Column(UTCDateTime, default=utcnow, nullable=False)