import time
import pytest

from app import create_app
from config import TestConfig
from backend.security import login_rate_limiter


@pytest.fixture()
def auth_client(tmp_path):
    app = create_app(TestConfig)
    app.config["PROJECTS_DIR"] = str(tmp_path / "projects")
    app.config["BACKUPS_DIR"] = str(tmp_path / "backups")
    app.config["LOGS_DIR"] = str(tmp_path / "logs")
    login_rate_limiter._buckets.clear()
    with app.test_client() as test_client:
        res = test_client.post("/api/auth/register", json={
            "username": "srv_tester",
            "password": "StrongPassword123",
            "confirm_password": "StrongPassword123",
        })
        assert res.status_code == 200
        yield test_client


def test_health_endpoint(auth_client):
    res = auth_client.get("/health")
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "ok"
    assert data["database"] == "connected"


def test_local_server_start_status_stop_and_logs(auth_client):
    save_res = auth_client.post("/api/files/save", json={
        "path": "main.py",
        "content": (
            "import time\n"
            "print('FIRE_AZIM_TEST_BOOT_OK', flush=True)\n"
            "time.sleep(10)\n"
        ),
    })
    assert save_res.status_code == 200

    try:
        start_res = auth_client.post("/api/server/start")
        assert start_res.status_code == 200
        assert start_res.get_json()["status"]["status"] == "RUNNING"

        time.sleep(0.8)

        status_res = auth_client.get("/api/server/status")
        assert status_res.status_code == 200
        assert status_res.get_json()["status"]["status"] == "RUNNING"

        logs_res = auth_client.get("/api/console/logs")
        assert logs_res.status_code == 200
        messages = [entry["message"] for entry in logs_res.get_json()["logs"]]
        assert any("FIRE_AZIM_TEST_BOOT_OK" in m for m in messages)
    finally:
        stop_res = auth_client.post("/api/server/stop")
        assert stop_res.status_code == 200
        assert stop_res.get_json()["status"]["status"] == "STOPPED"


def test_backup_create_and_list(auth_client):
    res = auth_client.post("/api/backups/create", json={"note": "pytest snapshot"})
    assert res.status_code == 200
    assert res.get_json()["ok"] is True

    listing = auth_client.get("/api/backups")
    assert listing.status_code == 200
    assert len(listing.get_json()["backups"]) >= 1