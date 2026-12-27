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
