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
import os
import smtplib
import sys
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests

_CONFIG_DIR = os.path.dirname(os.path.abspath(__file__))
# Legacy single-user file kept for backwards-compat migration on first load
_LEGACY_CONFIG_FILE = os.path.join(_CONFIG_DIR, "job_alerts_config.json")


def _config_file(*, user_id: int) -> str:
    return os.path.join(_CONFIG_DIR, f"job_alerts_config_{user_id}.json")


# ── Config helpers ────────────────────────────────────────────────


def load_config(*, user_id: int) -> dict:
    path = _config_file(user_id=user_id)
    # One-time migration: if the per-user file doesn't exist but the legacy file does,
    # seed from legacy (only for user 1 — the original single-user setup).
    if not os.path.exists(path) and user_id == 1 and os.path.exists(_LEGACY_CONFIG_FILE):
        try:
            import shutil

            shutil.copy2(_LEGACY_CONFIG_FILE, path)
        except OSError:
            pass
    if os.path.exists(path):
        try:
            with open(path) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {
        "alerts": [],
        "ntfy_topic": "",
        "resume_text": "",
        "seen_ids": [],
        "last_run": None,
    }


def save_config(config: dict, *, user_id: int):
    path = _config_file(user_id=user_id)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(config, f, indent=2)
    os.replace(tmp, path)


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
    try:
        headers = {
            "Title": title,
            "Priority": "default",
            "Tags": "briefcase",
        }
        if url:
            headers["Click"] = url
        r = requests.post(
            f"https://ntfy.sh/{topic}",
            data=body.encode("utf-8"),
            headers=headers,
            timeout=8,
        )
        return r.status_code < 300
    except Exception:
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
    from scorer import score_job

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
    seen_ids = set(config.get("seen_ids", []))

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
            seen_ids.add(jid)

            score = score_job(resume_text, j["description"]) if resume_text else 0
            if score >= min_score or not resume_text:
                sal = ""
                if j.get("salary_min") and j.get("salary_max"):
                    sal = f"\n💰 ${int(j['salary_min']):,}–${int(j['salary_max']):,}"
                body = (
                    f"{j['company']} · {j['location']}\n"
                    f"📊 Fit: {score}%  ·  {j['source']}{sal}\n"
                    f"{j.get('description', '')[:120]}…"
                )
                notified = False
                if topic and _alert_send_allowed(user_id, "alertntfy", 50):
                    notified = send_ntfy(
                        topic, f"New: {j['title']} @ {j['company']}", body, j.get("url", "")
                    )
                if alert_email and _alert_send_allowed(user_id, "alertmail", 20):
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

    # Persist seen IDs (keep last 3000)
    config["seen_ids"] = list(seen_ids)[-3000:]
    config["last_run"] = datetime.now().isoformat()
    save_config(config, user_id=user_id)

    return {"sent": sent, "checked": checked, "error": None}


# ── Cron entrypoint ───────────────────────────────────────────────

if __name__ == "__main__":
    result = run_alerts(user_id=int(sys.argv[1]) if len(sys.argv) > 1 else 1)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    if result["error"]:
        print(f"[{ts}] ERROR: {result['error']}")
    else:
        print(f"[{ts}] Checked {result['checked']} jobs · Sent {result['sent']} alerts")
