"""Argument combinations that the CLI has to reject or honour."""

import sys

import pytest

from sherlock_project import sherlock as sherlock_module


@pytest.mark.parametrize("username", ["", "   "])
def test_blank_username_is_rejected(monkeypatch, capsys, tmp_path, username):
    """An empty or blank argument is not a username: the run used to search
    every site for it and finish with "0 results"."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sherlock_module, "sherlock", lambda *args, **kwargs: pytest.fail("searched")
    )
    monkeypatch.setattr(sys, "argv", ["sherlock", "--no-color", username])

    with pytest.raises(SystemExit) as exit_info:
        sherlock_module.main()

    assert exit_info.value.code == 2
    assert "usernames must not be empty" in capsys.readouterr().err
