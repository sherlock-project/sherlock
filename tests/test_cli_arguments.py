"""Argument combinations that the CLI has to reject or honour."""

import sys

import pytest

from sherlock_project import sherlock as sherlock_module


def test_filename_prefix_with_output_is_rejected(monkeypatch, capsys, tmp_path):
    """--output names the file, so a prefix had nothing to rename and was
    silently dropped."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sherlock_module, "sherlock", lambda *args, **kwargs: pytest.fail("searched")
    )
    monkeypatch.setattr(
        sys, "argv", ["sherlock", "--no-color", "--output", "out.txt", "--filename-prefix", "pre_", "blue"]
    )

    with pytest.raises(SystemExit) as exit_info:
        sherlock_module.main()

    assert exit_info.value.code == 1
    assert "--filename-prefix cannot be used with --output" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []
