"""Argument combinations that the CLI has to reject or honour."""

import sys

import pytest

from sherlock_project import sherlock as sherlock_module




def test_argument_errors_are_reported_before_the_update_check(monkeypatch, capsys, tmp_path):
    """A wrong argument combination used to make a network request first, and
    print its failure, before saying what was wrong."""
    calls = []

    def fake_get(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("no network")

    monkeypatch.setattr(sherlock_module.requests, "get", fake_get)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sys, "argv", ["sherlock", "--no-color", "--output", "a", "--folderoutput", "b", "blue"]
    )

    with pytest.raises(SystemExit) as exit_info:
        sherlock_module.main()

    assert exit_info.value.code == 1
    assert "You can only use one of the output methods." in capsys.readouterr().out
    assert calls == []
