# Claude Code Context — CareerIQ / job_finder

## Run command
```bash
cd ~/Projects/job_finder && streamlit run app.py
```
Note: `~/job_finder` is a symlink → `~/Projects/job_finder` (canonical live location).
`~/Documents/Projects/job_finder` is a stale path from before the project moved — do not use it.

## Backup system
- Script: `bash ~/Projects/job_finder/backup.sh`
- Saves local snapshot to `backups/YYYYMMDD_HHMMSS/` (keeps 10) — captures all .py files, pages/, tests/, .env, DBs, config files
- Also mirrors the live tree to `~/Documents/Projects/job_finder/` (off-tree canonical copy)
- **"Save" or "backup" = run `bash ~/Projects/job_finder/backup.sh`**

## Architecture: 48 Python files total

### Entry points
| File | Role |
|------|------|
| `app.py` | Streamlit entry — `st.navigation()` multi-page setup, auth gate, CSS injection |
| `api.py` | FastAPI REST API — CORS locked, fail-secure auth, payload size limits |

### Core backend
| File | Role |
|------|------|
| `db.py` | Dual-mode DB layer — PostgreSQL (cloud) or SQLite (local) via DATABASE_URL |
| `resume_parser.py` | PDF/DOCX extraction with two-column layout detection, skill alias resolution |
| `resume_editor.py` | Bullet scoring, buzzword detection, section analysis, metric differentiation |
| `scorer.py` | Semantic job scoring — sentence-transformers + keyword fallback |
| `tracker.py` | Application pipeline — thread-safe, dual-backend via db.py |
| `claude_ai.py` | Claude API calls (Haiku 5.5 low effort, Sonnet 5.5 medium + server fallback), quota, streaming |
| `resume_builder.py` | Full resume rebuild (Opus 5.5, structured outputs, server-side fallback) + DOCX/PDF renderers + fact check |
| `writing_suite.py` | Write page prompts (application questions, outreach emails, bio) — Claude-first, template fallback |
| `ai_tools.py` | Keyword ATS scan, skill gap analysis, template fallbacks |
| `job_fetcher.py` | Multi-source job search — Jobicy, Remotive, Arbeitnow, company careers feeds; Adzuna/JSearch with keys (The Muse removed 2026-12-28: Cloudflare 403) |
| `job_market.py` | FRED macro data, BLS projections, RSS news feeds |
| `market_intel.py` | HackerNews hiring signals, GitHub trending, Jobicy skill counts |
| `linkedin_editor.py` | LinkedIn headline/about/DM generation, profile scoring |
| `salary_intel.py` | Role-based salary estimates with city cost-of-living multipliers |
| `vector_store.py` | ChromaDB semantic job store |
| `profile_store.py` | User profiles + STAR stories — dual-backend via db.py |
| `analytics.py` | Usage event tracking — dual-backend via db.py |
| `auth.py` | bcrypt password hashing, user accounts — dual-backend via db.py |
| `eval_engine.py` | LLM output quality scoring — grounding, specificity, relevance, tone |
| `ab_testing.py` | Resume A/B outcome tracking with response rate correlation |
| `company_research.py` | Company brief — Google News (12 mo), recent HN, site tech stack, open roles from the company's careers feed, Sonnet synthesis |
| `mcp_server.py` | MCP server — 7 tools for Claude Desktop / Cursor integration |
| `career_level.py` | Career level detection (entry/mid/senior/executive) |
| `pdf_export.py` | Resume report + writing output PDF generation |
| `charlotte_jobs.py` | Charlotte-specific job sources |
| `job_alerts.py` | ntfy push notification system |
| `background_scanner.py` | Scheduled job scanner daemon — cloud-aware, no-op notifications on cloud |
| `utils.py` | CSS injection, shared HTML helpers, xe() XSS escaping |
| `interview_prep.py` | Interview prep pack + answer feedback (Sonnet 5.5, structured outputs) |
| `rebuild_ui.py` | The rebuild panel, shared by Resume (free-form) and Apply (per job) |
| `registry.py` | System map: every module (page/component/library/tool/dormant), per-user stores, hub kinds |
| `career_hub.py` | Shared per-user memory: tools post what they learned about a job/company, others read it |

### Pages (pages/)
| File | Page |
|------|------|
| `1_Resume.py` | Resume — Rebuild with AI (full rewrite + Word/PDF), Review, Bullet Coach, Edit & Versions |
| `2_Jobs.py` | Find Jobs — search, filters, fit scoring; card actions open Apply / Company / Interview with the job |
| `3_LinkedIn.py` | LinkedIn — AI profile review (vs resume), headlines, About, messages, skills |
| `4_Write.py` | Write — application questions, outreach emails, offer comparison, search strategy |
| `5_Interview.py` | Interview Prep — AI prep pack per job + graded practice, STAR stories, salary scripts, debrief |
| `6_Track.py` | Track — pipeline, follow-ups, network CRM, scanner history, resume-version A/B |
| `7_Market.py` | Market Intelligence — admin only (nav + page check) |
| `8_Profile.py` | My Profile — preferences, scanner config, job alerts |
| `9_Apply.py` | Apply — one job: tailored resume (rebuild_ui) + cover letter + track applied + thank-you |
| `10_Stats.py` | Platform Stats — usage events, AI output quality; admin only |
| `11_Company.py` | Company Research — one-employer brief (job cards prefill it) |
| `12_AutoApply.py` | Auto Apply — DORMANT (out of the nav since 2026-12-28; see registry.DORMANT) |

### Tests (tests/)
- 209 passing tests (non-slow suite), on SQLite and on Postgres (CI runs both on every push)
- Run: `pytest tests/ -m "not slow" -q`
- Postgres locally: `DATABASE_URL=postgresql://... pytest tests/ -m "not slow and not network"`
  (each test gets a fresh schema; tests must close every connection they open)
- Browser walk-through of the account lifecycle (slow, isolated copy): `pytest tests/test_e2e_accounts.py`

## The framework (2026-12-28) — separate tools, one connected system
Same pattern as stockbot's nervous system; CareerIQ is one project under ~/stockbot/tools/auditor.py.
- **`registry.py`** maps every .py: PAGES, COMPONENTS (trigger: launchd/gha/manual + outputs with
  max age), LIBRARIES (by stage), TOOLS, DORMANT; plus STORES (every per-user table) and HUB_KINDS.
  **Adding a module = listing it in registry.py first.** `tests/test_framework.py` (every push) fails
  on an unregistered or missing file, a live import of a DORMANT module, a dormant page in the nav, a
  user_id table not in STORES / guest._STORES, and a hub kind whose listed posters/readers don't
  post/read it. `health_checks.py` (daily, Telegram on HIGH) repeats the file/dormant checks locally,
  checks every launchd component is loaded, scanner freshness/duration/yield, push drift, CI, live site.
- **`career_hub.py`** (`career_facts` table, through db.py, purged with the account): a tool that learns
  something about a job or employer posts it (`post(kind, key, data, *, user_id)`), others read it
  (`get` / `for_job`). Keys: `job_key(job)` (company+title, so a search result, saved job and prefill
  meet) and `company_key(name)`. Today: Company Research posts `company_brief` → Interview prep pack and
  the cover letter use it; Find Jobs posts `fit_assessment` → shown on Apply; Interview posts
  `prep_pack` and Apply posts `cover_letter` so both survive sign-out. The cover letter also gets the
  user's STAR stories. New cross-tool data goes on the hub with a HUB_KINDS entry, not a session key.

## Key files
- `.env` — API keys (ANTHROPIC_API_KEY, FRED_KEY, GITHUB_TOKEN, etc.)
- `db.py` — dual-mode database layer; set DATABASE_URL for PostgreSQL, omit for SQLite
- `applications.db` — application pipeline (SQLite, local only)
- `users.db` — user accounts (SQLite, local only)
- `analytics.db` — usage event tracking (SQLite, local only)
- `requirements.txt` — Python dependencies
- `Makefile` — `make run`, `make test`, `make lint`

## API keys (all in .env)
- `ANTHROPIC_API_KEY` — required for all AI features
- `DATABASE_URL` — PostgreSQL connection string for cloud deployment (omit to use SQLite locally)
- `FRED_KEY` — FRED economic data (Market page)
- `GITHUB_TOKEN` — GitHub trending (optional, raises rate limit)
- `ADZUNA_APP_ID` / `ADZUNA_APP_KEY` — live job listings (optional)
- `JSEARCH_API_KEY` — JSearch job listings (optional)

## Rules
- Python: `/opt/anaconda3/bin/python3`
- Never read all pages at once — search for specific functions
- Parameterized SQL only (no f-string interpolation with user data)
- `xe()` from utils for all user-facing HTML rendering (XSS protection)
- `_sanitize()` in claude_ai.py for all user input before Claude API calls
- Threading lock in tracker.py for all DB writes
- Streamlit uses `st.navigation()` — never call `st.set_page_config()` in page files
- **Every user-owned row/file is per-user.** Tables carry `user_id`; every read, update and delete
  filters on it (`WHERE id=? AND user_id=?`); uniqueness is `UNIQUE(key, user_id)`, never global.
  Pages pass `st.session_state.get("active_user_id", 1)` explicitly. Never rely on the `user_id=1`
  default from a page. `tests/test_user_isolation.py` must cover any new store.
- Sign Out clears all of `st.session_state`. Don't add per-user state that outlives it.
- The scanner (`--watch`) scans every non-demo, non-guest user with target roles; macOS popups only go to `--user-id`
- `user_id` is keyword-only and required on every per-user function (`f(..., *, user_id)`); never add a default.
- Guest mode ("Try it free", guest.py): each visitor is a real, isolated user on `@guest.careeriq.invalid`,
  seeded with sample data, purged after 24h unless converted. A new per-user store MUST be added to
  `guest._STORES`/`purge_user_data`; `tests/test_guest.py` fails if any table with `user_id` keeps rows.
- Chroma (`vector_store.py`) is single-process: each process role uses its own dir via `CAREERIQ_CHROMA_DIR`
  (app `chroma_db/`, scanner `chroma_db_scanner/`, tests a temp dir). Never point two processes at one dir.
- Every per-user store goes through db.py (Postgres in the cloud). Streamlit Cloud wipes local files on
  restart, so never keep user data in a local file or SQLite-only module.
- New stores: add to `guest._STORES` and `guest._ensure_stores()`; export, account deletion and guest
  cleanup all walk that list.
- Profile writers must create the row (`_ensure_row`); an UPDATE-only write silently loses data.
- Watched companies come from public Greenhouse/Lever/Ashby/SmartRecruiters/Recruitee feeds (`job_fetcher.fetch_company_jobs`), max 15.
- Admin-only UI is keyed on `ADMIN_USER_IDS` (ids, never emails).
- Fetch warnings are per caller (`job_fetcher._fetch_warnings` ContextVar); worker threads must be
  started with `_in_ctx(pool, fn, ...)`. Warnings carry only "HTTP <code>"/"timed out": request
  error text contains URLs, and Adzuna/JSearch put credentials in the query string.
- Career-feed requests use `allow_redirects=False`.
- `scorer.scam_flags(job)` is applied in the Jobs page, the scanner and job alerts: keep all three.
- Scanner relevance is `background_scanner.title_matches_roles` (field words, not generic nouns like
  "associate"/"analyst"); fast scores cap at 95 and need 8+ keyword hits for full credit.
- Guest demo data (`demo_seed.py`) must match `utils.DEMO_RESUME_TEXT` (marketing analytics).
- `.github/workflows/keepalive.yml` wakes the Community Cloud app every 6h (it sleeps after 12h idle).
- No `except Exception: pass`: log it (`logging.getLogger(__name__).warning(..., exc_info=True)`) or catch the
  specific expected exception.
- Resume rebuild (`resume_builder.py`): never-invent rule in the prompt, then `unsupported_claims`
  flags numbers/skills not in the original on the page. Keep both. Model output passes `_clean`
  (tags, link keywords stripped) and is still escaped (`xe`/`_md`) wherever it renders.
- Rebuilds use the heavy quota (`_ai_quota_block(heavy=True)`: guest 2/day, new 3, user 10,
  global 150), on top of the per-call buckets. Any new top-model call should use it too.
- Job descriptions: `_strip_html` decodes entities before stripping (Jobicy double-escapes);
  descriptions are capped at 8000 chars, not 2000 (requirements sections were cut).
- All Claude requests go through `claude_ai._messages_api` (effort, thinking headroom, Sonnet
  fallback) and `_final_text` (refusal/empty handling). Don't build request kwargs by hand.
  Answer length is set in the prompt: max_tokens gets +4000 headroom for thinking.
- One place per job: tailoring, cover letters and thank-you notes live on Apply (job cards'
  "Apply kit" opens it). Don't re-add them to Jobs or Write. Saved jobs store `description`.
- Writing prompts output only the text the user sends (no notes to the user) and use only facts
  from the resume; pass the full resume/posting (12000/8000 chars), not 1500-3000 excerpts.
- Show streamed model text with `utils.stream_plain`, never `st.write_stream` (Markdown: a posting
  could steer the model into an image link the browser fetches). Model text in HTML cards goes
  through `st.html` with `xe()` values, not `st.markdown(..., unsafe_allow_html=True)`.
- Structured JSON from Claude: `_call_claude(..., schema=claude_ai.json_schema(PydanticModel))`,
  then `model_validate`. Don't parse numbered lists or strip code fences.
- Admin-only pages (Market Intel, Platform Stats) check `auth.is_admin` on the page itself, not just
  in the nav: a page URL works without a nav entry.
- Streamlit expanders re-mount closed when element positions shift between runs; after an action
  that adds a results section (e.g. building the prep pack), `st.rerun()` before showing it.
- Job cards don't host their own copies of other pages: Research / Prep interview / Apply kit set a
  prefill in session state and `st.switch_page`. Pages taking a prefill write it into the keyed
  widgets' session keys (keyed widgets ignore `value=` after the first run).
- Company hiring data comes from the company's own careers feed (`job_fetcher.resolve_board`);
  Jobicy's company filter is ignored by their API. No Crunchbase/Glassdoor scraping (blocked).
- Keyed widgets keep their own state: when new model output replaces a draft, `st.session_state.pop()`
  the text_area's key (deleting is allowed after render; assigning raises) so the new text shows.
- Prefills from job cards are pinned (`apply_pinned_job`, `iq_pinned_job`), not only popped: the next
  button click reruns the page and the job must still be in the picker.
- Location and skill matching are whole-word (`background_scanner._has_place`, `scorer._skill_in_text`):
  substrings rejected "Indianapolis" as India and counted "excellent" as Excel.
- Job alerts mark a job seen only after delivery (a failed send retries), and re-read the config
  before saving it.
- The scanner and job alerts run only on the owner's Mac against the local DB: website (Postgres)
  accounts get neither yet. Profile says so on the site. A hosted scheduler is the fix.
- Resume edits and loaded versions are saved with `profile_store.set_resume_text` (the scanner, alerts
  and next login read the stored resume, not session state).
