"""Argument combinations that the CLI has to reject or honour."""

import sys

import pytest

from sherlock_project import sherlock as sherlock_module


@pytest.mark.parametrize("prefix", ["sub/dir/x", "sub\\\\dir\\\\x", "/abs/x"])
def test_filename_prefix_with_a_path_separator_is_rejected(monkeypatch, capsys, tmp_path, prefix):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        sherlock_module, "sherlock", lambda *args, **kwargs: pytest.fail("searched")
    )
    monkeypatch.setattr(
        sys, "argv", ["sherlock", "--no-color", "--csv", "--filename-prefix", prefix, "blue"]
    )

    with pytest.raises(SystemExit) as exit_info:
        sherlock_module.main()

    assert exit_info.value.code == 1
    assert "--filename-prefix must not contain a path separator" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []
