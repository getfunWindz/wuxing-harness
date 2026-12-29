import pytest

from wuxing.arbiter.jev import ArbiterConfigError, ArbiterError, JevArbiter
from wuxing.arbiter.protocol import MergeQuestion


class _Resp:
    def __init__(self, status, payload=None):
        self.status_code = status
        self._payload = payload or {}

    def json(self):
        return self._payload


class _Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers,
                           "timeout": timeout})
        return self.responses.pop(0)


def test_missing_key_raises_when_enabled():
    with pytest.raises(ArbiterConfigError):
        JevArbiter.from_config(
            {"arbiter_enabled": True, "arbiter_api_key_env": "NO_SUCH_KEY"},
            env={})


def test_disabled_returns_none():
    assert JevArbiter.from_config({"arbiter_enabled": False}, env={}) is None


def test_request_shape_and_answer_parsing():
    session = _Session([_Resp(200, {"answers": {
        "p1": {"type": "noul", "noul": 0.82}}})])
    arbiter = JevArbiter("https://x/v1", "jev-1.14.0", "k",
                         session=session)
    out = arbiter.decide_merges([MergeQuestion("p1", ("a",), ("b",))],
                                "state")
    assert out[0].probability == 0.82 and out[0].action == "merge"
    body = session.calls[0]["json"]
    assert body["model"] == "jev-1.14.0"
    assert body["state"] == "state"
    assert body["questions"]["p1"]["type"] == "noul"
    assert session.calls[0]["headers"]["Authorization"] == "Bearer k"
    assert session.calls[0]["url"] == "https://x/v1/systemone"


def test_retry_on_429_then_success():
    session = _Session([_Resp(429, {}),
                        _Resp(200, {"answers": {"p1": {"noul": 0.1}}})])
    arbiter = JevArbiter("https://x/v1", "m", "k", session=session,
                         backoff_s=0.0)
    out = arbiter.decide_merges([MergeQuestion("p1", ("a",), ("b",))], "s")
    assert len(session.calls) == 2 and out[0].action == "split"


def test_422_is_not_retried():
    session = _Session([_Resp(422, {}), _Resp(200, {})])
    arbiter = JevArbiter("https://x/v1", "m", "k", session=session,
                         backoff_s=0.0)
    with pytest.raises(ArbiterError):
        arbiter.decide_merges([MergeQuestion("p1", ("a",), ("b",))], "s")
    assert len(session.calls) == 1


def test_invalid_answer_falls_back():
    session = _Session([_Resp(200, {"answers": {
        "p1": {"noul": "oops"}}})])
    arbiter = JevArbiter("https://x/v1", "m", "k", session=session)
    out = arbiter.decide_merges([MergeQuestion("p1", ("a",), ("b",))], "s")
    assert out[0].action == "fallback" and out[0].source == "invalid"
