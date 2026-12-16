"""Private, expiring guest sandboxes so people can try CareerIQ without an account.

Each guest is a separate user (see auth.create_guest_user) seeded with sample data. Guests are
deleted with all their data after GUEST_TTL_HOURS unless converted to a real account.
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
    ],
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
    """Delete every row and file the user owns. Returns False if any store failed."""
    if not auth.is_guest(user_id):
        _log.error("refusing to purge non-guest user_id=%s", user_id)
        return False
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
            conn.execute(f"DELETE FROM ai_quota WHERE bucket={db.P}", (f"u:{user_id}",))
            conn.commit()
        finally:
            conn.close()
        import ab_testing

        conn = ab_testing._connect()
        try:
            conn.execute("DELETE FROM ab_applications WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM resume_versions WHERE user_id=?", (user_id,))
            conn.commit()
        finally:
            conn.close()
        import job_alerts

        try:
            os.remove(job_alerts._config_file(user_id=user_id))
        except FileNotFoundError:
            pass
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
