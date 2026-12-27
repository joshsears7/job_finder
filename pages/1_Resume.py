import logging
import os
import random
import re
import tempfile

import streamlit as st
from dotenv import load_dotenv

load_dotenv()

import tracker
from resume_editor import full_analysis
from resume_parser import parse_resume
from scorer import get_model
from utils import (
    _load_vault,
    _save_vault,
    alert,
    inject_css,
    progress_bar,
    score_color,
    score_ring,
    xe,
)

inject_css()


def _render_rebuild():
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
    c1, c2 = st.columns([3, 1])
    jd = c1.text_area(
        "Job posting (optional)",
        height=140,
        placeholder="Paste a job description to tailor the resume to it, or leave blank.",
        key="rb_jd",
    )
    role = c2.text_input("Target role (optional)", key="rb_role", placeholder="e.g. Data Analyst")
    c2.caption("Takes about 30-60 seconds.")
    if c2.button("Rebuild my resume", type="primary", use_container_width=True, key="rb_go"):
        with st.spinner("Rebuilding your resume..."):
            res = rb.rebuild_resume(profile["raw_text"], jd, role)
        if res is None:
            st.error(get_last_error() or "The rebuild failed. Try again.")
        else:
            st.session_state["rb_result"] = res
            st.session_state["rb_source"] = profile["raw_text"]
            st.session_state["rb_jd_used"] = jd

    res = st.session_state.get("rb_result")
    if not res:
        return
    r = res["resume"]
    new_text = rb.to_text(r)
    jd_used = st.session_state.get("rb_jd_used", "")

    flagged = rb.unsupported_claims(st.session_state.get("rb_source", ""), res)
    if flagged:
        st.warning(
            "Check before sending: the rebuild mentions "
            + ", ".join(_md(f) for f in flagged[:6])
            + ", which isn't in your original resume. Edit or remove it if it isn't accurate."
        )

    if jd_used.strip() and res.get("job_keywords"):
        kws = res["job_keywords"]
        had, _ = rb.keyword_coverage(st.session_state.get("rb_source", ""), kws)
        now, still = rb.keyword_coverage(new_text, kws)
        m1, m2 = st.columns(2)
        m1.metric("Job's key terms in your resume: before", f"{len(had)} of {len(kws)}")
        m2.metric("After", f"{len(now)} of {len(kws)}", f"{len(now) - len(had):+d}")
        if still:
            st.caption(
                "Still missing (add only if true; then rebuild): "
                + ", ".join(_md(k) for k in still[:12])
            )

    d1, d2, d3, d4 = st.columns(4)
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
    if d3.button(
        "Use as my resume",
        use_container_width=True,
        key="rb_use",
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
    if d4.button("Save as version", use_container_width=True, key="rb_save"):
        vault = _load_vault()
        from datetime import datetime as _dt

        name = (
            (re.sub(r"[^\w .,&/()+-]", "", role)[:60].strip() or "Rebuilt")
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
        st.markdown(
            "<div class='card' style='padding:20px 24px;line-height:1.55;font-size:13.5px'>"
            f"<div style='font-size:20px;font-weight:800'>{xe(r['name'])}</div>"
            f"<div style='color:#93c5fd'>{xe(r['headline'])}</div>"
            f"<div style='color:#94a3b8;font-size:12px'>{xe(' | '.join(r['contact']))}</div>"
            f"<div style='margin-top:12px'>{xe(r['summary'])}</div>{exp}"
            f"<div style='margin-top:12px'>{skills}</div></div>",
            unsafe_allow_html=True,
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


profile = st.session_state.get("resume")
if not profile:
    st.markdown("<div class='page-title'>Resume Analyzer</div>", unsafe_allow_html=True)
    st.markdown(
        "<div class='page-sub'>Upload your resume to get an instant score, section breakdown, bullet coaching, and ATS keyword analysis.</div>",
        unsafe_allow_html=True,
    )

    if st.session_state.get("is_guest"):
        st.caption(
            "Guest mode: anything you upload stays private to this session and is deleted after "
            "24 hours unless you save your work as an account."
        )

    uploaded = st.file_uploader(
        "Upload your resume (PDF or DOCX)", type=["pdf", "docx"], label_visibility="visible"
    )
    if uploaded:
        _MAX = 10 * 1024 * 1024
        if uploaded.size > _MAX:
            st.error("File too large (max 10 MB).")
            st.stop()
        suffix = "." + uploaded.name.rsplit(".", 1)[-1].lower()
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                tmp.write(uploaded.read())
                tmp_path = tmp.name
            with st.spinner("Analyzing your resume — loading AI model on first run (30–60 s)…"):
                from resume_parser import extract_text

                text = extract_text(tmp_path)
                if not text or len(text.strip()) < 50:
                    st.error(
                        "Could not extract text from this file. Try a different PDF or paste your resume as text."
                    )
                    st.stop()
                p = parse_resume(text)
                get_model()
                analysis = full_analysis(text)
                st.session_state.resume = p
                st.session_state.resume_analysis = analysis
                st.session_state.resume_score = analysis["overall_score"]
                try:
                    import profile_store as _ps

                    _ps.set_resume_text(text, user_id=st.session_state.get("active_user_id", 1))
                except Exception:
                    logging.getLogger(__name__).warning("suppressed error", exc_info=True)
                for k in [
                    "dashboard_jobs",
                    "cover_letter",
                    "ats_result",
                    "interview_qs",
                    "apply_pkg_job",
                    "apply_pkg_id",
                    "pkg_ats",
                    "pkg_cl",
                    "tailor_results",
                ]:
                    st.session_state.pop(k, None)
        except Exception as e:
            st.error(f"Upload failed: {e}")
            st.stop()
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.unlink(tmp_path)
        st.rerun()
    else:
        st.stop()

analysis = st.session_state.get("resume_analysis") or full_analysis(profile["raw_text"])

tab_rebuild, tab_analyze, tab_bullets, tab_edit = st.tabs(
    ["Rebuild with AI", "Review", "Bullet Coach", "Edit & Versions"]
)
# Section analysis and suggestions were two tabs covering one question ("what's weak?")
tab_suggestions = tab_analyze

# ── Edit tab ──
with tab_edit:
    st.caption("Edit your resume directly. Changes update your live analysis.")
    edited_text = st.text_area(
        "Resume Text", value=profile["raw_text"], height=900, label_visibility="collapsed"
    )
    col_update, col_dl, _ = st.columns([1, 1, 4])
    with col_update:
        if st.button("Update Analysis", type="primary"):
            new_profile = parse_resume(edited_text)
            new_profile["name"] = profile["name"]
            new_analysis = full_analysis(edited_text)
            st.session_state.resume = new_profile
            st.session_state.resume_analysis = new_analysis
            st.session_state.resume_score = new_analysis["overall_score"]
            for k in ["dashboard_jobs", "cover_letter", "ats_result", "interview_qs"]:
                st.session_state.pop(k, None)
            st.success(
                f"Updated! New score: {new_analysis['overall_score']}% (Grade {new_analysis['grade']})"
            )

    # ── Resume Vault ─────────────────────────────────────────
    st.markdown("---")
    st.markdown("<div class='section-tag'>Resume Vault — A/B Testing</div>", unsafe_allow_html=True)
    st.caption("Save named versions of your resume to track which performs best in applications.")

    from datetime import datetime as _dt

    vault = _load_vault()
    _vault_col1, _vault_col2 = st.columns([2, 2])
    with _vault_col1:
        _ver_name = st.text_input(
            "Version name",
            placeholder="e.g. Tech v1, Finance focus, Short version",
            key="vault_name_input",
        )
        if st.button("Save Current as Version", key="vault_save_btn") and _ver_name.strip():
            vault[_ver_name.strip()] = {
                "text": edited_text,
                "score": st.session_state.get("resume_score", 0),
                "saved": _dt.now().isoformat()[:10],
            }
            _save_vault(vault)
            st.session_state.active_resume_version = _ver_name.strip()
            st.success(
                f"Saved '{_ver_name.strip()}' to vault. Jobs saved from now will be tagged with this version."
            )
            st.rerun()

    with _vault_col2:
        if vault:
            _load_ver = st.selectbox(
                "Load a saved version",
                ["— select —"] + list(vault.keys()),
                key="vault_load_sel",
            )
            if st.button("Load Version", key="vault_load_btn") and _load_ver != "— select —":
                _vdata = vault[_load_ver]
                new_p = parse_resume(_vdata["text"])
                new_p["name"] = profile["name"]
                new_a = full_analysis(_vdata["text"])
                st.session_state.resume = new_p
                st.session_state.resume_analysis = new_a
                st.session_state.resume_score = new_a["overall_score"]
                st.session_state.active_resume_version = _load_ver
                st.success(f"Loaded '{_load_ver}'.")
                st.rerun()
        else:
            st.caption("No saved versions yet — save your first version above.")

    _active_ver = st.session_state.get("active_resume_version")
    if _active_ver:
        st.markdown(
            f"<div style='font-size:12px;color:#7c3aed;font-weight:600;margin-top:4px'>"
            f"Active version: <b>{xe(_active_ver)}</b> — jobs you save will be tagged with this version</div>",
            unsafe_allow_html=True,
        )
    if vault:
        with st.expander(f"Vault — {len(vault)} saved version(s)", expanded=False):
            _vstats = tracker.get_version_stats(user_id=st.session_state.get("active_user_id", 1))
            for _vn, _vd in vault.items():
                _vs = _vstats.get(_vn, {})
                _resp = _vs.get("response_rate", "—")
                _apps = (
                    _vs.get("applied", 0)
                    + _vs.get("interview", 0)
                    + _vs.get("offer", 0)
                    + _vs.get("rejected", 0)
                )
                _row_left, _row_right, _row_del = st.columns([4, 2, 1])
                _row_left.markdown(
                    f"<div style='padding:6px 0'><b style='font-size:13px'>{xe(_vn)}</b>"
                    f"<span style='color:#94a3b8;font-size:11px;margin-left:8px'>saved {_vd.get('saved', '')} · score {_vd.get('score', 0)}%</span></div>",
                    unsafe_allow_html=True,
                )
                _row_right.markdown(
                    f"<div style='font-size:12px;color:#475569;padding:10px 0'>{_apps} apps · "
                    f"<b style='color:#2563eb'>{_resp}% response</b></div>",
                    unsafe_allow_html=True,
                )
                if _row_del.button("🗑", key=f"del_vault_{_vn}", help=f"Delete '{_vn}'"):
                    tracker.delete_vault_version(
                        _vn, user_id=st.session_state.get("active_user_id", 1)
                    )
                    if st.session_state.get("active_resume_version") == _vn:
                        st.session_state.pop("active_resume_version", None)
                    st.rerun()

            # Score progression chart
            _scored_versions = [
                (_vn, _vd.get("score", 0), _vd.get("saved", ""))
                for _vn, _vd in vault.items()
                if _vd.get("score", 0) > 0
            ]
            if len(_scored_versions) >= 2:
                import pandas as _pd

                _chart_df = _pd.DataFrame(
                    [(s, n) for n, s, _ in _scored_versions],
                    columns=["Score", "Version"],
                )
                st.markdown(
                    "<div style='margin-top:12px;font-size:12px;font-weight:600;color:#475569'>Score Progression</div>",
                    unsafe_allow_html=True,
                )
                st.line_chart(_chart_df.set_index("Version"), height=160)

# ── Analysis tab ──
with tab_analyze:
    overall = analysis["overall_score"]
    dims = analysis.get("dimension_scores", {})
    col_score, col_breakdown = st.columns([1, 3])
    with col_score:
        st.markdown(
            f"<div style='text-align:center;padding:16px 0'>{score_ring(overall, size=130)}</div>",
            unsafe_allow_html=True,
        )
        if dims:

            def _dim_bar(label, val, color):
                filled = int(val / 10 * 80)
                return (
                    f"<div style='margin-bottom:10px'>"
                    f"<div style='display:flex;justify-content:space-between;font-size:11.5px;"
                    f"font-weight:600;color:#475569;margin-bottom:3px'>"
                    f"<span>{label}</span><span style='color:{color}'>{val}/10</span></div>"
                    f"<div style='background:#e2e8f0;border-radius:4px;height:6px'>"
                    f"<div style='background:{color};width:{filled}%;height:6px;border-radius:4px'></div>"
                    f"</div></div>"
                )

            imp_c = (
                "#059669"
                if dims["impact"] >= 7
                else "#d97706"
                if dims["impact"] >= 5
                else "#dc2626"
            )
            cla_c = (
                "#059669"
                if dims["clarity"] >= 7
                else "#d97706"
                if dims["clarity"] >= 5
                else "#dc2626"
            )
            str_c = (
                "#059669"
                if dims["structure"] >= 7
                else "#d97706"
                if dims["structure"] >= 5
                else "#dc2626"
            )
            st.markdown(
                "<div style='margin-top:16px;padding:12px 14px;background:#f8fafc;"
                "border-radius:10px;border:1px solid #e2e8f0'>"
                "<div style='font-size:11px;font-weight:700;color:#94a3b8;text-transform:uppercase;"
                "letter-spacing:.06em;margin-bottom:10px'>Score Breakdown</div>"
                + _dim_bar("Impact", dims["impact"], imp_c)
                + _dim_bar("Clarity", dims["clarity"], cla_c)
                + _dim_bar("Structure", dims["structure"], str_c)
                + "</div>",
                unsafe_allow_html=True,
            )
    with col_breakdown:
        for sec_name, sec_data in analysis["section_analyses"].items():
            s = sec_data["score"]
            bar_color = score_color(s)
            sec_grade = (
                "A" if s >= 85 else "B" if s >= 70 else "C" if s >= 55 else "D" if s >= 40 else "F"
            )
            grade_color = "#059669" if s >= 70 else "#d97706" if s >= 55 else "#dc2626"
            st.markdown(
                f"<div style='margin-bottom:14px'>"
                f"<div style='display:flex;justify-content:space-between;align-items:center'>"
                f"<span style='font-weight:600;font-size:13.5px'>{sec_name}</span>"
                f"<span style='display:flex;align-items:center;gap:8px'>"
                f"<span style='font-size:11px;font-weight:700;color:{grade_color};"
                f"background:{grade_color}18;border-radius:4px;padding:1px 7px'>{sec_grade}</span>"
                f"<span style='font-size:12px;font-weight:700;color:{bar_color}'>{s}/100</span>"
                f"</span></div>"
                f"{progress_bar(s, bar_color)}"
                + "".join(
                    f"<div style='font-size:12px;color:#dc2626;margin-top:3px;padding-left:2px'>⚠ {i}</div>"
                    for i in sec_data["issues"]
                )
                + "".join(
                    f"<div style='font-size:12px;color:#2563eb;margin-top:3px;padding-left:2px'>💡 {sg}</div>"
                    for sg in sec_data["suggestions"]
                )
                + "</div>",
                unsafe_allow_html=True,
            )

    if analysis["missing_sections"]:
        st.markdown("---")
        st.markdown("**Missing Sections**")
        for sec in analysis["missing_sections"]:
            st.markdown(
                alert(f"<b>{sec}</b> — {analysis['missing_tips'].get(sec, '')}", "red"),
                unsafe_allow_html=True,
            )

    st.markdown("---")
    from pdf_export import analysis_report_pdf

    rpt_bytes = analysis_report_pdf(profile, analysis)
    st.download_button(
        "⬇ Download Analysis Report PDF",
        data=rpt_bytes,
        file_name=f"CareerIQ_ResumeReport_{profile.get('name', '').replace(' ', '_')}.pdf",
        mime="application/pdf",
    )

# ── Bullet coach tab ──
with tab_bullets:
    bullets = analysis["bullet_analyses"]
    if not bullets:
        st.info(
            "No bullet points detected. Make sure your Experience section is in the resume text."
        )
    else:
        strong = [b for b in bullets if b["score"] >= 70]
        weak = [b for b in bullets if b["score"] < 70]
        avg_sc = int(sum(b["score"] for b in bullets) / len(bullets))

        from claude_ai import rewrite_bullet_claude

        _WEAK_VERB_MAP = {
            "helped": "Supported",
            "worked on": "Executed",
            "was responsible for": "Owned",
            "did": "Delivered",
            "made": "Built",
            "assisted": "Partnered on",
            "handled": "Managed",
            "worked with": "Collaborated with",
            "involved in": "Contributed to",
            "participated in": "Drove",
            "used": "Leveraged",
            "did work on": "Executed",
        }
        _STRONG_VERBS = [
            "Accelerated",
            "Achieved",
            "Analyzed",
            "Built",
            "Championed",
            "Collaborated",
            "Delivered",
            "Designed",
            "Developed",
            "Drove",
            "Engineered",
            "Executed",
            "Generated",
            "Launched",
            "Led",
            "Managed",
            "Optimized",
            "Orchestrated",
            "Owned",
            "Partnered",
            "Reduced",
            "Scaled",
            "Spearheaded",
            "Streamlined",
            "Transformed",
        ]

        def _local_bullet_rewrites(bullet_text):
            text = bullet_text.strip().rstrip(".")
            rewrite1 = text
            for weak_v, strong_v in _WEAK_VERB_MAP.items():
                if text.lower().startswith(weak_v):
                    rewrite1 = strong_v + text[len(weak_v) :]
                    break
            else:
                verb = random.choice(_STRONG_VERBS)
                parts = text.split(" ", 1)
                if len(parts) > 1:
                    rewrite1 = f"{verb} {parts[1]}"
            rewrite2 = f"{rewrite1.rstrip('.')} — resulting in [add specific metric: X%, $Y, Z hours saved]."
            rewrite3 = (
                f"{rewrite1.rstrip('.')} to achieve [outcome], saving [time/money] across [scope]."
            )
            return [
                ("Stronger verb", rewrite1),
                ("+ Result metric", rewrite2),
                ("+ Scope & impact", rewrite3),
            ]

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Bullets Analyzed", len(bullets))
        c2.metric("Avg Score", f"{avg_sc}%")
        c3.metric("Strong (75+)", len(strong))
        c4.metric("Need Work", len(weak))

        if weak:
            st.markdown(
                f"<div style='font-size:13px;color:#64748b;margin:14px 0 8px'>"
                f"Showing <b>{len(weak)}</b> bullets to improve — sorted from weakest to strongest.</div>",
                unsafe_allow_html=True,
            )
            for idx, b in enumerate(sorted(weak, key=lambda x: x["score"])):
                bg = score_color(b["score"])
                grade_l = "D" if b["score"] < 40 else "C" if b["score"] < 55 else "B-"
                left_border = "#dc2626" if b["score"] < 50 else "#d97706"
                issues_html = "".join(
                    f"<div style='display:flex;align-items:flex-start;gap:6px;margin-bottom:5px'>"
                    f"<span style='color:#ef4444;font-size:12px;line-height:1.6;flex-shrink:0'>⚠</span>"
                    f"<span style='font-size:12.5px;color:#fca5a5;line-height:1.6'>{xe(i)}</span>"
                    f"</div>"
                    for i in b["issues"]
                )
                st.markdown(
                    f"<div style='border:1px solid #1a2847;border-left:4px solid {left_border};"
                    f"border-radius:10px;padding:14px 16px;margin-bottom:12px;background:#0d1424'>"
                    f"<div style='display:flex;align-items:flex-start;gap:10px;margin-bottom:10px'>"
                    f"<div style='background:{bg};color:#fff;border-radius:6px;padding:3px 9px;"
                    f"font-size:12px;font-weight:800;white-space:nowrap;flex-shrink:0'>{b['score']}% {grade_l}</div>"
                    f"<div style='font-size:13px;color:#cbd5e1;font-style:italic;line-height:1.5'>\"{xe(b['text'][:150])}{'…' if len(b['text']) > 150 else ''}\"</div>"
                    f"</div>"
                    f"<div style='background:#1a0a0a;border-radius:6px;padding:8px 10px;margin-bottom:8px'>"
                    f"{issues_html}"
                    f"</div>"
                    f"<div style='padding:8px 12px;background:#0a1628;border-radius:6px;"
                    f"font-size:13px;border-left:3px solid #2563eb;color:#93c5fd;line-height:1.6'>"
                    f"<span style='font-weight:700;font-size:11px;text-transform:uppercase;"
                    f"letter-spacing:.06em;color:#3b82f6;display:block;margin-bottom:3px'>Suggested rewrite</span>"
                    f"{xe(b['suggestion'])}</div>"
                    f"</div>",
                    unsafe_allow_html=True,
                )

                ai_key = f"ai_bullet_{idx}"
                local_key = f"local_bullet_{idx}"
                col_local, col_ai, _ = st.columns([1.2, 1, 4])
                with col_local:
                    if st.button(
                        "⚡ Quick Rewrites", key=f"local_b_btn_{idx}", use_container_width=True
                    ):
                        st.session_state[local_key] = _local_bullet_rewrites(b["text"])
                with col_ai:
                    if st.button("✨ AI Rewrite", key=f"ai_b_btn_{idx}", use_container_width=True):
                        with st.spinner("Claude rewriting…"):
                            st.session_state[ai_key] = rewrite_bullet_claude(
                                b["text"], profile["raw_text"]
                            )
                if st.session_state.get(local_key):
                    for _rw_label, _rw_text in st.session_state[local_key]:
                        st.markdown(
                            f"<div style='background:#1a1040;border:1px solid #4c1d95;border-left:3px solid #7c3aed;"
                            f"border-radius:6px;padding:8px 12px;margin-bottom:6px'>"
                            f"<div style='font-size:10px;font-weight:700;color:#a78bfa;text-transform:uppercase;"
                            f"letter-spacing:.06em;margin-bottom:3px'>{xe(_rw_label)}</div>"
                            f"<div style='font-size:13px;color:#e2e8f0'>{xe(_rw_text)}</div>"
                            f"</div>",
                            unsafe_allow_html=True,
                        )
                if st.session_state.get(ai_key):
                    st.text_area(
                        "Claude's rewrite — copy & paste into your resume:",
                        value=st.session_state[ai_key],
                        key=f"ai_b_edit_{idx}",
                        height=80,
                    )

        if strong:
            with st.expander(f"✅ {len(strong)} strong bullets — click to review"):
                for b in strong:
                    st.markdown(
                        f"<div style='padding:6px 0;font-size:13px;color:#065f46;border-bottom:1px solid #dcfce7'>"
                        f"<span style='font-weight:700;color:#059669'>{b['score']}%</span>"
                        f"&nbsp;&nbsp;{xe(b['text'])}</div>",
                        unsafe_allow_html=True,
                    )

# ── Suggestions tab ──
with tab_suggestions:
    action_plan = analysis.get("action_plan", {})
    quick_wins = action_plan.get("quick_wins", [])
    high_impact = action_plan.get("high_impact", [])

    dims = analysis.get("dimension_scores", {})
    if dims:
        d_impact = dims.get("impact", 5)
        d_clarity = dims.get("clarity", 5)
        d_structure = dims.get("structure", 5)

        def _score_card(label, val, desc):
            c = "#10b981" if val >= 7 else "#f59e0b" if val >= 5 else "#ef4444"
            bg = "#031409" if val >= 7 else "#140c00" if val >= 5 else "#150404"
            return (
                f"<div style='background:{bg};border-radius:10px;padding:14px 16px;"
                f"text-align:center;border:1px solid {c}40'>"
                f"<div style='font-size:26px;font-weight:900;color:{c}'>{val}/10</div>"
                f"<div style='font-size:12px;font-weight:700;color:#e2e8f0;margin:2px 0'>{label}</div>"
                f"<div style='font-size:11px;color:#64748b'>{desc}</div>"
                f"</div>"
            )

        sc1, sc2, sc3 = st.columns(3)
        sc1.markdown(
            _score_card("Impact", d_impact, "Measurable results & outcomes"), unsafe_allow_html=True
        )
        sc2.markdown(
            _score_card("Clarity", d_clarity, "Specific, active language"), unsafe_allow_html=True
        )
        sc3.markdown(
            _score_card("Structure", d_structure, "Sections & completeness"), unsafe_allow_html=True
        )
        st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)

    if quick_wins:
        st.markdown(
            "<div style='font-size:14px;font-weight:800;color:#0f172a;margin:12px 0 6px'>"
            "Quick Wins — fix these in under 5 minutes each</div>",
            unsafe_allow_html=True,
        )
        for i, item in enumerate(quick_wins, 1):
            example_html = (
                (
                    f"<div style='margin-top:8px;padding:7px 10px;background:#0a1628;"
                    f"border-left:3px solid #2563eb;border-radius:4px;"
                    f"font-size:12.5px;color:#93c5fd;font-style:italic'>"
                    f"{item['example']}</div>"
                )
                if item.get("example")
                else ""
            )
            st.markdown(
                f"<div style='border:1px solid #14532d;border-left:4px solid #10b981;"
                f"border-radius:10px;padding:14px 16px;margin-bottom:8px;background:#031409'>"
                f"<div style='display:flex;align-items:flex-start;gap:10px'>"
                f"<div style='background:#10b981;color:#fff;border-radius:50%;width:22px;height:22px;"
                f"display:flex;align-items:center;justify-content:center;"
                f"font-size:11px;font-weight:800;flex-shrink:0'>{i}</div>"
                f"<div style='flex:1'>"
                f"<div style='font-size:13.5px;font-weight:700;color:#f1f5f9;margin-bottom:4px'>{item['title']}</div>"
                f"<div style='font-size:12.5px;color:#64748b;margin-bottom:4px'><b style='color:#94a3b8'>Why it matters:</b> {item['why']}</div>"
                f"<div style='font-size:12.5px;color:#cbd5e1'><b style='color:#94a3b8'>Fix:</b> {item['how']}</div>"
                f"{example_html}"
                f"</div></div></div>",
                unsafe_allow_html=True,
            )

    if high_impact:
        st.markdown(
            "<div style='font-size:14px;font-weight:800;color:#0f172a;margin:16px 0 6px'>"
            "High Impact — bigger improvements worth the time</div>",
            unsafe_allow_html=True,
        )
        for item in high_impact:
            example_html = (
                (
                    f"<div style='margin-top:8px;padding:7px 10px;background:#031409;"
                    f"border-left:3px solid #10b981;border-radius:4px;"
                    f"font-size:12.5px;color:#6ee7b7'>"
                    f"<b>Example:</b> {item['example']}</div>"
                )
                if item.get("example")
                else ""
            )
            st.markdown(
                f"<div style='border:1px solid #1e3a8a;border-left:4px solid #3b82f6;"
                f"border-radius:10px;padding:14px 16px;margin-bottom:8px;background:#0a1628'>"
                f"<div style='font-size:13.5px;font-weight:700;color:#f1f5f9;margin-bottom:5px'>{item['title']}</div>"
                f"<div style='font-size:12.5px;color:#64748b;margin-bottom:4px'><b style='color:#94a3b8'>Why:</b> {item['why']}</div>"
                f"<div style='font-size:12.5px;color:#cbd5e1'><b style='color:#94a3b8'>How:</b> {item['how']}</div>"
                f"{example_html}"
                f"</div>",
                unsafe_allow_html=True,
            )

    if not quick_wins and not high_impact:
        st.markdown(
            alert(
                "Your resume looks solid! Use the Tailor tab to optimize it for a specific job description.",
                "green",
            ),
            unsafe_allow_html=True,
        )

# ── Tailor for Job tab ──
with tab_rebuild:
    _render_rebuild()
