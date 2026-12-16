"""Alert emails only reach the account owner; API auth routes are source-throttled."""


def test_alerts_never_mail_a_foreign_address(all_stores, monkeypatch):
    import auth
    import job_alerts

    uid = auth.register("owner@x.co", "O", "longenough1", source="r")["user_id"]
    job_alerts.add_alert("Analyst", ["🌍 Remote"], 0, user_id=uid)
    job_alerts.set_alert_email("victim@elsewhere.com", user_id=uid)
    sent_to = []
    monkeypatch.setattr(job_alerts, "send_email", lambda to, *a: sent_to.append(to) or True)
    monkeypatch.setattr(job_alerts, "send_ntfy", lambda *a, **k: True)
    import job_fetcher

    monkeypatch.setattr(
        job_fetcher,
        "fetch_jobs_multicity",
        lambda *a, **k: [
            {
                "id": "j1",
                "title": "Analyst",
                "company": "A",
                "location": "Remote",
                "source": "t",
                "description": "x",
            }
        ],
    )
    job_alerts.run_alerts(user_id=uid)
    assert sent_to == []
    job_alerts.set_alert_email("owner@x.co", user_id=uid)
    job_alerts.save_config({**job_alerts.load_config(user_id=uid), "seen_ids": []}, user_id=uid)
    job_alerts.run_alerts(user_id=uid)
    assert sent_to == ["owner@x.co"]


def test_alert_email_daily_cap(all_stores):
    import job_alerts

    assert all(job_alerts._alert_send_allowed(5, "alertmail", 3) for _ in range(3))
    assert not job_alerts._alert_send_allowed(5, "alertmail", 3)


def test_api_login_is_source_throttled(all_stores, monkeypatch):
    from fastapi.testclient import TestClient

    import api
    import auth

    monkeypatch.setenv("JWT_SECRET", "x" * 64)
    auth.register("api@x.co", "A", "longenough1", source="r")
    c = TestClient(api.app)
    for _ in range(5):
        assert (
            c.post("/auth/login", json={"email": "api@x.co", "password": "wrong-pass"}).status_code
            == 401
        )
    r = c.post("/auth/login", json={"email": "api@x.co", "password": "longenough1"})
    assert r.status_code == 401 and "Too many" in r.json()["detail"]
