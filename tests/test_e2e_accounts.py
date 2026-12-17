"""Browser walk-through of the account lifecycle, against a throwaway copy of the app.

Guest sandbox -> every page renders -> second guest isolated -> convert guest to account ->
sign out -> sign back in -> a newly registered user sees none of the first user's data.
Runs on an isolated copy (fresh SQLite files, no .env), so it never touches real data.
"""

import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

pw = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.slow

ROOT = Path(__file__).resolve().parents[1]
_BAD = re.compile(
    r"Traceback|KeyError|TypeError|AttributeError|NameError|OperationalError|ProgrammingError"
)
_SKIP = shutil.ignore_patterns(
    "*.db",
    "*.db-*",
    ".env*",
    "backups",
    ".git",
    "chroma*",
    "__pycache__",
    ".pytest_cache",
    "job_alerts_config_*.json",
    "scanner_state.json",
    "logs",
    "*.log",
    ".venv",
    "node_modules",
)


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    work = tmp_path_factory.mktemp("app") / "careeriq"
    shutil.copytree(ROOT, work, ignore=_SKIP, symlinks=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "streamlit",
            "run",
            "app.py",
            f"--server.port={port}",
            "--server.headless=true",
        ],
        cwd=work,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    url = f"http://localhost:{port}"
    for _ in range(60):
        try:
            urllib.request.urlopen(f"{url}/_stcore/health", timeout=2)
            break
        except Exception:
            time.sleep(1)
    else:
        proc.kill()
        pytest.fail("streamlit did not start")
    yield url
    proc.terminate()
    proc.wait(10)


def _settle(pg, ms=3000):
    pg.wait_for_timeout(ms)
    try:
        pg.wait_for_selector("[data-testid='stStatusWidget']", state="detached", timeout=60000)
    except Exception:
        pass
    pg.wait_for_timeout(800)


def _expand_nav(pg):
    more = pg.get_by_text(re.compile(r"View \d+ more"))
    if more.count():
        more.first.click()
        pg.wait_for_timeout(500)


def _goto(pg, name):
    _expand_nav(pg)
    pg.locator("[data-testid='stSidebarNav'] a", has_text=name).first.click()
    _settle(pg)


def _assert_all_pages_clean(pg, who):
    _expand_nav(pg)
    n = pg.locator("[data-testid='stSidebarNav'] a").count()
    assert n >= 10, f"{who}: only {n} pages in nav"
    for i in range(n):
        _expand_nav(pg)
        link = pg.locator("[data-testid='stSidebarNav'] a").nth(i)
        name = link.inner_text().strip()
        link.click()
        _settle(pg, 2500)
        text = pg.inner_text("body")
        m = _BAD.search(text)
        assert not m, f"{who} / {name}: {text[max(0, m.start() - 200) : m.start() + 200]}"
        assert pg.locator("[data-testid='stException']").count() == 0, f"{who} / {name}: exception"


def _start_guest(browser, url):
    pg = browser.new_context().new_page()
    pg.goto(url)
    _settle(pg, 5000)
    pg.get_by_role("button", name=re.compile("Try it free")).click()
    _settle(pg, 8000)
    assert "Guest mode" in pg.inner_text("body")
    return pg


def test_account_lifecycle(app):
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        a = _start_guest(browser, app)
        _goto(a, "Resume")
        assert "Alex Rivera" in a.inner_text("body"), "guest sample resume not preloaded"
        _assert_all_pages_clean(a, "guest")
        _goto(a, "Track")
        assert "Stripe" in a.inner_text("body") or "Alex Rivera" in a.inner_text("body")

        _start_guest(browser, app)

        sb = a.locator("[data-testid='stSidebar']")
        sb.get_by_text("Save my work").click()
        a.wait_for_timeout(1200)
        sb.get_by_label("Full Name").fill("E2E Tester")
        sb.get_by_label("Email").fill("e2e@test.dev")
        sb.get_by_label(re.compile("Password")).fill("longenough1")
        sb.get_by_role("button", name="Create account").click()
        _settle(a, 5000)
        assert "Guest mode" not in a.inner_text("body"), "guest conversion failed"

        sb.get_by_role("button", name=re.compile("Sign out", re.I)).click()
        _settle(a, 5000)
        assert "Try it free" in a.inner_text("body"), "sign out did not return to login"
        a.get_by_label("Email").first.fill("e2e@test.dev")
        a.get_by_label("Password").first.fill("longenough1")
        a.get_by_role("button", name=re.compile("^(Sign In|Log In|Login)$", re.I)).first.click()
        _settle(a, 8000)
        assert "Try it free" not in a.inner_text("body"), "converted account cannot sign in"

        c = browser.new_context().new_page()
        c.goto(app)
        _settle(c, 5000)
        c.get_by_role("tab", name=re.compile("Create|Register|Sign Up", re.I)).first.click()
        c.wait_for_timeout(600)
        c.get_by_label("Full Name").last.fill("Second User")
        c.get_by_label("Email").last.fill("second@test.dev")
        c.get_by_label(re.compile("Password")).last.fill("longenough2")
        c.get_by_role("button", name=re.compile("Create Account", re.I)).last.click()
        _settle(c, 8000)
        assert "Try it free" not in c.inner_text("body"), "registration failed"
        _assert_all_pages_clean(c, "registered user")
        _goto(c, "Track")
        t = c.inner_text("body")
        assert "Alex Rivera" not in t and "Stripe" not in t, "new user sees another account's data"
        browser.close()


def test_new_user_setup_jobs_export_delete(app):
    with pw.sync_playwright() as p:
        browser = p.chromium.launch()
        pg = browser.new_context().new_page()
        pg.goto(app)
        _settle(pg, 5000)
        pg.get_by_role("tab", name=re.compile("Create|Register|Sign Up", re.I)).first.click()
        pg.wait_for_timeout(600)
        pg.get_by_label("Full Name").last.fill("Nurse Test")
        pg.get_by_label("Email").last.fill("setup@test.dev")
        pg.get_by_label(re.compile("Password")).last.fill("longenough3")
        pg.get_by_role("button", name=re.compile("Create Account", re.I)).last.click()
        _settle(pg, 8000)

        assert "Set up your search" in pg.inner_text("body"), "first-run setup card missing"
        pg.get_by_label("Roles you want (comma-separated)").fill("Software Engineer")
        pg.get_by_label("Where (cities, comma-separated)").fill("San Francisco, CA")
        pg.get_by_label(re.compile("Companies you'd love")).fill("Stripe")
        pg.get_by_role("button", name="Save and personalize").click()
        _settle(pg, 5000)
        assert "Set up your search" not in pg.inner_text("body"), "setup did not save"

        _goto(pg, "Find Jobs")
        assert pg.get_by_label("Role / Keywords").input_value() == "Software Engineer"
        assert "Stripe" in pg.get_by_label(re.compile("Companies to watch")).input_value()
        assert "San Francisco, CA" in pg.get_by_label(re.compile("Other cities")).input_value()
        pg.get_by_role("button", name="Search Jobs").click()
        _settle(pg, 30000)
        body = pg.inner_text("body")
        assert "Stripe → Greenhouse" in body, body[:500]
        assert "results for" in body and "Stripe" in body, "no company jobs in results"

        _goto(pg, "My Profile")
        pg.get_by_role("tab", name="Account").click()
        pg.wait_for_timeout(800)
        pg.get_by_role("button", name="Prepare download").click()
        _settle(pg, 3000)
        assert pg.get_by_role("button", name="Download my data").count() == 1

        pg.get_by_label("Type DELETE to confirm").fill("DELETE")
        pg.get_by_label("Password", exact=True).last.fill("longenough3")
        pg.get_by_role("button", name="Delete my account").click()
        _settle(pg, 6000)
        assert "Try it free" in pg.inner_text("body"), "not signed out after deletion"
        pg.get_by_label("Email").first.fill("setup@test.dev")
        pg.get_by_label("Password", exact=True).first.fill("longenough3")
        pg.get_by_role("button", name=re.compile("^(Sign In|Log In|Login)$", re.I)).first.click()
        _settle(pg, 6000)
        assert "Try it free" in pg.inner_text("body"), "deleted account can still sign in"
        browser.close()
