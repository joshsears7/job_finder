"""
job_alerts.py
-------------
Save job alert configs and send ntfy push notifications when
new matching jobs appear above a fit-score threshold.

Runs per user from background_scanner.py's watch loop (com.careerriq.scanner LaunchAgent).

Manual run:
    python job_alerts.py [user_id]
"""

import html as _html
import json
import logging
import os
import smtplib
import sys
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests

import db

# Configs live in the database: Streamlit Cloud does not keep runtime files, so the old
# per-user JSON files vanished on every restart. Files found on disk are imported once.
_SQLITE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "applications.db")
_CONFIG_DIR = os.path.dirname(os.path.abspath(__file__))
# Legacy single-user file kept for backwards-compat migration on first load
_LEGACY_CONFIG_FILE = os.path.join(_CONFIG_DIR, "job_alerts_config.json")


def _config_file(*, user_id: int) -> str:
    return os.path.join(_CONFIG_DIR, f"job_alerts_config_{user_id}.json")


# ── Config helpers ────────────────────────────────────────────────


_DEFAULT = {"alerts": [], "ntfy_topic": "", "resume_text": "", "seen_ids": [], "last_run": None}


def _conn():
    conn = db.connect(_SQLITE_PATH)
    db.create_table(
        conn,
        """CREATE TABLE IF NOT EXISTS alert_configs (
            user_id    INTEGER NOT NULL UNIQUE,
            config     TEXT NOT NULL,
            updated_at TEXT
        )""",
    )
    conn.commit()
    return conn


def _legacy_file_config(user_id: int) -> dict | None:
    for path in (_config_file(user_id=user_id), _LEGACY_CONFIG_FILE if user_id == 1 else None):
        if path and os.path.exists(path):
            try:
                with open(path) as f:
                    return json.load(f)
            except (json.JSONDecodeError, OSError):
                return None
    return None


def load_config(*, user_id: int) -> dict:
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT config FROM alert_configs WHERE user_id=?", (user_id,)
        ).fetchone()
    finally:
        conn.close()
    if row:
        return {**_DEFAULT, **json.loads(dict(row)["config"])}
    legacy = _legacy_file_config(user_id)
    if legacy is not None:
        save_config(legacy, user_id=user_id)
        return {**_DEFAULT, **legacy}
    return dict(_DEFAULT, alerts=[], seen_ids=[])


def save_config(config: dict, *, user_id: int):
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO alert_configs (user_id, config, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET config=excluded.config, updated_at=excluded.updated_at",
            (user_id, json.dumps(config), datetime.now().isoformat()),
        )
        conn.commit()
    finally:
        conn.close()


def delete_config(*, user_id: int):
    conn = _conn()
    try:
        conn.execute("DELETE FROM alert_configs WHERE user_id=?", (user_id,))
        conn.commit()
    finally:
        conn.close()
    try:
        os.remove(_config_file(user_id=user_id))
    except FileNotFoundError:
        pass


def add_alert(role: str, cities: list, min_score: int = 60, *, user_id: int):
    config = load_config(user_id=user_id)
    # Remove duplicate
    config["alerts"] = [
        a for a in config["alerts"] if not (a["role"] == role and a["cities"] == cities)
    ]
    config["alerts"].append({"role": role, "cities": cities, "min_score": min_score})
    save_config(config, user_id=user_id)


def remove_alert(role: str, cities: list, *, user_id: int):
    config = load_config(user_id=user_id)
    config["alerts"] = [
        a for a in config["alerts"] if not (a["role"] == role and a["cities"] == cities)
    ]
    save_config(config, user_id=user_id)


def set_ntfy_topic(topic: str, *, user_id: int):
    config = load_config(user_id=user_id)
    config["ntfy_topic"] = topic
    save_config(config, user_id=user_id)


def set_resume_text(text: str, *, user_id: int):
    config = load_config(user_id=user_id)
    config["resume_text"] = text
    save_config(config, user_id=user_id)


def set_alert_email(email: str, *, user_id: int):
    config = load_config(user_id=user_id)
    config["alert_email"] = email
    save_config(config, user_id=user_id)


# ── Email sender (SendGrid SMTP or any SMTP provider) ─────────────


def send_email(to_addr: str, subject: str, body_html: str) -> bool:
    api_key = os.getenv("SENDGRID_API_KEY", "")
    if not api_key or not to_addr:
        return False
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = "CareerIQ Alerts <alerts@careerriq.app>"
        msg["To"] = to_addr
        msg.attach(MIMEText(body_html, "html"))

        with smtplib.SMTP("smtp.sendgrid.net", 587, timeout=10) as server:
            server.starttls()
            server.login("apikey", api_key)
            server.sendmail(msg["From"], [to_addr], msg.as_string())
        return True
    except Exception:
        return False


def test_email(to_addr: str) -> bool:
    return send_email(
        to_addr,
        "CareerIQ Alerts — Connected!",
        "<h2>Job alerts are live.</h2><p>You'll receive an email when new matching jobs appear above your fit score threshold.</p>",
    )


# ── ntfy sender ───────────────────────────────────────────────────


def send_ntfy(topic: str, title: str, body: str, url: str = "") -> bool:
    if not topic:
        return False
    # JSON publish, not header fields: a title in an HTTP header failed on any non-Latin-1
    # character (em dash, umlaut, emoji) and is a header-injection surface.
    payload = {"topic": topic, "title": title, "message": body, "tags": ["briefcase"]}
    if str(url).startswith(("https://", "http://")):
        payload["click"] = url
    try:
        r = requests.post("https://ntfy.sh/", json=payload, timeout=8)
        return r.status_code < 300
    except requests.RequestException:
        logging.getLogger(__name__).warning("ntfy send failed", exc_info=True)
        return False


def test_ntfy(topic: str) -> bool:
    """Send a test notification to verify setup."""
    return send_ntfy(
        topic,
        "CareerIQ Alerts — Connected!",
        "Job alerts are set up. You'll get notified when new matching jobs appear.",
    )


def _alert_send_allowed(user_id: int, kind: str, per_day: int) -> bool:
    import analytics

    return analytics.consume_quota([(f"{kind}:{user_id}", per_day)]) is None


# ── Main runner ───────────────────────────────────────────────────


def run_alerts(*, user_id: int) -> dict:
    """
    Fetch jobs for each saved alert, score them, and push
    ntfy notifications for new jobs above threshold.
    Returns summary dict.
    """
    from job_fetcher import fetch_jobs_multicity
    from scorer import scam_flags, score_job

    config = load_config(user_id=user_id)
    topic = config.get("ntfy_topic", "")
    alert_email = config.get("alert_email", "")
    # Only ever mail the account's own login address: an arbitrary recipient would turn the
    # server's SendGrid key into a spam relay. Older configs may hold another address.
    import auth

    account = auth.get_user(user_id) or {}
    if alert_email and alert_email.strip().lower() != (account.get("email") or "").lower():
        alert_email = ""
    resume_text = config.get("resume_text", "")
    if not resume_text:
        import profile_store

        resume_text = profile_store.get_resume_text(user_id=user_id)
    alerts = config.get("alerts", [])
    seen_order = list(config.get("seen_ids", []))
    attempts = dict(config.get("alert_attempts", {}))
    seen_ids = set(seen_order)

    if not alerts:
        return {"sent": 0, "checked": 0, "error": "No alerts configured."}
    if not topic and not alert_email:
        return {"sent": 0, "checked": 0, "error": "No ntfy topic or alert email set."}

    sent = 0
    checked = 0

    for alert in alerts:
        role = alert.get("role", "")
        cities = alert.get("cities", [])
        min_score = alert.get("min_score", 60)
        if not role or not cities:
            continue

        jobs = fetch_jobs_multicity(role, cities, num_per_city=8)
        for j in jobs:
            checked += 1
            jid = j["id"]
            if jid in seen_ids:
                continue
            if scam_flags(j):
                seen_ids.add(jid)
                seen_order.append(jid)
                continue

            score = score_job(resume_text, j["description"]) if resume_text else 0
            if not (score >= min_score or not resume_text):
                seen_ids.add(jid)
                seen_order.append(jid)
                continue
            sal = ""
            if j.get("salary_min") and j.get("salary_max"):
                sal = f"\n💰 ${int(j['salary_min']):,}–${int(j['salary_max']):,}"
            body = (
                f"{j['company']} · {j['location']}\n"
                f"📊 Fit: {score}%  ·  {j['source']}{sal}\n"
                f"{j.get('description', '')[:120]}…"
            )
            notified = False
            tried = False
            if topic and _alert_send_allowed(user_id, "alertntfy", 50):
                tried = True
                notified = send_ntfy(
                    topic, f"New: {j['title']} @ {j['company']}", body, j.get("url", "")
                )
            if alert_email and _alert_send_allowed(user_id, "alertmail", 20):
                tried = True
                _raw_url = j.get("url", "")
                job_url = _raw_url if str(_raw_url).startswith(("https://", "http://")) else ""
                _e = _html.escape
                email_html = (
                    f"<h2 style='color:#2563eb'>{_e(j['title'])} @ {_e(j['company'])}</h2>"
                    f"<p><b>Location:</b> {_e(j['location'])} &nbsp;|&nbsp; "
                    f"<b>Fit Score:</b> {score}% &nbsp;|&nbsp; "
                    f"<b>Source:</b> {_e(j['source'])}</p>"
                    + (
                        f"<p><b>Salary:</b> ${int(j['salary_min']):,}–${int(j['salary_max']):,}</p>"
                        if j.get("salary_min") and j.get("salary_max")
                        else ""
                    )
                    + f"<p>{_e(j.get('description', '')[:300])}…</p>"
                    + (
                        f"<p><a href='{_e(job_url, quote=True)}'>View Job →</a></p>"
                        if job_url
                        else ""
                    )
                )
                email_ok = send_email(
                    alert_email,
                    f"CareerIQ: {_e(j['title'])} @ {_e(j['company'])} ({score}% match)",
                    email_html,
                )
                notified = notified or email_ok
            if notified:
                sent += 1
            elif tried:
                attempts[jid] = attempts.get(jid, 0) + 1
            # Seen once delivered, or after 3 failed sends (a permanent failure must not retry
            # forever and spend the daily cap). Skipped only for the cap: not an attempt.
            if notified or attempts.get(jid, 0) >= 3:
                seen_ids.add(jid)
                seen_order.append(jid)
                attempts.pop(jid, None)

    # Re-read before saving: the user may have edited alerts or the topic during this run.
    latest = load_config(user_id=user_id)
    latest["seen_ids"] = seen_order[-3000:]
    latest["alert_attempts"] = dict(list(attempts.items())[-500:])
    latest["last_run"] = datetime.now().isoformat()
    save_config(latest, user_id=user_id)

    return {"sent": sent, "checked": checked, "error": None}


# ── Cron entrypoint ───────────────────────────────────────────────

if __name__ == "__main__":
    result = run_alerts(user_id=int(sys.argv[1]) if len(sys.argv) > 1 else 1)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    if result["error"]:
        print(f"[{ts}] ERROR: {result['error']}")
    else:
        print(f"[{ts}] Checked {result['checked']} jobs · Sent {result['sent']} alerts")
