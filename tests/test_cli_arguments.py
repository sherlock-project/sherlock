"""Argument combinations that the CLI has to reject or honour."""

import sys

import pytest

from sherlock_project import sherlock as sherlock_module


@pytest.mark.parametrize("flag", ["--output", "-o", "--folderoutput", "-fo"])
@pytest.mark.parametrize("value", ["", "   "])
def test_empty_output_paths_are_rejected(monkeypatch, capsys, tmp_path, flag, value):
    """An empty path is falsy, so the report was written under the default name
    in the current directory instead of the run failing."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sherlock_module, "sherlock", lambda *args, **kwargs: pytest.fail("searched")
    )
    monkeypatch.setattr(sys, "argv", ["sherlock", "--no-color", flag, value, "blue"])

    with pytest.raises(SystemExit) as exit_info:
        sherlock_module.main()

    assert exit_info.value.code == 1
    assert "needs a" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []
