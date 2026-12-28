import importlib.util
import json
import re
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "devel" / "site_health.py"
spec = importlib.util.spec_from_file_location("site_health", SCRIPT)
health = importlib.util.module_from_spec(spec)
spec.loader.exec_module(health)

INFO = {"urlMain": "https://a.example", "url": "https://a.example/{}", "username_claimed": "blue", "errorType": "status_code"}


def answer(status, http):
    return {"username": "someone", "status": status, "http": http}


def result(verdict):
    return {"verdict": verdict, "claimed": answer("CLAIMED", 200), "randoms": [answer("CLAIMED", 200)]}


def run_days(verdicts, state=None, data=("A",), quarantine=(), open_issues=None, start=1):
    """Feed one verdict per day, giving each opened issue the number 7."""
    state = {} if state is None else state
    open_issues = {} if open_issues is None else open_issues
    log = []
    for day, verdict in enumerate(verdicts, start):
        actions = health.update_state(state, {"A": result(verdict)}, data, quarantine, open_issues, f"day{day}")
        for action, name, _ in actions:
            log.append((day, action))
            if action == "open":
                state[name].update(issue=7, reported=state[name]["kind"])
                open_issues[7] = ""
            if action == "close":
                open_issues.pop(7)
    return state, open_issues, log


@pytest.mark.parametrize("claimed, randoms, error_type, expected", [
    (("CLAIMED", 200), [("AVAILABLE", 404)], "status_code", health.OK),
    (("CLAIMED", 200), [("CLAIMED", 200)] * 3, "status_code", health.FALSE_POSITIVE),
    (("CLAIMED", 200), [("CLAIMED", 200), ("AVAILABLE", 404)], "status_code", health.OK),
    (("AVAILABLE", 404), [("AVAILABLE", 404)], "status_code", health.USERNAME_MISSING),
    (("AVAILABLE", 200), [("AVAILABLE", 200)], "message", health.USERNAME_MISSING),
    (("AVAILABLE", 302), [("AVAILABLE", 302)], "response_url", health.USERNAME_MISSING),
    (("AVAILABLE", 200), [("AVAILABLE", 404)], "message", health.FALSE_NEGATIVE),
    # The site refuses everyone, which says nothing about the username
    (("AVAILABLE", 403), [("AVAILABLE", 403)], "status_code", health.INCONCLUSIVE),
    (("AVAILABLE", 403), [("AVAILABLE", 404)], "status_code", health.INCONCLUSIVE),
    (("CLAIMED", 200), [("CLAIMED", 400)] * 3, "message", health.INCONCLUSIVE),
    (("CLAIMED", 202), [("CLAIMED", 202)] * 3, "status_code", health.INCONCLUSIVE),
    (("UNKNOWN", "?"), [("AVAILABLE", 404)], "status_code", health.INCONCLUSIVE),
    (("WAF", 200), [("WAF", 200)], "status_code", health.INCONCLUSIVE),
])
def test_classify(claimed, randoms, error_type, expected):
    assert health.classify(answer(*claimed), [answer(*r) for r in randoms], error_type) == expected


def test_random_usernames_fit_every_site(sites_info):
    for name, info in sites_info.items():
        pattern = info.get("regexCheck")
        username = health.random_username(pattern)
        assert username and (not pattern or re.search(pattern, username)), name


def test_issue_opens_only_after_consecutive_days():
    fp, ok = health.FALSE_POSITIVE, health.OK
    assert run_days([fp, fp, ok, fp, fp])[2] == []
    assert run_days([fp, fp, fp, fp, fp])[2] == [(3, "open")]


def test_inconclusive_day_neither_counts_nor_resets():
    fp = health.FALSE_POSITIVE
    assert run_days([fp, fp, health.INCONCLUSIVE, fp])[2] == [(4, "open")]


def test_second_run_on_one_day_does_not_count():
    state = {}
    for _ in range(5):
        assert run_days([health.FALSE_POSITIVE], state)[2] == []
    assert state["A"]["bad"] == 1


def test_issue_closes_after_recovery():
    state, _, log = run_days([health.FALSE_POSITIVE] * 3 + [health.OK] * 3)
    assert log == [(3, "open"), (6, "close")]
    assert state == {}


@pytest.mark.parametrize("kind, moved", [
    (health.FALSE_POSITIVE, ["A"]), (health.FALSE_NEGATIVE, ["A"]), (health.USERNAME_MISSING, []),
])
def test_only_false_results_are_quarantined(kind, moved):
    state, open_issues, _ = run_days([kind] * 3)
    assert health.plan_moves(state, {"A": INFO}, {}, open_issues) == (moved, [])


def test_closing_the_issue_dismisses_the_site():
    state, _, _ = run_days([health.FALSE_POSITIVE] * 3)
    _, _, log = run_days([health.FALSE_POSITIVE] * 5, state, start=4)
    assert log == []
    assert health.plan_moves(state, {"A": INFO}, {}, {}) == ([], [])


def test_quarantined_site_is_restored_and_then_closed():
    state, open_issues, _ = run_days([health.FALSE_POSITIVE] * 3)
    state, open_issues, log = run_days([health.OK] * 3, state, (), ("A",), open_issues, start=4)
    assert log == []
    assert health.plan_moves(state, {}, {"A": {}}, open_issues) == ([], ["A"])
    assert run_days([health.OK], state, ("A",), (), open_issues, start=7)[2] == [(7, "close")]


def test_removed_site_closes_its_issue():
    state, open_issues, _ = run_days([health.FALSE_POSITIVE] * 3)
    actions = health.update_state(state, {}, (), (), open_issues, "day4")
    assert [a[:2] for a in actions] == [("close", "A")] and state == {}


def test_new_issues_are_capped():
    names = [f"S{i}" for i in range(20)]
    state = {}
    for day in range(3):
        actions = health.update_state(state, {n: result(health.FALSE_POSITIVE) for n in names}, names, (), {}, day)
    assert len(actions) == health.MAX_NEW_ISSUES


def test_widespread_failure_is_not_trusted():
    def results(bad, count):
        return {str(i): result(bad if i < count else health.OK) for i in range(100)}
    assert health.implausible(results(health.FALSE_POSITIVE, 10)) is None
    assert health.implausible(results(health.FALSE_POSITIVE, 40))
    assert health.implausible(results(health.INCONCLUSIVE, 60))


def test_moving_there_and_back_changes_nothing_else(tmp_path, monkeypatch):
    original = health.DATA.read_text(encoding="utf-8")
    sites = list(json.loads(original))
    names = [sites[1], sites[len(sites) // 2], sites[-1]]
    monkeypatch.setattr(health, "DATA", tmp_path / "data.json")
    monkeypatch.setattr(health, "QUARANTINE", tmp_path / "quarantine.json")
    health.DATA.write_text(original, encoding="utf-8")
    state = {n: {"reported": health.FALSE_POSITIVE, "issue": 7} for n in names}

    health.apply_moves(names, [], state, {}, "2026-01-01")
    text = health.DATA.read_text(encoding="utf-8")
    expected = {k: v for k, v in json.loads(original).items() if k not in names}
    assert json.loads(text) == expected
    assert set(text.splitlines()) <= set(original.splitlines()) | {"  }"}

    quarantine = json.loads(health.QUARANTINE.read_text(encoding="utf-8"))
    assert set(quarantine) == set(names)
    health.apply_moves([], names, state, quarantine, "2026-01-02")
    assert json.loads(health.DATA.read_text(encoding="utf-8")) == json.loads(original)
    assert json.loads(health.QUARANTINE.read_text(encoding="utf-8")) == {}


@pytest.mark.parametrize("kind", [health.FALSE_POSITIVE, health.FALSE_NEGATIVE, health.USERNAME_MISSING])
def test_issue_text_names_the_site_and_can_be_found_again(kind):
    title, body = health.issue_text("A", INFO, {"kind": kind, "bad": 3}, result(kind))
    assert title.endswith(": A")
    assert health.marker("A") in body and health.marker("AB") not in body


# data.json is not in name order, so a restored site has to go back next to the
# site it was moved away from, or the pull request that restores it moves an
# unrelated entry as well.

UNSORTED = json.dumps({
    "$schema": "https://example.com/schema.json",
    "Bravo": {"errorType": "status_code", "url": "https://b.example/{}", "urlMain": "https://b.example", "username_claimed": "blue"},
    "Alpha": {"errorType": "status_code", "url": "https://a.example/{}", "urlMain": "https://a.example", "username_claimed": "blue"},
    "Charlie": {"errorType": "message", "errorMsg": "no user", "url": "https://c.example/{}", "urlMain": "https://c.example", "username_claimed": "blue"},
}, indent=2) + "\n"


def unsorted_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(health, "DATA", tmp_path / "data.json")
    monkeypatch.setattr(health, "QUARANTINE", tmp_path / "quarantine.json")
    health.DATA.write_text(UNSORTED, encoding="utf-8")
    health.QUARANTINE.write_text("{}\n", encoding="utf-8")


def test_a_restored_site_goes_back_where_it_was(tmp_path, monkeypatch):
    unsorted_manifest(tmp_path, monkeypatch)
    state = {"Alpha": {"reported": health.FALSE_POSITIVE, "issue": 7}}
    quarantine = {}

    health.apply_moves(["Alpha"], [], state, quarantine, "2026-01-01")
    assert "Alpha" not in json.loads(health.DATA.read_text(encoding="utf-8"))
    neighbour = quarantine["Alpha"].get("after")

    health.apply_moves([], ["Alpha"], state, quarantine, "2026-01-02")
    assert health.DATA.read_text(encoding="utf-8") == UNSORTED
    assert neighbour == "Bravo"


def test_a_restore_without_a_recorded_neighbour_still_lands(tmp_path, monkeypatch):
    unsorted_manifest(tmp_path, monkeypatch)
    entry = json.loads(UNSORTED)["Alpha"]

    text = health.insert_entry(health.remove_entry(UNSORTED, "Alpha"), "Alpha", entry, after="Gone")

    assert json.loads(text)["Alpha"] == entry
    assert list(json.loads(text)) == ["$schema", "Alpha", "Bravo", "Charlie"]
