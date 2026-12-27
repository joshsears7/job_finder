from types import SimpleNamespace

import claude_ai as c

CLIENT = SimpleNamespace(
    messages=SimpleNamespace(stream="std"),
    beta=SimpleNamespace(messages=SimpleNamespace(stream="beta")),
)


def test_haiku_55_gets_low_effort_and_thinking_headroom_no_fallback():
    fn, kw = c._messages_api(CLIENT, "claude-haiku-5-5", 150, "s", "u")
    assert fn == "std" and kw["output_config"] == {"effort": "low"}
    assert kw["max_tokens"] >= 150 + 2000 and "extra_body" not in kw


def test_sonnet_55_uses_server_side_fallback():
    fn, kw = c._messages_api(CLIENT, "claude-sonnet-5-5", 800, "s", "u")
    assert fn == "beta" and kw["extra_body"] == {"fallbacks": "default"}
    assert kw["output_config"] == {"effort": "medium"}


def test_old_model_override_keeps_old_request_shape():
    fn, kw = c._messages_api(CLIENT, "claude-haiku-4-5", 150, "s", "u")
    assert fn == "std" and kw["max_tokens"] == 150 and "output_config" not in kw


def _msg(stop, *blocks):
    return SimpleNamespace(stop_reason=stop, content=list(blocks))


def test_final_text_reads_text_blocks_after_thinking():
    msg = _msg(
        "end_turn",
        SimpleNamespace(type="thinking", thinking=""),
        SimpleNamespace(type="text", text="hi"),
    )
    assert c._final_text(msg) == ("hi", "")


def test_final_text_refusal_and_cap_before_text_are_errors():
    assert c._final_text(_msg("refusal"))[0] is None
    text, err = c._final_text(_msg("max_tokens", SimpleNamespace(type="thinking", thinking="")))
    assert text is None and "room" in err


def test_schema_goes_into_output_config_on_both_generations():
    schema = {"type": "object", "properties": {}, "additionalProperties": False, "required": []}
    _, kw = c._messages_api(CLIENT, "claude-sonnet-5-5", 500, "s", "u", schema)
    assert kw["output_config"]["format"]["schema"] is schema and kw["output_config"]["effort"]
    _, kw = c._messages_api(CLIENT, "claude-haiku-4-5", 500, "s", "u", schema)
    assert kw["output_config"] == {"format": {"type": "json_schema", "schema": schema}}


def _fake_call(text, seen=None):
    def call(system, user, max_tokens=2048, retries=2, model=None, schema=None):
        if seen is not None:
            seen.update(user=user, model=model, schema=schema)
        return text

    return call


def test_prep_pack_parses_and_sends_full_posting(monkeypatch):
    import json

    import interview_prep as ip

    pack = {
        "role_summary": "Analyst role.",
        "questions": [
            {
                "question": "Why us?",
                "category": "Motivation",
                "why_they_ask": "Fit.",
                "your_material": "GrowthCo dashboards",
                "answer_outline": ["a", "b", "c"],
            }
        ],
        "likely_concerns": [{"concern": "No SaaS", "how_to_address": "Be direct"}],
        "questions_to_ask": [{"question": "What matters?", "why": "Priorities"}],
    }
    seen = {}
    monkeypatch.setattr(c, "_call_claude", _fake_call(json.dumps(pack), seen))
    out = ip.prep_pack("resume", {"title": "Analyst", "company": "Acme", "description": "x" * 7000})
    assert out["questions"][0]["your_material"] == "GrowthCo dashboards"
    assert "x" * 7000 in seen["user"] and seen["model"] == c._SONNET and seen["schema"]


def test_prep_pack_bad_output_is_an_error(monkeypatch):
    import interview_prep as ip

    monkeypatch.setattr(c, "_call_claude", _fake_call("not json"))
    assert ip.prep_pack("resume", {"title": "A", "company": "B"}) is None
    assert c.get_last_error()


def test_headlines_are_not_truncated(monkeypatch):
    import json

    long = "x" * 230
    monkeypatch.setattr(
        c, "_call_claude", _fake_call(json.dumps({"headlines": ["a", long, "c", "d"]}))
    )
    out = c.generate_headlines_claude({"raw_text": "r"})
    assert out == ["a", long, "c"]  # over-limit shown with a warning, not cut mid-word
