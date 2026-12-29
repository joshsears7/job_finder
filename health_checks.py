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
        "select run_at, jobs_found, jobs_saved, duration_secs from scanner_runs "
        "order by id desc limit 6"
    ).fetchall()
    con.close()
    if rows:
        last = dt.datetime.fromisoformat(rows[0][0])
        if dt.datetime.now() - last > dt.timedelta(hours=30):
            add("med", "scanner", f"last scan {last:%m-%d %H:%M}")
        if (rows[0][3] or 0) > 600:
            # Normal scans take 10-120s; a long one means a source is hanging on timeouts.
            add("med", "scanner", f"last scan took {rows[0][3]:.0f}s")
        if all(r[1] == 0 for r in rows[:3]):
            add("HIGH", "scanner", "last 3 scans found 0 jobs")
        week = dt.datetime.now() - dt.timedelta(days=7)
        if sum(r[2] for r in rows if dt.datetime.fromisoformat(r[0]) > week) == 0:
            add("med", "scanner", "0 jobs saved in 7 days")
else:
    add("HIGH", "applications.db", "missing")


# Framework (registry.py): every module mapped, nothing dormant imported, every launchd
# component loaded. tests/test_framework.py enforces the same on push; this catches a file
# added and run locally without a push, and a LaunchAgent that was unloaded.
try:
    import ast
    import sys

    sys.path.insert(0, ROOT)
    import registry

    files = set()
    for sub in ("", "pages", "scripts"):
        d = os.path.join(ROOT, sub)
        if os.path.isdir(d):
            files |= {
                os.path.join(sub, f) if sub else f for f in os.listdir(d) if f.endswith(".py")
            }
    unlisted = sorted(files - set(registry.all_listed()))
    if unlisted:
        add("HIGH", "registry", f"unregistered modules: {', '.join(unlisted[:5])}")
    dormant = {
        os.path.splitext(os.path.basename(d))[0]
        for d in registry.DORMANT
        if not d.startswith("pages/")
    }
    for rel in sorted(files - set(registry.DORMANT)):
        try:
            with open(os.path.join(ROOT, rel)) as fh:
                tree = ast.parse(fh.read())
        except SyntaxError as e:
            add("HIGH", rel, f"syntax error: {e}")
            continue
        mods = {
            a.name.split(".")[0]
            for n in ast.walk(tree)
            if isinstance(n, ast.Import)
            for a in n.names
        }
        mods |= {
            n.module.split(".")[0]
            for n in ast.walk(tree)
            if isinstance(n, ast.ImportFrom) and n.module
        }
        if mods & dormant:
            add("med", "registry", f"{rel} imports dormant {sorted(mods & dormant)}")
    loaded = subprocess.run(
        ["launchctl", "list"], capture_output=True, text=True, timeout=30
    ).stdout
    for mod, c in registry.COMPONENTS.items():
        if c["trigger"].startswith("launchd:"):
            label = c["trigger"].split(":", 1)[1]
            if label not in loaded:
                add("HIGH", mod, f"LaunchAgent {label} not loaded")
except Exception as e:
    add("HIGH", "registry", f"framework check crashed: {type(e).__name__}: {e}")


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
