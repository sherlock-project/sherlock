"""Argument combinations that the CLI has to reject or honour."""

import sys

import pytest

from sherlock_project import sherlock as sherlock_module




def test_local_and_json_together_are_rejected(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sherlock_module, "sherlock", lambda *args, **kwargs: pytest.fail("searched")
    )
    monkeypatch.setattr(sys, "argv", ["sherlock", "--no-color", "--local", "--json", "m.json", "blue"])

    with pytest.raises(SystemExit) as exit_info:
        sherlock_module.main()

    assert exit_info.value.code == 1
    assert "one of --local and --json" in capsys.readouterr().out
