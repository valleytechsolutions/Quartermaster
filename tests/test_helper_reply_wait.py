"""Reply polling services pending signals without renewing request deadlines."""

import json
from types import SimpleNamespace

import pytest

from quartermaster.radio import helper_client


def client_with_wait(monkeypatch, wait):
    client = helper_client.Client()
    client.sock = SimpleNamespace(send=lambda data: len(data))
    monkeypatch.setattr(helper_client.queue, "Queue", lambda **kwargs: SimpleNamespace(get=wait))
    return client


def test_reply_polling_keeps_the_original_total_timeout_and_clears_request(monkeypatch):
    now, waits = [100.], []
    monkeypatch.setattr(helper_client.time, "monotonic", lambda: now[0])

    def wait(timeout):
        waits.append(timeout)
        now[0] += timeout
        raise helper_client.queue.Empty

    client = client_with_wait(monkeypatch, wait)
    with pytest.raises(helper_client.HelperError, match="did not answer"):
        client.request("scan", timeout=.25)
    assert waits == pytest.approx([.1, .1, .05])
    assert now[0] == pytest.approx(100.25)
    assert client._waiting == {}


def test_a_reply_after_several_poll_intervals_is_returned_without_resending(monkeypatch):
    now, sent, waits = [100.], [], []
    monkeypatch.setattr(helper_client.time, "monotonic", lambda: now[0])
    reply = {"ok": True, "text": "completed scan"}

    def wait(timeout):
        waits.append(timeout)
        if len(waits) == 3:
            return reply
        now[0] += timeout
        raise helper_client.queue.Empty

    client = client_with_wait(monkeypatch, wait)
    client.sock.send = lambda data: sent.append(json.loads(data))
    assert client.request("scan", timeout=.5) is reply
    assert len(sent) == 1 and sent[0]["cmd"] == "scan"
    assert waits == [.1, .1, .1]
    assert client._waiting == {}


@pytest.mark.parametrize("exception", [SystemExit(), KeyboardInterrupt()])
def test_signal_exception_removes_the_inflight_request(monkeypatch, exception):
    def wait(timeout):
        raise exception

    client = client_with_wait(monkeypatch, wait)
    with pytest.raises(type(exception)):
        client.request("scan")
    assert client._waiting == {}


@pytest.mark.parametrize("timeout", [0, None])
def test_ready_reply_keeps_zero_and_unbounded_wait_semantics(monkeypatch, timeout):
    waits = []
    client = client_with_wait(monkeypatch, lambda timeout: waits.append(timeout) or {"ok": True})
    assert client.request("scan", timeout=timeout) == {"ok": True}
    assert waits == [0 if timeout == 0 else helper_client.REPLY_POLL_SECONDS]
    assert client._waiting == {}


def test_polling_does_not_hide_a_disconnected_helper(monkeypatch):
    client = client_with_wait(monkeypatch, lambda timeout: None)
    with pytest.raises(helper_client.HelperError, match="went away"):
        client.request("scan")
    assert client._waiting == {}


@pytest.mark.parametrize("timeout", [float("nan"), float("inf"), -float("inf"), -1])
def test_invalid_timeouts_are_rejected_before_sending_or_registering_request(monkeypatch, timeout):
    def forbidden(*args, **kwargs):
        pytest.fail("invalid timeout must not allocate or send a request")

    client = helper_client.Client()
    client.sock = SimpleNamespace(send=forbidden)
    monkeypatch.setattr(helper_client.queue, "Queue", forbidden)
    with pytest.raises(ValueError, match="finite and non-negative"):
        client.request("scan", timeout=timeout)
    assert client._waiting == {} and client._next_id == 0
