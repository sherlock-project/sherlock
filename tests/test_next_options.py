import json
import os

import pytest

from sherlock_project import sherlock as sherlock_module
from sherlock_project.reports import ReportError
from sherlock_project.sherlock import report_path


def test_filename_prefix_applies_with_and_without_folder():
    assert report_path("blue", "txt", prefix="run1_") == "run1_blue.txt"
    assert report_path("blue", "csv", folderoutput="out", prefix="run1_") == os.path.join("out", "run1_blue.csv")


def test_filename_prefix_cannot_escape_the_output_folder():
    """A prefix with a separator in it used to be reduced to its last
    component, which put the report in a directory the caller did not name.
    It is refused now."""
    with pytest.raises(ReportError):
        report_path("blue", "txt", folderoutput="out", prefix="../x_")


def run_main(monkeypatch, tmp_path, *argv):
    class Response:
        text = json.dumps({"tag_name": f"v{sherlock_module.__version__}"})

    seen = {}

    def fake_sherlock(username, site_data, *args, **kwargs):
        seen["sites"] = list(site_data)
        return {}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sherlock_module.requests, "get", lambda *a, **k: Response())
    monkeypatch.setattr(sherlock_module, "sherlock", fake_sherlock)
    monkeypatch.setattr(sherlock_module.signal, "signal", lambda *a: None)
    monkeypatch.setattr("sys.argv", ["sherlock", "--local", *argv])
    sherlock_module.main()
    return seen["sites"]


def test_short_f_still_means_folderoutput(monkeypatch, tmp_path):
    run_main(monkeypatch, tmp_path, "--site", "GitHub", "--txt", "-f", "out", "blue")
    assert (tmp_path / "out" / "blue.txt").is_file()
