import logging

import streamlit as st
from dotenv import load_dotenv

load_dotenv()

import tracker
from linkedin_editor import generate_salary_negotiation
from utils import alert, inject_css, stream_plain, xe

inject_css()

st.markdown(
    "<div class='page-title'>Interview Prep</div><div class='page-sub'>Prepare for a specific interview, practice your answers with feedback, and keep your best stories ready.</div>",
    unsafe_allow_html=True,
)

profile = st.session_state.get("resume")
if not profile:
    st.markdown(
        alert(
            "Upload your resume on the Dashboard first — questions are tailored to your background.",
            "blue",
        ),
        unsafe_allow_html=True,
    )
    st.stop()

tab_qs, tab_star, tab_salary, tab_debrief = st.tabs(
    ["Prep Pack", "STAR Stories", "Salary & Questions to Ask", "After the Interview"]
)
# Salary coaching and questions-to-ask are both short static guides: one tab.
tab_ask = tab_salary

# ── Question Bank ─────────────────────────────────────────────────
with tab_qs:
    import interview_prep
    from claude_ai import claude_available, get_last_error
    from rebuild_ui import _md

    _uid = st.session_state.get("active_user_id", 1)
    st.markdown(
        "<div class='page-sub'>A prep pack for one interview: the questions this employer is "
        "most likely to ask, which of your experiences to use for each, the gaps they will probe, "
        "and questions to ask them. Then practice any answer and get graded.</div>",
        unsafe_allow_html=True,
    )
    _jobs = []
    for a in tracker.get_all(user_id=_uid):
        if a["status"] in ("saved", "applied", "interview"):
            _jobs.append(
                {
                    "key": f"saved_{a['id']}",
                    "title": a["title"],
                    "company": a["company"],
                    "description": a.get("description") or "",
                    "label": f"{a['title']} @ {a['company']}"
                    + (" (interviewing)" if a["status"] == "interview" else ""),
                }
            )
    for j in st.session_state.get("jobs", []):
        _jobs.append({**j, "key": j["id"], "label": f"{j['title']} @ {j['company']} (search)"})
    _jobs.sort(key=lambda j: "(interviewing)" not in j["label"])
    _new_pre = st.session_state.pop("iq_prefill_job", None)
    if _new_pre:
        st.session_state["iq_pinned_job"] = _new_pre
    _pre = st.session_state.get("iq_pinned_job")
    if _pre:
        _jobs = [j for j in _jobs if j["key"] != _pre["id"]]
        _jobs.insert(
            0, {**_pre, "key": _pre["id"], "label": f"{_pre['title']} @ {_pre['company']}"}
        )
        if _new_pre:
            st.session_state["iq_pick"] = 0
    _labels = [j["label"] for j in _jobs] + ["Another job (type it in)"]
    _pick = st.selectbox(
        "Interview for", range(len(_labels)), format_func=lambda i: _labels[i], key="iq_pick"
    )
    _base = _jobs[_pick] if _pick < len(_jobs) else {"key": "manual"}
    with st.expander("Job details", expanded=not (_base.get("description") or "").strip()):
        c1, c2 = st.columns(2)
        job = {
            "title": c1.text_input(
                "Job title", value=_base.get("title", ""), key=f"iq_t_{_base['key']}"
            ),
            "company": c2.text_input(
                "Company", value=_base.get("company", ""), key=f"iq_c_{_base['key']}"
            ),
            "description": st.text_area(
                "Job description",
                value=_base.get("description", ""),
                height=140,
                key=f"iq_d_{_base['key']}",
                placeholder="Paste the posting: the questions are built from it.",
            ),
        }

    import career_hub

    packs = st.session_state.setdefault("prep_packs", {})
    pack = packs.get(_base["key"])
    if pack is None and job["title"] and job["company"]:
        # Packs live on the hub, so one built last week (or before signing out) comes back.
        pack = career_hub.get("prep_pack", career_hub.job_key(job), user_id=_uid)
        if pack:
            packs[_base["key"]] = pack
    _brief = (
        career_hub.get("company_brief", career_hub.company_key(job["company"]), user_id=_uid)
        if job["company"]
        else None
    )
    if _brief:
        st.caption(
            f"Using your Company Research brief on {job['company']} for the questions to ask."
        )
    ready = bool(job["title"] and job["company"])
    if not claude_available():
        st.warning("AI prep isn't configured on this server.")
    elif st.button(
        ("Rebuild my prep pack" if pack else "Build my prep pack") + " (about 30-45 seconds)",
        type="secondary" if pack else "primary",
        disabled=not ready,
        key="iq_go",
    ):
        import profile_store as _ps_pack

        with st.spinner("Preparing your interview pack..."):
            res = interview_prep.prep_pack(
                profile["raw_text"],
                job,
                _ps_pack.get_star_stories(user_id=_uid),
                company_brief=_brief,
            )
        if res is None:
            st.error(get_last_error() or "Couldn't build the prep pack. Try again.")
        else:
            packs[_base["key"]] = {**res, "job": job}
            career_hub.post("prep_pack", career_hub.job_key(job), packs[_base["key"]], user_id=_uid)
            # Rerun so the pack first renders in its steady layout: otherwise the build run's
            # extra elements shift positions and the next rerun re-creates the expanders closed.
            st.rerun()
    if not ready:
        st.caption("Pick a job or add its title and company to start.")

    if pack:
        st.html(
            "<div class='card' style='padding:16px 20px;line-height:1.55'>"
            "<div style='font-size:11px;font-weight:800;color:#60a5fa;letter-spacing:.08em'>"
            f"WHAT THIS INTERVIEW IS ABOUT</div><div style='margin-top:6px'>{xe(pack['role_summary'])}</div></div>"
        )
        order = ["Motivation", "Behavioral", "Role skills", "Technical", "Gap"]
        qs = sorted(
            pack["questions"],
            key=lambda q: order.index(q["category"]) if q["category"] in order else 9,
        )
        st.markdown("<div class='section-tag'>Likely questions</div>", unsafe_allow_html=True)
        feedback = st.session_state.setdefault("iq_feedback", {})
        for n, q in enumerate(qs):
            with st.expander(f"{_md(q['category'])}: {_md(q['question'])}"):
                st.html(
                    "<div style='line-height:1.6;font-size:13.5px'>"
                    f"<div style='color:#94a3b8'><b>Why they ask:</b> {xe(q['why_they_ask'])}</div>"
                    f"<div style='margin-top:6px;color:#6ee7b7'><b>Use:</b> {xe(q['your_material'])}</div>"
                    "<ol style='margin:8px 0 0 18px;padding:0'>"
                    + "".join(
                        f"<li style='font-size:13.5px'>{xe(pt)}</li>" for pt in q["answer_outline"]
                    )
                    + "</ol></div>"
                )
                fk = f"{_base['key']}:{n}"
                ans = st.text_area(
                    "Practice: type your answer as you'd say it",
                    key=f"iq_ans_{fk}",
                    height=120,
                )
                if st.button(
                    "Grade my answer", key=f"iq_grade_{fk}", disabled=len(ans.split()) < 15
                ):
                    with st.spinner("Reviewing your answer..."):
                        fb = interview_prep.answer_feedback(
                            q["question"], ans, profile["raw_text"], job
                        )
                    if fb is None:
                        st.error(get_last_error() or "Couldn't review that answer. Try again.")
                    else:
                        feedback[fk] = fb
                fb = feedback.get(fk)
                if fb:
                    color = {"Strong": "#10b981", "Good": "#3b82f6", "Needs work": "#f59e0b"}.get(
                        fb["verdict"], "#ef4444"
                    )
                    st.html(
                        f"<div style='border-left:3px solid {color};padding:10px 14px;line-height:1.55;font-size:13.5px'>"
                        f"<div style='font-weight:800;color:{color}'>{xe(fb['verdict'])} · {int(fb['score'])}/100</div>"
                        "<div style='margin-top:6px'><b>Working:</b><ul style='margin:2px 0 0 18px;padding:0'>"
                        + "".join(
                            f"<li style='font-size:13.5px'>{xe(x)}</li>" for x in fb["strengths"]
                        )
                        + "</ul></div><div style='margin-top:6px'><b>Fix:</b><ul style='margin:2px 0 0 18px;padding:0'>"
                        + "".join(
                            f"<li style='font-size:13.5px'>{xe(x)}</li>" for x in fb["improvements"]
                        )
                        + f"</ul></div><div style='margin-top:6px;color:#93c5fd'><b>Try opening with:</b> {xe(fb['stronger_opening'])}</div></div>"
                    )
        if pack["likely_concerns"]:
            st.markdown(
                "<div class='section-tag'>What they may push on</div>", unsafe_allow_html=True
            )
            for c in pack["likely_concerns"]:
                st.html(
                    "<div class='card' style='padding:12px 16px;margin-bottom:8px;line-height:1.55;font-size:13.5px'>"
                    f"<div style='color:#fbbf24;font-weight:700'>{xe(c['concern'])}</div>"
                    f"<div style='margin-top:4px'>{xe(c['how_to_address'])}</div></div>"
                )
        st.markdown("<div class='section-tag'>Questions to ask them</div>", unsafe_allow_html=True)
        for a in pack["questions_to_ask"]:
            st.html(
                "<div style='margin-bottom:8px;line-height:1.5;font-size:13.5px'>"
                f"<b>{xe(a['question'])}</b><div style='color:#94a3b8'>{xe(a['why'])}</div></div>"
            )
        try:
            from pdf_export import interview_pdf as _ipdf

            _items = [
                {
                    "question": q["question"],
                    "type": q["category"],
                    "hint": f"{q['why_they_ask']} Use: {q['your_material']} Outline: "
                    + " / ".join(q["answer_outline"]),
                }
                for q in qs
            ] + [
                {"question": a["question"], "type": "Ask them", "hint": a["why"]}
                for a in pack["questions_to_ask"]
            ]
            st.download_button(
                "Download prep pack (PDF)",
                _ipdf(
                    _items,
                    job_title=job["title"],
                    company=job["company"],
                    name=profile.get("name", ""),
                ),
                f"Interview_Prep_{(job['company'] or 'job').replace(' ', '_')[:30]}.pdf",
                "application/pdf",
            )
        except Exception:
            logging.getLogger(__name__).warning("prep pack PDF failed", exc_info=True)


# ── STAR Story Builder ────────────────────────────────────────────
with tab_star:
    st.markdown("<div class='section-tag'>Build Your STAR Stories</div>", unsafe_allow_html=True)
    st.caption(
        "STAR = Situation · Task · Action · Result. Prepare 5–7 of these before any interview. They cover 80% of behavioral questions."
    )

    if "star_stories" not in st.session_state:
        try:
            import profile_store as _ps_star

            _uid_star = st.session_state.get("active_user_id", 1)
            st.session_state["star_stories"] = _ps_star.get_star_stories(user_id=_uid_star)
        except Exception:
            st.session_state["star_stories"] = []

    with st.expander(
        "➕ Add a new STAR story", expanded=not bool(st.session_state["star_stories"])
    ):
        story_title = st.text_input(
            "Story title / theme",
            placeholder="e.g. Led a team project under deadline pressure",
            key="star_title",
        )
        col_s, col_t = st.columns(2)
        situation = col_s.text_area(
            "Situation",
            height=120,
            placeholder="Set the scene. What was the context? What was at stake?",
            key="star_situation",
        )
        task = col_t.text_area(
            "Task",
            height=120,
            placeholder="What was your specific responsibility? What needed to happen?",
            key="star_task",
        )
        col_a, col_r = st.columns(2)
        action = col_a.text_area(
            "Action",
            height=120,
            placeholder="What did YOU specifically do? Use 'I', not 'we'. Be specific.",
            key="star_action",
        )
        result = col_r.text_area(
            "Result",
            height=120,
            placeholder="What was the outcome? Quantify if possible. What did you learn?",
            key="star_result",
        )

        if st.button("Save Story", type="primary", key="star_save"):
            if story_title and situation and action and result:
                st.session_state["star_stories"].append(
                    {
                        "title": story_title,
                        "situation": situation,
                        "task": task,
                        "action": action,
                        "result": result,
                    }
                )
                try:
                    import profile_store as _ps_star

                    _ps_star.set_star_stories(
                        st.session_state["star_stories"],
                        user_id=st.session_state.get("active_user_id", 1),
                    )
                except Exception:
                    logging.getLogger(__name__).warning("suppressed error", exc_info=True)
                st.success(f"Story saved: '{story_title}'")
                st.rerun()
            else:
                st.error("Fill in at least Title, Situation, Action, and Result.")

    stories = st.session_state.get("star_stories", [])
    if stories:
        try:
            from pdf_export import star_stories_pdf as _spdf

            _star_pdf = _spdf(stories, name=profile.get("name", "") if profile else "")
            st.download_button(
                "⬇ Download All STAR Stories PDF",
                data=_star_pdf,
                file_name="star_stories.pdf",
                mime="application/pdf",
                use_container_width=True,
            )
        except Exception:
            logging.getLogger(__name__).warning("suppressed error", exc_info=True)
        st.markdown(
            f"<div class='section-tag' style='margin-top:16px'>Your Stories ({len(stories)})</div>",
            unsafe_allow_html=True,
        )
        for i, s in enumerate(stories):
            with st.expander(f"📖 {s['title']}", expanded=False):
                st.markdown(
                    f"<div style='display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:8px'>"
                    f"<div><div style='font-size:10px;font-weight:800;color:#3b82f6;text-transform:uppercase;margin-bottom:4px'>Situation</div>"
                    f"<div style='font-size:13px;color:#cbd5e1;line-height:1.6'>{xe(s['situation'])}</div></div>"
                    f"<div><div style='font-size:10px;font-weight:800;color:#8b5cf6;text-transform:uppercase;margin-bottom:4px'>Task</div>"
                    f"<div style='font-size:13px;color:#cbd5e1;line-height:1.6'>{xe(s.get('task', '—'))}</div></div>"
                    f"<div><div style='font-size:10px;font-weight:800;color:#10b981;text-transform:uppercase;margin-bottom:4px'>Action</div>"
                    f"<div style='font-size:13px;color:#cbd5e1;line-height:1.6'>{xe(s['action'])}</div></div>"
                    f"<div><div style='font-size:10px;font-weight:800;color:#f59e0b;text-transform:uppercase;margin-bottom:4px'>Result</div>"
                    f"<div style='font-size:13px;color:#cbd5e1;line-height:1.6'>{xe(s['result'])}</div></div>"
                    f"</div>",
                    unsafe_allow_html=True,
                )
                if st.button("Delete", key=f"del_story_{i}"):
                    st.session_state["star_stories"].pop(i)
                    try:
                        import profile_store as _ps_star

                        _ps_star.set_star_stories(
                            st.session_state["star_stories"],
                            user_id=st.session_state.get("active_user_id", 1),
                        )
                    except Exception:
                        logging.getLogger(__name__).warning("suppressed error", exc_info=True)
                    st.rerun()
    else:
        st.markdown(
            alert("No stories yet. Add your first STAR story above.", "blue"),
            unsafe_allow_html=True,
        )

# ── Salary Coach ──────────────────────────────────────────────────
with tab_salary:
    st.markdown(
        "<div class='section-tag'>How to Handle 'What Are Your Salary Expectations?'</div>",
        unsafe_allow_html=True,
    )

    st.markdown(
        "<div class='card-amber' style='margin-bottom:16px'>"
        "<b>Golden rule: Never give a number first.</b> The first person to name a number is at a disadvantage. "
        "Always ask them to share the range, or deflect until you have an offer."
        "</div>",
        unsafe_allow_html=True,
    )

    scripts = [
        (
            "Early in the process (before you have any range)",
            '"I\'d love to learn more about the role before discussing compensation. Could you share the budgeted range for this position?"',
            "This is almost always appropriate and puts the ball back in their court.",
        ),
        (
            "If they push for a number",
            "\"Based on my research for this role in this market, I'm targeting [range]. But I'm more focused on finding the right fit — is that in line with your budget?\"",
            "Give a range, not a specific number. The bottom of your range should be your actual minimum.",
        ),
        (
            "When you have an offer and want to negotiate",
            '"Thank you so much for the offer — I\'m genuinely excited about this role. After reviewing it carefully, I was hoping we could discuss the base salary. Based on market data and my background, I was targeting [higher number]. Is there flexibility there?"',
            "Always express enthusiasm first. Never apologize for negotiating.",
        ),
        (
            "If they say 'the budget is fixed'",
            '"I understand completely. If the base is set, would there be room to discuss a signing bonus, additional PTO, or an earlier performance review?"',
            "Always have 3 asks ready: base, signing bonus, and one other (equity, remote days, PTO).",
        ),
        (
            "The silence technique",
            "Make your ask, then stop talking. Don't fill the silence. The next person to speak loses leverage.",
            "This is the single most powerful thing you can do in a negotiation. Practice it.",
        ),
    ]

    for title, script, note in scripts:
        with st.expander(title):
            st.markdown(
                f"<div style='background:#0f1f4a;border:1px solid #1e3a8a;border-radius:10px;padding:14px 18px;margin-bottom:10px'>"
                f"<div style='font-size:14px;color:#bfdbfe;font-style:italic;line-height:1.7'>{xe(script)}</div>"
                f"</div>"
                f"<div style='font-size:12.5px;color:#64748b;line-height:1.6'>💡 {xe(note)}</div>",
                unsafe_allow_html=True,
            )

    st.markdown("---")
    st.markdown(
        "<div class='section-tag'>Answering 'What's Your Weakness?'</div>", unsafe_allow_html=True
    )
    st.markdown(
        "<div class='card' style='padding:18px 22px'>"
        "<div style='font-size:13px;color:#e2e8f0;line-height:1.7'>"
        "<b style='color:#f1f5f9'>Formula:</b> Real weakness → what you're doing about it → evidence of improvement.<br><br>"
        "<b style='color:#93c5fd'>Example:</b> \"Earlier in my career, I tended to take on too much without asking for help — I'd rather figure things out independently than seem uncertain. "
        "What I've learned is that asking the right questions early actually saves more time and produces better outcomes than working in isolation. "
        'In my last project, I proactively scheduled weekly check-ins with my manager to catch gaps early, and it made a real difference in how smoothly things ran."'
        "<br><br>"
        "<b style='color:#fca5a5'>Never say:</b> 'I'm a perfectionist' or 'I work too hard' — every interviewer has heard it 500 times and it signals you didn't prepare."
        "</div></div>",
        unsafe_allow_html=True,
    )

# ── Questions to Ask ──────────────────────────────────────────────
# ── Negotiation scripts (moved from LinkedIn: salary isn't a LinkedIn task) ──
with tab_salary:
    st.markdown("<div class='section-tag'>Salary Negotiation Scripts</div>", unsafe_allow_html=True)
    st.caption("85% of employers have room to negotiate. Most people never ask.")

    name_neg = profile.get("name", "")

    c_n1, c_n2, c_n3 = st.columns(3)
    offer_amt = c_n1.number_input(
        "Current offer ($)", min_value=0, max_value=500000, value=65000, step=1000, key="neg_offer"
    )
    target_amt = c_n2.number_input(
        "Your target ($)", min_value=0, max_value=500000, value=75000, step=1000, key="neg_target"
    )
    neg_co = c_n3.text_input("Company", placeholder="Goldman Sachs", key="neg_company")
    neg_role = st.text_input("Role title", placeholder="Business Analyst", key="neg_role")

    if st.button("Generate Negotiation Scripts", type="primary", key="gen_neg"):
        if offer_amt == 0:
            st.warning("Enter the offer amount to get negotiation scripts.")
        elif target_amt <= offer_amt:
            st.error("Your target must be higher than the current offer.")
        else:
            with st.spinner("Building your negotiation playbook…"):
                scripts = generate_salary_negotiation(
                    offer_amt, target_amt, neg_co, neg_role, name_neg
                )
                st.session_state["li_neg_scripts"] = scripts
                for _k in ("neg_opening_display", "neg_email_display", "neg_verbal_display"):
                    st.session_state.pop(_k, None)

    scripts = st.session_state.get("li_neg_scripts")
    if scripts:
        gap = scripts["gap_pct"]
        mid = scripts["mid"]
        st.markdown(
            f"<div class='card-blue' style='margin-bottom:16px'>"
            f"<b>Gap: {gap}% above offer</b> · Midpoint: ${mid:,} · "
            f"{'Well within normal range (under 20%)' if gap <= 20 else 'Significant ask — prepare strong justification'}"
            f"</div>",
            unsafe_allow_html=True,
        )

        with st.expander("📞 Opening Script (in-person / phone)", expanded=True):
            st.text_area("Opening", value=scripts["opening"], height=180, key="neg_opening_display")

        with st.expander("✉️ Counter-Offer Email"):
            st.text_area(
                "Counter email", value=scripts["counter_email"], height=260, key="neg_email_display"
            )

        with st.expander("🎯 Verbal Script (exact words to say)"):
            st.text_area(
                "Verbal script",
                value=scripts["verbal_script"],
                height=220,
                key="neg_verbal_display",
            )

        with st.expander("💡 Negotiation Tips"):
            for tip in scripts["notes"]:
                st.markdown(
                    f"<div style='color:#93c5fd;font-size:13px;margin-bottom:6px'>• {xe(tip)}</div>",
                    unsafe_allow_html=True,
                )


with tab_ask:
    st.markdown(
        "<div class='section-tag'>Smart Questions to Ask Your Interviewer</div>",
        unsafe_allow_html=True,
    )
    st.caption(
        "Always ask 2–3 questions. It signals engagement, helps you evaluate the role, and keeps you memorable."
    )

    QUESTIONS_TO_ASK = [
        (
            "Role Clarity",
            "What does success look like in the first 90 days?",
            "This question signals you're already thinking about delivering results, not just passing the interview.",
        ),
        (
            "Team Dynamics",
            "What's the team's biggest challenge right now, and how would this role help address it?",
            "Shows you want to contribute, not just collect a paycheck. Also reveals real organizational context.",
        ),
        (
            "Culture",
            "How would you describe the team culture — and what kind of person tends to thrive here?",
            "Helps you evaluate fit. Also gives you language to use in your thank-you note.",
        ),
        (
            "Growth",
            "What does the career path look like for someone in this role?",
            "Especially important for internships and entry-level. Shows you're thinking long term.",
        ),
        (
            "Decision Process",
            "What's the timeline for next steps, and when should I expect to hear back?",
            "Close every interview with this. Sets expectations and gives you a follow-up anchor.",
        ),
        (
            "Interviewer-Specific",
            "What's your favorite thing about working here — and what's something you'd like to see change?",
            "The second part is what makes this question different. The honest answer tells you a lot about the company.",
        ),
        (
            "Role Context",
            "Is this a newly created role, or would I be replacing someone? What's the origin story of this position?",
            "Tells you whether the role has established expectations or whether you'll be defining it from scratch.",
        ),
        (
            "Strategy",
            "Where do you see the team or company in 2–3 years? What's the big bet?",
            "Good for senior roles. Shows strategic thinking and genuine interest in the company's direction.",
        ),
    ]

    for category, question, note in QUESTIONS_TO_ASK:
        col_q, col_note = st.columns([2, 3])
        with col_q:
            st.markdown(
                f"<div class='card-slate' style='padding:14px 16px;height:100%'>"
                f"<div style='font-size:10px;font-weight:700;color:#64748b;text-transform:uppercase;margin-bottom:6px'>{xe(category)}</div>"
                f"<div style='font-size:14px;color:#e2e8f0;font-weight:600;line-height:1.5'>&ldquo;{xe(question)}&rdquo;</div>"
                f"</div>",
                unsafe_allow_html=True,
            )
        with col_note:
            st.markdown(
                f"<div style='padding:14px 0;font-size:13px;color:#64748b;line-height:1.6'>{xe(note)}</div>",
                unsafe_allow_html=True,
            )

# ── Post-Interview Debrief ────────────────────────────────────────
with tab_debrief:
    st.markdown(
        "<div class='page-sub'>Turn your interview notes into a specific, ready-to-send thank-you note — not a generic template.</div>",
        unsafe_allow_html=True,
    )

    _db_c1, _db_c2 = st.columns(2)
    _db_interviewer = _db_c1.text_input(
        "Interviewer name", placeholder="Sarah Johnson", key="db_interviewer"
    )
    _db_role = _db_c2.text_input(
        "Role you interviewed for", placeholder="Data Analyst", key="db_role"
    )
    _db_company = st.text_input("Company", placeholder="Acme Corp", key="db_company")
    _db_topics = st.text_area(
        "What did you discuss? (be specific — the more detail, the better the note)",
        height=140,
        placeholder=(
            "Examples:\n"
            "- They mentioned the team is expanding into ML-powered forecasting\n"
            "- We discussed how I'd approach cleaning their messy CRM data\n"
            "- Interviewer Sarah shared that the biggest pain point is slow reporting\n"
            "- I asked about the 90-day success metric and they said shipping the dashboard MVP"
        ),
        key="db_topics",
    )

    if st.button(
        "Generate Thank-You Note", type="primary", key="db_gen_btn", use_container_width=True
    ):
        if not _db_topics.strip():
            st.error(
                "Add at least a few notes about what you discussed — that's what makes the note specific."
            )
        else:
            from claude_ai import stream_thankyou_claude

            st.session_state.pop("db_ty_result", None)
            _role_ctx = _db_role or job.get("title", "the role")
            _co_ctx = _db_company or job.get("company", "the company")
            streamed_ty = stream_plain(
                stream_thankyou_claude(
                    interviewer_name=_db_interviewer,
                    role=_role_ctx,
                    company=_co_ctx,
                    topics_discussed=_db_topics,
                    candidate_name=profile.get("name", "") if profile else "",
                    resume_text=profile.get("raw_text", "")[:1000] if profile else "",
                )
            )
            st.session_state["db_ty_result"] = streamed_ty
            st.session_state.pop("db_ty_edit", None)
            st.rerun()

    _ty_out = st.session_state.get("db_ty_result", "")
    if _ty_out:
        st.text_area(
            "Your thank-you note — review, edit, then copy:",
            value=_ty_out,
            height=220,
            key="db_ty_edit",
        )
        st.markdown(
            "<div style='font-size:12px;color:#64748b;margin-top:8px'>"
            "💡 Send within 24 hours. Email is better than LinkedIn for this. Subject line: "
            '"Thank you — [Role] interview" — direct and easy to find.'
            "</div>",
            unsafe_allow_html=True,
        )

        st.markdown("---")
        st.markdown(
            "<div class='section-tag'>Post-Interview Debrief Checklist</div>",
            unsafe_allow_html=True,
        )
        _checklist = [
            ("Send thank-you note within 24 hours", bool(_ty_out)),
            ("Note down every question you were asked — review them before next rounds", False),
            ("Record any red flags or concerns that came up", False),
            ("Check LinkedIn profiles of everyone you spoke with", False),
            ("Research any topics they mentioned that you weren't fully prepared for", False),
            ("If you blanked on a question, draft a better answer now while it's fresh", False),
        ]
        for _ci, (_ct, _cd) in enumerate(_checklist):
            _done = st.checkbox(_ct, value=_cd, key=f"debrief_chk_{_ci}")
    else:
        st.markdown(
            alert(
                "Fill in the fields above and click Generate — the more specific your notes, the better the thank-you note.",
                "blue",
            ),
            unsafe_allow_html=True,
        )
