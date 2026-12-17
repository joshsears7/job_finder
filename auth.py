"""
auth.py
-------
Lightweight multi-user auth for CareerIQ.
Passwords hashed with bcrypt. Backward-compatible with legacy SHA256 hashes.
Works with SQLite locally and PostgreSQL on cloud (via db.py).
"""

import hashlib
import hmac
import logging
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import bcrypt
import jwt

import db

# ── JWT config ────────────────────────────────────────────────────
_JWT_ALGORITHM = "HS256"
_JWT_TTL_DAYS = 7


def _jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError(
            "JWT_SECRET is not set. Add a random 32-char hex string to your .env file. "
            'Generate one with: python3 -c "import secrets; print(secrets.token_hex(32))"'
        )
    return secret


def _pwd_fingerprint(user_id: int) -> str | None:
    conn = _conn()
    try:
        row = conn.execute(f"SELECT pwd_hash FROM users WHERE id={db.P}", (user_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    import hashlib

    return hashlib.sha256(dict(row)["pwd_hash"].encode()).hexdigest()[:16]


def create_token(user_id: int, name: str) -> str:
    """Issue a signed JWT valid for 7 days, bound to the current password: changing the
    password (or deleting the account) invalidates every token issued before it."""
    payload = {
        "sub": str(user_id),
        "name": name,
        "pv": _pwd_fingerprint(user_id),
        "exp": datetime.now(UTC) + timedelta(days=_JWT_TTL_DAYS),
    }
    return jwt.encode(payload, _jwt_secret(), algorithm=_JWT_ALGORITHM)


def token_still_valid(payload: dict) -> bool:
    try:
        uid = int(payload["sub"])
    except (KeyError, ValueError):
        return False
    current = _pwd_fingerprint(uid)
    return current is not None and payload.get("pv") == current


def decode_token(token: str) -> dict:
    """Decode and verify a JWT. Returns payload dict or raises jwt.PyJWTError."""
    return jwt.decode(token, _jwt_secret(), algorithms=[_JWT_ALGORITHM])


_SQLITE_PATH = Path(__file__).parent / "users.db"
DEMO_EMAIL = "demo@careeriq.app"
DEMO_PASSWORD = os.getenv("DEMO_PASSWORD", "demo1234")


def _conn():
    return db.connect(_SQLITE_PATH)


def _init():
    with _conn() as c:
        db.create_table(
            c,
            """
            CREATE TABLE IF NOT EXISTS users (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                email      TEXT UNIQUE NOT NULL,
                name       TEXT NOT NULL,
                pwd_hash   TEXT NOT NULL,
                salt       TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now'))
            )
        """,
        )


_init()

# Login throttling is keyed on (email, source) so an attacker's failed guesses don't lock the
# real owner out from their own device; the per-email ceiling is a backstop against guessing
# spread across many sources. `source` is a hashed client IP (spoofable, so never the only control).
_PER_SOURCE_FAILURES = 5
_PER_SOURCE_WINDOW_MIN = 15
_PER_EMAIL_FAILURES = 50
_PER_EMAIL_WINDOW_MIN = 60
_REG_PER_SOURCE_PER_DAY = int(os.getenv("REGISTRATIONS_PER_SOURCE_PER_DAY", "3"))
# Flood backstop only: spend is already capped by the global AI bucket, so a low global cap
# would mostly let an attacker block real sign-ups.
_REG_GLOBAL_PER_HOUR = int(os.getenv("REGISTRATIONS_PER_HOUR", "500"))
_throttle_lock = threading.Lock()


def _init_throttle_tables():
    with _conn() as c:
        db.create_table(
            c,
            """
            CREATE TABLE IF NOT EXISTS login_failures (
                id     INTEGER PRIMARY KEY AUTOINCREMENT,
                email  TEXT NOT NULL,
                ts     TEXT NOT NULL,
                source TEXT DEFAULT ''
            )
        """,
        )
        db.add_column_if_missing(c, "login_failures", "source", "TEXT DEFAULT ''")
        db.create_table(
            c,
            """
            CREATE TABLE IF NOT EXISTS registrations (
                id     INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                ts     TEXT NOT NULL
            )
        """,
        )


_init_throttle_tables()


def _ago(minutes: int) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat()


def _count(conn, sql: str, params: tuple) -> int:
    row = conn.execute(sql, params).fetchone()
    return dict(row)["cnt"] if row else 0


def _hash_bcrypt(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=12)).decode()


def _verify(password: str, stored_hash: str, salt: str) -> bool:
    if stored_hash.startswith(("$2b$", "$2a$")):
        return bcrypt.checkpw(password.encode(), stored_hash.encode())
    # Legacy SHA256 path — constant-time comparison prevents timing attacks
    computed = hashlib.sha256(f"{salt}{password}".encode()).hexdigest()
    return hmac.compare_digest(computed, stored_hash)


def register(email: str, name: str, password: str, source: str = "") -> dict:
    """Returns {ok, error, user_id}"""
    email = email.strip().lower()
    source = source or "unknown"
    if not email or not password or not name:
        return {"ok": False, "error": "All fields required."}
    if len(password) < 8:
        return {"ok": False, "error": "Password must be at least 8 characters."}
    # The guest domain marks accounts for deletion after 24h; a real signup must never get it.
    if "@" not in email or len(email) > 254 or len(name) > 100 or is_guest_email(email):
        return {"ok": False, "error": "Enter a valid email and name."}
    pwd_hash = _hash_bcrypt(password)
    conn = _conn()
    try:
        with _throttle_lock:
            # New accounts each get an AI allowance, so account creation itself is rate limited
            # server-side (per source, plus a global hourly cap that spoofed sources can't dodge).
            if (
                _count(
                    conn,
                    f"SELECT COUNT(*) AS cnt FROM registrations WHERE source={db.P} AND ts >= {db.P}",
                    (source, _ago(24 * 60)),
                )
                >= _REG_PER_SOURCE_PER_DAY
            ):
                return {"ok": False, "error": "Too many accounts created — try again tomorrow."}
            if (
                _count(
                    conn,
                    f"SELECT COUNT(*) AS cnt FROM registrations WHERE ts >= {db.P} AND source NOT LIKE {db.P}",
                    (_ago(60), "guest:%"),
                )
                >= _REG_GLOBAL_PER_HOUR
            ):
                return {"ok": False, "error": "Sign-ups are busy right now — try again in an hour."}
            user_id = db.insert_returning(
                conn,
                f"INSERT INTO users (email, name, pwd_hash, salt) VALUES ({db.P},{db.P},{db.P},{db.P})",
                (email, name, pwd_hash, "bcrypt"),
            )
            conn.execute(
                f"INSERT INTO registrations (source, ts) VALUES ({db.P},{db.P})",
                (source, datetime.now(UTC).isoformat()),
            )
            conn.commit()
        return {"ok": True, "user_id": user_id, "name": name}
    except Exception as e:
        err = str(e).lower()
        if "unique" in err or "duplicate" in err or "integrity" in err:
            return {"ok": False, "error": "An account with that email already exists."}
        return {"ok": False, "error": "Registration failed — please try again."}
    finally:
        conn.close()


def login(email: str, password: str, source: str = "") -> dict:
    """Returns {ok, error, user_id, name}"""
    email = email.strip().lower()
    source = source or "unknown"
    locked = {"ok": False, "error": "Too many failed attempts — try again in 15 minutes."}
    conn = _conn()
    try:
        with _throttle_lock:
            conn.execute(
                f"DELETE FROM login_failures WHERE ts < {db.P}", (_ago(_PER_EMAIL_WINDOW_MIN),)
            )
            if (
                _count(
                    conn,
                    f"SELECT COUNT(*) AS cnt FROM login_failures WHERE email={db.P} AND source={db.P} AND ts >= {db.P}",
                    (email, source, _ago(_PER_SOURCE_WINDOW_MIN)),
                )
                >= _PER_SOURCE_FAILURES
                or _count(
                    conn,
                    f"SELECT COUNT(*) AS cnt FROM login_failures WHERE email={db.P} AND ts >= {db.P}",
                    (email, _ago(_PER_EMAIL_WINDOW_MIN)),
                )
                >= _PER_EMAIL_FAILURES
            ):
                conn.commit()
                return locked
            row = conn.execute(
                f"SELECT id, name, pwd_hash, salt FROM users WHERE email={db.P}", (email,)
            ).fetchone()
            row = dict(row) if row else None
            # Reserve the failure before the slow bcrypt check so concurrent guesses can't all
            # pass the count; it is removed again on success. Unknown emails aren't recorded.
            failure_id = None
            if row:
                failure_id = db.insert_returning(
                    conn,
                    f"INSERT INTO login_failures (email, ts, source) VALUES ({db.P},{db.P},{db.P})",
                    (email, datetime.now(UTC).isoformat(), source),
                )
            conn.commit()
        if not row or not _verify(password, row["pwd_hash"], row["salt"]):
            return {"ok": False, "error": "Invalid email or password."}
        with _throttle_lock:
            conn.execute(
                f"DELETE FROM login_failures WHERE email={db.P} AND source={db.P}", (email, source)
            )
            if failure_id is not None:
                conn.execute(f"DELETE FROM login_failures WHERE id={db.P}", (failure_id,))
            conn.commit()
    finally:
        conn.close()
    return {"ok": True, "user_id": row["id"], "name": row["name"]}


def account_age_hours(user_id: int) -> float | None:
    conn = _conn()
    try:
        row = conn.execute(f"SELECT created_at FROM users WHERE id={db.P}", (user_id,)).fetchone()
    finally:
        conn.close()
    if not row or not dict(row).get("created_at"):
        return None
    return (datetime.now(UTC) - _parse_ts(dict(row)["created_at"])).total_seconds() / 3600


def _parse_ts(value) -> datetime:
    # SQLite stores naive UTC ("2026-12-16 14:12:33"); Postgres NOW() cast to TEXT keeps the
    # session offset ("2026-12-16 09:12:33.12-05"), which must not be dropped.
    if isinstance(value, str):
        value = datetime.fromisoformat(value.strip().replace(" ", "T"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value


# ── Guest accounts ────────────────────────────────────────────────
# A guest is a real, isolated user row with an unusable login. It exists so people can try the
# app without signing up and without sharing a sandbox with other visitors.
GUEST_DOMAIN = "guest.careeriq.invalid"
_GUESTS_PER_SOURCE_PER_DAY = int(os.getenv("GUESTS_PER_SOURCE_PER_DAY", "20"))
_GUESTS_GLOBAL_PER_HOUR = int(os.getenv("GUESTS_PER_HOUR", "300"))


def is_guest_email(email: str | None) -> bool:
    return bool(email) and email.endswith("@" + GUEST_DOMAIN)


def is_guest(user_id: int) -> bool:
    u = get_user(user_id)
    return bool(u) and is_guest_email(u["email"])


def create_guest_user(source: str = "") -> dict:
    import secrets

    source = f"guest:{source or 'unknown'}"
    email = f"guest-{secrets.token_hex(8)}@{GUEST_DOMAIN}"
    unusable = _hash_bcrypt(secrets.token_urlsafe(32))
    conn = _conn()
    try:
        with _throttle_lock:
            if (
                _count(
                    conn,
                    f"SELECT COUNT(*) AS cnt FROM registrations WHERE source={db.P} AND ts >= {db.P}",
                    (source, _ago(24 * 60)),
                )
                >= _GUESTS_PER_SOURCE_PER_DAY
                or _count(
                    conn,
                    f"SELECT COUNT(*) AS cnt FROM registrations WHERE source LIKE {db.P} AND ts >= {db.P}",
                    ("guest:%", _ago(60)),
                )
                >= _GUESTS_GLOBAL_PER_HOUR
            ):
                return {"ok": False, "error": "Guest access is busy right now — try again later."}
            user_id = db.insert_returning(
                conn,
                f"INSERT INTO users (email, name, pwd_hash, salt) VALUES ({db.P},{db.P},{db.P},{db.P})",
                (email, "Guest", unusable, "bcrypt"),
            )
            conn.execute(
                f"INSERT INTO registrations (source, ts) VALUES ({db.P},{db.P})",
                (source, datetime.now(UTC).isoformat()),
            )
            conn.commit()
    finally:
        conn.close()
    return {"ok": True, "user_id": user_id, "name": "Guest"}


def convert_guest(user_id: int, email: str, name: str, password: str, source: str = "") -> dict:
    """Turn a guest into a normal account in place, keeping everything they made."""
    if not is_guest(user_id):
        return {"ok": False, "error": "This session is not a guest session."}
    email = email.strip().lower()
    source = source or "unknown"
    if not email or not password or not name:
        return {"ok": False, "error": "All fields required."}
    if len(password) < 8:
        return {"ok": False, "error": "Password must be at least 8 characters."}
    if "@" not in email or len(email) > 254 or len(name) > 100 or is_guest_email(email):
        return {"ok": False, "error": "Enter a valid email and name."}
    pwd_hash = _hash_bcrypt(password)
    conn = _conn()
    try:
        with _throttle_lock:
            if (
                _count(
                    conn,
                    f"SELECT COUNT(*) AS cnt FROM registrations WHERE source={db.P} AND ts >= {db.P}",
                    (source, _ago(24 * 60)),
                )
                >= _REG_PER_SOURCE_PER_DAY
            ):
                return {"ok": False, "error": "Too many accounts created — try again tomorrow."}
            if (
                _count(
                    conn,
                    f"SELECT COUNT(*) AS cnt FROM registrations WHERE ts >= {db.P} AND source NOT LIKE {db.P}",
                    (_ago(60), "guest:%"),
                )
                >= _REG_GLOBAL_PER_HOUR
            ):
                return {"ok": False, "error": "Sign-ups are busy right now — try again shortly."}
            if conn.execute(f"SELECT id FROM users WHERE email={db.P}", (email,)).fetchone():
                return {"ok": False, "error": "An account with that email already exists."}
            cur = conn.execute(
                f"UPDATE users SET email={db.P}, name={db.P}, pwd_hash={db.P}, salt={db.P} "
                f"WHERE id={db.P} AND email LIKE {db.P} AND name <> {db.P}",
                (email, name, pwd_hash, "bcrypt", user_id, "%@" + GUEST_DOMAIN, _PURGING),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return {"ok": False, "error": "This guest session has expired."}
            conn.execute(
                f"INSERT INTO registrations (source, ts) VALUES ({db.P},{db.P})",
                (source, datetime.now(UTC).isoformat()),
            )
            conn.commit()
    finally:
        conn.close()
    return {"ok": True, "user_id": user_id, "name": name}


def expired_guest_ids(ttl_hours: float, limit: int = 200) -> list[int]:
    conn = _conn()
    try:
        rows = conn.execute(
            f"SELECT id, created_at FROM users WHERE email LIKE {db.P} ORDER BY id LIMIT {db.P}",
            ("%@" + GUEST_DOMAIN, limit * 5),
        ).fetchall()
    finally:
        conn.close()
    cutoff = datetime.now(UTC) - timedelta(hours=ttl_hours)
    out = [dict(r)["id"] for r in rows if _parse_ts(dict(r)["created_at"]) < cutoff]
    return out[:limit]


_PURGING = "__purging__"


def claim_guest_for_purge(user_id: int) -> bool:
    """Atomically mark a guest as being purged so it can no longer be converted. A failed
    purge leaves the mark in place and the next pass retries."""
    conn = _conn()
    try:
        cur = conn.execute(
            f"UPDATE users SET name={db.P} WHERE id={db.P} AND email LIKE {db.P}",
            (_PURGING, user_id, "%@" + GUEST_DOMAIN),
        )
        conn.commit()
        return cur.rowcount == 1
    finally:
        conn.close()


def session_user_valid(user_id: int) -> bool:
    u = get_user(user_id)
    return bool(u) and u["name"] != _PURGING


def delete_user_row(user_id: int):
    conn = _conn()
    try:
        conn.execute(
            f"DELETE FROM users WHERE id={db.P} AND email LIKE {db.P}",
            (user_id, "%@" + GUEST_DOMAIN),
        )
        conn.commit()
    finally:
        conn.close()


def ensure_demo_user() -> dict:
    """Return {ok, user_id, name} for the shared demo account, creating it if needed."""
    conn = _conn()
    row = conn.execute(f"SELECT id, name FROM users WHERE email={db.P}", (DEMO_EMAIL,)).fetchone()
    if row:
        conn.close()
        row = dict(row)
        try:
            import demo_seed

            demo_seed.seed(row["id"])
        except Exception:
            logging.getLogger(__name__).warning("suppressed error", exc_info=True)
        return {"ok": True, "user_id": row["id"], "name": row["name"]}
    user_id = db.insert_returning(
        conn,
        f"INSERT INTO users (email, name, pwd_hash, salt) VALUES ({db.P},{db.P},{db.P},{db.P})",
        (DEMO_EMAIL, "Alex Rivera", _hash_bcrypt(DEMO_PASSWORD), "bcrypt"),
    )
    conn.commit()
    conn.close()
    try:
        import demo_seed

        demo_seed.seed(user_id)
    except Exception:
        logging.getLogger(__name__).warning("suppressed error", exc_info=True)
    return {"ok": True, "user_id": user_id, "name": "Alex Rivera"}


def change_password(user_id: int, current: str, new: str, source: str = "") -> dict:
    u = get_user(user_id)
    if not u or is_guest_email(u["email"]):
        return {"ok": False, "error": "No password to change on this account."}
    if len(new) < 8:
        return {"ok": False, "error": "New password must be at least 8 characters."}
    # login() gives this the same brute-force throttling as the sign-in form.
    if not login(u["email"], current, source=source)["ok"]:
        return {"ok": False, "error": "Current password is incorrect."}
    conn = _conn()
    try:
        conn.execute(
            f"UPDATE users SET pwd_hash={db.P}, salt={db.P} WHERE id={db.P}",
            (_hash_bcrypt(new), "bcrypt", user_id),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ok": True}


def delete_account_row(user_id: int):
    conn = _conn()
    try:
        conn.execute(f"DELETE FROM users WHERE id={db.P}", (user_id,))
        conn.commit()
    finally:
        conn.close()


def registration_sources(hours: int = 24) -> dict:
    """How many distinct client sources signed up recently. If Streamlit Cloud hides client IPs,
    every row shares one source and per-source limits act as one global limit."""
    conn = _conn()
    try:
        rows = conn.execute(
            f"SELECT source FROM registrations WHERE ts >= {db.P}", (_ago(hours * 60),)
        ).fetchall()
    finally:
        conn.close()
    srcs = [dict(r)["source"].removeprefix("guest:") for r in rows]
    return {"signups": len(srcs), "distinct_sources": len(set(srcs))}


def is_admin(user_id: int) -> bool:
    # By id, not email: an email that hasn't registered yet could be claimed by anyone.
    ids = {x.strip() for x in os.getenv("ADMIN_USER_IDS", "").split(",") if x.strip()}
    return str(user_id) in ids


def get_user(user_id: int) -> dict | None:
    conn = _conn()
    row = conn.execute(f"SELECT id, email, name FROM users WHERE id={db.P}", (user_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def user_count() -> int:
    conn = _conn()
    row = conn.execute("SELECT COUNT(*) as cnt FROM users").fetchone()
    conn.close()
    return row["cnt"] if row else 0
