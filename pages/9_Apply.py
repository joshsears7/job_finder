import logging
import re

import streamlit as st

import analytics as _analytics
import rebuild_ui
import tracker
from claude_ai import (
    claude_available,
    get_last_error,
    stream_cover_letter_claude,
)
from utils import alert, inject_css, stream_plain, xe

inject_css()
_log = logging.getLogger(__name__)
uid = st.session_state.get("active_user_id", 1)

st.markdown(
    "<div class='page-title'>Apply</div><div class='page-sub'>Everything for one application: "
    "your resume tailored to the posting, a cover letter, and "
    "tracking with a follow-up reminder.</div>",
    unsafe_allow_html=True,
)

profile = st.session_state.get("resume")
if not profile:
    st.markdown(
        alert("Add your resume on the Dashboard first: everything here is built from it.", "blue"),
        unsafe_allow_html=True,
    )
    st.stop()

# ── Pick the job ─────────────────────────────────────────────────
all_saved = tracker.get_all(user_id=uid)
_new_prefill = st.session_state.pop("apply_pkg_job", None)
if _new_prefill:
    # Pinned, not just popped: the next button click reruns the page and the job must still be listed.
    st.session_state["apply_pinned_job"] = _new_prefill
prefill = st.session_state.get("apply_pinned_job")
options = []
if prefill:
    options.append({**prefill, "_label": f"{prefill['title']} @ {prefill['company']}"})
for a in all_saved:
    if prefill and a["job_id"] == prefill.get("id"):
        continue
    options.append(
        {
            "id": f"saved_{a['id']}",
            "title": a["title"],
            "company": a["company"],
            "location": a.get("location") or "",
            "url": a.get("url") or "",
            "description": a.get("description") or "",
            "source": a.get("source") or "",
            "_label": f"{a['title']} @ {a['company']} (saved)",
        }
    )
for j in st.session_state.get("jobs", []):
    if not any(o["id"] == j["id"] for o in options):
        options.append({**j, "_label": f"{j['title']} @ {j['company']} (search)"})

st.markdown("<div class='section-tag'>1 · The job</div>", unsafe_allow_html=True)
if options:
    labels = [o["_label"] for o in options] + ["Another job (paste it)"]
    if _new_prefill:
        st.session_state["apply_job_sel"] = 0
    idx = st.selectbox(
        "Job",
        range(len(labels)),
        format_func=lambda i: labels[i],
        key="apply_job_sel",
        label_visibility="collapsed",
    )
    job = dict(options[idx]) if idx < len(options) else {"id": "manual", "source": "manual"}
else:
    st.caption("Save jobs from Find Jobs to pick them here, or paste one below.")
    job = {"id": "manual", "source": "manual"}
job.pop("_label", None)

needs_details = job["id"] == "manual" or not (job.get("description") or "").strip()
with st.expander("Job details", expanded=needs_details):
    c1, c2 = st.columns(2)
    job["title"] = c1.text_input("Job title", value=job.get("title", ""), key=f"ap_t_{job['id']}")
    job["company"] = c2.text_input("Company", value=job.get("company", ""), key=f"ap_c_{job['id']}")
    job["description"] = st.text_area(
        "Job description",
        value=job.get("description", ""),
        height=160,
        key=f"ap_d_{job['id']}",
        placeholder="Paste the full posting: the resume and cover letter are tailored to it.",
    )
job.setdefault("location", "")
job.setdefault("url", "")

if not job.get("title") or not job.get("company"):
    st.info("Add the job title and company to continue.")
    st.stop()
if not claude_available():
    st.warning("AI writing isn't configured on this server.")
    st.stop()

st.markdown(
    f"<div class='pkg-banner'><div><div style='font-weight:800;font-size:17px;color:#fff'>"
    f"{xe(job['title'])}</div><div style='font-size:13px;color:#93c5fd;margin-top:2px'>"
    f"{xe(job['company'])}{' · ' + xe(job['location']) if job['location'] else ''}</div></div></div>",
    unsafe_allow_html=True,
)

import career_hub  # noqa: E402
from interview_prep import _stories_text, brief_text  # noqa: E402

_hub = career_hub.for_job(job, user_id=uid) if job.get("company") else {}
if _hub.get("fit_assessment"):
    with st.expander("Your fit assessment for this job (from Find Jobs)"):
        st.text(_hub["fit_assessment"])

# ── Tailored resume ──────────────────────────────────────────────
st.markdown("<div class='section-tag'>2 · Your resume, tailored</div>", unsafe_allow_html=True)
rebuild_ui.render(profile, job=job, k="ap")

# ── Cover letter ─────────────────────────────────────────────────
st.markdown("<div class='section-tag'>3 · Cover letter</div>", unsafe_allow_html=True)
letters = st.session_state.setdefault("ap_letters", {})
letter = letters.get(job["id"], "") or _hub.get("cover_letter", "")
if _hub.get("company_brief"):
    st.caption(f"The letter will use your Company Research brief on {job['company']}.")
cl_label = "Write a new version" if letter else "Write my cover letter"
if st.button(cl_label, key=f"ap_cl_go_{job['id']}", type="secondary" if letter else "primary"):
    with st.spinner("Writing your cover letter..."):
        import profile_store as _ps_cl

        letter = stream_plain(
            stream_cover_letter_claude(
                profile,
                job,
                company_brief=brief_text(_hub["company_brief"])
                if _hub.get("company_brief")
                else "",
                stories=_stories_text(_ps_cl.get_star_stories(user_id=uid)),
            )
        )
    if get_last_error():
        st.error(get_last_error())
    else:
        letters[job["id"]] = letter
        if job.get("company"):
            career_hub.post("cover_letter", career_hub.job_key(job), letter, user_id=uid)
        st.session_state.pop(f"ap_cl_{job['id']}", None)
        _analytics.track("cover_letter_generated", meta=job["title"])
        st.rerun()
if letter:
    edited = st.text_area("Edit before sending", value=letter, height=380, key=f"ap_cl_{job['id']}")
    try:
        from pdf_export import cover_letter_pdf

        st.download_button(
            "Download cover letter (PDF)",
            cover_letter_pdf(edited, profile.get("name", ""), job["company"], job["title"]),
            f"Cover_Letter_{re.sub(r'[^A-Za-z0-9]+', '_', job['company'])[:30]}.pdf",
            "application/pdf",
        )
    except Exception:
        _log.warning("cover letter PDF failed", exc_info=True)

# ── Apply and follow up ──────────────────────────────────────────
st.markdown("<div class='section-tag'>4 · Apply and track it</div>", unsafe_allow_html=True)
a1, a2 = st.columns(2)
url = str(job.get("url", "")).strip()
if url.startswith(("https://", "http://")):
    a1.link_button("Open the application ↗", url, use_container_width=True, type="primary")

saved_id = None
if str(job["id"]).startswith("saved_"):
    saved_id = int(str(job["id"])[6:])
if saved_id is None:
    # A search result can already be in the tracker; without this an interview would be
    # downgraded to "applied".
    saved_id = next((a["id"] for a in all_saved if a["job_id"] == job["id"]), None)
status = next((a["status"] for a in all_saved if a["id"] == saved_id), None)
if job["id"] != "manual" and status in (None, "saved"):
    if a2.button("I applied: track it", use_container_width=True, key=f"ap_mark_{job['id']}"):
        if saved_id is None:
            tracker.save_job(
                job,
                score=job.get("score", 0) or 0,
                resume_version=st.session_state.get("active_resume_version"),
                user_id=uid,
            )
            saved_id = next(
                (a["id"] for a in tracker.get_all(user_id=uid) if a["job_id"] == job["id"]), None
            )
        if saved_id is not None:
            tracker.update_status(saved_id, "applied", user_id=uid)
            st.toast("Tracked as applied. A follow-up reminder is set for 7 days from now.")
            st.rerun()
elif status and status != "saved":
    a2.caption(f"Status in your tracker: {status}")
