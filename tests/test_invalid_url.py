"""Tests for handling usernames that produce unparseable hostnames."""

from concurrent.futures import Future

from urllib3.exceptions import LocationParseError

from sherlock_project.sherlock import get_response


def _make_future_with_exception(exc):
    """Create a Future that raises the given exception."""
    future = Future()
    future.set_exception(exc)
    return future


def test_get_response_handles_location_parse_error():
    """Regression test for issue #2970.

    A username ending in a period (e.g. 'alice.') produces a hostname like
    'alice..example.com'. urllib3 raises LocationParseError for it, which is
    not a RequestException, so it previously crashed the whole run.
    """
    future = _make_future_with_exception(
        LocationParseError("alice..example.com")
    )
    response, error_context, exception_text = get_response(
        request_future=future,
        error_type=["status_code"],
        social_network="TestSite",
    )
    assert response is None
    assert error_context == "Invalid URL"
    assert "alice..example.com" in exception_text
