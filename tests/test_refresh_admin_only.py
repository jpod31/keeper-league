"""POST /refresh rebuilds the player and stats files, so only an admin may run it."""

import pytest

import app as app_module
import config
from models.database import db, User


class Reached(BaseException):
    """Raised by the first step, so the test never runs a real refresh."""


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "SQLALCHEMY_DATABASE_URI", f"sqlite:///{tmp_path / 't.db'}")
    monkeypatch.setattr(config, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(app_module, "_XLSX_PATH", str(tmp_path / "none.xlsx"))
    monkeypatch.setattr(app_module, "_cba_backfill_if_empty", lambda app: None)
    monkeypatch.setattr("models.scheduler.init_scheduler", lambda *a, **k: None, raising=False)

    def first_step():
        raise Reached

    monkeypatch.setattr(app_module, "build_master_player_list", first_step)
    a = app_module.create_app()
    a.config.update(TESTING=True, WTF_CSRF_ENABLED=False, SESSION_COOKIE_SECURE=False)
    with a.app_context():
        db.create_all()
        for name, admin in (("boss", True), ("coach", False)):
            db.session.add(User(username=name, email=f"{name}@example.com", password_hash="x", is_admin=admin))
        db.session.commit()
        ids = {u.username: u.id for u in User.query.all()}
    c = a.test_client()

    def as_user(name):
        with c.session_transaction() as s:
            s["_user_id"], s["_fresh"] = str(ids[name]), True
        return c
    c.as_user = as_user
    return c


def test_logged_out_is_refused(client):
    assert client.post("/refresh").status_code in (302, 401)


def test_ordinary_coach_is_refused(client):
    assert client.as_user("coach").post("/refresh").status_code == 302


def test_admin_gets_through(client):
    with pytest.raises(Reached):
        client.as_user("boss").post("/refresh")
