"""Bot check pages served with a 2xx status must not count as accounts."""

import pytest
import requests

from sherlock_project.notify import QueryNotify
from sherlock_project.result import QueryStatus
from sherlock_project.sherlock import sherlock


@pytest.mark.parametrize(
    "status_code, page",
    [
        (202, "<script>\n        window.POW_CHALLENGE_DATA={\n challenge_nonce:'1'"),
        (200, "<title>Just a moment...</title><h1>Just a moment...</h1>"),
        (200, "<title>Security Verification</title>"),
        (200, '<script\n defer\n onload="onCaptchaScriptLoaded()"\n></script>'),
    ],
)
@pytest.mark.parametrize(
    "detection",
    [
        {"errorType": "status_code", "request_method": "GET"},
        {"errorType": "message", "errorMsg": "not found"},
    ],
)
def test_bot_check_page_is_reported_as_blocked(
    monkeypatch, status_code, page, detection
):
    def send(self, request, **kwargs):
        response = requests.Response()
        response.status_code = status_code
        response._content = page.encode()
        response.encoding = "utf-8"
        response.request = request
        response.url = request.url
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    site = {
        "url": "https://example.com/{}",
        "urlMain": "https://example.com",
        **detection,
    }

    results = sherlock("user", {"Example": site}, QueryNotify())

    assert results["Example"]["status"].status is QueryStatus.WAF
