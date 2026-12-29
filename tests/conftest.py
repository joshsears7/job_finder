"""
Shared fixtures for CareerIQ test suite.
"""

import os as _os
import tempfile as _tempfile

# Tests must never open the live Chroma index (concurrent writers corrupt it).
_os.environ["CAREERIQ_CHROMA_DIR"] = _tempfile.mkdtemp(prefix="careeriq-chroma-")
import os
import sys

import pytest

# Make project root importable without installation
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


# ── Sample data ───────────────────────────────────────────────────────────────

SAMPLE_RESUME = """
Joshua Sears
Finance & Analytics Professional | Python · SQL · Excel · Power BI
joshuasears03@att.net · Charlotte, NC

SKILLS
Python, SQL, Excel, Power BI, Tableau, Financial Modeling, Data Analysis,
Project Management, Communication, Stakeholder Management, Agile

EXPERIENCE
Business Analyst — Acme Corp (2023–2025)
- Analyzed financial data using Python and SQL to surface $1.2M in cost savings
- Built Power BI dashboards tracking 12 KPIs for executive leadership
- Led cross-functional project coordinating 5 teams to deliver on-time migration

Data Analyst Intern — StartupCo (2022)
- Queried PostgreSQL databases to support product analytics
- Created Excel models for financial forecasting

EDUCATION
University of North Carolina — B.S. Finance / Data Science (2023)
"""

SAMPLE_JD_ANALYST = """
Business Data Analyst — FinanceCo

We are looking for a Business Analyst with strong Python and SQL skills.
Responsibilities:
- Analyze financial data and build dashboards in Power BI or Tableau
- Collaborate with stakeholders to define KPIs
- Write clean SQL queries for data extraction
- Project management experience a plus

Requirements:
- Experience with Python, SQL, Excel
- Strong communication and stakeholder management skills
- Financial modeling background preferred
- Agile / Scrum familiarity
"""

SAMPLE_JD_UNRELATED = """
Registered Nurse — City Hospital

We seek an experienced RN for our ICU ward.
Must have NCLEX license, 3+ years clinical experience,
IV administration, patient care documentation, HIPAA compliance.
Emergency triage and team collaboration required.
"""

SAMPLE_JOB = {
    "id": "test-job-001",
    "title": "Business Analyst",
    "company": "FinanceCo",
    "location": "Charlotte, NC",
    "url": "https://example.com/job/001",
    "source": "test",
    "description": SAMPLE_JD_ANALYST,
    "salary_min": 70_000,
    "salary_max": 95_000,
    "date": "2026-04-20",
}


# ── Tracker DB fixture ────────────────────────────────────────────────────────


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    """
    Redirect tracker to a fresh temp SQLite DB for each test.
    Returns the db path (rarely needed directly).
    """

    import tracker as tr

    db_path = tmp_path / "test_applications.db"
    monkeypatch.setattr(tr, "_SQLITE_PATH", db_path)

    # Reinitialize all tables in the temp db
    tr.init_db()
    tr._init_contacts()
    tr._init_resume_vault()
    yield str(db_path)


@pytest.fixture
def all_stores(tmp_path, monkeypatch):
    """Point every per-user store (and the demo seeder) at fresh temp files."""
    import ab_testing
    import analytics
    import auth
    import career_hub
    import demo_seed
    import eval_engine
    import guest
    import job_alerts
    import profile_store
    import tracker

    app_db = tmp_path / "applications.db"
    ana_db = tmp_path / "analytics.db"
    eval_db = tmp_path / "eval_results.db"
    for mod, attr, val in [
        (tracker, "_SQLITE_PATH", app_db),
        (profile_store, "_SQLITE_PATH", app_db),
        (career_hub, "_SQLITE_PATH", app_db),
        (demo_seed, "_APP_DB", app_db),
        (demo_seed, "_ANA_DB", ana_db),
        (analytics, "_SQLITE_PATH", ana_db),
        (eval_engine, "_SQLITE_PATH", eval_db),
        (ab_testing, "_DB", str(tmp_path / "ab.db")),
        (job_alerts, "_SQLITE_PATH", str(app_db)),
        (auth, "_SQLITE_PATH", tmp_path / "users.db"),
        (job_alerts, "_CONFIG_DIR", str(tmp_path)),
        (job_alerts, "_LEGACY_CONFIG_FILE", str(tmp_path / "none.json")),
    ]:
        monkeypatch.setattr(mod, attr, val)
    monkeypatch.setattr(
        guest,
        "_STORES",
        {
            app_db: guest._STORES[guest._DIR / "applications.db"],
            tmp_path / "ab.db": ["ab_applications", "ab_versions"],
            ana_db: ["events"],
            eval_db: ["eval_results"],
        },
    )
    tracker.init_db()
    tracker._init_contacts()
    tracker._init_resume_vault()
    profile_store.init_profiles()
    analytics._init()
    eval_engine._init()
    ab_testing._init()
    auth._init()
    auth._init_throttle_tables()
    return tmp_path


@pytest.fixture(autouse=True)
def _postgres_clean_slate():
    """When DATABASE_URL points at Postgres (CI job), every test starts from an empty schema."""
    import db

    if not db.IS_POSTGRES:
        yield
        return
    conn = db.connect()
    # A connection a previous test left open would block DROP SCHEMA forever; end it loudly.
    conn.execute(
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
        "WHERE datname = current_database() AND pid <> pg_backend_pid()"
    )
    conn.execute("SET lock_timeout = '10s'")
    conn.execute("DROP SCHEMA public CASCADE")
    conn.execute("CREATE SCHEMA public")
    conn.commit()
    conn.close()
    import analytics
    import auth
    import eval_engine
    import profile_store
    import tracker

    tracker.init_db()
    tracker._init_contacts()
    tracker._init_resume_vault()
    profile_store.init_profiles()
    analytics._init()
    eval_engine._init()
    auth._init()
    auth._init_throttle_tables()
    yield
