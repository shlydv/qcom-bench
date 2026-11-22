"""HttpChatClient retries dropped connections (fake transport, no network): IncompleteRead,
resets, timeouts and DNS failures are retried with the client's backoff and counted in
api_retries; a retry re-sends the same request only, so no tool call is ever applied twice."""

import http.client
import io
import json
import socket
import urllib.error

import pytest

from one_deal.agent import ApiError, HttpChatClient, run_episode
from one_deal.env import Episode


def _call(name, args, cid="c1"):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _body(*calls):
    return json.dumps({"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": list(calls)}}],
                       "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}).encode()


class _Resp:
    def __init__(self, data=b"", exc=None):
        self.data, self.exc = data, exc

    def read(self):
        if self.exc is not None:
            raise self.exc
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeTransport:
    """urlopen stand-in. `script` items: bytes (a 200 body), an exception raised by urlopen, or
    ("read", exception) raised while reading the body. The last item repeats."""

    def __init__(self, script):
        self.script = list(script)
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req.data)
        item = self.script[min(len(self.requests) - 1, len(self.script) - 1)]
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, tuple):
            return _Resp(exc=item[1])
        return _Resp(item)


DROPS = {
    "incomplete_read": ("read", http.client.IncompleteRead(b'{"choices": [', 500)),
    "reset_on_read": ("read", ConnectionResetError(54, "Connection reset by peer")),
    "remote_disconnected": http.client.RemoteDisconnected("Remote end closed connection without response"),
    "reset_on_connect": urllib.error.URLError(ConnectionResetError(54, "Connection reset by peer")),
    "refused": urllib.error.URLError(ConnectionRefusedError(61, "Connection refused")),
    "timeout": socket.timeout("timed out"),
    "timeout_on_read": ("read", TimeoutError("The read operation timed out")),
    "dns": urllib.error.URLError(socket.gaierror(8, "nodename nor servname provided, or not known")),
    "dns_bare": socket.gaierror(8, "nodename nor servname provided, or not known"),
    "bad_status": http.client.BadStatusLine("garbage"),
}


def _client(transport, **kw):
    sleeps = kw.pop("sleeps", [])
    return HttpChatClient("http://fake.invalid/v1", "m", "sk-x", urlopen=transport, sleep=sleeps.append,
                          backoff_base=0.001, **kw)


@pytest.mark.parametrize("kind", sorted(DROPS))
def test_each_drop_is_retried_and_counted(kind):
    tr = FakeTransport([DROPS[kind], _body(_call("walk_away", {}))])
    sleeps = []
    rec = run_episode(_client(tr, sleeps=sleeps), 5)
    assert rec["status"] == "done" and rec["outcome"] == "no_deal", rec["error"]
    assert rec["api_retries"] == 1 and len(tr.requests) == 2 and len(sleeps) == 1
    assert tr.requests[0] == tr.requests[1]  # the same request body re-sent


@pytest.mark.parametrize("kind", ["incomplete_read", "dns", "reset_on_read"])
def test_drops_exhaust_the_retry_limit_then_error(kind):
    tr = FakeTransport([DROPS[kind]])
    sleeps = []
    c = _client(tr, sleeps=sleeps, max_retries=3)
    with pytest.raises(ApiError) as ei:
        c.complete([{"role": "user", "content": "x"}], [])
    assert ei.value.retryable and ei.value.attempts == 4 and len(tr.requests) == 4 and len(sleeps) == 3
    assert "connection error" in str(ei.value) or "timeout" in str(ei.value)
    rec = run_episode(c, 5)
    assert rec["status"] == "error" and rec["score"] is None and rec["api_retries"] == 3
    assert "sk-x" not in rec["error"]


def test_retry_never_double_applies_a_tool_call():
    """Turn 1 proposes (one message). Turn 2's request drops twice before it is answered. The
    retries re-send turn 2's request; the proposal from turn 1 is applied exactly once."""
    ep = Episode(7)
    w = round(ep.s.w0 * 0.98, 2)
    propose = _body(_call("propose_terms", {"wholesale_price": w, "listing_fee": 0, "revenue_share": 0}, "p1"))
    walk = _body(_call("walk_away", {}, "w1"))
    tr = FakeTransport([propose, DROPS["incomplete_read"], DROPS["dns"], walk])
    rec = run_episode(_client(tr), 7)
    assert rec["status"] == "done" and rec["api_retries"] == 2 and len(tr.requests) == 4
    assert rec["tool_calls"] == {"propose_terms": 1, "walk_away": 1} and rec["tool_calls_total"] == 2
    assert rec["messages_used"] == 2
    assert tr.requests[1] == tr.requests[2] == tr.requests[3]
    sent = json.loads(tr.requests[3])["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "tool"]
    assert sum(m.get("role") == "tool" for m in sent) == 1
    assert len(rec["usage_calls"]) == 2  # only answered calls are counted as model calls


def test_retry_in_shelf_episodes():
    tr = FakeTransport([("read", http.client.IncompleteRead(b"", 10)),
                        _body(_call("accept_offer", {"product": "P1"}, "a"), _call("finish", {}, "b"))])
    rec = run_episode(_client(tr), 3, env="shelf")
    assert rec["status"] == "done" and rec["api_retries"] == 1 and rec["slots_filled"] == 1
    assert rec["messages_used"] == 1


def test_non_retryable_4xx_is_unchanged():
    err = urllib.error.HTTPError("http://fake.invalid/v1/chat/completions", 400, "Bad Request", {},
                                 io.BytesIO(b'{"error": "bad"}'))
    tr = FakeTransport([err])
    sleeps = []
    rec = run_episode(_client(tr, sleeps=sleeps), 5)
    assert rec["status"] == "error" and "HTTP 400" in rec["error"] and len(tr.requests) == 1 and sleeps == []
