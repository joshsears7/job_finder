"""Every per-user store must keep users' data apart."""

import pytest

from tests.conftest import SAMPLE_JOB


def test_contacts_isolated(tmp_db):
    import tracker as tr

    tr.save_contact(name="Alice", company="Acme", user_id=1)
    tr.save_contact(name="Bob", company="Beta", user_id=2)
    assert [c["name"] for c in tr.get_contacts(user_id=1)] == ["Alice"]
    assert [c["name"] for c in tr.get_contacts(user_id=2)] == ["Bob"]
    alice = tr.get_contacts(user_id=1)[0]["id"]
    tr.update_contact(alice, user_id=2, notes="hijack")
    tr.delete_contact(alice, user_id=2)
    assert tr.get_contacts(user_id=1)[0]["notes"] in ("", None)


def test_vault_isolated_and_same_name_allowed(tmp_db):
    import tracker as tr

    tr.save_vault_version("Main", "user one text", 80, user_id=1)
    tr.save_vault_version("Main", "user two text", 60, user_id=2)
    assert tr.get_vault(user_id=1)["Main"]["text"] == "user one text"
    assert tr.get_vault(user_id=2)["Main"]["text"] == "user two text"
    tr.delete_vault_version("Main", user_id=2)
    assert "Main" in tr.get_vault(user_id=1)
    assert tr.get_vault(user_id=2) == {}


def test_legacy_vault_schema_migrated(tmp_path, monkeypatch):
    import sqlite3

    import db

    if db.IS_POSTGRES:
        pytest.skip(
            "SQLite table-rebuild migration; Postgres path covered by the live PG migration run"
        )

    import tracker as tr

    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE resume_versions (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " name TEXT UNIQUE NOT NULL, text TEXT, score INTEGER DEFAULT 0, date_saved TEXT)"
    )
    conn.execute("INSERT INTO resume_versions (name, text) VALUES ('Main', 'old')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(tr, "_SQLITE_PATH", db_path)
    tr._init_resume_vault()
    tr._init_resume_vault()
    assert tr.get_vault(user_id=1)["Main"]["text"] == "old"
    tr.save_vault_version("Main", "new", 1, user_id=2)
    assert tr.get_vault(user_id=1)["Main"]["text"] == "old"


def test_followup_actions_scoped(tmp_db):
    import tracker as tr

    tr.save_job(SAMPLE_JOB, score=70, user_id=1)
    tr.update_status(tr.get_all(user_id=1)[0]["id"], "applied", user_id=1)
    fid = tr.get_all_followups(user_id=1)[0]["id"]
    tr.skip_followup(fid, user_id=2)
    tr.complete_followup(fid, user_id=2)
    tr.save_followup_draft(fid, "hijack", user_id=2)
    fu = tr.get_all_followups(user_id=1)[0]
    assert fu["status"] == "pending"
    assert fu["draft_text"] in ("", None)


@pytest.fixture
def tmp_ab(tmp_path, monkeypatch):
    import ab_testing

    monkeypatch.setattr(ab_testing, "_DB", str(tmp_path / "ab.db"))
    ab_testing._init()
    return ab_testing


def test_ab_testing_isolated(tmp_ab):
    v1 = tmp_ab.save_version("A", "text", user_id=1)
    tmp_ab.save_version("B", "text", user_id=2)
    tmp_ab.log_application(v1, "Analyst", "Acme", user_id=1)
    assert [v["name"] for v in tmp_ab.get_versions(user_id=1)] == ["A"]
    assert [v["name"] for v in tmp_ab.get_versions(user_id=2)] == ["B"]
    assert tmp_ab.get_applications(user_id=2) == []
    tmp_ab.delete_version(v1, user_id=2)
    assert len(tmp_ab.get_versions(user_id=1)) == 1
    assert [s["name"] for s in tmp_ab.compute_stats(user_id=2)] == ["B"]


def test_eval_history_isolated(tmp_path, monkeypatch):
    import eval_engine

    monkeypatch.setattr(eval_engine, "_SQLITE_PATH", tmp_path / "eval.db")
    eval_engine._init()
    text = "I led a campaign that grew signups 40% at Acme using SQL and Tableau."
    eval_engine.evaluate(text, "cover_letter", resume_text=text, user_id=1)
    assert len(eval_engine.get_eval_history(user_id=1)) == 1
    assert eval_engine.get_eval_history(user_id=2) == []
    assert eval_engine.get_eval_summary(2) == {"total": 0}


def test_analytics_events_and_stats_isolated(tmp_path, monkeypatch):
    import analytics

    monkeypatch.setattr(analytics, "_SQLITE_PATH", tmp_path / "an.db")
    analytics._init()
    analytics.track("jobs_searched", user_id=1, meta="secret search")
    analytics.track("resume_analyzed", user_id=2)
    assert [e["meta"] for e in analytics.get_recent_events(50, 2)] == [""]
    assert analytics.get_stats(2)["jobs_searched"] == 0
    assert analytics.get_stats(2)["resumes"] == 1
    assert analytics.get_stats(1)["jobs_searched"] == 1


def test_job_alert_configs_isolated(tmp_path, monkeypatch):
    import job_alerts

    monkeypatch.setattr(job_alerts, "_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(job_alerts, "_SQLITE_PATH", str(tmp_path / "alerts.db"))
    monkeypatch.setattr(job_alerts, "_LEGACY_CONFIG_FILE", str(tmp_path / "none.json"))
    job_alerts.set_ntfy_topic("user-two-topic", user_id=2)
    assert job_alerts.load_config(user_id=2)["ntfy_topic"] == "user-two-topic"
    assert job_alerts.load_config(user_id=1).get("ntfy_topic", "") == ""


def test_alert_config_lives_in_db_and_imports_legacy_file(tmp_path, monkeypatch):
    import json

    import job_alerts

    monkeypatch.setattr(job_alerts, "_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(job_alerts, "_LEGACY_CONFIG_FILE", str(tmp_path / "none.json"))
    monkeypatch.setattr(job_alerts, "_SQLITE_PATH", str(tmp_path / "a.db"))
    (tmp_path / "job_alerts_config_7.json").write_text(json.dumps({"ntfy_topic": "old-topic"}))
    assert job_alerts.load_config(user_id=7)["ntfy_topic"] == "old-topic"
    (tmp_path / "job_alerts_config_7.json").unlink()
    assert job_alerts.load_config(user_id=7)["ntfy_topic"] == "old-topic", "not persisted in db"
    job_alerts.set_ntfy_topic("new", user_id=7)
    assert job_alerts.load_config(user_id=7)["ntfy_topic"] == "new"
    assert job_alerts.load_config(user_id=8)["ntfy_topic"] == ""


def test_legacy_ab_table_renamed_with_data(tmp_path, monkeypatch):
    import sqlite3

    import ab_testing
    import db

    if db.IS_POSTGRES:
        pytest.skip("SQLite file migration")
    path = tmp_path / "old_ab.db"
    c = sqlite3.connect(path)
    c.execute(
        "CREATE TABLE resume_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,"
        " label TEXT DEFAULT '', raw_text TEXT NOT NULL, summary TEXT DEFAULT '',"
        " created_at TEXT NOT NULL, is_active INTEGER DEFAULT 1, user_id INTEGER DEFAULT 1)"
    )
    c.execute(
        "INSERT INTO resume_versions (name, raw_text, created_at, user_id) VALUES ('V1','t','x',1)"
    )
    c.commit()
    c.close()
    monkeypatch.setattr(ab_testing, "_DB", str(path))
    ab_testing._init()
    assert [v["name"] for v in ab_testing.get_versions(user_id=1)] == ["V1"]


def test_new_account_profile_resume_and_stories_persist(all_stores):
    import auth
    import profile_store

    uid = auth.register("fresh@x.co", "F", "longenough1", source="r")["user_id"]
    prof = profile_store.get_profile(user_id=uid)
    prof["target_roles"] = ["Registered Nurse"]
    profile_store.save_profile(prof, user_id=uid)
    profile_store.set_resume_text("RN resume", user_id=uid)
    profile_store.set_star_stories([{"title": "s"}], user_id=uid)
    assert profile_store.get_profile(user_id=uid)["target_roles"] == ["Registered Nurse"]
    assert profile_store.get_resume_text(user_id=uid) == "RN resume"
    assert profile_store.get_star_stories(user_id=uid) == [{"title": "s"}]
    assert profile_store.get_profile(user_id=uid + 1)["target_roles"] == []
