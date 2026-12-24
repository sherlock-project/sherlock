"""Regression tests for session cleanup in sherlock()."""

from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from sherlock_project import sherlock as sherlock_mod
from sherlock_project.notify import QueryNotify
from sherlock_project.result import QueryStatus


def _context(events, name):
    context = MagicMock()
    context.__enter__.side_effect = lambda: events.append(f"{name}.enter") or context
    context.__exit__.side_effect = lambda *exc: events.append(f"{name}.exit") or False
    return context


def _patch_sessions(monkeypatch, fail_init=False):
    events = []
    underlying = _context(events, "underlying")
    futures = _context(events, "futures")
    response = Future()
    response.set_result(
        SimpleNamespace(status_code=200, text="", elapsed=0.01, encoding="utf-8")
    )
    futures.head.return_value = response
    created = {}

    def make_futures(max_workers, session):
        created.update(max_workers=max_workers, session=session)
        if fail_init:
            raise ValueError("init failed")
        return futures

    monkeypatch.setattr(sherlock_mod.requests, "session", lambda: underlying)
    monkeypatch.setattr(sherlock_mod, "SherlockFuturesSession", make_futures)
    return events, underlying, created


def _run(**overrides):
    site = {
        "urlMain": "https://example.com",
        "url": "https://example.com/{}",
        "errorType": "status_code",
        "errorCode": 404,
        "username_claimed": "alice",
    }
    site.update(overrides)
    return sherlock_mod.sherlock("alice", {"Example": site}, QueryNotify())


def test_closes_sessions_after_normal_exit(monkeypatch):
    events, underlying, created = _patch_sessions(monkeypatch)
    results = _run()
    assert results["Example"]["status"].status is QueryStatus.CLAIMED
    assert created["max_workers"] == 1 and created["session"] is underlying
    assert events == [
        "underlying.enter",
        "futures.enter",
        "futures.exit",
        "underlying.exit",
    ]


def test_closes_sessions_after_loop_exception(monkeypatch):
    events, _, _ = _patch_sessions(monkeypatch)
    with pytest.raises(RuntimeError, match="Unsupported request_method"):
        _run(request_method="DELETE")
    assert events == [
        "underlying.enter",
        "futures.enter",
        "futures.exit",
        "underlying.exit",
    ]


def test_closes_underlying_session_if_futures_init_fails(monkeypatch):
    events, _, _ = _patch_sessions(monkeypatch, fail_init=True)
    with pytest.raises(ValueError, match="init failed"):
        _run()
    assert events == ["underlying.enter", "underlying.exit"]
