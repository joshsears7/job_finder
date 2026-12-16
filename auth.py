"""
auth.py
-------
Lightweight multi-user auth for CareerIQ.
Passwords hashed with bcrypt. Backward-compatible with legacy SHA256 hashes.
Works with SQLite locally and PostgreSQL on cloud (via db.py).
"""

import hashlib
import hmac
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


def create_token(user_id: int, name: str) -> str:
    """Issue a signed JWT valid for 7 days."""
    payload = {
        "sub": str(user_id),
        "name": name,
        "exp": datetime.now(UTC) + timedelta(days=_JWT_TTL_DAYS),
    }
    return jwt.encode(payload, _jwt_secret(), algorithm=_JWT_ALGORITHM)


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
    if not email or not password or not name:
        return {"ok": False, "error": "All fields required."}
    if len(password) < 8:
        return {"ok": False, "error": "Password must be at least 8 characters."}
    if "@" not in email or len(email) > 254 or len(name) > 100:
        return {"ok": False, "error": "Enter a valid email and name."}
    pwd_hash = _hash_bcrypt(password)
    conn = _conn()
    try:
        with _throttle_lock:
            # New accounts each get an AI allowance, so account creation itself is rate limited
            # server-side (per source, plus a global hourly cap that spoofed sources can't dodge).
            if (
                source
                and _count(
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
                    f"SELECT COUNT(*) AS cnt FROM registrations WHERE ts >= {db.P}",
                    (_ago(60),),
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
                (source or "unknown", datetime.now(UTC).isoformat()),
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
    created = dict(row)["created_at"]
    if isinstance(created, str):
        # SQLite stores naive UTC ("2026-12-16 14:12:33"); Postgres NOW() cast to TEXT keeps the
        # session offset ("2026-12-16 09:12:33.12-05"), which must not be dropped.
        created = datetime.fromisoformat(created.strip().replace(" ", "T"))
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return (datetime.now(UTC) - created).total_seconds() / 3600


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
            pass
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
        pass
    return {"ok": True, "user_id": user_id, "name": "Alex Rivera"}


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
