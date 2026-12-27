import contextvars
import html as _html
import logging
import os
import re
from pathlib import Path

import requests
from dotenv import load_dotenv

# Explicit path: the scanner LaunchAgent and Streamlit don't always start in this folder.
load_dotenv(Path(__file__).parent / ".env")

# ── Fetch warnings ────────────────────────────────────────────────
# Each fetch function appends (source, reason) on failure so callers can surface "X source
# unavailable" instead of silent empty results. The list belongs to the caller's context, not
# the process: Streamlit serves every user from one process, and a module-level list showed
# one user's warnings (including the companies they typed) to whoever searched next.
_fetch_warnings: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "fetch_warnings", default=None
)


def _warn_list() -> list:
    lst = _fetch_warnings.get()
    if lst is None:
        lst = []
        _fetch_warnings.set(lst)
    return lst


def _in_ctx(pool, fn, *args):
    """pool.submit that carries the caller's warning list into the worker thread."""
    _warn_list()
    return pool.submit(contextvars.copy_context().run, fn, *args)


def get_fetch_warnings() -> list[tuple[str, str]]:
    """Return and clear this caller's accumulated fetch warnings: [(source, reason), ...]"""
    lst = _warn_list()
    out = list(lst)
    lst.clear()
    return out


_SECRET_IN_TEXT = re.compile(r"(\?|&)[^\s'\"]*|(app_key|app_id|api_key|key|token)=[^\s&'\"]+", re.I)


def _warn(source: str, reason: str):
    # Exception text from requests includes the URL, and Adzuna/JSearch put credentials in
    # the query string: never pass that through to the page.
    clean = _SECRET_IN_TEXT.sub("", reason)
    logging.getLogger(__name__).info("source unavailable: %s: %s", source, clean)
    m = re.search(r"\b([45]\d\d)\b", clean)
    if m:
        msg = f"returned HTTP {m.group(1)}"
    elif re.search(r"timed? ?out|timeout", clean, re.I):
        msg = "timed out"
    else:
        msg = "temporarily unavailable"
    _warn_list().append((source, msg))


def _index_jobs_async(jobs: list) -> None:
    """Index fetched jobs into ChromaDB in a background thread. Never raises."""
    if not jobs:
        return

    def _do():
        try:
            from vector_store import index_job

            for j in jobs:
                if j.get("description", "").strip():
                    index_job(
                        job_id=str(j["id"]),
                        title=j.get("title", ""),
                        company=j.get("company", ""),
                        description=j.get("description", ""),
                        source=j.get("source", ""),
                        location=j.get("location", ""),
                    )
        except Exception:
            logging.getLogger(__name__).warning("suppressed error", exc_info=True)

    import threading

    threading.Thread(target=_do, daemon=True).start()


def _dedup_jobs(jobs: list[dict]) -> list[dict]:
    """
    Remove near-duplicate jobs across sources.
    Two jobs are duplicates if company + title are both highly similar.
    Keeps whichever version has richer data (salary preferred).
    """
    from difflib import SequenceMatcher

    def _norm(s: str) -> str:
        return re.sub(r"[^a-z0-9 ]", "", s.lower()).strip()

    def _sim(a: str, b: str) -> float:
        na, nb = _norm(a), _norm(b)
        if not na or not nb:
            return 0.0
        return SequenceMatcher(None, na, nb).ratio()

    kept: list[dict] = []
    for job in jobs:
        is_dup = False
        for i, existing in enumerate(kept):
            co_sim = _sim(existing.get("company", ""), job.get("company", ""))
            title_sim = _sim(existing.get("title", ""), job.get("title", ""))
            if co_sim >= 0.80 and title_sim >= 0.75:
                # Keep whichever has salary data; otherwise keep first seen
                if job.get("salary_min") and not existing.get("salary_min"):
                    kept[i] = job
                is_dup = True
                break
        if not is_dup:
            kept.append(job)
    return kept


ADZUNA_APP_ID = os.getenv("ADZUNA_APP_ID", "")
ADZUNA_APP_KEY = os.getenv("ADZUNA_APP_KEY", "")

# City presets → Adzuna country code + display label
CITY_PRESETS = {
    # ── Domestic ──────────────────────────────────────────────
    "🗽 New York": {"where": "New York", "country": "us", "flag": "🇺🇸"},
    "🌲 Raleigh": {"where": "Raleigh", "country": "us", "flag": "🇺🇸"},
    "🏙️ Charlotte": {"where": "Charlotte", "country": "us", "flag": "🇺🇸"},
    "🏛️ Washington DC": {"where": "Washington DC", "country": "us", "flag": "🇺🇸"},
    "🏙️ Chicago": {"where": "Chicago", "country": "us", "flag": "🇺🇸"},
    "🌴 Los Angeles": {"where": "Los Angeles", "country": "us", "flag": "🇺🇸"},
    "🌉 San Francisco": {"where": "San Francisco", "country": "us", "flag": "🇺🇸"},
    "🌞 Miami": {"where": "Miami", "country": "us", "flag": "🇺🇸"},
    "🏔️ Atlanta": {"where": "Atlanta", "country": "us", "flag": "🇺🇸"},
    "🤠 Dallas": {"where": "Dallas", "country": "us", "flag": "🇺🇸"},
    "🚀 Houston": {"where": "Houston", "country": "us", "flag": "🇺🇸"},
    "🐟 Seattle": {"where": "Seattle", "country": "us", "flag": "🇺🇸"},
    "🦞 Boston": {"where": "Boston", "country": "us", "flag": "🇺🇸"},
    "🏔️ Denver": {"where": "Denver", "country": "us", "flag": "🇺🇸"},
    "🎵 Nashville": {"where": "Nashville", "country": "us", "flag": "🇺🇸"},
    "🌍 Remote": {"where": "", "country": "us", "flag": "🌍"},
    # ── International ─────────────────────────────────────────
    "🇬🇧 London": {"where": "London", "country": "gb", "flag": "🇬🇧"},
    "🇳🇱 Amsterdam": {"where": "Amsterdam", "country": "nl", "flag": "🇳🇱"},
    "🇮🇹 Milan": {"where": "Milan", "country": "it", "flag": "🇮🇹"},
    "🇩🇪 Berlin": {"where": "Berlin", "country": "de", "flag": "🇩🇪"},
    "🇫🇷 Paris": {"where": "Paris", "country": "fr", "flag": "🇫🇷"},
    "🇨🇦 Toronto": {"where": "Toronto", "country": "ca", "flag": "🇨🇦"},
    "🇮🇪 Dublin": {"where": "Dublin", "country": "ie", "flag": "🇮🇪"},
    "🇨🇭 Zurich": {"where": "Zurich", "country": "ch", "flag": "🇨🇭"},
    "🇸🇪 Stockholm": {"where": "Stockholm", "country": "se", "flag": "🇸🇪"},
    "🇪🇸 Barcelona": {"where": "Barcelona", "country": "es", "flag": "🇪🇸"},
}


def _strip_html(html):
    # Some feeds (Jobicy) escape their HTML once or twice, so "&amp;lt;span data-x=...&amp;gt;"
    # arrives as text: decode until stable, then strip tags. Raw descriptions used to reach the
    # scorer and the AI full of markup.
    text = html or ""
    for _ in range(3):
        decoded = _html.unescape(text)
        if decoded == text:
            break
        text = decoded
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.replace("\u00a0", " ")
    return re.sub(r"\s+", " ", text).strip()


# ── Adzuna ───────────────────────────────────────────────────────


# Countries Adzuna runs a job index for (no Ireland or Sweden: adzuna.ie/.se don't exist).
ADZUNA_COUNTRIES = {
    "us",
    "gb",
    "ca",
    "au",
    "nz",
    "at",
    "be",
    "br",
    "ch",
    "de",
    "es",
    "fr",
    "in",
    "it",
    "mx",
    "nl",
    "pl",
    "sg",
    "za",
}


def country_for(location: str) -> str:
    """Adzuna country code for a place: matched against the city presets, else US."""
    loc = (location or "").lower()
    for info in CITY_PRESETS.values():
        name = info["where"].lower()
        if name and name not in ("remote", "") and name in loc:
            return info["country"]
    return "us"


def fetch_adzuna(role, where="", country="us", num_results=20):
    if not (ADZUNA_APP_ID and ADZUNA_APP_KEY) or country not in ADZUNA_COUNTRIES:
        return []
    url = f"https://api.adzuna.com/v1/api/jobs/{country}/search/1"
    params = {
        "app_id": ADZUNA_APP_ID,
        "app_key": ADZUNA_APP_KEY,
        "what": role,
        "results_per_page": num_results,
    }
    if where:
        params["where"] = where
    try:
        r = requests.get(url, params=params, timeout=10)
        r.raise_for_status()
        jobs = []
        for j in r.json().get("results", []):
            jobs.append(
                {
                    "id": f"az_{j.get('id', '')}",
                    "title": j.get("title", ""),
                    "company": j.get("company", {}).get("display_name", "Unknown"),
                    "location": j.get("location", {}).get("display_name", where or country.upper()),
                    "salary_min": j.get("salary_min"),
                    "salary_max": j.get("salary_max"),
                    "description": j.get("description", ""),
                    "url": j.get("redirect_url", ""),
                    "source": "Adzuna",
                    "date": (j.get("created") or "")[:10],
                    "country": country,
                }
            )
        return jobs
    except Exception as e:
        _warn("Adzuna", str(e))
        return []


# ── Jobicy ───────────────────────────────────────────────────────

_JOBICY_GEO = {
    "us": "USA",
    "gb": "UK",
    "nl": "Netherlands",
    "it": "Italy",
    "de": "Germany",
    "fr": "France",
}


def fetch_jobicy(role, country="", num_results=20):
    url = "https://jobicy.com/api/v2/remote-jobs"
    params = {"count": min(num_results, 50), "tag": role}
    geo = _JOBICY_GEO.get(country, "")
    if geo:
        params["geo"] = geo
    try:
        r = requests.get(url, params=params, timeout=10)
        r.raise_for_status()
        jobs = []
        for j in r.json().get("jobs", [])[:num_results]:
            desc = _strip_html(j.get("jobDescription", j.get("jobExcerpt", "")))
            jobs.append(
                {
                    "id": f"jc_{j.get('id', '')}",
                    "title": j.get("jobTitle", ""),
                    "company": j.get("companyName", "Unknown"),
                    "location": j.get("jobGeo") or "Remote",
                    "salary_min": None,
                    "salary_max": None,
                    "description": desc,
                    "url": j.get("url", ""),
                    "source": "Jobicy",
                    "date": (j.get("pubDate") or "")[:10],
                    "country": country,
                }
            )
        return jobs
    except Exception as e:
        _warn("Jobicy", str(e))
        return []


# ── The Muse ─────────────────────────────────────────────────────


def fetch_muse(role, num_results=15):
    url = "https://www.themuse.com/api/public/jobs"
    keywords = [w.lower() for w in role.split() if len(w) > 2]
    collected = []

    for page in range(6):
        if len(collected) >= num_results * 4:
            break
        try:
            r = requests.get(url, params={"page": page, "descending": "true"}, timeout=10)
            r.raise_for_status()
            results = r.json().get("results", [])
            if not results:
                break
            collected.extend(results)
        except Exception:
            break

    jobs = []
    for j in collected:
        title = j.get("name", "").lower()
        desc = _strip_html(j.get("contents", ""))
        # Require all keywords in title OR all keywords in description (strict match)
        title_match = not keywords or all(kw in title for kw in keywords)
        desc_match = not keywords or all(kw in desc.lower() for kw in keywords)
        if not (title_match or desc_match):
            continue
        locs = j.get("locations", [])
        loc = locs[0].get("name", "Remote") if locs else "Remote"
        jobs.append(
            {
                "id": f"mu_{j.get('id', '')}",
                "title": j.get("name", ""),
                "company": j.get("company", {}).get("name", "Unknown"),
                "location": loc,
                "salary_min": None,
                "salary_max": None,
                "description": desc,
                "url": j.get("refs", {}).get("landing_page", ""),
                "source": "The Muse",
                "date": (j.get("publication_date") or "")[:10],
                "country": "us",
            }
        )
        if len(jobs) >= num_results:
            break
    return jobs


# ── Remotive ─────────────────────────────────────────────────────

_REMOTIVE_CATEGORY = {
    "software": "software-dev",
    "engineer": "software-dev",
    "developer": "software-dev",
    "data": "data",
    "analyst": "data",
    "scientist": "data",
    "product": "product",
    "design": "design",
    "ux": "design",
    "marketing": "marketing",
    "sales": "sales",
    "finance": "finance",
    "hr": "human-resources",
    "recruiter": "human-resources",
    "devops": "devops-sysadmin",
    "security": "cybersecurity",
    "management": "management-finance",
    "project": "project-management",
}


def fetch_remotive(role, num_results=15):
    """Remote jobs from Remotive — free, no API key required."""
    role_lower = role.lower()
    category = next((v for k, v in _REMOTIVE_CATEGORY.items() if k in role_lower), "")
    try:
        params = {"limit": 20}
        if category:
            params["category"] = category
        else:
            params["search"] = role
        r = requests.get(
            "https://remotive.com/api/remote-jobs",
            params=params,
            timeout=10,
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
            },
        )
        r.raise_for_status()
        jobs = []
        for j in r.json().get("jobs", [])[:num_results]:
            desc = _strip_html(j.get("description", ""))
            sal_min, sal_max = None, None
            sal_str = j.get("salary", "") or ""
            # Capture K suffix explicitly so "$500K" → 500,000 (not 500)
            m = re.search(r"\$?([\d,]+)([kK])?\s*[-–]\s*\$?([\d,]+)([kK])?", sal_str)
            if m:
                lo = float(m.group(1).replace(",", ""))
                hi = float(m.group(3).replace(",", ""))
                lo_k = bool(m.group(2))
                hi_k = bool(m.group(4))
                sal_min = lo * 1000 if (lo_k or lo < 500) else lo
                sal_max = hi * 1000 if (hi_k or hi < 500) else hi
            jobs.append(
                {
                    "id": f"rm_{j.get('id', '')}",
                    "title": j.get("title", ""),
                    "company": j.get("company_name", "Unknown"),
                    "location": j.get("candidate_required_location") or "Remote",
                    "salary_min": sal_min,
                    "salary_max": sal_max,
                    "description": desc[:8000],
                    "url": j.get("url", ""),
                    "source": "Remotive",
                    "date": (j.get("publication_date") or "")[:10],
                    "country": "us",
                }
            )
        return jobs
    except Exception as e:
        _warn("Remotive", str(e))
        return []


# ── Arbeitnow ─────────────────────────────────────────────────────


def fetch_arbeitnow(role, num_results=15):
    """European & remote jobs from Arbeitnow — free, no API key required."""
    try:
        r = requests.get(
            "https://www.arbeitnow.com/api/job-board-api",
            timeout=10,
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
            },
        )
        r.raise_for_status()
        jobs = []
        # API ignores search param — filter client-side across title + tags
        kw = [w for w in role.lower().split() if len(w) > 2]
        for j in r.json().get("data", []):
            title = j.get("title", "").lower()
            tags = " ".join(j.get("tags", [])).lower()
            desc = _strip_html(j.get("description", "")).lower()
            combined = title + " " + tags
            if kw:
                # Require all keywords in title+tags OR at least 2 in description
                title_ok = all(k in combined for k in kw)
                desc_hits = sum(1 for k in kw if k in desc)
                if not title_ok and desc_hits < max(2, len(kw) // 2):
                    continue
            desc = _strip_html(j.get("description", ""))
            loc = j.get("location", "Remote")
            if j.get("remote"):
                loc = "Remote" if loc == "" else f"{loc} / Remote"
            jobs.append(
                {
                    "id": f"an_{j.get('slug', j.get('title', '')[:20])}",
                    "title": j.get("title", ""),
                    "company": j.get("company_name", "Unknown"),
                    "location": loc,
                    "salary_min": None,
                    "salary_max": None,
                    "description": desc[:8000],
                    "url": j.get("url", ""),
                    "source": "Arbeitnow",
                    "date": str(j.get("created_at") or "")[:10],
                    "country": "eu",
                }
            )
            if len(jobs) >= num_results:
                break
        return jobs
    except Exception as e:
        _warn("Arbeitnow", str(e))
        return []


# ── JSearch (RapidAPI) ──────────────────────────────────────────


def fetch_jsearch(role: str, location: str = "", num_results: int = 15) -> list[dict]:
    """
    JSearch API via RapidAPI — aggregates Indeed, LinkedIn, Glassdoor, and more.
    Requires JSEARCH_API_KEY in .env (free tier: 100 req/month).
    """
    key = os.getenv("JSEARCH_API_KEY", "")
    if not key:
        return []
    query = f"{role} in {location}" if location else role
    try:
        r = requests.get(
            "https://jsearch.p.rapidapi.com/search",
            headers={
                "X-RapidAPI-Key": key,
                "X-RapidAPI-Host": "jsearch.p.rapidapi.com",
            },
            params={"query": query, "page": "1", "num_pages": "1"},
            timeout=12,
        )
        r.raise_for_status()
        jobs = []
        for j in r.json().get("data", [])[:num_results]:
            sal_min = j.get("job_min_salary")
            sal_max = j.get("job_max_salary")
            # Convert hourly → annual
            if sal_min and str(j.get("job_salary_period", "")).lower() == "hour":
                sal_min = sal_min * 2080
                sal_max = (sal_max or sal_min) * 2080
            loc_parts = filter(None, [j.get("job_city"), j.get("job_state")])
            jobs.append(
                {
                    "id": f"js_{j.get('job_id', '')}",
                    "title": j.get("job_title", ""),
                    "company": j.get("employer_name", "Unknown"),
                    "location": ", ".join(loc_parts) or location or "Unknown",
                    "salary_min": sal_min,
                    "salary_max": sal_max,
                    "description": (j.get("job_description") or "")[:8000],
                    "url": j.get("job_apply_link") or j.get("job_google_link") or "",
                    "source": "JSearch",
                    "date": (j.get("job_posted_at_datetime_utc") or "")[:10],
                    "country": "us",
                }
            )
        return jobs
    except Exception as e:
        _warn("JSearch", str(e))
        return []


# ── Multi-city search ────────────────────────────────────────────


# ── Profile-aware job checks ──────────────────────────────────────
_NO_SPONSOR = re.compile(
    r"\b(?:not|unable to|cannot|can't|won't|will not|do not|does not|are not able to)\s+"
    r"(?:\w+\s+){0,3}sponsor"
    r"|\bno\s+(?:visa\s+)?sponsorship"
    r"|\bwithout\s+(?:the\s+need\s+for\s+)?(?:\w+\s+)?sponsorship"
    r"|\bmust\s+be\s+(?:a\s+)?u\.?s\.?\s+citizen",
    re.I,
)


def needs_sponsorship(profile: dict | None) -> bool:
    return str((profile or {}).get("work_auth", "")).lower().startswith("will need")


def says_no_sponsorship(job: dict) -> bool:
    return bool(_NO_SPONSOR.search(job.get("description") or ""))


# "7+ years of experience", "5-7 years' experience", "minimum of 4 years in"
_YEARS_REQ = re.compile(
    r"(\d{1,2})\s*(?:\+|plus)?\s*(?:-|to|–)?\s*(?:\d{1,2}\s*\+?\s*)?years?['’]?\s+"
    r"(?:of\s+)?(?:\w+\s+){0,3}(?:experience|exp\b)",
    re.I,
)


def min_years_required(description: str) -> int | None:
    nums = [int(m.group(1)) for m in _YEARS_REQ.finditer(description or "")]
    nums = [n for n in nums if n <= 20]
    return min(nums) if nums else None


# ── Company career pages (Greenhouse / Lever / Ashby public job-board APIs) ──
# These are the official, keyless feeds companies publish for their own careers pages, so any
# user can follow specific employers regardless of city or whether a paid job API is configured.

_BOARD_CACHE: dict[str, tuple[str, str] | None] = {}
_BOARD_CACHE_MAX = 2000
MAX_COMPANIES = 15  # each unknown name costs up to 9 outbound lookups
_BOARD_TIMEOUT = 15


def _board_slugs(company: str) -> list[str]:
    base = re.sub(r"[^a-z0-9 ]", "", company.lower())
    base = re.sub(
        r"\b(inc|llc|ltd|corp|corporation|co|company|technologies|labs)\b", "", base
    ).strip()
    words = base.split()
    out = ["".join(words), "-".join(words)]
    if words:
        out.append(words[0])
    return list(dict.fromkeys(x for x in out if x))


def _board_jobs(kind: str, slug: str) -> list[dict]:
    if kind == "greenhouse":
        r = requests.get(
            f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
            params={"content": "true"},
            timeout=_BOARD_TIMEOUT,
            allow_redirects=False,
        )
        r.raise_for_status()
        return [
            {
                "id": f"gh_{slug}_{j['id']}",
                "title": j.get("title", ""),
                "location": (j.get("location") or {}).get("name", ""),
                "url": j.get("absolute_url", ""),
                "description": _strip_html(_html.unescape(j.get("content") or ""))[:8000],
                "date": (j.get("updated_at") or "")[:10],
            }
            for j in r.json().get("jobs", [])
        ]
    if kind == "lever":
        r = requests.get(
            f"https://api.lever.co/v0/postings/{slug}",
            params={"mode": "json"},
            timeout=_BOARD_TIMEOUT,
            allow_redirects=False,
        )
        r.raise_for_status()
        return [
            {
                "id": f"lv_{slug}_{j['id']}",
                "title": j.get("text", ""),
                "location": (j.get("categories") or {}).get("location", ""),
                "url": j.get("hostedUrl", ""),
                "description": (j.get("descriptionPlain") or "")[:8000],
                "date": "",
            }
            for j in r.json()
        ]
    if kind == "smartrecruiters":
        r = requests.get(
            f"https://api.smartrecruiters.com/v1/companies/{slug}/postings",
            params={"limit": 100},
            timeout=_BOARD_TIMEOUT,
            allow_redirects=False,
        )
        r.raise_for_status()
        return [
            {
                "id": f"sr_{slug}_{j['id']}",
                "title": j.get("name", ""),
                "location": (j.get("location") or {}).get("fullLocation", "")
                + (" (Remote)" if (j.get("location") or {}).get("remote") else ""),
                "url": f"https://jobs.smartrecruiters.com/{slug}/{j['id']}",
                "description": "",  # list view has none; filled for matches (_sr_description)
                "detail": j.get("ref", ""),
                "date": (j.get("releasedDate") or "")[:10],
                "board_name": (j.get("company") or {}).get("name", ""),
            }
            for j in r.json().get("content", [])
        ]
    if kind == "recruitee":
        r = requests.get(
            f"https://{slug}.recruitee.com/api/offers",
            timeout=_BOARD_TIMEOUT,
            allow_redirects=False,
        )
        r.raise_for_status()
        return [
            {
                "id": f"rc_{slug}_{j['id']}",
                "title": j.get("title", ""),
                "location": (j.get("location") or "") + (" (Remote)" if j.get("remote") else ""),
                "url": j.get("careers_url", ""),
                "description": _strip_html(_html.unescape(j.get("description") or ""))[:8000],
                "date": (j.get("published_at") or j.get("created_at") or "")[:10],
                "board_name": j.get("company_name", ""),
            }
            for j in r.json().get("offers", [])
        ]
    r = requests.get(
        f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
        timeout=_BOARD_TIMEOUT,
        allow_redirects=False,
    )
    r.raise_for_status()
    return [
        {
            "id": f"ab_{slug}_{j['id']}",
            "title": j.get("title", ""),
            "location": j.get("location", "") or ("Remote" if j.get("isRemote") else ""),
            "url": j.get("jobUrl", ""),
            "description": (j.get("descriptionPlain") or "")[:8000],
            "date": (j.get("publishedAt") or "")[:10],
        }
        for j in r.json().get("jobs", [])
    ]


_BOARD_URL = re.compile(
    r"(?:boards(?:-api)?\.greenhouse\.io/(?:v1/boards/)?|job-boards\.greenhouse\.io/)([A-Za-z0-9_-]+)"
    r"|jobs\.lever\.co/([A-Za-z0-9_-]+)|jobs\.ashbyhq\.com/([A-Za-z0-9_.-]+)"
    r"|(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)|([A-Za-z0-9-]+)\.recruitee\.com"
)
_BOARD_KINDS = ("greenhouse", "lever", "ashby", "smartrecruiters", "recruitee")


def _name_ok(company: str, board_name: str) -> bool:
    # Same slug, different company (greenhouse "ramp" is not Ramp): check the board's own name.
    if not board_name:
        return True
    first = (re.findall(r"[a-z0-9]+", company.lower()) or [""])[0]
    return first in re.sub(r"[^a-z0-9]", "", board_name.lower())


def _sr_description(detail_url: str) -> str:
    if not detail_url.startswith("https://api.smartrecruiters.com/"):
        return ""
    try:
        r = requests.get(detail_url, timeout=_BOARD_TIMEOUT, allow_redirects=False)
        r.raise_for_status()
        sec = r.json()["jobAd"]["sections"]
        text = " ".join(
            (sec.get(k) or {}).get("text", "") for k in ("jobDescription", "qualifications")
        )
        return _strip_html(_html.unescape(text))[:8000]
    except Exception:
        logging.getLogger(__name__).warning("SmartRecruiters detail failed", exc_info=True)
        return ""


def _greenhouse_name_ok(slug: str, company: str) -> bool:
    try:
        name = (
            requests.get(
                f"https://boards-api.greenhouse.io/v1/boards/{slug}", timeout=_BOARD_TIMEOUT
            )
            .json()
            .get("name", "")
        )
    except Exception:
        return True
    first = (re.findall(r"[a-z0-9]+", company.lower()) or [""])[0]
    return first in re.sub(r"[^a-z0-9]", "", name.lower())


def resolve_board(company: str) -> tuple[str, str] | None:
    """(ats, slug) for a company name or a pasted careers-page link, or None."""
    m = _BOARD_URL.search(company)
    if m:
        kind = _BOARD_KINDS[[i for i, g in enumerate(m.groups()) if g][0]]
        return kind, next(g for g in m.groups() if g)
    key = company.strip().lower()
    if key in _BOARD_CACHE:
        return _BOARD_CACHE[key]
    found = None
    for slug in _board_slugs(company):
        for kind in _BOARD_KINDS:
            try:
                jobs = _board_jobs(kind, slug)
                if jobs and (
                    _greenhouse_name_ok(slug, company)
                    if kind == "greenhouse"
                    else _name_ok(company, jobs[0].get("board_name", ""))
                ):
                    found = (kind, slug)
                    break
            except Exception:  # noqa: S112 - a miss on one board/slug is the normal case
                continue
        if found:
            break
    if len(_BOARD_CACHE) >= _BOARD_CACHE_MAX:
        _BOARD_CACHE.pop(next(iter(_BOARD_CACHE)))
    _BOARD_CACHE[key] = found
    return found


def _role_matches(role: str, title: str) -> bool:
    words = [w for w in re.findall(r"[a-z]+", role.lower()) if len(w) > 2]
    t = title.lower()
    return not words or all(w in t for w in words)


def fetch_company_jobs(
    role: str, companies: list[str], cities: list[str] | None = None
) -> list[dict]:
    """Open roles at specific companies, from their own career pages. `cities` are plain place
    names ("Denver"); a job matches if its location mentions one of them or is remote."""
    from concurrent.futures import ThreadPoolExecutor

    wanted = [c.lower() for c in (cities or []) if c]

    def _one(company: str) -> list[dict]:
        board = resolve_board(company)
        if not board:
            return []
        try:
            jobs = _board_jobs(*board)
        except Exception:
            logging.getLogger(__name__).warning("%s careers feed failed", company, exc_info=True)
            _warn(f"{company} careers", "couldn't load their job board right now")
            return []
        out = []
        for j in jobs:
            loc = (j["location"] or "").lower()
            if not _role_matches(role, j["title"]):
                continue
            if wanted and not ("remote" in loc or any(c in loc for c in wanted)):
                continue
            if not j["description"] and j.get("detail") and len(out) < 10:
                j["description"] = _sr_description(j["detail"])
            out.append(
                {
                    **j,
                    "company": board[1].replace("-", " ").title()
                    if _BOARD_URL.search(company)
                    else company.strip(),
                    "salary_min": None,
                    "salary_max": None,
                    "source": "Company careers",
                    "country": "us",
                }
            )
        return out

    with ThreadPoolExecutor(max_workers=6) as pool:
        selected = [c for c in companies if c.strip()][:MAX_COMPANIES]
        futs = [_in_ctx(pool, _one, c) for c in selected]
        results = [f.result() for f in futs]
    return [j for batch in results for j in batch]


def city_info(city_key: str) -> dict:
    """Preset city, or any place the user typed (e.g. "Boise, ID")."""
    if city_key in CITY_PRESETS:
        return CITY_PRESETS[city_key]
    return {"where": city_key.strip(), "country": "us", "flag": ""}


def city_name(city_key: str) -> str:
    return city_info(city_key)["where"].split(",")[0].strip()


def fetch_jobs_multicity(role, selected_cities, num_per_city=10, companies=None):
    """
    Fetch jobs across cities, plus open roles at `companies` from their career pages.
    selected_cities: CITY_PRESETS keys or typed place names, e.g. ["🗽 New York", "Boise, ID"]
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    all_jobs = []
    seen_ids = set()

    def _fetch_city(city_key):
        info = city_info(city_key)
        jobs = fetch_adzuna(role, info["where"], info["country"], num_per_city)
        jobs += fetch_jsearch(role, info["where"], num_per_city)
        for j in jobs:
            j["city_label"] = city_key
        if not jobs:
            # No city-capable source configured: offer country-wide remote roles, labelled as
            # remote. (Labelling them with the city made remote jobs look local.)
            for j in fetch_jobicy(role, info["country"], num_per_city):
                j["city_label"] = "🌍 Remote"
                jobs.append(j)
        return jobs

    if "🌍 Remote" in selected_cities:
        remote_jobs = []
        remote_jobs += fetch_jobicy(role, "", num_per_city)
        remote_jobs += fetch_muse(role, num_per_city)
        remote_jobs += fetch_remotive(role, num_per_city)
        for j in remote_jobs:
            j["city_label"] = "🌍 Remote"
        all_jobs += remote_jobs

    if "🏙️ Charlotte" in selected_cities:
        try:
            from charlotte_jobs import fetch_all_charlotte_design_jobs

            clt_jobs = fetch_all_charlotte_design_jobs(target_roles=[role])
            for j in clt_jobs:
                j["city_label"] = "🏙️ Charlotte"
            all_jobs += clt_jobs
        except Exception as e:
            _warn("Charlotte", str(e))

    non_remote = [c for c in selected_cities if c != "🌍 Remote"]
    if non_remote:
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = {_in_ctx(pool, _fetch_city, c): c for c in non_remote}
            for fut in as_completed(futures):
                all_jobs += fut.result()

    if companies:
        for j in fetch_company_jobs(role, companies, [city_name(c) for c in non_remote]):
            j["city_label"] = "🏢 Target companies"
            all_jobs.append(j)

    # Deduplicate by id first, then by fuzzy title+company
    unique = []
    for j in all_jobs:
        if j["id"] not in seen_ids:
            seen_ids.add(j["id"])
            unique.append(j)

    result = _dedup_jobs(unique)
    _index_jobs_async(result)
    return result


def fetch_jobs(role, location="", num_results=20):
    """Single-location search — hits all available sources."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    jobs = []
    seen_ids = set()

    def _add(fetched):
        for j in fetched:
            if j["id"] not in seen_ids:
                seen_ids.add(j["id"])
                jobs.append(j)

    if ADZUNA_APP_ID and ADZUNA_APP_KEY:
        _add(fetch_adzuna(role, location, country_for(location), num_results))

    if "charlotte" in location.lower():
        try:
            from charlotte_jobs import fetch_all_charlotte_design_jobs

            _add(fetch_all_charlotte_design_jobs(target_roles=[role]))
        except Exception as e:
            _warn("Charlotte", str(e))

    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [
            _in_ctx(pool, fetch_jobicy, role, "", 12),
            _in_ctx(pool, fetch_muse, role, 10),
            _in_ctx(pool, fetch_remotive, role, 12),
            _in_ctx(pool, fetch_arbeitnow, role, 10),
            _in_ctx(pool, fetch_jsearch, role, location, 10),
        ]
        for f in as_completed(futures):
            try:
                _add(f.result())
            except Exception:
                logging.getLogger(__name__).warning("suppressed error", exc_info=True)

    result = _dedup_jobs(jobs)
    _index_jobs_async(result)
    return result


def has_adzuna():
    return bool(ADZUNA_APP_ID and ADZUNA_APP_KEY)


def has_city_search() -> bool:
    return has_adzuna() or bool(os.getenv("JSEARCH_API_KEY"))


def has_jsearch():
    return bool(os.getenv("JSEARCH_API_KEY"))
