import re

import streamlit as st

from resume_editor import full_analysis
from resume_parser import parse_resume
from utils import _load_vault, _save_vault, xe


def render(profile: dict, *, job: dict | None = None, k: str = "rb"):
    """The rebuild panel. With `job`, it tailors to that posting (Apply page) and keeps its result
    per job; without, the user types an optional posting and role (Resume page)."""
    import resume_builder as rb
    from claude_ai import claude_available, get_last_error

    uid = st.session_state.get("active_user_id", 1)
    st.markdown(
        "<div class='page-sub'>Rebuilds your whole resume: stronger bullets, a clear summary, "
        "grouped skills and a clean layout recruiters and applicant tracking systems read easily. "
        "Paste a job posting to tailor it. Nothing is invented: every fact comes from your resume, "
        "and anything that would need new information becomes a question for you.</div>",
        unsafe_allow_html=True,
    )
    if not claude_available():
        st.warning("AI rebuilding isn't configured on this server.")
        return
    if job is None:
        c1, c2 = st.columns([3, 1])
        jd = c1.text_area(
            "Job posting (optional)",
            height=140,
            placeholder="Paste a job description to tailor the resume to it, or leave blank.",
            key="rb_jd",
        )
        role = c2.text_input(
            "Target role (optional)", key="rb_role", placeholder="e.g. Data Analyst"
        )
        c2.caption("Takes about 30-60 seconds.")
        go = c2.button("Rebuild my resume", type="primary", use_container_width=True, key=f"{k}_go")
    else:
        jd, role = job.get("description", ""), job.get("title", "")
        if st.session_state.get(f"{k}_job") != job.get("id"):
            for suffix in ("result", "source", "jd_used"):
                st.session_state.pop(f"{k}_{suffix}", None)
        if not jd.strip():
            st.info("Paste the job description above to tailor your resume to it.")
        go = st.button(
            "Tailor my resume for this job (about 30-60 seconds)",
            type="primary",
            key=f"{k}_go",
            disabled=not jd.strip(),
        )
    # A result built from an older resume, or a different pasted posting, must not be offered
    # as current: "Use as my resume" would overwrite the new resume with the old rebuild.
    _src = st.session_state.get(f"{k}_source")
    _jd_prev = st.session_state.get(f"{k}_jd_used")
    if _src is not None and (_src != profile["raw_text"] or (job is not None and _jd_prev != jd)):
        for suffix in ("result", "source", "jd_used"):
            st.session_state.pop(f"{k}_{suffix}", None)
    if go:
        with st.spinner("Rebuilding your resume..."):
            res = rb.rebuild_resume(profile["raw_text"], jd, role)
        if res is None:
            st.error(get_last_error() or "The rebuild failed. Try again.")
        else:
            st.session_state[f"{k}_result"] = res
            st.session_state[f"{k}_source"] = profile["raw_text"]
            st.session_state[f"{k}_jd_used"] = jd
            st.session_state[f"{k}_job"] = job.get("id") if job else None

    res = st.session_state.get(f"{k}_result")
    if not res:
        return
    r = res["resume"]
    new_text = rb.to_text(r)
    jd_used = st.session_state.get(f"{k}_jd_used", "")

    flagged = rb.unsupported_claims(st.session_state.get(f"{k}_source", ""), res)
    if flagged:
        st.warning(
            "Check before sending: the rebuild mentions "
            + ", ".join(_md(f) for f in flagged[:6])
            + ", which isn't in your original resume. Edit or remove it if it isn't accurate."
        )

    if jd_used.strip() and res.get("job_keywords"):
        kws = res["job_keywords"]
        had, _ = rb.keyword_coverage(st.session_state.get(f"{k}_source", ""), kws)
        now, still = rb.keyword_coverage(new_text, kws)
        m1, m2 = st.columns(2)
        m1.metric("Job's key terms in your resume: before", f"{len(had)} of {len(kws)}")
        m2.metric("After", f"{len(now)} of {len(kws)}", f"{len(now) - len(had):+d}")
        if still:
            st.caption(
                "Still missing (add only if true; then rebuild): "
                + ", ".join(_md(t) for t in still[:12])
            )

    cols = st.columns(4 if job is None else 3)
    d1, d2, d4 = cols[0], cols[1], cols[-1]
    d3 = cols[2] if job is None else None
    fname = re.sub(r"[^A-Za-z0-9]+", "_", r["name"]).strip("_") or "resume"
    d1.download_button(
        "Download Word",
        rb.to_docx(r),
        f"{fname}_Resume.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        use_container_width=True,
        type="primary",
    )
    d2.download_button(
        "Download PDF",
        rb.to_pdf(r),
        f"{fname}_Resume.pdf",
        "application/pdf",
        use_container_width=True,
    )
    if job is None and d3.button(
        "Use as my resume",
        use_container_width=True,
        key=f"{k}_use",
        help="Replaces your working resume; the old one is saved as a version first.",
    ):
        vault = _load_vault()
        from datetime import datetime as _dt

        stamp = _dt.now().strftime("%Y-%m-%d %H:%M")
        vault[f"Before rebuild {stamp}"] = {
            "text": profile["raw_text"],
            "score": st.session_state.get("resume_score", 0),
            "saved": stamp[:10],
        }
        _save_vault(vault)
        new_profile = parse_resume(new_text)
        new_analysis = full_analysis(new_text)
        st.session_state.resume = new_profile
        st.session_state.resume_analysis = new_analysis
        st.session_state.resume_score = new_analysis["overall_score"]
        import profile_store as _ps

        _ps.set_resume_text(new_text, user_id=uid)
        st.success(f"Done. Your previous resume is saved as 'Before rebuild {stamp}'.")
        st.rerun()
    if d4.button("Save as version", use_container_width=True, key=f"{k}_save"):
        vault = _load_vault()
        from datetime import datetime as _dt

        name = (
            (
                re.sub(r"[^\w .,&/()+-]", "", (job or {}).get("company") or role)[:60].strip()
                or "Rebuilt"
            )
            + " "
            + _dt.now().strftime("%Y-%m-%d %H:%M")
        )
        vault[name] = {"text": new_text, "score": 0, "saved": name[-16:-6]}
        _save_vault(vault)
        st.success(f"Saved as '{_md(name)}' in Edit & Versions.")

    left, right = st.columns([3, 2])
    with left:
        st.markdown("<div class='section-tag'>Your rebuilt resume</div>", unsafe_allow_html=True)
        exp = "".join(
            f"<div style='margin-top:10px'><b>{xe(j['title'])}</b> · {xe(j['company'])}"
            f"<span style='float:right;color:#94a3b8'>{xe(j['dates'])}</span></div>"
            + "".join(f"<div style='margin:3px 0 0 14px'>• {xe(b)}</div>" for b in j["bullets"])
            for j in r["experience"]
        )
        skills = "".join(
            f"<div><b>{xe(g['category'])}:</b> {xe(', '.join(g['items']))}</div>"
            for g in r["skills"]
        )
        # st.html, not st.markdown: values are HTML-escaped, and Markdown (image links that would
        # be fetched) must not be parsed in model text either.
        st.html(
            "<div class='card' style='padding:20px 24px;line-height:1.55;font-size:13.5px'>"
            f"<div style='font-size:20px;font-weight:800'>{xe(r['name'])}</div>"
            f"<div style='color:#93c5fd'>{xe(r['headline'])}</div>"
            f"<div style='color:#94a3b8;font-size:12px'>{xe(' | '.join(r['contact']))}</div>"
            f"<div style='margin-top:12px'>{xe(r['summary'])}</div>{exp}"
            f"<div style='margin-top:12px'>{skills}</div></div>",
        )
        with st.expander("Copy as plain text"):
            st.code(new_text, language=None)
    with right:
        st.markdown("<div class='section-tag'>What changed</div>", unsafe_allow_html=True)
        for c in res["changes"]:
            st.markdown(f"- {_md(c)}")
        if res["questions"]:
            st.markdown("<div class='section-tag'>Make it stronger</div>", unsafe_allow_html=True)
            st.caption("Answer these in your resume (Edit & Versions), then rebuild again.")
            for q in res["questions"]:
                st.markdown(f"- {_md(q)}")
        if res["role_priorities"]:
            st.markdown(
                "<div class='section-tag'>What this job cares about</div>", unsafe_allow_html=True
            )
            for q in res["role_priorities"]:
                st.markdown(f"- {_md(q)}")


def _md(text: str) -> str:
    # model text shown as Markdown: escape so a stray [x](url) or * doesn't render
    return re.sub(r"([\\`*_{}\[\]()#+!|<>~])", r"\\\1", text)
