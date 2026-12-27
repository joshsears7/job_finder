import json
from types import SimpleNamespace

import pytest

import claude_ai
import resume_builder as rb

RESUME = {
    "name": "Sam Lee",
    "headline": "Operations Analyst",
    "contact": ["Austin, TX", "sam@example.com"],
    "summary": "Operations analyst who cut ticket backlog 30% with SQL reporting.",
    "experience": [
        {
            "title": "Operations Analyst",
            "company": "Acme",
            "location": "Austin, TX",
            "dates": "2023 - Present",
            "bullets": ["Built SQL reports that cut ticket backlog 30%."],
        }
    ],
    "education": [
        {
            "degree": "B.A. Economics",
            "school": "UT Austin",
            "location": "",
            "dates": "2023",
            "details": [],
        }
    ],
    "skills": [{"category": "Tools", "items": ["SQL", "Excel"]}],
    "projects": [],
    "certifications": [],
}
ORIGINAL = """Sam Lee
Austin, TX | sam@example.com
Operations Analyst, Acme, 2023 - Present
- Made SQL reports, ticket backlog went down 30%
Education: B.A. Economics, UT Austin, 2023
Skills: SQL, Excel
"""
RESULT = {
    "resume": RESUME,
    "changes": ["Tightened bullets"],
    "questions": [],
    "role_priorities": [],
    "job_keywords": ["SQL", "Tableau"],
}


class _FakeStream:
    def __init__(self, msg):
        self.msg = msg

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.msg


def _client(stop_reason="end_turn", text=json.dumps(RESULT), seen=None):
    def stream(**kw):
        if seen is not None:
            seen.update(kw)
        return _FakeStream(
            SimpleNamespace(
                stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)]
            )
        )

    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))


@pytest.fixture
def ai(monkeypatch):
    monkeypatch.setattr(claude_ai, "_ai_quota_block", lambda heavy=False: None)

    def use(client):
        monkeypatch.setattr(claude_ai, "_get_client", lambda: client)

    return use


def test_rebuild_sends_full_text_and_schema_and_parses(ai):
    seen = {}
    ai(_client(seen=seen))
    long_resume = ORIGINAL + ("x " * 6000)
    out = rb.rebuild_resume(long_resume, "We need SQL and Tableau.")
    assert out["resume"]["name"] == "Sam Lee"
    sent = seen["messages"][0]["content"]
    assert "We need SQL and Tableau." in sent and len(sent) > 12000  # not cut to 3000 chars
    assert seen["model"] == rb.MODEL
    assert seen["output_config"]["format"]["type"] == "json_schema"
    assert seen["extra_body"] == {"fallbacks": "default"}


@pytest.mark.parametrize(
    "stop,text", [("refusal", ""), ("max_tokens", "{"), ("end_turn", "not json")]
)
def test_rebuild_failures_return_none_with_reason(ai, stop, text):
    ai(_client(stop_reason=stop, text=text))
    assert rb.rebuild_resume(ORIGINAL) is None
    assert claude_ai.get_last_error()


def test_schema_is_closed_for_structured_outputs():
    def walk(n):
        if isinstance(n, dict):
            if n.get("type") == "object":
                assert n["additionalProperties"] is False
                assert set(n["required"]) == set(n["properties"])
            for v in n.values():
                walk(v)
        elif isinstance(n, list):
            for v in n:
                walk(v)

    walk(rb._schema())


def test_unsupported_claims_flags_invented_numbers_and_skills():
    assert rb.unsupported_claims(ORIGINAL, RESULT) == []
    bad = json.loads(json.dumps(RESULT))
    bad["resume"]["experience"][0]["bullets"].append("Saved $250K a year.")
    bad["resume"]["skills"][0]["items"].append("Tableau")
    flagged = rb.unsupported_claims(ORIGINAL, bad)
    assert any("250K" in f for f in flagged) and any("Tableau" in f for f in flagged)


def test_keyword_coverage_is_whole_word():
    covered, missing = rb.keyword_coverage(
        "Built SQL reports; no MySQL here", ["SQL", "R", "Tableau"]
    )
    assert covered == ["SQL"] and missing == ["R", "Tableau"]


def test_documents_render_and_text_reparses():
    assert rb.to_docx(RESUME)[:2] == b"PK"
    assert rb.to_pdf(RESUME)[:5] == b"%PDF-"
    from resume_parser import parse_resume

    assert parse_resume(rb.to_text(RESUME))["name"] == "Sam Lee"


def test_model_output_is_stripped_of_tags_and_link_keywords(ai):
    bad = json.loads(json.dumps(RESULT))
    bad["resume"]["summary"] = "Analyst <img src=x onerror=alert(1)>who ships."
    bad["job_keywords"] = ["SQL", "see https://evil.example", "x" * 80]
    ai(_client(text=json.dumps(bad)))
    out = rb.rebuild_resume(ORIGINAL)
    assert "<" not in out["resume"]["summary"]
    assert out["job_keywords"] == ["SQL"]


def test_model_fields_are_single_line(ai):
    bad = json.loads(json.dumps(RESULT))
    bad["resume"]["summary"] = "Line one\n\n![x](https://evil.example/?q=1)\n# Heading"
    ai(_client(text=json.dumps(bad)))
    assert "\n" not in rb.rebuild_resume(ORIGINAL)["resume"]["summary"]
