"""Login lockout, AI spend quotas, SSRF guard."""

import pytest


@pytest.fixture
def tmp_auth(tmp_path, monkeypatch):
    import auth

    monkeypatch.setattr(auth, "_SQLITE_PATH", tmp_path / "users.db")
    auth._init()
    auth._init_login_failures()
    return auth


def test_register_rejects_weak_or_invalid(tmp_auth):
    assert not tmp_auth.register("a@b.co", "A", "short")["ok"]
    assert not tmp_auth.register("not-an-email", "A", "longenough1")["ok"]
    assert tmp_auth.register("a@b.co", "A", "longenough1")["ok"]


def test_login_locks_after_repeated_failures(tmp_auth):
    tmp_auth.register("v@b.co", "Victim", "correct-horse")
    for _ in range(5):
        assert not tmp_auth.login("v@b.co", "wrong-guess")["ok"]
    locked = tmp_auth.login("v@b.co", "correct-horse")
    assert not locked["ok"] and "Too many" in locked["error"]


def test_successful_login_resets_failures(tmp_auth):
    tmp_auth.register("u@b.co", "U", "correct-horse")
    for _ in range(4):
        tmp_auth.login("u@b.co", "nope-nope")
    assert tmp_auth.login("u@b.co", "correct-horse")["ok"]
    for _ in range(4):
        tmp_auth.login("u@b.co", "nope-nope")
    assert tmp_auth.login("u@b.co", "correct-horse")["ok"]


@pytest.fixture
def tmp_analytics(tmp_path, monkeypatch):
    import analytics

    monkeypatch.setattr(analytics, "_SQLITE_PATH", tmp_path / "an.db")
    analytics._init()
    return analytics


def test_ai_quota_per_user(tmp_analytics):
    assert all(tmp_analytics.consume_ai_call(7, 3, 100) is None for _ in range(3))
    assert tmp_analytics.consume_ai_call(7, 3, 100) == "user"
    assert tmp_analytics.consume_ai_call(8, 3, 100) is None


def test_ai_quota_global_ceiling_beats_many_accounts(tmp_analytics):
    for uid in range(10, 15):
        assert tmp_analytics.consume_ai_call(uid, 50, 5) is None
    assert tmp_analytics.consume_ai_call(99, 50, 5) == "global"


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
