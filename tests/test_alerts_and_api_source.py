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


def test_api_token_revoked_by_password_change_and_deletion(all_stores, monkeypatch):
    from fastapi.testclient import TestClient

    import api
    import auth
    import guest

    monkeypatch.setenv("JWT_SECRET", "x" * 64)
    c = TestClient(api.app)
    tok = c.post(
        "/auth/register", json={"email": "t@x.co", "name": "T", "password": "longenough1"}
    ).json()["token"]
    hdr = {"Authorization": f"Bearer {tok}"}
    assert c.get("/applications", headers=hdr).status_code == 200
    uid = auth.login("t@x.co", "longenough1", source="s")["user_id"]
    assert auth.change_password(uid, "longenough1", "newpassword2", source="s")["ok"]
    assert c.get("/applications", headers=hdr).status_code == 401
    tok2 = c.post("/auth/login", json={"email": "t@x.co", "password": "newpassword2"}).json()[
        "token"
    ]
    hdr2 = {"Authorization": f"Bearer {tok2}"}
    assert c.get("/applications", headers=hdr2).status_code == 200
    assert guest.delete_account(uid, "newpassword2", source="s")["ok"]
    assert c.get("/applications", headers=hdr2).status_code == 401


def test_admin_is_by_id_not_email(all_stores, monkeypatch):
    import auth

    uid = auth.register("boss@x.co", "B", "longenough1", source="r")["user_id"]
    monkeypatch.setenv("ADMIN_EMAILS", "boss@x.co")
    monkeypatch.delenv("ADMIN_USER_IDS", raising=False)
    assert not auth.is_admin(uid)
    monkeypatch.setenv("ADMIN_USER_IDS", str(uid))
    assert auth.is_admin(uid)


def test_adzuna_country_routing(monkeypatch):
    import job_fetcher as jf

    monkeypatch.setattr(jf, "ADZUNA_APP_ID", "id")
    monkeypatch.setattr(jf, "ADZUNA_APP_KEY", "key")
    calls = []

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": []}

    monkeypatch.setattr(jf.requests, "get", lambda url, **k: calls.append(url) or R())
    assert jf.country_for("London") == "gb" and jf.country_for("Boise, ID") == "us"
    jf.fetch_adzuna("analyst", "London", jf.country_for("London"))
    jf.fetch_adzuna("analyst", "Dublin", jf.country_for("Dublin"))
    assert calls == ["https://api.adzuna.com/v1/api/jobs/gb/search/1"]


def test_pasted_career_links_resolve_without_network():
    import job_fetcher as jf

    cases = {
        "https://jobs.smartrecruiters.com/BoschGroup/123-x": ("smartrecruiters", "BoschGroup"),
        "https://bunq.recruitee.com/o/branch-manager": ("recruitee", "bunq"),
        "https://jobs.ashbyhq.com/ramp": ("ashby", "ramp"),
        "https://job-boards.greenhouse.io/stripe/jobs/1": ("greenhouse", "stripe"),
    }
    for url, want in cases.items():
        assert jf.resolve_board(url) == want, url
    assert not jf._name_ok("Visa", "Bosch Group") and jf._name_ok("Bosch", "Bosch Group")


def test_scam_flags_catch_ftc_red_flags_without_flagging_normal_jobs():
    from scorer import scam_flags

    assert scam_flags({"description": "Pay a $99 starter kit fee to begin."})
    assert scam_flags({"description": "Interviews are conducted via Telegram."})
    assert scam_flags({"description": "Receive and forward packages from home."})
    assert not scam_flags({"description": "Crypto exchange hiring a marketing analyst."})
    assert not scam_flags({"description": "Background check after the offer, paid by us."})


def test_fetch_warnings_are_per_caller_not_process_wide():
    import threading

    import job_fetcher as jf

    seen = {}

    def user(name):
        jf._warn(f"{name} careers", "down")
        seen[name] = jf.get_fetch_warnings()

    ts = [threading.Thread(target=user, args=(n,)) for n in ("alice", "bob")]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert [w[0] for w in seen["alice"]] == ["alice careers"]
    assert [w[0] for w in seen["bob"]] == ["bob careers"]


def test_worker_thread_warnings_reach_their_caller(monkeypatch):
    import job_fetcher as jf

    monkeypatch.setattr(jf, "resolve_board", lambda c: ("lever", c))
    monkeypatch.setattr(jf, "_board_jobs", lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    jf.get_fetch_warnings()
    jf.fetch_company_jobs("Marketing", ["acme"])
    assert [w[0] for w in jf.get_fetch_warnings()] == ["acme careers"]


def test_scam_flags_survive_newlines_and_odd_spaces():
    from scorer import scam_flags

    assert scam_flags({"description": "Please pay\nthe starter kit fee first."})
    assert scam_flags({"description": "Interviews  are held​ via Telegram."})


def test_warnings_never_carry_credentials_and_cap_holds(monkeypatch):
    import job_fetcher as jf
    from scorer import scam_flags

    jf.get_fetch_warnings()
    jf._warn(
        "Adzuna", "401 Client Error for url: https://api.adzuna.com/v1/x?app_id=AID&app_key=SECRET"
    )
    ((src, msg),) = jf.get_fetch_warnings()
    assert "SECRET" not in msg and "AID" not in msg and msg == "returned HTTP 401"

    calls = []
    monkeypatch.setattr(jf, "resolve_board", lambda c: calls.append(c))
    jf.fetch_company_jobs("x", [f"c{i}" for i in range(40)])
    assert len(calls) == jf.MAX_COMPANIES

    assert scam_flags({"description": "Interview via Tele​gram"})
    assert scam_flags({"description": "Interview via Tele­gram"})


def test_scam_flags_ignore_variation_selectors_and_fillers():
    from scorer import scam_flags

    assert scam_flags({"description": "Interview via Tele️gram"})
    assert scam_flags({"description": "Interview via Teleㅤgram"})


def _one_job(monkeypatch, title="Analyst — EMEA"):
    import job_fetcher

    monkeypatch.setattr(
        job_fetcher,
        "fetch_jobs_multicity",
        lambda *a, **k: [
            {
                "id": "j1",
                "title": title,
                "company": "Düsseldorf GmbH",
                "location": "Remote",
                "source": "t",
                "description": "x",
            }
        ],
    )


def test_failed_alert_retries_then_stops_after_three(all_stores, monkeypatch):
    import job_alerts

    _one_job(monkeypatch)
    job_alerts.add_alert("Analyst", ["🌍 Remote"], 0, user_id=3)
    job_alerts.set_ntfy_topic("t", user_id=3)
    calls = []
    monkeypatch.setattr(job_alerts, "send_ntfy", lambda *a, **k: calls.append(1) and False)
    for _ in range(5):
        job_alerts.run_alerts(user_id=3)
    assert len(calls) == 3, "a permanently failing alert must stop retrying"
    assert "j1" in job_alerts.load_config(user_id=3)["seen_ids"]


def test_delivered_alert_sent_once(all_stores, monkeypatch):
    import job_alerts

    _one_job(monkeypatch)
    job_alerts.add_alert("Analyst", ["🌍 Remote"], 0, user_id=4)
    job_alerts.set_ntfy_topic("t", user_id=4)
    calls = []
    monkeypatch.setattr(job_alerts, "send_ntfy", lambda *a, **k: calls.append(1) or True)
    job_alerts.run_alerts(user_id=4)
    job_alerts.run_alerts(user_id=4)
    assert len(calls) == 1


def test_ntfy_sends_json_not_headers(monkeypatch):
    import job_alerts

    seen = {}

    class R:
        status_code = 200

    def fake_post(url, **kw):
        seen.update(url=url, **kw)
        return R()

    monkeypatch.setattr(job_alerts.requests, "post", fake_post)
    assert job_alerts.send_ntfy("topic1", "Analyst — Düsseldorf 🚀", "body", "javascript:x")
    assert seen["url"] == "https://ntfy.sh/" and "headers" not in seen
    assert seen["json"]["title"] == "Analyst — Düsseldorf 🚀" and "click" not in seen["json"]
