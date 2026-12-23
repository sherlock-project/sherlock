"""Tests for handling usernames with special/unicode characters."""

import io
import sys
from concurrent.futures import Future
from types import SimpleNamespace

import pytest
from requests.exceptions import ConnectionError, ConnectTimeout, ReadTimeout

from sherlock_project import sherlock as sherlock_module
from sherlock_project.sherlock import get_response


def _make_future_with_exception(exc):
    """Create a Future that raises the given exception."""
    future = Future()
    future.set_exception(exc)
    return future


@pytest.mark.parametrize(("error", "expected"), [
    (ConnectTimeout, "Timeout Error"),
    (ReadTimeout, "Timeout Error"),
    (ConnectionError, "Error Connecting"),
])
def test_get_response_classifies_request_errors(error, expected):
    future = _make_future_with_exception(error("request failed"))
    assert get_response(future, ["status_code"], "TestSite") == (None, expected, "request failed")


def test_get_response_handles_unicode_decode_error():
    """Regression test for issue #2730.

    Usernames with special characters (e.g. 'Émile') can trigger a
    UnicodeDecodeError inside the requests library during redirect
    handling. This must not crash the program.
    """
    future = _make_future_with_exception(
        UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "invalid continuation byte")
    )
    response, error_context, exception_text = get_response(
        request_future=future,
        error_type=["status_code"],
        social_network="TestSite",
    )
    assert response is None
    assert error_context == "Encoding Error"
    assert "utf-8" in exception_text


def test_get_response_handles_unicode_encode_error():
    """UnicodeEncodeError should also be caught (subclass of UnicodeError)."""
    future = _make_future_with_exception(
        UnicodeEncodeError("ascii", "É", 0, 1, "ordinal not in range(128)")
    )
    response, error_context, exception_text = get_response(
        request_future=future,
        error_type=["status_code"],
        social_network="TestSite",
    )
    assert response is None
    assert error_context == "Encoding Error"
    assert "ascii" in exception_text


def test_main_does_not_crash_when_stdout_cannot_encode_username(monkeypatch):
    """Redirected output on Windows is cp1252, which has no Cyrillic."""
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    monkeypatch.setattr(sys, "argv", ["sherlock", "--local", "--no-color", "\u0438\u0432\u0430\u043d"])
    monkeypatch.setattr(
        sherlock_module.requests, "get",
        lambda *args, **kwargs: SimpleNamespace(text="{}"),
    )

    def fake_sherlock(username, site_data, query_notify, **kwargs):
        query_notify.start(username)
        return {}

    monkeypatch.setattr(sherlock_module, "sherlock", fake_sherlock)

    sherlock_module.main()

    sys.stdout.flush()
    assert b"\\u0438\\u0432\\u0430\\u043d" in raw.getvalue()
