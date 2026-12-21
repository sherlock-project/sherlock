import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "devel" / "site-list.py"


@pytest.fixture
def tool():
    spec = importlib.util.spec_from_file_location("site_list_tool", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def site(url="https://example.com", **extra):
    return {"urlMain": url, "url": f"{url}/{{}}", **extra}


@pytest.fixture
def data_file(tmp_path):
    path = tmp_path / "data.json"
    path.write_text(json.dumps({
        "beta": site(), "Zed": site(isNSFW=True), "alpha": site(), "9GAG": site(), "$schema": "s", "Alpine": site(),
    }), encoding="utf-8")
    return path


def run(tool, data_file, *extra):
    return tool.main(["--data-file", str(data_file), "--output-dir", str(data_file.parent / "out"), *extra])


def test_order_and_list(tool, data_file):
    assert run(tool, data_file) == 0
    assert list(json.loads(data_file.read_text())) == ["$schema", "9GAG", "alpha", "Alpine", "beta", "Zed"]
    listing = (data_file.parent / "out" / "sites.mdx").read_text()
    assert "supports **5** sites" in listing
    assert "1. [Zed](https://example.com) **(NSFW)**\n" in listing
    assert listing.index("[9GAG]") < listing.index("[alpha]") < listing.index("[Zed]")


def test_running_twice_changes_nothing(tool, data_file):
    run(tool, data_file)
    first = data_file.read_bytes()
    assert run(tool, data_file) == 0
    assert data_file.read_bytes() == first
    assert sorted(p.name for p in data_file.parent.iterdir()) == ["data.json", "out"]


def test_check_writes_nothing(tool, data_file, capsys):
    before = data_file.read_bytes()
    assert run(tool, data_file, "--check") == 1
    assert "not sorted" in capsys.readouterr().err
    assert data_file.read_bytes() == before
    assert not (data_file.parent / "out").exists()
    run(tool, data_file)
    assert run(tool, data_file, "--check") == 0


@pytest.mark.parametrize("entry", [None, {"url": "x"}, {"urlMain": " "}])
def test_malformed_entry_is_named_and_nothing_written(tool, data_file, capsys, entry):
    data = json.loads(data_file.read_text())
    data["Broken"] = entry
    data_file.write_text(json.dumps(data))
    before = data_file.read_bytes()
    assert run(tool, data_file) == 1
    assert "Broken" in capsys.readouterr().err
    assert data_file.read_bytes() == before


def test_failed_write_keeps_the_old_file(tool, data_file, monkeypatch):
    before = data_file.read_bytes()

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(tool.os, "replace", fail)
    with pytest.raises(OSError):
        tool.write_atomically(data_file, "new")
    assert data_file.read_bytes() == before
    assert [p.name for p in data_file.parent.iterdir()] == ["data.json"]
