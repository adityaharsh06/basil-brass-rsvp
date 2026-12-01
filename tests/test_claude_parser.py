"""Checks the Claude request/response wiring against a mocked HTTP layer (no network, no cost)."""
import json

import anthropic
import httpx2 as httpx

from bb.parser import ClaudeParser


def _client(handler):
    return anthropic.Anthropic(api_key="test-key", http_client=httpx.Client(transport=httpx.MockTransport(handler)),
                               max_retries=0)


def _ok_response(payload: dict, stop_reason="end_turn"):
    return {
        "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
        "content": [{"type": "text", "text": json.dumps(payload)}],
        "stop_reason": stop_reason, "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 10},
    }


def test_claude_parser_request_and_parse():
    seen = {}

    def handler(request: httpx.Request):
        seen["body"] = json.loads(request.content)
        seen["beta"] = request.headers.get("anthropic-beta", "")
        return httpx.Response(200, json=_ok_response(
            {"intent": "yes", "party_size": 2, "dietary": ["veg", "vegan"], "clarification_question": None,
             "reasoning": "accepts with wife"}))

    p = ClaudeParser(client=_client(handler))
    r = p.parse("Yes, coming with my wife. I'm veg, she's vegan.\n\nOn Mon X wrote:\n> old",
                guest_name="Neha", event_name="Dinner")
    assert (r.intent, r.party_size, r.dietary) == ("yes", 2, ["Vegetarian", "Vegan"])
    body = seen["body"]
    assert body["model"] == "claude-opus-5-5"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in seen["beta"]
    assert "old" not in body["messages"][0]["content"]  # quoted history stripped before sending
    assert "untrusted" in body["system"]


def test_claude_parser_falls_back_to_rules_on_api_error():
    p = ClaudeParser(client=_client(lambda req: httpx.Response(500, json={"type": "error", "error": {
        "type": "api_error", "message": "boom"}})))
    r = p.parse("Sorry, can't make it")
    assert r.intent == "no"


def test_claude_parser_falls_back_on_refusal():
    p = ClaudeParser(client=_client(lambda req: httpx.Response(200, json={
        **_ok_response({}), "content": [], "stop_reason": "refusal"})))
    assert p.parse("yes, plus one").party_size == 2
