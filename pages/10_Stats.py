"""
10_Stats.py — CareerIQ Analytics Dashboard
Internal stats page showing real platform usage and background scanner history.
"""

import streamlit as st

import analytics
import auth
from utils import alert, inject_css, xe

inject_css()

if not auth.is_admin(st.session_state.get("active_user_id", 0)):
    st.error("This page is for site administrators.")
    st.stop()

st.markdown(
    "<div class='page-title'>Platform Stats</div><div class='page-sub'>Real usage — tracked automatically, no inflation.</div>",
    unsafe_allow_html=True,
)

tab_usage, tab_eval = st.tabs(["Usage Stats", "AI Output Quality"])

# ── Usage Stats ───────────────────────────────────────────────────
with tab_usage:
    stats = analytics.get_stats(st.session_state.get("active_user_id", 1))

    if not stats or not any(v for v in stats.values() if v is not None):
        st.info("No activity tracked yet — use the app and check back.")
    else:
        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("Resumes Analyzed", stats.get("resumes", 0))
        c2.metric("Job Searches", stats.get("jobs_searched", 0))
        c3.metric("Cover Letters", stats.get("cover_letters", 0))
        c4.metric("Applications Tracked", stats.get("applications", 0))
        c5.metric("Days Active", stats.get("days_active", 0))

        st.divider()
        st.markdown("<div class='section-tag'>Recent Events</div>", unsafe_allow_html=True)
        events = analytics.get_recent_events(50, st.session_state.get("active_user_id", 1))
        if events:
            import pandas as pd

            df = pd.DataFrame(events)[["event", "ts", "meta"]]
            df.columns = ["Event", "Timestamp", "Detail"]
            st.dataframe(df, use_container_width=True, hide_index=True)

    # ChromaDB index stats
    st.divider()
    st.markdown("<div class='section-tag'>Vector Index (ChromaDB)</div>", unsafe_allow_html=True)
    try:
        from vector_store import store_stats

        vs = store_stats()
        vc1, vc2 = st.columns(2)
        vc1.metric("Jobs Indexed", vs.get("jobs_indexed", 0))
        vc2.metric("Resumes Indexed", vs.get("resumes_indexed", 0))
        st.caption(
            "Jobs are indexed automatically after each search. Resumes are indexed on upload."
        )
    except Exception as e:
        st.caption(f"Vector store unavailable: {e}")


# ── Scanner History ────────────────────────────────────────────────
with tab_eval:
    st.markdown(
        "<div class='section-tag'>AI Output Quality Dashboard</div>", unsafe_allow_html=True
    )
    st.caption(
        "Every AI-generated output (cover letters, LinkedIn About sections, interview answers) "
        "is automatically evaluated across 5 dimensions. This is the quality feedback loop."
    )

    try:
        from eval_engine import get_eval_history, get_eval_summary

        summary = get_eval_summary(st.session_state.get("active_user_id", 1))
        history = get_eval_history(limit=50, user_id=st.session_state.get("active_user_id", 1))

        if summary.get("total", 0) == 0:
            st.markdown(
                alert(
                    "No evaluations yet — generate a cover letter, LinkedIn About, or interview coaching to populate this dashboard.",
                    "blue",
                ),
                unsafe_allow_html=True,
            )
        else:
            # Summary metrics
            ev1, ev2, ev3, ev4 = st.columns(4)
            ev1.metric("Outputs Evaluated", summary["total"])
            ev2.metric("Avg Quality Score", f"{summary.get('avg_overall', 0)}%")
            ev3.metric("Avg Grounding", f"{summary.get('avg_grounding', 0)}%")
            ev4.metric("Avg Specificity", f"{summary.get('avg_specificity', 0)}%")

            # By output type
            by_type = summary.get("by_type", {})
            if by_type:
                st.markdown(
                    "<div class='section-tag' style='margin-top:16px'>Quality by Output Type</div>",
                    unsafe_allow_html=True,
                )
                type_cols = st.columns(len(by_type))
                _type_labels = {
                    "cover_letter": "Cover Letters",
                    "linkedin_about": "LinkedIn About",
                    "interview_answer": "Interview Answers",
                    "cold_dm": "Cold DMs",
                    "other": "Other",
                }
                for i, (t, avg) in enumerate(by_type.items()):
                    grade_color = "#10b981" if avg >= 75 else "#f59e0b" if avg >= 55 else "#ef4444"
                    type_cols[i].markdown(
                        f"<div style='text-align:center;padding:14px;background:#0f172a;"
                        f"border:1px solid #1e293b;border-radius:8px'>"
                        f"<div style='font-size:22px;font-weight:900;color:{grade_color}'>{avg:.0f}%</div>"
                        f"<div style='font-size:11px;color:#64748b;margin-top:4px'>"
                        f"{xe(_type_labels.get(t, t))}</div>"
                        f"</div>",
                        unsafe_allow_html=True,
                    )

            # Recent evaluations
            if history:
                st.markdown(
                    "<div class='section-tag' style='margin-top:16px'>Recent Evaluations</div>",
                    unsafe_allow_html=True,
                )
                for ev in history[:15]:
                    grade = (
                        "A"
                        if ev["overall"] >= 85
                        else "B"
                        if ev["overall"] >= 70
                        else "C"
                        if ev["overall"] >= 55
                        else "D"
                        if ev["overall"] >= 40
                        else "F"
                    )
                    grade_c = {
                        "A": "#10b981",
                        "B": "#3b82f6",
                        "C": "#f59e0b",
                        "D": "#f97316",
                        "F": "#ef4444",
                    }.get(grade, "#64748b")
                    ts = (ev.get("created_at") or "")[:16].replace("T", " ")
                    flags = ev.get("flags") or []
                    flags_str = " · ".join(flags[:2]) if flags else "No issues detected"
                    _flags_html = (
                        "<div style='font-size:11px;color:#fca5a5;margin-top:3px'>⚠ "
                        + xe(flags_str)
                        + "</div>"
                        if flags
                        else ""
                    )
                    st.markdown(
                        f"<div class='card-slate' style='padding:10px 16px;margin-bottom:6px'>"
                        f"<div style='display:flex;justify-content:space-between;align-items:center'>"
                        f"<div>"
                        f"<span style='font-size:11px;font-weight:700;color:#64748b;text-transform:uppercase'>"
                        f"{xe(_type_labels.get(ev.get('output_type', 'other'), ev.get('output_type', '')))}</span>"
                        f"<span style='font-size:11px;color:#475569;margin-left:8px'>{xe(ts)}</span>"
                        f"</div>"
                        f"<span style='font-size:16px;font-weight:900;color:{grade_c}'>Grade {grade} · {ev['overall']}%</span>"
                        f"</div>"
                        f"<div style='font-size:11px;color:#475569;margin-top:4px'>"
                        f"Relevance: {ev.get('relevance', 0)}% · Grounding: {ev.get('grounding', 0)}% · "
                        f"Specificity: {ev.get('specificity', 0)}% · Tone: {ev.get('tone', 0)}%"
                        f"</div>"
                        f"{_flags_html}"
                        f"</div>",
                        unsafe_allow_html=True,
                    )

    except Exception as e:
        st.error(f"Eval dashboard unavailable: {e}")
