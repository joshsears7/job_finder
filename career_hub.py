"""Career hub: the one place CareerIQ's tools leave what they learned about a job, so the
others can use it.

Before this, every tool kept its result in session_state on its own page: the company brief
never reached the interview prep pack or the cover letter, the honest fit assessment vanished
on navigation, and a prep pack was lost at sign-out. Now:

  post(kind, key, data, *, user_id)   a tool publishes a fact (replaces the previous one)
  get(kind, key, *, user_id)          the fact if it is younger than its kind's ttl, else None
  for_job(job, *, user_id)            every live fact for one job (and its company)
  heartbeats()                        per kind: rows and last post, for health_checks.py

Kinds (who posts, who reads, ttl) live in registry.HUB_KINDS. Keys are job_key(job) for facts
about one posting and company_key(name) for facts about an employer, so a search result, a
saved job and a prefilled job all meet on the same key. Per-user, through db.py (Postgres in
the cloud), purged with the account (guest._STORES).
"""

import json
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path

import db

_SQLITE_PATH = Path(__file__).parent / "applications.db"
_lock = threading.Lock()
_DDL = """CREATE TABLE IF NOT EXISTS career_facts (
    user_id   INTEGER NOT NULL,
    fact_key  TEXT NOT NULL,
    kind      TEXT NOT NULL,
    data      TEXT NOT NULL,
    posted_at TEXT NOT NULL,
    PRIMARY KEY (user_id, fact_key, kind)
)"""
_MAX_BYTES = 200_000


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def company_key(company: str) -> str:
    return "co:" + _norm(company)[:120]


def job_key(job: dict) -> str:
    # Company + title, not the source id: the same posting is "saved_12" on Track, a hash on
    # Find Jobs and a prefill dict on Apply.
    return "job:" + _norm(job.get("company", ""))[:80] + "|" + _norm(job.get("title", ""))[:120]


def _connect():
    conn = db.connect(None if db.IS_POSTGRES else _SQLITE_PATH)
    db.create_table(conn, _DDL)
    conn.commit()
    return conn


def init():
    _connect().close()


def _kind(kind: str) -> dict:
    import registry

    if kind not in registry.HUB_KINDS:
        raise KeyError(f"unregistered hub kind {kind!r}: add it to registry.HUB_KINDS")
    return registry.HUB_KINDS[kind]


def post(kind: str, key: str, data, *, user_id: int) -> None:
    _kind(kind)
    payload = json.dumps(data, default=str)
    if len(payload) > _MAX_BYTES:
        raise ValueError(f"hub fact {kind} too large ({len(payload)} bytes)")
    now = datetime.now().isoformat(timespec="seconds")
    with _lock:
        conn = _connect()
        try:
            conn.execute(
                f"DELETE FROM career_facts WHERE user_id={db.P} AND fact_key={db.P} AND kind={db.P}",
                (user_id, key, kind),
            )
            conn.execute(
                f"INSERT INTO career_facts (user_id, fact_key, kind, data, posted_at) "
                f"VALUES ({db.P},{db.P},{db.P},{db.P},{db.P})",
                (user_id, key, kind, payload, now),
            )
            conn.commit()
        finally:
            conn.close()


def get(kind: str, key: str, *, user_id: int):
    ttl_h = _kind(kind)["ttl_hours"]
    conn = _connect()
    try:
        row = conn.execute(
            f"SELECT data, posted_at FROM career_facts WHERE user_id={db.P} AND fact_key={db.P} AND kind={db.P}",
            (user_id, key, kind),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    row = dict(row)
    if datetime.now() - datetime.fromisoformat(row["posted_at"]) > timedelta(hours=ttl_h):
        return None
    return json.loads(row["data"])


def for_job(job: dict, *, user_id: int) -> dict:
    import registry

    out = {}
    for kind, spec in registry.HUB_KINDS.items():
        key = company_key(job.get("company", "")) if spec["key"] == "company" else job_key(job)
        val = get(kind, key, user_id=user_id)
        if val is not None:
            out[kind] = val
    return out


def heartbeats() -> dict:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT kind, COUNT(*) AS n, MAX(posted_at) AS last FROM career_facts GROUP BY kind"
        ).fetchall()
    finally:
        conn.close()
    return {dict(r)["kind"]: {"rows": dict(r)["n"], "last": dict(r)["last"]} for r in rows}
