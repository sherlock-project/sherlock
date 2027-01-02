import sys

import pytest

from sherlock_project import sherlock


@pytest.mark.parametrize(
    "proxy, expected",
    [
        ("socks5://127.0.0.1:1080", "socks5://127.0.0.1:1080"),
        ("http://proxy.example:8080", "http://proxy.example:8080"),
        ("socks5://user:secret@127.0.0.1:1080", "socks5://***@127.0.0.1:1080"),
        ("http://token@proxy.example:8080/", "http://***@proxy.example:8080/"),
        ("user:secret@proxy.example:8080", "***@proxy.example:8080"),
        ("proxy.example:8080", "proxy.example:8080"),
        ("socks5://user:p@ss@127.0.0.1:1080", "socks5://***@127.0.0.1:1080"),
        ("http://user:secret@@proxy.example:8080", "http://***@proxy.example:8080"),
        (
            "http://proxy.example:8080/path?user=a@b",
            "http://proxy.example:8080/path?user=a@b",
        ),
        (
            "http://user:secret@proxy.example:8080/path?user=a@b",
            "http://***@proxy.example:8080/path?user=a@b",
        ),
        (
            "http://user:secret@proxy.example:8080#a@b",
            "http://***@proxy.example:8080#a@b",
        ),
    ],
)
def test_redact_proxy_credentials(proxy, expected):
    assert sherlock.redact_proxy_credentials(proxy) == expected
    assert "secret" not in sherlock.redact_proxy_credentials(proxy)
    assert "ss@" not in sherlock.redact_proxy_credentials(proxy)


def test_main_does_not_print_proxy_credentials(monkeypatch, capsys, tmp_path):

    def fake_get(*args, **kwargs):
        raise OSError("offline")

    monkeypatch.setattr(sherlock.requests, "get", fake_get)
    monkeypatch.setattr(sherlock, "sherlock", lambda *a, **k: {})
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "sherlock",
            "--local",
            "--proxy",
            "socks5://alice:hunter2@127.0.0.1:1080",
            "someuser",
        ],
    )
    sherlock.main()
    out = capsys.readouterr().out
    assert "Using the proxy: socks5://***@127.0.0.1:1080" in out
    assert "hunter2" not in out
    assert "alice" not in out
