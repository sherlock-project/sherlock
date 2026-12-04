"""A local stand-in for target sites, used by the offline engine tests.

Path layout: /<behaviour>/<username>. Usernames starting with "nobody" do
not exist; every other username does.
"""

import json
from collections import Counter
from http.server import BaseHTTPRequestHandler
from typing import ClassVar


class FakeSites(BaseHTTPRequestHandler):
    hits: ClassVar[Counter] = Counter()

    def log_message(self, *args):  # keep pytest output clean
        pass

    def _send(self, code, body="", headers=None):
        payload = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _route(self):
        FakeSites.hits[self.path] += 1
        kind, _, user = self.path.strip("/").partition("/")
        exists = not user.startswith("nobody")
        if kind == "status":
            self._send(200 if exists else 404, "profile")
        elif kind == "message":
            self._send(200, "<h1>Welcome</h1>" if exists else "<p>User not found</p>")
        elif kind == "ratelimit":
            self._send(429, "<p>Slow down</p>")
        elif kind == "down":
            self._send(503, "<p>Maintenance</p>")
        elif kind == "waf":
            self._send(403, "<p>Just a moment...</p>", {"cf-mitigated": "challenge"})
        elif kind == "redirect":
            if exists:
                self._send(200, "profile")
            else:
                self._send(302, "", {"Location": "/home"})
        elif kind == "flaky":
            # Fails once per path, then answers normally.
            if FakeSites.hits[self.path] == 1:
                self._send(503, "<p>Try again</p>")
            else:
                self._send(200, "profile")
        elif kind == "api":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            self._send(200, '{"taken": true}' if body.get("name") == user else '{"taken": false}')
        else:
            self._send(200, "home")

    do_GET = do_HEAD = do_POST = _route
