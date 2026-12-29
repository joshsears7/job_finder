#!/usr/bin/env python3
"""
background_scanner.py
---------------------
Silent background daemon that finds new jobs matching your profile,
scores them, auto-saves above your threshold, and fires macOS notifications.

Run via LaunchAgent (auto-installed with setup_scanner.py) or manually:
    python background_scanner.py          # one scan, then exit
    python background_scanner.py --watch  # loop every N hours per profile

Logs each run to scanner_runs table in SQLite.
"""

import os as _os
from pathlib import Path as _Path

# Must be set before vector_store is imported (via job_fetcher): the Streamlit app owns chroma_db/.
_os.environ.setdefault("CAREERIQ_CHROMA_DIR", str(_Path(__file__).parent / "chroma_db_scanner"))
import argparse
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time

_stop_event = threading.Event()

# Add app directory to path so we can import modules
sys.path.insert(0, os.path.dirname(__file__))

from dotenv import load_dotenv

load_dotenv()
os.environ.setdefault("TQDM_DISABLE", "1")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")

_IS_CLOUD = bool(
    os.getenv("SPACE_ID")  # HuggingFace Spaces
    or os.getenv("RAILWAY_ENVIRONMENT")  # Railway
    or os.getenv("RENDER")  # Render
    or os.getenv("DYNO")  # Heroku
    or os.getenv("FLY_APP_NAME")  # Fly.io
)
if _IS_CLOUD:
    logging.basicConfig(
        stream=sys.stdout, level=logging.INFO, format="%(asctime)s [SCANNER] %(message)s"
    )
else:
    logging.basicConfig(
        filename=os.path.join(os.path.dirname(__file__), "scanner.log"),
        level=logging.INFO,
        format="%(asctime)s [SCANNER] %(message)s",
    )
log = logging.getLogger("scanner")
for _noisy in ("httpx", "huggingface_hub", "sentence_transformers", "urllib3"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

_INTERN_TITLE = re.compile(r"\b(intern|interns|internship|co-?op)\b", re.I)
_SENIOR_TITLE = re.compile(
    r"\b(senior|sr\.?|director|head of|lead|principal|staff|manager|vp|vice president|"
    r"chief|founding|architect)\b",
    re.I,
)
_DACH_TITLE = re.compile(
    r"\b(m|w|f|d)/(m|w|f|d)(/(m|w|f|d))?\b|\(gn\)|all genders|german[- ]speaking|\bdach\b|"
    r"werkstudent|praktikum|praktikant|working student|ausbildung",
    re.I,
)


def _has_place(loc: str, names) -> bool:
    # Whole words only: substring matching rejected "Indianapolis" (india) and "Milwaukee" (uk).
    return any(re.search(r"(?<![a-z])" + re.escape(n) + r"(?![a-z])", loc) for n in names)


_COUNTRY_SIGNALS = {
    "us": ["united states", "usa", "us", "u.s."],
    "uk": ["united kingdom", "london", "manchester", "edinburgh", "uk"],
    "ireland": ["ireland", "dublin"],
    "netherlands": ["netherlands", "amsterdam", "rotterdam"],
    "germany": [
        "germany",
        "deutschland",
        "berlin",
        "munich",
        "münchen",
        "hamburg",
        "frankfurt",
        "düsseldorf",
        "cologne",
        "köln",
        "stuttgart",
        "eschborn",
        "augsburg",
        "nürnberg",
    ],
    "france": ["france", "paris"],
    "canada": ["canada", "toronto", "vancouver"],
    "spain": ["spain", "barcelona", "madrid"],
    "italy": ["italy", "milan"],
    "switzerland": ["switzerland", "zurich"],
    "sweden": ["sweden", "stockholm"],
    "poland": ["poland", "warsaw"],
    "portugal": ["portugal", "lisbon"],
    "india": ["india", "bangalore", "bengaluru"],
    "singapore": ["singapore", "apac", "asia"],
    "australia": ["australia", "sydney", "melbourne"],
    "israel": ["israel", "tel aviv"],
    "latam": ["latam", "brazil", "mexico", "argentina", "colombia", "chile", "peru"],
    "japan": ["japan", "tokyo", "osaka"],
    "china": ["china", "shanghai", "beijing", "shenzhen", "hong kong"],
    "korea": ["korea", "seoul"],
    "southeast asia": [
        "philippines",
        "manila",
        "vietnam",
        "indonesia",
        "jakarta",
        "malaysia",
        "kuala lumpur",
        "thailand",
        "bangkok",
    ],
    "south asia": ["pakistan", "bangladesh", "sri lanka"],
    "new zealand": ["new zealand", "auckland"],
    "middle east": [
        "uae",
        "dubai",
        "abu dhabi",
        "saudi",
        "riyadh",
        "qatar",
        "doha",
        "egypt",
        "cairo",
        "turkey",
        "istanbul",
    ],
    "africa": ["south africa", "nigeria", "lagos", "kenya", "nairobi"],
    "belgium": ["belgium", "brussels"],
    "nordics": ["denmark", "copenhagen", "norway", "oslo", "finland", "helsinki"],
    "austria": ["austria", "vienna"],
    "eastern europe": [
        "romania",
        "bucharest",
        "ukraine",
        "kyiv",
        "czech",
        "prague",
        "hungary",
        "budapest",
        "bulgaria",
        "serbia",
        "greece",
        "athens",
    ],
}

from job_fetcher import min_years_required as _min_years_required  # noqa: E402
from scorer import scam_flags  # noqa: E402


def _network_up() -> bool:
    # Scans that start in DarkWake/sleep get no network and used to run 26h+ returning 0 jobs.
    import socket

    try:
        socket.create_connection(("1.1.1.1", 443), timeout=5).close()
        return True
    except OSError:
        return False


def _handle_stop(signum, frame):
    log.info("Signal %s received — stopping scanner", signum)
    _stop_event.set()


def send_notification(title: str, message: str, subtitle: str = ""):
    """Send a macOS notification via osascript. No-op on non-macOS or cloud environments."""
    if sys.platform != "darwin" or _IS_CLOUD:
        return
    try:

        def _clean(s):
            return s.replace('"', "'").replace("\n", " ").replace("\r", "")

        script = f'display notification "{_clean(message)}" with title "{_clean(title)}"' + (
            f' subtitle "{_clean(subtitle)}"' if subtitle else ""
        )
        subprocess.run(["osascript", "-e", script], timeout=5, capture_output=True)
    except Exception:
        logging.getLogger(__name__).warning("suppressed error", exc_info=True)


# Words that say the level or form of a job, not the field: "Trademark Associate" shares
# "associate" with "Marketing Associate" but is a different career.
_GENERIC_ROLE_WORDS = {
    "analyst",
    "associate",
    "coordinator",
    "representative",
    "specialist",
    "manager",
    "executive",
    "assistant",
    "officer",
    "lead",
    "junior",
    "senior",
    "entry",
    "level",
    "intern",
    "internship",
    "graduate",
    "trainee",
    "rep",
    "consultant",
    "partner",
    "staff",
    "i",
    "ii",
    "iii",
    "and",
    "of",
    "the",
    "&",
    "-",
    "/",
}
_FIELD_SYNONYMS = {
    "business development": [
        "business development",
        "sales development",
        "bdr",
        "sdr",
        "partnerships",
    ],
    "marketing": ["marketing", "demand gen", "demand generation", "growth", "brand", "content"],
    "operations": ["operations", "ops"],
    "strategy": ["strategy", "strategic"],
}


def _role_fields(target_roles: list) -> set[str]:
    fields = set()
    for r in target_roles:
        words = [w for w in re.findall(r"[a-z]+", r.lower()) if w not in _GENERIC_ROLE_WORDS]
        if words:
            fields.add(" ".join(words))
    return fields


def title_matches_roles(title: str, target_roles: list) -> bool:
    t = " " + " ".join(re.findall(r"[a-z]+", (title or "").lower())) + " "
    for field in _role_fields(target_roles):
        terms = {field}
        for key, syns in _FIELD_SYNONYMS.items():
            if key in field:
                terms.update(field.replace(key, s_) for s_ in syns)
        if any(f" {term} " in t for term in terms):
            return True
    return False


def _score_job_fast(
    resume_text: str, job_description: str, job_title: str, target_roles: list | None = None
) -> int:
    """
    Fast keyword-based scoring (no ML model load).
    Adapts keyword pool from target_roles so it works for any profession.
    Returns 0-100 score.
    """
    if not resume_text or not job_description:
        return 40

    resume_lower = resume_text.lower()
    jd_lower = (job_description + " " + job_title).lower()

    # Universal base keywords present in almost every professional role
    BASE_KEYWORDS = [
        "communication",
        "collaboration",
        "team",
        "leadership",
        "project",
        "management",
        "strategy",
        "analytics",
        "content",
        "social media",
        "presentation",
        "research",
        "digital",
        "brand",
        "marketing",
    ]

    # Role-specific keyword pools — auto-selected from target_roles
    ROLE_KEYWORD_MAP = {
        "design": [
            "graphic design",
            "visual design",
            "digital design",
            "brand design",
            "adobe",
            "photoshop",
            "illustrator",
            "indesign",
            "premiere",
            "figma",
            "sketch",
            "typography",
            "layout",
            "ui",
            "ux",
            "web design",
            "print",
            "motion",
            "creative",
            "portfolio",
            "branding",
            "identity",
            "illustration",
            "photography",
            "canva",
            "after effects",
            "color",
            "composition",
            "mockup",
            "wireframe",
        ],
        "marketing": [
            "marketing",
            "campaign",
            "seo",
            "sem",
            "email marketing",
            "hubspot",
            "salesforce",
            "crm",
            "google analytics",
            "paid media",
            "growth",
            "conversion",
            "copywriting",
            "content marketing",
            "social media",
            "influencer",
            "roi",
            "a/b testing",
            "market research",
        ],
        "business": [
            "business development",
            "sales",
            "revenue",
            "pipeline",
            "strategy",
            "operations",
            "consulting",
            "finance",
            "excel",
            "powerpoint",
            "international",
            "entrepreneurship",
            "startup",
            "growth",
            "bd",
        ],
        "tech": [
            "python",
            "sql",
            "javascript",
            "react",
            "node",
            "api",
            "aws",
            "data",
            "machine learning",
            "software",
            "engineering",
            "backend",
            "frontend",
            "devops",
            "cloud",
            "database",
        ],
        "communications": [
            "communications",
            "pr",
            "public relations",
            "media relations",
            "press release",
            "journalism",
            "writing",
            "editing",
            "storytelling",
            "crisis communications",
            "internal communications",
            "copywriting",
        ],
    }

    # Build keyword pool from target roles
    keywords = list(BASE_KEYWORDS)
    if target_roles:
        roles_str = " ".join(target_roles).lower()
        for pool_key, pool_kws in ROLE_KEYWORD_MAP.items():
            if pool_key in roles_str or any(pool_key in r.lower() for r in target_roles):
                keywords.extend(pool_kws)
    if not target_roles or len(keywords) <= len(BASE_KEYWORDS):
        # Fallback: include all pools
        for pool_kws in ROLE_KEYWORD_MAP.values():
            keywords.extend(pool_kws)

    keywords = list(set(keywords))

    resume_hits = [kw for kw in keywords if kw in resume_lower]
    jd_hits = [kw for kw in keywords if kw in jd_lower]
    overlap = set(resume_hits) & set(jd_hits)

    if not jd_hits:
        return 38
    # A posting naming 3 keywords that the resume also has is not a 100% match: below 8
    # keyword hits there isn't enough evidence for a high score.
    match_rate = len(overlap) / max(len(jd_hits), 8)
    score = int(35 + match_rate * 50)

    if target_roles:
        if not title_matches_roles(job_title, target_roles):
            return max(0, score - 40)
        jt_lower = job_title.lower()
        if any(r.lower() in jt_lower for r in target_roles):
            score += 8

    # Entry-level / new grad boost
    if any(
        w in jd_lower
        for w in [
            "entry level",
            "new grad",
            "recent grad",
            "junior",
            "associate",
            "0-2 years",
            "1-2 years",
        ]
    ):
        score += 5

    return max(0, min(95, score))


def run_scan(user_id: int = 1, desktop_notify: bool = True) -> dict:
    """
    Run one full scan cycle for the given user.
    Returns summary dict: {jobs_found, jobs_saved, jobs_notified, duration}
    """
    start = time.time()
    log.info(f"Starting scan for user_id={user_id}")

    import profile_store
    import tracker
    from job_fetcher import fetch_jobs

    profile = profile_store.get_profile(user_id=user_id)
    resume_text = profile_store.get_resume_text(user_id=user_id)

    roles = profile.get("target_roles", [])
    cities = profile.get("target_cities", [])
    threshold = int(profile.get("auto_save_threshold", 60))
    # min score to include in macOS notification (distinct from auto_save_threshold)
    notify_score_thr = int(profile.get("fresh_threshold", 72))
    notify_fresh = bool(profile.get("notify_on_fresh", True))
    blacklist = [c.lower() for c in profile.get("blacklist_companies", [])]

    if not roles:
        log.info("No target roles configured — skipping scan")
        return {}

    # Build geography filter from profile
    target_countries = [c.lower() for c in profile.get("target_countries", [])]
    target_cities_lower = [c.lower() for c in cities]
    open_to_remote = bool(profile.get("open_to_remote", True))

    # US-only cities trigger a strict geography check
    _us_only = (
        target_cities_lower
        and all(
            c
            not in (
                "london",
                "dublin",
                "amsterdam",
                "berlin",
                "paris",
                "toronto",
                "stockholm",
                "barcelona",
                "milan",
                "zurich",
                "remote",
                "",
            )
            for c in target_cities_lower
        )
        and not any(
            c in target_countries
            for c in ["uk", "ireland", "netherlands", "germany", "france", "canada"]
        )
    )

    entry_level = str(profile.get("job_type", "")).lower() in (
        "internship",
        "both",
        "entry",
        "entry-level",
        "new grad",
    )
    wants_dach = any(c in target_countries for c in ("germany", "austria", "switzerland"))
    excluded_signals = [
        sig
        for country, sigs in _COUNTRY_SIGNALS.items()
        if target_countries and country not in target_countries
        for sig in sigs
    ]

    from job_fetcher import needs_sponsorship, says_no_sponsorship

    wants_sponsorship = needs_sponsorship(profile)
    open_to_relocate = bool(profile.get("open_to_relocate", True))
    home = (profile.get("current_location") or "").split(",")[0].strip().lower()

    wants_internships = str(profile.get("job_type", "")).lower() in ("internship", "both")

    def _title_ok(job: dict) -> bool:
        title = job.get("title") or ""
        if entry_level and _SENIOR_TITLE.search(title):
            return False
        if not wants_internships and _INTERN_TITLE.search(title):
            return False
        if scam_flags(job):
            return False
        if entry_level:
            # Early-career searches kept saving roles that ask for 5-10 years; titles often
            # don't say "Senior", so check the stated requirement.
            need = _min_years_required(job.get("description", ""))
            if need is not None and need >= 4:
                return False
        if wants_sponsorship and says_no_sponsorship(job):
            return False
        return wants_dach or not _DACH_TITLE.search(title)

    def _location_ok(job: dict) -> bool:
        """Return False if this job is clearly in the wrong geography."""
        loc = (job.get("location") or "").lower()
        # US place names that contain a foreign one ("New Mexico" holds "mexico").
        loc = loc.replace("new mexico", "nm")
        if _has_place(loc, excluded_signals):
            return False
        # Always allow remote if user is open to it
        if open_to_remote and any(w in loc for w in ["remote", "worldwide", "anywhere"]):
            return True
        # If we know user is US-only, reject clearly non-US locations
        if _us_only:
            non_us_signals = [
                "germany",
                "deutschland",
                "berlin",
                "munich",
                "hamburg",
                "frankfurt",
                "london",
                "uk",
                "amsterdam",
                "netherlands",
                "paris",
                "france",
                "toronto",
                "canada",
                "dublin",
                "ireland",
                "stockholm",
                "sweden",
                "barcelona",
                "spain",
                "milan",
                "italy",
                "zurich",
                "switzerland",
                "singapore",
                "australia",
                "india",
                "israel",
                "latam",
                "asia",
                "europe",
                "emea",
            ]
            if _has_place(loc, non_us_signals):
                return False
        # If target cities specified, require at least one to appear in location
        if target_cities_lower and not open_to_remote:
            return any(c in loc for c in target_cities_lower)
        # Not relocating: only places they named or where they live (remote handled above).
        local = [c for c in target_cities_lower + [home] if c and c != "remote"]
        if not open_to_relocate and local:
            return any(c in loc for c in local)
        return True

    jobs_found = jobs_saved = jobs_notified = 0
    top_jobs = []

    # Scan a subset of cities per run (rotate to avoid API limits)
    # Each run covers a window of roles and cities (API limits); the window moves every hour so
    # successive runs reach the whole list instead of only its first few entries.
    def _window(items: list, n: int) -> list:
        if len(items) <= n:
            return list(items)
        start = (int(time.time()) // 3600 * n) % len(items)
        return [items[(start + i) % len(items)] for i in range(n)]

    scan_roles = _window(roles, 5)
    scan_cities = _window(cities, 3) if cities else [""]

    # Charlotte-only design users: run charlotte_jobs directly for richer local results
    is_charlotte_designer = target_cities_lower == ["charlotte"] and any(
        "design" in r.lower() or "creative" in r.lower() or "graphic" in r.lower() for r in roles
    )
    if is_charlotte_designer:
        try:
            from charlotte_jobs import fetch_all_charlotte_design_jobs

            clt_jobs = fetch_all_charlotte_design_jobs(target_roles=roles[:5])
            jobs_found += len(clt_jobs)
            for j in clt_jobs:
                if tracker.is_saved(j["id"], user_id=user_id) or not _title_ok(j):
                    continue
                company_lower = (j.get("company") or "").lower()
                if any(bl in company_lower for bl in blacklist):
                    continue
                score = _score_job_fast(
                    resume_text, j.get("description", ""), j.get("title", ""), target_roles=roles
                )
                j["score"] = score
                if score >= threshold:
                    saved = tracker.save_job(j, score, user_id=user_id)
                    if saved:
                        jobs_saved += 1
                        log.info(f"Saved [Charlotte]: {j['title']} @ {j['company']} ({score}%)")
                        if score >= notify_score_thr:
                            top_jobs.append(j)
                            jobs_notified += 1
        except Exception as e:
            log.warning(f"Charlotte jobs fetch error: {e}")

    for role in scan_roles:
        for city in scan_cities:
            try:
                fetched = fetch_jobs(role, city, num_results=10)
                jobs_found += len(fetched)

                for j in fetched:
                    # Geography filter
                    if not _location_ok(j) or not _title_ok(j):
                        continue

                    company_lower = (j.get("company") or "").lower()
                    if any(bl in company_lower for bl in blacklist):
                        continue

                    # Skip if already saved
                    if tracker.is_saved(j["id"], user_id=user_id):
                        continue

                    score = _score_job_fast(
                        resume_text,
                        j.get("description", ""),
                        j.get("title", ""),
                        target_roles=roles,
                    )
                    j["score"] = score

                    if score >= threshold:
                        saved = tracker.save_job(j, score, user_id=user_id)
                        if saved:
                            jobs_saved += 1
                            log.info(f"Saved: {j['title']} @ {j['company']} ({score}%)")

                            if score >= notify_score_thr:
                                top_jobs.append(j)
                                jobs_notified += 1

            except Exception as e:
                log.warning(f"Fetch error for {role}/{city}: {e}")

    companies = [c for c in profile.get("target_companies", []) if c.strip()][:15]
    if companies:
        from job_fetcher import fetch_company_jobs

        place_names = [c for c in cities if c.lower() != "remote"]
        for role in scan_roles:
            try:
                for j in fetch_company_jobs(role, companies, place_names):
                    jobs_found += 1
                    if not _location_ok(j) or not _title_ok(j):
                        continue
                    if tracker.is_saved(j["id"], user_id=user_id):
                        continue
                    score = _score_job_fast(
                        resume_text,
                        j.get("description", ""),
                        j.get("title", ""),
                        target_roles=roles,
                    )
                    j["score"] = score
                    if score >= threshold and tracker.save_job(j, score, user_id=user_id):
                        jobs_saved += 1
                        log.info(f"Saved [company]: {j['title']} @ {j['company']} ({score}%)")
                        if score >= notify_score_thr:
                            top_jobs.append(j)
                            jobs_notified += 1
            except Exception as e:
                log.warning(f"Company careers fetch error for {role}: {e}")

    duration = round(time.time() - start, 1)

    # Send macOS notification
    if desktop_notify and top_jobs and notify_fresh:
        best = sorted(top_jobs, key=lambda x: -x.get("score", 0))[:3]
        if len(best) == 1:
            j = best[0]
            send_notification(
                "CareerIQ — New Match",
                f"{j['title']} at {j['company']}",
                subtitle=f"{j.get('score', 0)}% fit · {j.get('location', '')}",
            )
        else:
            send_notification(
                "CareerIQ — New Matches",
                f"{len(best)} high-fit jobs found",
                subtitle=", ".join(j["company"] for j in best[:3]),
            )
    elif desktop_notify and notify_fresh and jobs_saved > 0:
        send_notification(
            "CareerIQ",
            f"{jobs_saved} new job(s) saved to your queue",
        )

    # Log run
    tracker.log_scanner_run(
        jobs_found=jobs_found,
        jobs_saved=jobs_saved,
        jobs_notified=jobs_notified,
        cities=", ".join(scan_cities),
        roles=", ".join(scan_roles),
        duration=duration,
        user_id=user_id,
    )

    log.info(
        f"Scan complete — found={jobs_found} saved={jobs_saved} notified={jobs_notified} ({duration}s)"
    )
    return {
        "jobs_found": jobs_found,
        "jobs_saved": jobs_saved,
        "jobs_notified": jobs_notified,
        "duration": duration,
        "top_jobs": top_jobs,
    }


_STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scanner_state.json")


def _load_state() -> dict:
    try:
        with open(_STATE_FILE) as f:
            data = json.load(f)
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    if "last_scan_at" in data:  # pre-multi-user format belonged to user 1
        data = {"1": data["last_scan_at"]}
    return data


def _mark_scanned(user_id: int):
    state = _load_state()
    state[str(user_id)] = time.time()
    tmp = _STATE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, _STATE_FILE)


def _scannable_users() -> list[int]:
    import auth
    import profile_store

    demo = auth.ensure_demo_user().get("user_id")
    users = []
    for uid, _name in profile_store.get_all_profiles():
        if uid == demo or auth.is_guest(uid):
            continue
        if profile_store.get_profile(user_id=uid).get("target_roles"):
            users.append(uid)
    return users


def _run_user_alerts(user_id: int):
    import job_alerts

    cfg = job_alerts.load_config(user_id=user_id)
    if not cfg.get("alerts") or not (cfg.get("ntfy_topic") or cfg.get("alert_email")):
        return
    res = job_alerts.run_alerts(user_id=user_id)
    log.info(f"Alerts user_id={user_id}: checked={res.get('checked')} sent={res.get('sent')}")


def watch_loop(owner_id: int = 1):
    """Scan every user with target roles on their own interval. Desktop popups go to owner_id."""
    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    import profile_store

    log.info(f"Watch mode started (desktop notifications -> user_id={owner_id})")
    # Event.wait uses the monotonic clock, which stops while the Mac sleeps, so a 4h wait
    # stretched to ~4 days. Poll wall-clock time in short ticks instead; persist last scan
    # times per user so a launchd restart doesn't trigger immediate rescans.
    while not _stop_event.is_set():
        try:
            import guest

            guest.purge_expired()
        except Exception:
            log.exception("Guest purge failed")
        try:
            users = _scannable_users()
        except Exception as e:
            log.exception(f"Could not list users: {e}")
            users = [owner_id]
        state = _load_state()
        for uid in users:
            if _stop_event.is_set():
                break
            interval = (
                float(profile_store.get_profile(user_id=uid).get("scan_interval_hours", 4)) * 3600
            )
            if time.time() - float(state.get(str(uid), 0)) < interval:
                continue
            if not _network_up():
                log.info("Network unreachable — deferring scans")
                break
            try:
                run_scan(uid, desktop_notify=(uid == owner_id))
                _run_user_alerts(uid)
                _mark_scanned(uid)
            except Exception as e:
                log.exception(f"Scan failed for user_id={uid}: {e}")
        _stop_event.wait(timeout=300)
    log.info("Scanner stopped cleanly")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="CareerIQ background scanner")
    parser.add_argument("--watch", action="store_true", help="Loop continuously")
    parser.add_argument(
        "--user-id",
        type=int,
        default=1,
        help="Single-scan mode: user to scan. Watch mode: user who gets macOS popups (all users are scanned)",
    )
    args = parser.parse_args()

    if args.watch:
        watch_loop(args.user_id)
    else:
        result = run_scan(args.user_id)
        print(
            f"Scan complete: {result.get('jobs_found', 0)} found, "
            f"{result.get('jobs_saved', 0)} saved, "
            f"{result.get('jobs_notified', 0)} notified"
        )
