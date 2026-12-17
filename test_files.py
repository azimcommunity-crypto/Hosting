import io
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
            "username": "file_tester",
            "password": "StrongPassword123",
            "confirm_password": "StrongPassword123",
        })
        assert res.status_code == 200
        yield test_client


def test_create_read_save_rename_delete_file(auth_client):
    c = auth_client.post("/api/files/create", json={
        "parent_path": "",
        "filename": "helper.py",
        "content": "print('hello fire azim')\n",
    })
    assert c.status_code == 200

    r = auth_client.get("/api/files/read?path=helper.py")
    assert r.status_code == 200
    assert "hello fire azim" in r.get_json()["content"]

    s = auth_client.post("/api/files/save", json={
        "path": "helper.py",
        "content": "print('updated')\n",
    })
    assert s.status_code == 200

    rn = auth_client.post("/api/files/rename", json={
        "path": "helper.py",
        "new_name": "worker.py",
    })
    assert rn.status_code == 200

    d = auth_client.post("/api/files/delete", json={"path": "worker.py"})
    assert d.status_code == 200


def test_path_traversal_blocked(auth_client):
    r = auth_client.get("/api/files/read?path=../../etc/passwd")
    assert r.status_code == 400
    assert "traversal" in r.get_json()["error"].lower()

    d = auth_client.post("/api/files/delete", json={"path": "../outside"})
    assert d.status_code == 400


def test_upload_disallowed_extension_rejected(auth_client):
    data = {
        "parent_path": "",
        "file": (io.BytesIO(b"binary"), "payload.exe"),
    }
    res = auth_client.post("/api/files/upload", data=data, content_type="multipart/form-data")
    assert res.status_code == 400
    assert res.get_json()["ok"] is False