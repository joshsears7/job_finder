"""Login lockout, AI spend quotas, SSRF guard."""

import pytest


@pytest.fixture
def tmp_auth(tmp_path, monkeypatch):
    import auth

    monkeypatch.setattr(auth, "_SQLITE_PATH", tmp_path / "users.db")
    auth._init()
    auth._init_throttle_tables()
    return auth


def test_register_rejects_weak_or_invalid(tmp_auth):
    assert not tmp_auth.register("a@b.co", "A", "short")["ok"]
    assert not tmp_auth.register("not-an-email", "A", "longenough1")["ok"]
    assert tmp_auth.register("a@b.co", "A", "longenough1")["ok"]


def test_attacker_lockout_does_not_lock_owner_elsewhere(tmp_auth):
    tmp_auth.register("v@b.co", "Victim", "correct-horse")
    for _ in range(5):
        assert not tmp_auth.login("v@b.co", "wrong-guess", source="attacker")["ok"]
    assert "Too many" in tmp_auth.login("v@b.co", "correct-horse", source="attacker")["error"]
    assert tmp_auth.login("v@b.co", "correct-horse", source="owner-phone")["ok"]


def test_per_email_backstop_against_distributed_guessing(tmp_auth, monkeypatch):
    monkeypatch.setattr(tmp_auth, "_PER_EMAIL_FAILURES", 8)
    tmp_auth.register("d@b.co", "D", "correct-horse")
    for i in range(8):
        tmp_auth.login("d@b.co", "wrong-guess", source=f"bot{i}")
    assert "Too many" in tmp_auth.login("d@b.co", "correct-horse", source="fresh")["error"]


def test_successful_login_resets_source_failures(tmp_auth):
    tmp_auth.register("u@b.co", "U", "correct-horse")
    for _ in range(4):
        tmp_auth.login("u@b.co", "nope-nope", source="s")
    assert tmp_auth.login("u@b.co", "correct-horse", source="s")["ok"]
    for _ in range(4):
        tmp_auth.login("u@b.co", "nope-nope", source="s")
    assert tmp_auth.login("u@b.co", "correct-horse", source="s")["ok"]


def test_unknown_emails_not_recorded(tmp_auth):
    for _ in range(10):
        tmp_auth.login("ghost@b.co", "whatever1", source="x")
    conn = tmp_auth._conn()
    try:
        assert dict(conn.execute("SELECT COUNT(*) AS n FROM login_failures").fetchone())["n"] == 0
    finally:
        conn.close()


def test_parallel_guesses_cannot_race_past_limit(tmp_auth):
    from concurrent.futures import ThreadPoolExecutor

    tmp_auth.register("r@b.co", "R", "correct-horse")
    with ThreadPoolExecutor(max_workers=20) as ex:
        list(ex.map(lambda _: tmp_auth.login("r@b.co", "wrong-guess", source="a"), range(20)))
    conn = tmp_auth._conn()
    try:
        assert dict(conn.execute("SELECT COUNT(*) AS n FROM login_failures").fetchone())["n"] == 5
    finally:
        conn.close()


def test_registration_limited_server_side(tmp_auth, monkeypatch):
    for i in range(3):
        assert tmp_auth.register(f"s{i}@b.co", "S", "longenough1", source="one")["ok"]
    assert not tmp_auth.register("s9@b.co", "S", "longenough1", source="one")["ok"]
    monkeypatch.setattr(tmp_auth, "_REG_GLOBAL_PER_HOUR", 5)
    assert tmp_auth.register("t1@b.co", "T", "longenough1", source="two")["ok"]
    assert tmp_auth.register("t2@b.co", "T", "longenough1", source="three")["ok"]
    blocked = tmp_auth.register("t3@b.co", "T", "longenough1", source="four")
    assert not blocked["ok"] and "busy" in blocked["error"]


def test_new_account_age(tmp_auth):
    uid = tmp_auth.register("n@b.co", "N", "longenough1")["user_id"]
    assert 0 <= tmp_auth.account_age_hours(uid) < 1


@pytest.fixture
def tmp_analytics(tmp_path, monkeypatch):
    import analytics

    monkeypatch.setattr(analytics, "_SQLITE_PATH", tmp_path / "an.db")
    analytics._init()
    return analytics


def test_ai_quota_per_user(tmp_analytics):
    b = [("global", 100), ("u:7", 3)]
    assert all(tmp_analytics.consume_quota(b) is None for _ in range(3))
    assert tmp_analytics.consume_quota(b) == "u:7"
    assert tmp_analytics.consume_quota([("global", 100), ("u:8", 3)]) is None


def test_ai_quota_per_source_stops_one_client_using_global(tmp_analytics):
    for uid in range(5):
        assert (
            tmp_analytics.consume_quota([("global", 100), (f"u:{uid}", 50), ("src:a", 5)]) is None
        )
    assert tmp_analytics.consume_quota([("global", 100), ("u:99", 50), ("src:a", 5)]) == "src:a"
    assert tmp_analytics.consume_quota([("global", 100), ("u:99", 50), ("src:b", 5)]) is None


def test_ai_quota_global_ceiling_beats_many_accounts(tmp_analytics):
    for uid in range(5):
        assert tmp_analytics.consume_quota([("global", 5), (f"u:{uid}", 50)]) is None
    assert tmp_analytics.consume_quota([("global", 5), ("u:99", 50)]) == "global"


def test_blocked_call_is_not_counted(tmp_analytics):
    tmp_analytics.consume_quota([("global", 100), ("u:1", 1)])
    for _ in range(5):
        tmp_analytics.consume_quota([("global", 100), ("u:1", 1)])
    conn = tmp_analytics._conn()
    try:
        assert (
            dict(conn.execute("SELECT calls FROM ai_quota WHERE bucket='global'").fetchone())[
                "calls"
            ]
            == 1
        )
    finally:
        conn.close()


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost:8501/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "http://192.168.1.1/",
        "http://[::1]/",
        "file:///etc/passwd",
        "gopher://example.com/",
    ],
)
def test_ssrf_guard_blocks_internal(url):
    from company_research import _is_public_url

    assert _is_public_url(url) is False


def test_ssrf_guard_allows_public_ip():
    from company_research import _is_public_url

    assert _is_public_url("https://8.8.8.8/") is True


def test_pinned_fetch_refuses_rebinding_to_internal(monkeypatch):
    import socket

    import company_research

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))],
    )
    assert company_research._safe_get("https://attacker-rebind.example/") is None


@pytest.mark.network
def test_pinned_fetch_real_https_with_cert_check():
    import company_research

    r = company_research._safe_get("https://example.com/")
    assert r is not None and r.status_code == 200 and "example" in r.text.lower()


def test_guest_gets_two_heavy_rebuilds_but_keeps_normal_calls(tmp_analytics, monkeypatch):
    import streamlit
    import streamlit.runtime.scriptrunner as sr

    import analytics
    import claude_ai

    monkeypatch.setattr(sr, "get_script_run_ctx", lambda: object())
    monkeypatch.setattr(streamlit, "session_state", {"is_guest": True, "active_user_id": 42})
    monkeypatch.setattr(analytics, "request_source", lambda: "local")
    assert claude_ai._ai_quota_block(heavy=True) is None
    assert claude_ai._ai_quota_block(heavy=True) is None
    msg = claude_ai._ai_quota_block(heavy=True)
    assert msg and "rebuild" in msg
    assert claude_ai._ai_quota_block() is None
