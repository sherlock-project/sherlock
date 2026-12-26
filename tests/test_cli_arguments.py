"""Argument combinations that the CLI has to reject or honour."""

import sys

import pytest

from sherlock_project import sherlock as sherlock_module


def test_filename_prefix_without_an_output_option_is_rejected(monkeypatch, capsys, tmp_path):
    """The prefix only names result files: on its own it used to be accepted
    and no report was written."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sherlock_module, "sherlock", lambda *args, **kwargs: pytest.fail("searched")
    )
    monkeypatch.setattr(sys, "argv", ["sherlock", "--no-color", "--filename-prefix", "pre_", "blue"])

    with pytest.raises(SystemExit) as exit_info:
        sherlock_module.main()

    assert exit_info.value.code == 1
    assert "needs an output option" in capsys.readouterr().out
