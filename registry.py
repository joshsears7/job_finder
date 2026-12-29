# ruff: noqa: C408  (dict(...) reads better than literals for this table)
"""The CareerIQ system map: every module, the stage it belongs to, what runs it, what it must
produce and how fresh, every per-user store, and every kind of fact on the career hub.

This file is the contract that tests/test_framework.py (every push) and health_checks.py
(daily, via ~/stockbot/tools/auditor.py) enforce:
  - a .py file not listed here is a finding (nothing joins the system unannounced)
  - a COMPONENT whose launchd job is not loaded, or whose output is missing or older than its
    max age, is a finding (it ran is not it produced)
  - a DORMANT module that something imports is a finding (wake it deliberately)
  - a table with a user_id column that is not in STORES / guest._STORES is a finding
  - a hub kind posted by nothing, or read by nothing, is a finding

Adding a module: list it here first (PAGES, COMPONENTS, LIBRARIES, TOOLS or DORMANT). If it
learns something about a job another tool could use, give it a HUB_KINDS entry and
career_hub.post() it; readers call career_hub.get() / for_job().
"""

STAGES = (
    "interface",  # app shell, pages, API, MCP
    "profile",  # resume parse, analysis, versions, LinkedIn profile
    "ingest",  # job discovery: sources, careers feeds, scanner, alerts
    "matching",  # fit scoring, skill gaps, scam flags
    "application",  # tailored resume, cover letter, tracking an application
    "interview",  # prep pack, practice, STAR stories, negotiation
    "research",  # company brief, market data, salaries
    "writing",  # application questions, outreach, PDFs
    "tracking",  # pipeline, follow-ups, contacts, version outcomes
    "platform",  # auth, guests, quotas, analytics, AI client
    "data",  # storage layers and the hub
    "ops",  # health checks, keepalive
)

# Freshness budgets in hours. The Mac sleeps and travels; budgets allow a long weekend.
DAILY, WEEKLY = 50, 24 * 9

PAGES = {
    "app.py": "interface",
    "pages/1_Resume.py": "profile",
    "pages/2_Jobs.py": "ingest",
    "pages/3_LinkedIn.py": "profile",
    "pages/4_Write.py": "writing",
    "pages/5_Interview.py": "interview",
    "pages/6_Track.py": "tracking",
    "pages/7_Market.py": "research",  # admin only
    "pages/8_Profile.py": "platform",
    "pages/9_Apply.py": "application",
    "pages/10_Stats.py": "ops",  # admin only
    "pages/11_Company.py": "research",
}

# Things that run on their own.
# trigger: "launchd:<label>", "gha:<workflow file>", or "manual:<command>" (a server you start)
# outputs: {"table:<name>": max age hours} checked in applications.db by health_checks.py
COMPONENTS = {
    "background_scanner.py": dict(
        stage="ingest",
        trigger="launchd:com.careerriq.scanner",
        outputs={"table:scanner_runs": DAILY},
        note="local Mac only; scans every non-guest user with target roles in the local DB",
    ),
    "scripts/keepalive.py": dict(stage="ops", trigger="gha:keepalive.yml"),
    "api.py": dict(stage="interface", trigger="manual:uvicorn api:app"),
    "mcp_server.py": dict(stage="interface", trigger="manual:python mcp_server.py"),
}

LIBRARIES = {
    "db.py": "data",
    "career_hub.py": "data",
    "vector_store.py": "data",
    "tracker.py": "tracking",
    "ab_testing.py": "tracking",  # API platform counts only; Track uses tracker.get_version_stats
    "profile_store.py": "profile",
    "resume_parser.py": "profile",
    "resume_editor.py": "profile",
    "resume_builder.py": "profile",
    "linkedin_editor.py": "profile",
    "job_fetcher.py": "ingest",
    "charlotte_jobs.py": "ingest",
    "job_alerts.py": "ingest",
    "scorer.py": "matching",
    "ai_tools.py": "matching",
    "rebuild_ui.py": "application",
    "interview_prep.py": "interview",
    "company_research.py": "research",
    "job_market.py": "research",
    "market_intel.py": "research",
    "salary_intel.py": "research",
    "writing_suite.py": "writing",
    "pdf_export.py": "writing",
    "claude_ai.py": "platform",
    "auth.py": "platform",
    "guest.py": "platform",
    "demo_seed.py": "platform",
    "analytics.py": "platform",
    "eval_engine.py": "platform",
    "utils.py": "platform",
    "registry.py": "ops",
}

TOOLS = {
    "health_checks.py": "run daily by ~/stockbot/tools/auditor.py",
}

# Kept for reference, wired to nothing. Importing one from live code is a finding.
DORMANT = {
    "career_level.py": "seniority detection; never wired in",
    "pages/12_AutoApply.py": "off 2026-12-28: Apply/Skip never registered and every run paid for "
    "up to 80 cover letters; needs a two-phase rebuild before returning to the nav",
    "linkedin_applier.py": "only used by the dormant Auto Apply page",
}

# Every table holding per-user rows, by database file. Must match guest._STORES (export,
# account deletion and guest purge walk that list) plus the stores guest.py clears by hand.
STORES = {
    "applications.db": (
        "applications",
        "followup_schedule",
        "scanner_runs",
        "resume_versions",
        "contacts",
        "user_profiles",
        "career_facts",
        "alert_configs",  # cleared by job_alerts.delete_config
    ),
    "ab_testing.db": ("ab_applications", "ab_versions"),
    "analytics.db": ("events", "ai_quota"),  # ai_quota buckets cleared by guest._erase_all
    "eval_results.db": ("eval_results",),
}

# Per-user stores that guest.py clears by hand (no user_id column or a module-owned delete).
CLEARED_BY_HAND = {"alert_configs", "ai_quota"}

# Facts on the career hub. key: "job" (one posting) or "company" (an employer).
# posted_by / read_by name the modules that call post / get for that kind.
HUB_KINDS = {
    "company_brief": dict(
        key="company",
        ttl_hours=24 * 7,
        posted_by=("pages/11_Company.py",),
        read_by=("pages/5_Interview.py", "pages/9_Apply.py"),
        note="Company Research synthesis: summary, culture, talking points, red flags",
    ),
    "fit_assessment": dict(
        key="job",
        ttl_hours=24 * 30,
        posted_by=("pages/2_Jobs.py",),
        read_by=("pages/9_Apply.py", "pages/2_Jobs.py"),
        note="'What are my real chances?' honest assessment text",
    ),
    "prep_pack": dict(
        key="job",
        ttl_hours=24 * 30,
        posted_by=("pages/5_Interview.py",),
        read_by=("pages/5_Interview.py",),
        note="interview_prep.PrepPack; survives sign-out",
    ),
    "cover_letter": dict(
        key="job",
        ttl_hours=24 * 90,
        posted_by=("pages/9_Apply.py",),
        read_by=("pages/9_Apply.py",),
        note="the last letter written for this job",
    ),
}


def all_listed() -> dict:
    out = {}
    for group in (PAGES, COMPONENTS, LIBRARIES, TOOLS, DORMANT):
        out.update(dict.fromkeys(group, group))
    return out
