"""Result checks for CareerIQ, run daily by ~/stockbot/tools/auditor.py.

Read-only. Prints a JSON list of {"sev", "where", "msg"}. Moved here from watchdog.sh's
output-quality block so the checks live and change with the code they check.
"""

import datetime as dt
import json
import os
import sqlite3
import subprocess
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
out = []


def add(sev, where, msg):
    out.append({"sev": sev, "where": where, "msg": msg})


# Scanner: "it ran" is not "it found jobs" (found=0 for days once: asleep, no network).
db = os.path.join(ROOT, "applications.db")
if os.path.exists(db):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = con.execute(
        "select run_at, jobs_found, jobs_saved from scanner_runs order by id desc limit 6"
    ).fetchall()
    con.close()
    if rows:
        last = dt.datetime.fromisoformat(rows[0][0])
        if dt.datetime.now() - last > dt.timedelta(hours=30):
            add("med", "scanner", f"last scan {last:%m-%d %H:%M}")
        if all(r[1] == 0 for r in rows[:3]):
            add("HIGH", "scanner", "last 3 scans found 0 jobs")
        week = dt.datetime.now() - dt.timedelta(days=7)
        if sum(r[2] for r in rows if dt.datetime.fromisoformat(r[0]) > week) == 0:
            add("med", "scanner", "0 jobs saved in 7 days")
else:
    add("HIGH", "applications.db", "missing")


# Deploy drift: the public app builds from origin/master, and work once sat
# uncommitted/unpushed for 6 months while the live site ran stale, broken code.
def git(*a):
    return subprocess.run(
        ["git", "-C", ROOT, *a], capture_output=True, text=True, timeout=30
    ).stdout.strip()


try:
    ahead = git("rev-list", "--count", "origin/master..master")
    if ahead and int(ahead) > 0:
        age_h = (
            dt.datetime.now().timestamp()
            - int(git("log", "-1", "--format=%ct", "origin/master..master") or 0)
        ) / 3600
        if age_h > 48:
            add(
                "HIGH",
                "deploy",
                f"{ahead} commits not pushed (oldest pending >{int(age_h)}h): live site is stale",
            )
    dirty = [
        ln[3:]
        for ln in git("status", "--porcelain").splitlines()
        if not ln[3:].startswith(("backups/", "logs/"))
    ]
    present = [os.path.join(ROOT, f) for f in dirty if os.path.exists(os.path.join(ROOT, f))]
    if (
        present
        and dt.datetime.now().timestamp() - min(os.path.getmtime(p) for p in present) > 72 * 3600
    ):
        add("med", "deploy", f"{len(dirty)} uncommitted files, oldest edit >3 days")
    req = urllib.request.Request(
        "https://api.github.com/repos/joshsears7/job_finder/actions/runs?branch=master&status=completed&per_page=1",
        headers={"User-Agent": "watchdog"},
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        runs = json.load(r).get("workflow_runs", [])
    if runs and runs[0]["conclusion"] != "success":
        add("HIGH", "CI", f"{runs[0]['conclusion']} on {runs[0]['head_sha'][:7]}")
except Exception as e:
    add("med", "deploy", f"drift check error: {type(e).__name__}: {e}")

# Live site: CI and pushes can be green while the public app is down (crash on boot, asleep with
# the keepalive broken). Streamlit's health endpoint answers "ok" only when the app server is up.
try:
    req = urllib.request.Request(
        "https://mycareeriq.streamlit.app/~/+/_stcore/health", headers={"User-Agent": "watchdog"}
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        body = r.read(200).decode("utf-8", "replace").strip()
    if body != "ok":
        add("HIGH", "live site", f"health endpoint returned {body[:60]!r}")
except Exception as e:
    add("HIGH", "live site", f"unreachable: {type(e).__name__}: {e}")

print(json.dumps(out))
