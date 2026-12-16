"""Guest sandboxes: private, seeded, convertible, and fully purged on expiry."""

import sqlite3

from tests.conftest import SAMPLE_JOB


def _new_guest(src="s"):
    import guest

    res = guest.create_guest(source=src)
    assert res["ok"], res
    return res["user_id"]


def test_guest_gets_private_seeded_sandbox(all_stores):
    import auth
    import profile_store
    import tracker

    g1, g2 = _new_guest("a"), _new_guest("b")
    assert g1 != g2 and auth.is_guest(g1) and auth.is_guest(g2)
    assert len(tracker.get_all(user_id=g1)) > 0, "guest should see sample pipeline"
    assert profile_store.get_resume_text(user_id=g1)
    tracker.save_contact(name="Only G1", user_id=g1)
    assert tracker.get_contacts(user_id=g2) == []
    ids_g1 = {a["id"] for a in tracker.get_all(user_id=g1)}
    assert ids_g1.isdisjoint({a["id"] for a in tracker.get_all(user_id=g2)})


def test_guest_cannot_log_in_with_a_password(all_stores):
    import auth

    uid = _new_guest()
    email = auth.get_user(uid)["email"]
    assert not auth.login(email, "")["ok"]
    assert not auth.login(email, "Guest")["ok"]


def test_convert_guest_keeps_data_and_enables_login(all_stores):
    import auth
    import tracker

    uid = _new_guest()
    tracker.save_job({**SAMPLE_JOB, "id": "kept-job"}, score=80, user_id=uid)
    res = auth.convert_guest(uid, "new@x.co", "New User", "longenough1", source="z")
    assert res["ok"], res
    assert not auth.is_guest(uid)
    assert auth.login("new@x.co", "longenough1")["user_id"] == uid
    assert tracker.is_saved("kept-job", user_id=uid)
    assert not auth.convert_guest(uid, "again@x.co", "N", "longenough1")["ok"]


def test_convert_rejects_taken_email(all_stores):
    import auth

    auth.register("taken@x.co", "T", "longenough1", source="r")
    uid = _new_guest()
    assert not auth.convert_guest(uid, "taken@x.co", "T", "longenough1", source="q")["ok"]


def test_expired_guests_purged_from_every_store(all_stores, monkeypatch):
    import ab_testing
    import analytics
    import auth
    import eval_engine
    import guest
    import job_alerts
    import tracker

    keep = auth.register("real@x.co", "Real", "longenough1", source="r")["user_id"]
    tracker.save_job(SAMPLE_JOB, score=70, user_id=keep)
    uid = _new_guest()
    tracker.save_contact(name="c", user_id=uid)
    tracker.save_vault_version("v", "t", 1, user_id=uid)
    analytics.track("jobs_searched", user_id=uid)
    eval_engine.evaluate(
        "Grew revenue 20% using SQL.", "cover_letter", resume_text="SQL", user_id=uid
    )
    ab_testing.save_version("A", "t", user_id=uid)
    job_alerts.set_ntfy_topic("t", user_id=uid)

    assert guest.purge_expired() == 0, "fresh guest must not be purged"
    monkeypatch.setattr(guest, "GUEST_TTL_HOURS", -1)
    assert guest.purge_expired() == 1
    assert auth.get_user(uid) is None
    import db

    if db.IS_POSTGRES:
        conn = db.connect()
        tables = [
            dict(r)["table_name"]
            for r in conn.execute(
                "SELECT table_name FROM information_schema.columns "
                "WHERE column_name='user_id' AND table_schema='public'"
            ).fetchall()
        ]
        assert "applications" in tables and "events" in tables
        for table in tables:
            left = dict(
                conn.execute(
                    f"SELECT COUNT(*) AS n FROM {table} WHERE user_id=%s", (uid,)
                ).fetchone()
            )["n"]
            assert left == 0, f"postgres:{table} still holds {left} guest rows"
        conn.close()
    for path in all_stores.glob("*.db"):
        conn = sqlite3.connect(path)
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
            if "user_id" in cols:
                left = conn.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE user_id=?", (uid,)
                ).fetchone()[0]
                assert left == 0, f"{path.name}:{table} still holds {left} guest rows"
        conn.close()
    assert not (all_stores / f"job_alerts_config_{uid}.json").exists()
    assert auth.get_user(keep) and len(tracker.get_all(user_id=keep)) == 1


def test_guest_creation_does_not_consume_real_signup_capacity(all_stores, monkeypatch):
    import auth

    monkeypatch.setattr(auth, "_REG_GLOBAL_PER_HOUR", 2)
    for i in range(5):
        _new_guest(f"g{i}")
    assert auth.register("first@x.co", "F", "longenough1", source="r1")["ok"]


def test_guest_creation_rate_limited(all_stores, monkeypatch):
    import auth
    import guest

    monkeypatch.setattr(auth, "_GUESTS_PER_SOURCE_PER_DAY", 2)
    _new_guest("same")
    _new_guest("same")
    assert not guest.create_guest(source="same")["ok"]


def test_scanner_skips_guests(all_stores, monkeypatch):
    import auth
    import background_scanner

    uid = _new_guest()
    monkeypatch.setattr(auth, "ensure_demo_user", lambda: {"ok": True, "user_id": -1})
    assert uid not in background_scanner._scannable_users()
