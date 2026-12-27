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


def test_claimed_guest_cannot_convert_and_converted_guest_is_not_purged(all_stores, monkeypatch):
    import auth
    import guest
    import tracker

    a, b = _new_guest("a"), _new_guest("b")
    assert auth.claim_guest_for_purge(a)
    assert not auth.convert_guest(a, "late@x.co", "L", "longenough1", source="z")["ok"]
    assert auth.convert_guest(b, "won@x.co", "W", "longenough1", source="z")["ok"]
    tracker.save_job({**SAMPLE_JOB, "id": "keep-me"}, score=1, user_id=b)
    monkeypatch.setattr(guest, "GUEST_TTL_HOURS", -1)
    monkeypatch.setattr(auth, "expired_guest_ids", lambda *_a, **_k: [a, b])
    assert guest.purge_expired() == 1
    assert auth.get_user(a) is None
    assert tracker.is_saved("keep-me", user_id=b), "converted account's data was purged"


def test_failed_purge_keeps_row_for_retry(all_stores, monkeypatch):
    import auth
    import guest

    uid = _new_guest()
    real_purge = guest.purge_user_data
    monkeypatch.setattr(guest, "GUEST_TTL_HOURS", -1)
    monkeypatch.setattr(guest, "purge_user_data", lambda _uid: False)
    assert guest.purge_expired() == 0
    assert auth.get_user(uid) is not None, "row deleted despite failed purge: data stranded"
    assert not auth.session_user_valid(uid), "claimed guest session must end"
    # Restore only this function: monkeypatch.undo() would also undo all_stores and point
    # the retry at the real databases.
    monkeypatch.setattr(guest, "purge_user_data", real_purge)
    assert guest.purge_expired() == 1


def test_purged_guest_session_is_invalid(all_stores, monkeypatch):
    import auth
    import guest

    uid = _new_guest()
    assert auth.session_user_valid(uid)
    monkeypatch.setattr(guest, "GUEST_TTL_HOURS", -1)
    guest.purge_expired()
    assert not auth.session_user_valid(uid)


def test_real_signup_cannot_use_guest_domain(all_stores):
    import auth

    assert not auth.register("x@" + auth.GUEST_DOMAIN, "X", "longenough1", source="r")["ok"]


def test_purge_refuses_real_users(all_stores):
    import auth
    import guest
    import tracker

    uid = auth.register("real2@x.co", "R", "longenough1", source="r")["user_id"]
    tracker.save_job(SAMPLE_JOB, score=1, user_id=uid)
    assert guest.purge_user_data(uid) is False
    assert len(tracker.get_all(user_id=uid)) == 1


def test_convert_respects_global_signup_cap(all_stores, monkeypatch):
    import auth

    monkeypatch.setattr(auth, "_REG_GLOBAL_PER_HOUR", 1)
    auth.register("first@x.co", "F", "longenough1", source="r1")
    uid = _new_guest("g")
    assert not auth.convert_guest(uid, "second@x.co", "S", "longenough1", source="r2")["ok"]


def test_delete_account_removes_everything_and_only_that_user(all_stores):
    import ab_testing
    import auth
    import guest
    import job_alerts
    import tracker

    me = auth.register("me@x.co", "Me", "longenough1", source="r")["user_id"]
    other = auth.register("other@x.co", "O", "longenough1", source="r2")["user_id"]
    for uid in (me, other):
        tracker.save_job({**SAMPLE_JOB, "id": f"j{uid}"}, score=1, user_id=uid)
        tracker.save_contact(name=f"c{uid}", user_id=uid)
        ab_testing.save_version("A", "t", user_id=uid)
        job_alerts.set_ntfy_topic(f"t{uid}", user_id=uid)

    assert not guest.delete_account(me, "wrong-password", source="z")["ok"]
    assert auth.get_user(me)
    assert guest.delete_account(me, "longenough1", source="z")["ok"]
    assert auth.get_user(me) is None
    assert not auth.login("me@x.co", "longenough1", source="z")["ok"]
    for path in all_stores.glob("*.db"):
        conn = sqlite3.connect(path)
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            if "user_id" in [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]:
                n = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id=?", (me,)).fetchone()[
                    0
                ]
                assert n == 0, f"{path.name}:{table} kept {n} rows of a deleted account"
        conn.close()
    assert len(tracker.get_all(user_id=other)) == 1
    assert job_alerts.load_config(user_id=other)["ntfy_topic"] == f"t{other}"


def test_export_contains_only_own_data(all_stores):
    import auth
    import guest
    import tracker

    me = auth.register("me@x.co", "Me", "longenough1", source="r")["user_id"]
    other = auth.register("other@x.co", "O", "longenough1", source="r2")["user_id"]
    tracker.save_job({**SAMPLE_JOB, "id": "mine", "title": "Mine"}, score=1, user_id=me)
    tracker.save_job({**SAMPLE_JOB, "id": "theirs", "title": "Theirs"}, score=1, user_id=other)
    out = guest.export_user_data(me)
    assert [a["job_id"] for a in out["applications"]] == ["mine"]
    assert out["account"]["email"] == "me@x.co"
    assert "pwd_hash" not in str(out)


def test_change_password(all_stores):
    import auth

    uid = auth.register("pw@x.co", "P", "longenough1", source="r")["user_id"]
    assert not auth.change_password(uid, "wrong-one1", "newpassword1", source="s")["ok"]
    assert not auth.change_password(uid, "longenough1", "short", source="s")["ok"]
    assert auth.change_password(uid, "longenough1", "newpassword1", source="s")["ok"]
    assert auth.login("pw@x.co", "newpassword1", source="s")["ok"]
    assert not auth.login("pw@x.co", "longenough1", source="s")["ok"]


def test_scanner_filters_for_entry_level_jobseeker(all_stores, monkeypatch):
    import background_scanner as bs
    import job_fetcher
    import profile_store
    import tracker

    uid = 1
    prof = profile_store.get_profile(user_id=uid)
    prof.update(
        {
            "target_roles": ["Marketing Coordinator"],
            "target_cities": ["New York", "London", "Remote"],
            "target_countries": ["US", "UK"],
            "job_type": "entry-level",
            "work_auth": "Will need visa sponsorship",
            "auto_save_threshold": 0,
        }
    )
    profile_store.save_profile(prof, user_id=uid)
    profile_store.set_resume_text("Marketing coordinator, social media, campaigns", user_id=uid)
    base = {"company": "Acme", "url": "", "source": "t", "date": "2026-12-18"}
    feed = [
        {
            **base,
            "id": "ok",
            "title": "Marketing Coordinator",
            "location": "New York, NY",
            "description": "1-2 years of experience in marketing campaigns.",
        },
        {
            **base,
            "id": "intern",
            "title": "Marketing Intern",
            "location": "New York, NY",
            "description": "campaigns",
        },
        {
            **base,
            "id": "japan",
            "title": "Marketing Coordinator",
            "location": "Tokyo, Japan",
            "description": "campaigns",
        },
        {
            **base,
            "id": "senior",
            "title": "Marketing Coordinator Lead",
            "location": "Remote",
            "description": "7+ years of experience required.",
        },
        {
            **base,
            "id": "nosponsor",
            "title": "Marketing Coordinator",
            "location": "New York, NY",
            "description": "We are unable to sponsor visas.",
        },
    ]
    monkeypatch.setattr(bs, "fetch_jobs", lambda *a, **k: [dict(j) for j in feed], raising=False)
    monkeypatch.setattr(job_fetcher, "fetch_jobs", lambda *a, **k: [dict(j) for j in feed])
    monkeypatch.setattr(bs, "_network_up", lambda: True)
    bs.run_scan(uid, desktop_notify=False)
    saved = {a["job_id"] for a in tracker.get_all(user_id=uid)}
    assert saved == {"ok"}, saved


def test_title_gate_rejects_shared_generic_words():
    import background_scanner as bs

    roles = [
        "Marketing Associate",
        "Business Development Representative",
        "Operations Analyst",
        "Product Marketing Associate",
        "Strategy Analyst",
    ]
    for good in [
        "Sales Development Representative (SDR)",
        "Demand Gen Associate",
        "People Operations Associate",
        "Strategy and Operations Analyst - London",
        "Product Marketing Manager",
    ]:
        assert bs.title_matches_roles(good, roles), good
    for bad in [
        "Trademark Associate",
        "Privacy Analyst",
        "Product Designer - Marketplace",
        "Chef Recruiting Associate",
        "Data Analyst",
    ]:
        assert not bs.title_matches_roles(bad, roles), bad


def test_fast_score_needs_evidence_for_high_scores():
    import background_scanner as bs

    resume = "marketing campaign seo crm"
    thin = bs._score_job_fast(
        resume, "marketing campaign seo", "Marketing Associate", ["Marketing Associate"]
    )
    assert thin < 80, thin
    assert (
        bs._score_job_fast(
            resume * 5, "x " * 50 + "marketing", "Marketing Associate", ["Marketing Associate"]
        )
        <= 95
    )
