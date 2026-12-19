"""AUTH_MODE=external: the proxy authenticates, the app treats requests as admin."""

import pytest


@pytest.fixture
def external_app(tmp_path, monkeypatch):
    import utils.constants as constants
    import utils.db as db
    import utils.scheduler as scheduler
    old = getattr(db._local, "conn", None)
    if old is not None:
        old.close()
        db._local.conn = None
    monkeypatch.setattr(constants, "DB_FILE", tmp_path / "audible.db")
    monkeypatch.setattr(constants, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(scheduler, "init_scheduler", lambda app: None)
    monkeypatch.setenv("SECRET_KEY", "test-only-secret")
    monkeypatch.setenv("AUTH_MODE", "external")
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    from app import create_app
    app = create_app()
    app.config.update(TESTING=True, SESSION_COOKIE_SECURE=False)
    yield app, tmp_path
    db._local.conn.close()
    db._local.conn = None


def test_requests_are_admin_without_login(external_app):
    app, tmp_path = external_app
    client = app.test_client()
    assert client.get("/").status_code == 200
    assert client.get("/api/accounts").status_code == 200
    assert not (tmp_path / "initial-admin-credentials.json").exists()


def test_password_login_is_disabled(external_app):
    app, _ = external_app
    client = app.test_client()
    assert client.get("/login").status_code == 302
    assert client.post("/login", json={"username": "admin", "password": "x"}).status_code in (400, 404)
    assert "Sign out" not in client.get("/").get_data(as_text=True)


def test_invalid_mode_is_rejected(monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "bogus")
    from utils.security import auth_mode
    with pytest.raises(RuntimeError):
        auth_mode()
