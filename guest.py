"""User-data lifecycle: guest sandboxes, account export, account deletion.

Each guest is a separate user (see auth.create_guest_user) seeded with sample data. Guests are
deleted with all their data after GUEST_TTL_HOURS unless converted to a real account. _STORES is
the single list of where a user's data lives; export and deletion both walk it.
"""

import logging
import os
from pathlib import Path

import auth
import db

GUEST_TTL_HOURS = float(os.getenv("GUEST_TTL_HOURS", "24"))
_log = logging.getLogger(__name__)
_DIR = Path(__file__).parent

# Every store that holds per-user rows. tests/test_guest.py checks this stays complete.
_STORES = {
    _DIR / "applications.db": [
        "applications",
        "followup_schedule",
        "scanner_runs",
        "resume_versions",
        "contacts",
        "user_profiles",
        "career_facts",
    ],
    # Children first: ab_applications references ab_versions.
    _DIR / "ab_testing.db": ["ab_applications", "ab_versions"],
    _DIR / "analytics.db": ["events"],
    _DIR / "eval_results.db": ["eval_results"],
}


def create_guest(source: str = "") -> dict:
    try:
        purge_expired()
    except Exception:
        _log.exception("guest purge failed during guest creation")
    res = auth.create_guest_user(source)
    if not res["ok"]:
        return res
    uid = res["user_id"]
    try:
        import demo_seed
        import profile_store
        from utils import DEMO_RESUME_TEXT

        demo_seed.seed(uid)
        profile_store.set_resume_text(DEMO_RESUME_TEXT, user_id=uid)
    except Exception:
        _log.exception("guest seed failed for user_id=%s", uid)
    return res


def purge_user_data(user_id: int) -> bool:
    """Delete everything a guest owns. Refuses real accounts (those go through delete_account)."""
    if not auth.is_guest(user_id):
        _log.error("refusing to purge non-guest user_id=%s", user_id)
        return False
    return _erase_all(user_id)


def _ensure_stores():
    # Several stores create their tables on first import. On a fresh deploy a user can
    # export or delete before ever touching (say) A/B testing, so make every table exist.
    import ab_testing
    import analytics
    import career_hub
    import eval_engine
    import profile_store
    import tracker

    tracker.init_db()
    tracker._init_contacts()
    tracker._init_resume_vault()
    profile_store.init_profiles()
    analytics._init()
    eval_engine._init()
    ab_testing._init()
    career_hub.init()


def _erase_all(user_id: int) -> bool:
    """Delete every row and file the user owns. Returns False if any store failed."""
    _ensure_stores()
    ok = True
    for path, tables in _STORES.items():
        conn = db.connect(path)
        try:
            for table in tables:
                conn.execute(f"DELETE FROM {table} WHERE user_id={db.P}", (user_id,))
                conn.commit()
        except Exception:
            ok = False
            _log.exception("guest purge failed in %s for user_id=%s", path.name, user_id)
        finally:
            conn.close()
    try:
        import analytics

        conn = analytics._conn()
        try:
            for bucket in (f"u:{user_id}", f"heavy:u:{user_id}"):
                conn.execute(f"DELETE FROM ai_quota WHERE bucket={db.P}", (bucket,))
            conn.commit()
        finally:
            conn.close()
        import job_alerts

        job_alerts.delete_config(user_id=user_id)
    except Exception:
        ok = False
        _log.exception("guest purge failed for user_id=%s", user_id)
    return ok


def purge_expired() -> int:
    purged = 0
    for uid in auth.expired_guest_ids(GUEST_TTL_HOURS):
        # Claim first: once marked, convert_guest refuses, so a guest converting at this moment
        # either wins (claim fails, data kept) or loses (conversion refused) — never half of each.
        if not auth.claim_guest_for_purge(uid):
            continue
        if purge_user_data(uid):
            auth.delete_user_row(uid)
            purged += 1
    if purged:
        _log.info("purged %d expired guest accounts", purged)
    return purged


def hours_left(user_id: int) -> float:
    age = auth.account_age_hours(user_id) or 0.0
    return max(0.0, GUEST_TTL_HOURS - age)


def export_user_data(user_id: int) -> dict:
    """Everything stored about the user, for the 'download my data' button."""
    import json

    import job_alerts

    _ensure_stores()
    out: dict = {}
    for path, tables in _STORES.items():
        conn = db.connect(path)
        try:
            for table in tables:
                rows = conn.execute(
                    f"SELECT * FROM {table} WHERE user_id={db.P}", (user_id,)
                ).fetchall()
                out[table] = [dict(r) for r in rows]
        finally:
            conn.close()
    out["alert_config"] = job_alerts.load_config(user_id=user_id)
    u = auth.get_user(user_id) or {}
    out["account"] = {k: u.get(k) for k in ("id", "email", "name", "created_at")}
    return json.loads(json.dumps(out, default=str))


def delete_account(user_id: int, password: str, source: str = "") -> dict:
    """Permanently delete a real account and all its data after re-checking the password."""
    u = auth.get_user(user_id)
    if not u or auth.is_guest(user_id):
        return {"ok": False, "error": "No account to delete."}
    if not auth.login(u["email"], password, source=source)["ok"]:
        return {"ok": False, "error": "Password is incorrect."}
    if not _erase_all(user_id):
        return {
            "ok": False,
            "error": "Some data could not be deleted. Your account is still active so you can try again.",
        }
    auth.delete_account_row(user_id)
    return {"ok": True}
