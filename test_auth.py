import pytest

from app import create_app
from config import TestConfig
from backend.security import login_rate_limiter


@pytest.fixture()
def client(tmp_path):
    app = create_app(TestConfig)
    app.config["PROJECTS_DIR"] = str(tmp_path / "projects")
    app.config["BACKUPS_DIR"] = str(tmp_path / "backups")
    app.config["LOGS_DIR"] = str(tmp_path / "logs")
    login_rate_limiter._buckets.clear()
    with app.test_client() as test_client:
        yield test_client


def test_register_login_logout_flow(client):
    res = client.post("/api/auth/register", json={
        "username": "azim_tester",
        "password": "StrongPassword123",
        "confirm_password": "StrongPassword123",
    })
    assert res.status_code == 200
    assert res.get_json()["ok"] is True

    dash = client.get("/dashboard")
    assert dash.status_code == 200

    logout = client.post("/api/auth/logout")
    assert logout.status_code == 200

    unauth = client.get("/api/server/status")
    assert unauth.status_code == 401

    login = client.post("/api/auth/login", json={
        "username": "azim_tester",
        "password": "StrongPassword123",
    })
    assert login.status_code == 200
    assert login.get_json()["ok"] is True


def test_invalid_login_rejected(client):
    client.post("/api/auth/register", json={
        "username": "user_two",
        "password": "Password1234",
        "confirm_password": "Password1234",
    })
    client.post("/api/auth/logout")

    bad = client.post("/api/auth/login", json={
        "username": "user_two",
        "password": "WrongPassword!",
    })
    assert bad.status_code == 401
    assert bad.get_json()["ok"] is False


def test_password_mismatch_rejected(client):
    res = client.post("/api/auth/register", json={
        "username": "mismatch_user",
        "password": "Password1234",
        "confirm_password": "DifferentPassword",
    })
    assert res.status_code == 400
    assert res.get_json()["ok"] is False