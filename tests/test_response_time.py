import time

import requests
from requests.adapters import BaseAdapter

from sherlock_project.sherlock import SherlockFuturesSession

DELAY = 0.1


class SlowAdapter(BaseAdapter):
    """Answers every request after DELAY seconds, without touching the network."""

    def send(self, request, **kwargs):
        time.sleep(DELAY)
        response = requests.Response()
        response.status_code = 200
        if request.url.endswith("/redirect"):
            response.status_code = 302
            response.headers["Location"] = "mock://site/final"
        response.url = request.url
        response.request = request
        response._content = b""
        return response

    def close(self):
        pass


def test_response_time_excludes_queue_wait() -> None:
    # One worker, five requests: the later requests wait in the pool queue
    # before they are sent. That wait must not count as response time.
    session = SherlockFuturesSession(max_workers=1)
    session.mount("mock://", SlowAdapter())
    start = time.monotonic()
    futures = [session.get(f"mock://site/{i}") for i in range(5)]
    elapsed = [future.result().elapsed for future in futures]
    wall_time = time.monotonic() - start
    session.close()

    # The requests run one after another, so their own times cannot add up to
    # more than the wall time. Counting the queue wait would exceed it. This
    # holds however slow the machine is.
    assert all(t >= 0.9 * DELAY for t in elapsed), elapsed
    assert sum(elapsed) <= 1.1 * wall_time, (elapsed, wall_time)


def test_response_time_includes_redirect_hops() -> None:
    session = SherlockFuturesSession(max_workers=1)
    session.mount("mock://", SlowAdapter())
    start = time.monotonic()
    response = session.get("mock://site/redirect").result()
    wall_time = time.monotonic() - start
    session.close()

    assert response.url == "mock://site/final"
    assert 1.8 * DELAY <= response.elapsed <= 1.1 * wall_time, (response.elapsed, wall_time)


def test_request_does_not_mutate_caller_hooks() -> None:
    calls = []

    def user_hook(resp, *args, **kwargs):
        calls.append(resp.elapsed)

    hooks = {"response": [user_hook]}
    session = SherlockFuturesSession(max_workers=1)
    session.mount("mock://", SlowAdapter())
    first = session.get("mock://site/1", hooks=hooks).result()
    second = session.get("mock://site/2", hooks=hooks).result()
    session.close()

    assert hooks["response"] == [user_hook]
    assert len(calls) == 2
    assert isinstance(first.elapsed, float)
    assert isinstance(second.elapsed, float)
