"""Tests for the WAF fingerprint layer.

Two kinds of test here. The first kind checks the matcher itself: what a rule
is allowed to declare, and what counts as a match. The second kind checks the
fingerprint file that ships with Sherlock: that every rule is valid, that every
rule still matches a page built from its own criteria (so a fingerprint that
stops working fails here instead of turning into false results), and that a
clean page matches nothing.
"""

import json
from pathlib import Path

import pytest

from sherlock_project import waf
from sherlock_project.waf import (
    FINGERPRINTS,
    FINGERPRINTS_PATH,
    FingerprintError,
    WafMatcher,
    WafRule,
    load_fingerprints,
    rule_from_dict,
)


class FakeResponse:
    """The parts of a requests response the matcher looks at."""

    def __init__(self, text="", status_code=200, headers=None):
        self.text = text
        self.status_code = status_code
        self.headers = headers or {}


def read_fingerprint_file():
    with open(FINGERPRINTS_PATH, encoding="utf-8") as handle:
        return json.load(handle)


def page_for(rule: WafRule) -> FakeResponse:
    """Build the response a rule describes, from the rule itself."""
    body = ""
    if rule.body_contains:
        body = "<html><body>" + rule.body_contains[0] + "</body></html>"
    status = rule.statuses[0] if rule.statuses else 200
    headers = {name: value for name, value in rule.headers}
    return FakeResponse(text=body, status_code=status, headers=headers)


# ---------------------------------------------------------------------------
# Rule parsing
# ---------------------------------------------------------------------------


def test_rule_requires_an_id():
    with pytest.raises(FingerprintError, match="non-empty string id"):
        rule_from_dict({"body_contains": ["x"]})


def test_rule_id_must_be_a_string():
    with pytest.raises(FingerprintError, match="non-empty string id"):
        rule_from_dict({"id": 7, "body_contains": ["x"]})


def test_rule_needs_at_least_one_criterion():
    with pytest.raises(FingerprintError, match="needs at least one of"):
        rule_from_dict({"id": "empty"})


def test_rule_rejects_a_non_string_marker():
    with pytest.raises(FingerprintError, match="non-empty strings"):
        rule_from_dict({"id": "bad", "body_contains": [7]})


def test_rule_rejects_an_empty_marker():
    with pytest.raises(FingerprintError, match="non-empty strings"):
        rule_from_dict({"id": "bad", "body_contains": [""]})


def test_rule_rejects_a_non_object_header_block():
    with pytest.raises(FingerprintError, match="headers must be an object"):
        rule_from_dict({"id": "bad", "headers": ["cf-mitigated"]})


def test_rule_rejects_a_non_string_header_value():
    with pytest.raises(FingerprintError, match="must have a string value"):
        rule_from_dict({"id": "bad", "headers": {"cf-mitigated": 1}})


def test_rule_rejects_a_non_integer_status():
    with pytest.raises(FingerprintError, match="statuses must be integers"):
        rule_from_dict({"id": "bad", "statuses": ["202"]})


def test_rule_rejects_a_boolean_status():
    with pytest.raises(FingerprintError, match="statuses must be integers"):
        rule_from_dict({"id": "bad", "statuses": [True]})


def test_rule_accepts_a_single_marker_string():
    rule = rule_from_dict({"id": "one", "body_contains": "marker"})

    assert rule.body_contains == ("marker",)


def test_rule_accepts_a_single_status():
    rule = rule_from_dict({"id": "one", "statuses": 202})

    assert rule.statuses == (202,)


def test_rule_keeps_its_note():
    rule = rule_from_dict({"id": "one", "note": "Cloudflare, 2024", "body_contains": "x"})

    assert rule.note == "Cloudflare, 2024"


def test_rule_rejects_a_non_string_note():
    with pytest.raises(FingerprintError, match="note must be a string"):
        rule_from_dict({"id": "one", "note": 3, "body_contains": "x"})


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


def test_body_marker_matches_as_a_substring():
    rule = WafRule(id="r", body_contains=("jsc_token",))

    assert rule.matches(FakeResponse(text='<input name="jsc_token">'))


def test_body_marker_does_not_match_another_page():
    rule = WafRule(id="r", body_contains=("jsc_token",))

    assert not rule.matches(FakeResponse(text="<html>blue's profile</html>"))


def test_body_marker_does_not_match_an_empty_body():
    rule = WafRule(id="r", body_contains=("jsc_token",))

    assert not rule.matches(FakeResponse(text=""))


def test_any_marker_is_enough():
    rule = WafRule(id="r", body_contains=("one", "two"))

    assert rule.matches(FakeResponse(text="two"))


def test_header_rule_matches_without_regard_to_case():
    rule = WafRule(id="r", headers=(("cf-mitigated", "challenge"),))

    assert rule.matches(FakeResponse(headers={"CF-Mitigated": "Challenge"}))


def test_header_rule_needs_the_value():
    rule = WafRule(id="r", headers=(("cf-mitigated", "challenge"),))

    assert not rule.matches(FakeResponse(headers={"cf-mitigated": "pass"}))


def test_header_rule_needs_the_header():
    rule = WafRule(id="r", headers=(("cf-mitigated", "challenge"),))

    assert not rule.matches(FakeResponse(headers={}))


def test_every_header_must_match():
    rule = WafRule(id="r", headers=(("a", "1"), ("b", "2")))

    assert not rule.matches(FakeResponse(headers={"a": "1"}))


def test_status_rule_needs_the_status():
    rule = WafRule(id="r", body_contains=("challenge",), statuses=(202,))

    assert rule.matches(FakeResponse(text="challenge", status_code=202))
    assert not rule.matches(FakeResponse(text="challenge", status_code=200))


def test_all_declared_criteria_must_match():
    rule = WafRule(id="r", body_contains=("challenge",), headers=(("cf-mitigated", "challenge"),))

    assert not rule.matches(FakeResponse(text="challenge", headers={}))
    assert rule.matches(FakeResponse(text="challenge", headers={"cf-mitigated": "challenge"}))


def test_a_rule_without_criteria_never_matches():
    assert not WafRule(id="r").matches(FakeResponse(text="anything"))


def test_rule_limited_to_a_site_only_speaks_for_that_site():
    rule = WafRule(id="r", body_contains=("marker",), sites=("Reddit",))

    assert rule.matches(FakeResponse(text="marker"), "Reddit")
    assert rule.matches(FakeResponse(text="marker"), "reddit")
    assert not rule.matches(FakeResponse(text="marker"), "GitHub")
    assert not rule.matches(FakeResponse(text="marker"), None)


def test_rule_without_sites_speaks_for_every_site():
    rule = WafRule(id="r", body_contains=("marker",))

    assert rule.matches(FakeResponse(text="marker"), "anything")
    assert rule.matches(FakeResponse(text="marker"), None)


def test_rule_round_trips_through_its_dict_form():
    rule = rule_from_dict(
        {
            "id": "r",
            "note": "note",
            "body_contains": ["a"],
            "headers": {"cf-mitigated": "challenge"},
            "statuses": [202],
            "sites": ["Reddit"],
        }
    )

    assert rule_from_dict(rule.to_dict()) == rule


def test_rule_dict_omits_empty_criteria():
    assert rule_from_dict({"id": "r", "body_contains": "a"}).to_dict() == {
        "id": "r",
        "note": "",
        "body_contains": ["a"],
    }


# ---------------------------------------------------------------------------
# Matcher
# ---------------------------------------------------------------------------


def test_matcher_returns_the_first_matching_rule():
    first = WafRule(id="first", body_contains=("marker",))
    second = WafRule(id="second", body_contains=("marker",))
    matcher = WafMatcher(rules=(first, second))

    assert matcher.match(FakeResponse(text="marker")).id == "first"


def test_matcher_returns_none_for_a_clean_page():
    matcher = WafMatcher(rules=(WafRule(id="r", body_contains=("marker",)),))

    assert matcher.match(FakeResponse(text="profile")) is None


def test_matcher_can_be_iterated_and_looked_up():
    matcher = WafMatcher(rules=(WafRule(id="a", body_contains=("x",)), WafRule(id="b", headers=(("h", "v"),))))

    assert len(matcher) == 2
    assert [rule.id for rule in matcher] == ["a", "b"]
    assert matcher.rule("b").id == "b"
    assert matcher.rule_ids() == ("a", "b")


def test_matcher_rule_lookup_of_an_unknown_id():
    with pytest.raises(KeyError):
        WafMatcher(rules=(WafRule(id="a", body_contains=("x",)),)).rule("nope")


def test_matcher_rejects_a_payload_without_rules():
    with pytest.raises(FingerprintError, match="at least one rule"):
        WafMatcher.from_dict({})


def test_matcher_rejects_a_payload_that_is_not_an_object():
    with pytest.raises(FingerprintError, match="must be a JSON object"):
        WafMatcher.from_dict([])


def test_matcher_rejects_duplicate_rule_ids():
    with pytest.raises(FingerprintError, match="duplicate rule id"):
        WafMatcher.from_dict(
            {"rules": [{"id": "a", "body_contains": "x"}, {"id": "a", "body_contains": "y"}]}
        )


def test_matcher_reports_a_missing_file(tmp_path):
    with pytest.raises(FingerprintError, match="does not exist"):
        WafMatcher.from_file(str(tmp_path / "nope.json"))


def test_matcher_reports_invalid_json(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(FingerprintError, match="not valid JSON"):
        WafMatcher.from_file(str(path))


def test_match_text_skips_rules_that_need_headers_or_status():
    matcher = WafMatcher(
        rules=(
            WafRule(id="header", headers=(("h", "v"),)),
            WafRule(id="body", body_contains=("marker",)),
        )
    )

    assert matcher.match_text("marker").id == "body"


# ---------------------------------------------------------------------------
# The fingerprint file that ships with Sherlock
# ---------------------------------------------------------------------------


def test_fingerprint_file_parses():
    payload = read_fingerprint_file()

    assert payload["version"] == 1
    assert isinstance(payload["rules"], list)


def test_every_shipped_rule_is_valid():
    matcher = load_fingerprints()

    assert len(matcher) >= 14


def test_every_shipped_rule_has_a_note_naming_where_it_came_from():
    for rule in load_fingerprints():
        assert rule.note.strip(), rule.id
        assert any(char.isdigit() for char in rule.note), rule.id


def test_every_shipped_rule_matches_a_page_built_from_it():
    """A fingerprint that stops matching turns into false results, so each one
    has to be exercised."""
    for rule in load_fingerprints():
        assert rule.matches(page_for(rule)), rule.id


def test_every_shipped_rule_is_reachable_through_the_matcher():
    matcher = load_fingerprints()

    for rule in matcher:
        assert matcher.match(page_for(rule)).id == rule.id


def test_a_clean_profile_page_matches_nothing():
    page = FakeResponse(
        text="<html><head><title>blue (@blue) - Example</title></head>"
        "<body><h1>blue</h1><p>Joined March 2019</p></body></html>",
        status_code=200,
        headers={"content-type": "text/html; charset=utf-8"},
    )

    assert FINGERPRINTS.match(page, "Example") is None


def test_the_shipped_fingerprints_still_catch_the_known_challenge_pages():
    matcher = load_fingerprints()

    reddit = FakeResponse(text='<script>var t = document.querySelector(\'[name="jsc_token"]\');</script>')
    cloudflare = FakeResponse(text="<h1>Just a moment...</h1>", status_code=403)
    yandex = FakeResponse(text='<body onload="onCaptchaScriptLoaded()">')

    assert matcher.match(reddit, "Reddit").id == "reddit-js-challenge"
    assert matcher.match(cloudflare, "Realmeye").id == "cloudflare-just-a-moment"
    assert matcher.match(yandex, "igromania").id == "yandex-smartcaptcha"


def test_the_cloudflare_header_rule_matches_its_header():
    matcher = load_fingerprints()

    rule = matcher.match(FakeResponse(headers={"cf-mitigated": "challenge"}), "Any")

    assert rule is not None
    assert rule.id == "cloudflare-mitigated-header"


def test_the_proof_of_work_rule_needs_its_status():
    matcher = load_fingerprints()
    body = "window.POW_CHALLENGE_DATA={}"

    assert matcher.match(FakeResponse(text=body, status_code=202), "Airliners").id == "proof-of-work-challenge"
    assert matcher.match(FakeResponse(text=body, status_code=200), "Airliners") is None


# ---------------------------------------------------------------------------
# Engine integration
# ---------------------------------------------------------------------------


def test_a_challenge_page_is_reported_as_waf(monkeypatch):
    """A challenge page must not turn into a claimed or a free username."""
    import datetime

    from sherlock_project import sherlock as sherlock_mod
    from sherlock_project.notify import QueryNotify
    from sherlock_project.result import QueryStatus

    class Response:
        text = '<html><body><h1>Just a moment...</h1></body></html>'
        status_code = 200
        encoding = "utf-8"
        elapsed = datetime.timedelta(seconds=0.1)

    class Future:
        def result(self):
            return Response()

    monkeypatch.setattr(
        sherlock_mod.SherlockFuturesSession, "get", lambda self, *a, **k: Future()
    )
    monkeypatch.setattr(
        sherlock_mod.SherlockFuturesSession, "head", lambda self, *a, **k: Future()
    )
    results = sherlock_mod.sherlock(
        "blue",
        {"Example": {"url": "https://example.com/{}", "urlMain": "https://example.com",
                     "errorType": "status_code", "username_claimed": "blue"}},
        QueryNotify(),
        timeout=1,
    )

    assert results["Example"]["status"].status is QueryStatus.WAF


def test_a_clean_page_is_not_reported_as_waf(monkeypatch):
    import datetime

    from sherlock_project import sherlock as sherlock_mod
    from sherlock_project.notify import QueryNotify
    from sherlock_project.result import QueryStatus

    class Response:
        text = "<html><body><h1>blue</h1></body></html>"
        status_code = 200
        encoding = "utf-8"
        elapsed = datetime.timedelta(seconds=0.1)

    class Future:
        def result(self):
            return Response()

    monkeypatch.setattr(
        sherlock_mod.SherlockFuturesSession, "get", lambda self, *a, **k: Future()
    )
    monkeypatch.setattr(
        sherlock_mod.SherlockFuturesSession, "head", lambda self, *a, **k: Future()
    )
    results = sherlock_mod.sherlock(
        "blue",
        {"Example": {"url": "https://example.com/{}", "urlMain": "https://example.com",
                     "errorType": "status_code", "username_claimed": "blue"}},
        QueryNotify(),
        timeout=1,
    )

    assert results["Example"]["status"].status is QueryStatus.CLAIMED


def test_a_waf_result_carries_the_rule_note(monkeypatch):
    """--print-all can only say why a site was blocked if the note travels."""
    import datetime

    from sherlock_project import sherlock as sherlock_mod
    from sherlock_project.notify import QueryNotify

    class Response:
        text = 'name="jsc_token"'
        status_code = 200
        encoding = "utf-8"
        elapsed = datetime.timedelta(seconds=0.1)

    class Future:
        def result(self):
            return Response()

    monkeypatch.setattr(
        sherlock_mod.SherlockFuturesSession, "get", lambda self, *a, **k: Future()
    )
    monkeypatch.setattr(
        sherlock_mod.SherlockFuturesSession, "head", lambda self, *a, **k: Future()
    )
    results = sherlock_mod.sherlock(
        "blue",
        {"Example": {"url": "https://example.com/{}", "urlMain": "https://example.com",
                     "errorType": "status_code", "username_claimed": "blue"}},
        QueryNotify(),
        timeout=1,
    )

    assert "Reddit" in results["Example"]["status"].context


def test_the_fingerprint_file_is_packaged():
    """The JSON has to ship with the package, or the matcher cannot load it."""
    path = Path(waf.__file__).parent / "resources" / "waf_fingerprints.json"

    assert path.is_file()
    assert path == Path(FINGERPRINTS_PATH)


# ---------------------------------------------------------------------------
# Additional fingerprint files
# ---------------------------------------------------------------------------


def write_rules(path, rules):
    path.write_text(json.dumps({"version": 1, "rules": rules}), encoding="utf-8")
    return str(path)


def test_loading_the_shipped_file_alone_is_the_builtin_set():
    assert load_fingerprints().rule_ids() == FINGERPRINTS.rule_ids()


def test_an_extra_file_adds_its_rules(tmp_path):
    extra = write_rules(
        tmp_path / "extra.json",
        [{"id": "custom-wall", "note": "custom, 2026-12-23", "body_contains": ["custom-marker"]}],
    )

    matcher = load_fingerprints([extra])

    assert matcher.rule_ids()[-1] == "custom-wall"
    assert matcher.match(FakeResponse(text="custom-marker")).id == "custom-wall"


def test_a_rule_with_a_shipped_id_replaces_it(tmp_path):
    extra = write_rules(
        tmp_path / "extra.json",
        [{"id": "reddit-js-challenge", "note": "narrowed, 2026-12-23", "body_contains": ["narrower-marker"]}],
    )

    matcher = load_fingerprints([extra])

    assert matcher.rule("reddit-js-challenge").note == "narrowed, 2026-12-23"
    assert matcher.match(FakeResponse(text="narrower-marker"), "Reddit").id == "reddit-js-challenge"
    assert matcher.match(FakeResponse(text='name="jsc_token"'), "Reddit") is None


def test_a_replacement_keeps_the_position_of_the_rule_it_replaces():
    base = WafMatcher(
        rules=(
            WafRule(id="first", body_contains=("a",)),
            WafRule(id="second", body_contains=("b",)),
        )
    )
    extra = WafMatcher(rules=(WafRule(id="first", body_contains=("c",)),))

    merged = waf.merge_matchers(base, extra)

    assert merged.rule_ids() == ("first", "second")
    assert merged.match(FakeResponse(text="c")).id == "first"


def test_new_rules_are_appended_in_the_order_they_arrive():
    base = WafMatcher(rules=(WafRule(id="first", body_contains=("a",)),))
    extra = WafMatcher(
        rules=(
            WafRule(id="added-one", body_contains=("x",)),
            WafRule(id="added-two", body_contains=("y",)),
        )
    )

    assert waf.merge_matchers(base, extra).rule_ids() == ("first", "added-one", "added-two")


def test_later_files_win_over_earlier_ones(tmp_path):
    first = write_rules(
        tmp_path / "first.json",
        [{"id": "custom-wall", "note": "first, 2026-12-23", "body_contains": ["one"]}],
    )
    second = write_rules(
        tmp_path / "second.json",
        [{"id": "custom-wall", "note": "second, 2026-12-23", "body_contains": ["two"]}],
    )

    matcher = load_fingerprints([first, second])

    assert matcher.rule("custom-wall").note == "second, 2026-12-23"
    assert matcher.match(FakeResponse(text="two")).id == "custom-wall"
    assert matcher.match(FakeResponse(text="one")) is None


def test_an_extra_file_is_validated_like_the_shipped_one(tmp_path):
    broken = write_rules(tmp_path / "broken.json", [{"id": "no-criteria"}])

    with pytest.raises(FingerprintError, match="needs at least one of"):
        load_fingerprints([broken])


def test_a_missing_extra_file_is_reported(tmp_path):
    with pytest.raises(FingerprintError, match="does not exist"):
        load_fingerprints([str(tmp_path / "missing.json")])


def test_a_single_path_may_be_passed_without_a_list(tmp_path):
    extra = write_rules(
        tmp_path / "extra.json",
        [{"id": "custom-wall", "note": "custom, 2026-12-23", "body_contains": ["marker"]}],
    )

    assert "custom-wall" in load_fingerprints(extra).rule_ids()


# ---------------------------------------------------------------------------
# Per-site overrides
# ---------------------------------------------------------------------------


def test_no_overrides_means_no_change():
    overrides = waf.SiteOverrides()

    assert overrides.is_empty
    assert FINGERPRINTS.for_site("Reddit", overrides) is FINGERPRINTS


def test_overrides_default_to_empty():
    assert waf.SiteOverrides.from_dict(None).is_empty
    assert waf.SiteOverrides.from_dict({}).is_empty


def test_overrides_read_disable_and_enable():
    overrides = waf.SiteOverrides.from_dict({"disable": ["a"], "enable": "b"})

    assert overrides.disable == ("a",)
    assert overrides.enable == ("b",)


def test_overrides_reject_an_unknown_key():
    with pytest.raises(FingerprintError, match="unknown wafFingerprints key"):
        waf.SiteOverrides.from_dict({"disabled": ["a"]})


def test_overrides_reject_a_non_object():
    with pytest.raises(FingerprintError, match="must be an object"):
        waf.SiteOverrides.from_dict(["a"])


def test_overrides_reject_a_non_string_rule_id():
    with pytest.raises(FingerprintError, match="non-empty strings"):
        waf.SiteOverrides.from_dict({"disable": [7]})


def test_a_disabled_rule_stops_matching_for_that_site():
    matcher = WafMatcher(
        rules=(
            WafRule(id="noisy", body_contains=("marker",)),
            WafRule(id="other", body_contains=("other",)),
        )
    )

    site = matcher.for_site("Example", waf.SiteOverrides(disable=("noisy",)))

    assert site.match(FakeResponse(text="marker"), "Example") is None
    assert site.match(FakeResponse(text="other"), "Example").id == "other"
    # the matcher itself is untouched
    assert matcher.match(FakeResponse(text="marker"), "Example").id == "noisy"


def test_an_enabled_rule_is_scoped_to_that_site():
    matcher = WafMatcher(rules=(WafRule(id="scoped", body_contains=("marker",), sites=("Other",)),))

    site = matcher.for_site("Example", waf.SiteOverrides(enable=("scoped",)))

    assert site.match(FakeResponse(text="marker"), "Example").id == "scoped"
    assert matcher.match(FakeResponse(text="marker"), "Example") is None


def test_disable_wins_over_enable():
    matcher = WafMatcher(rules=(WafRule(id="scoped", body_contains=("marker",)),))

    site = matcher.for_site(
        "Example", waf.SiteOverrides(disable=("scoped",), enable=("scoped",))
    )

    assert site.match(FakeResponse(text="marker"), "Example") is None


def test_unknown_rule_ids_in_an_override_are_reported():
    overrides = waf.SiteOverrides(disable=("no-such-rule",), enable=("also-missing",))

    assert FINGERPRINTS.unknown_rule_ids(overrides) == ("no-such-rule", "also-missing")


def test_known_rule_ids_in_an_override_are_not_reported():
    overrides = waf.SiteOverrides(disable=("reddit-js-challenge",))

    assert FINGERPRINTS.unknown_rule_ids(overrides) == ()


# ---------------------------------------------------------------------------
# Engine integration for overrides and extra files
# ---------------------------------------------------------------------------


def run_site(monkeypatch, site_info, text, status_code=200, **kwargs):
    """Run one site through the engine against a canned response."""
    import datetime

    from sherlock_project import sherlock as sherlock_mod
    from sherlock_project.notify import QueryNotify

    class Response:
        def __init__(self):
            self.text = text
            self.status_code = status_code
            self.encoding = "utf-8"
            self.elapsed = datetime.timedelta(seconds=0.1)
            self.headers = {}

    class Future:
        def result(self):
            return Response()

    monkeypatch.setattr(sherlock_mod.SherlockFuturesSession, "get", lambda self, *a, **k: Future())
    monkeypatch.setattr(sherlock_mod.SherlockFuturesSession, "head", lambda self, *a, **k: Future())
    info = {
        "url": "https://example.com/{}",
        "urlMain": "https://example.com",
        "errorType": "status_code",
        "username_claimed": "blue",
    }
    info.update(site_info)
    return sherlock_mod.sherlock("blue", {"Example": info}, QueryNotify(), timeout=1, **kwargs)[
        "Example"
    ]


CHALLENGE = '<html><body><h1>Just a moment...</h1></body></html>'


def test_a_site_can_turn_off_a_fingerprint_that_misfires_on_it(monkeypatch):
    from sherlock_project.result import QueryStatus

    result = run_site(
        monkeypatch, {"wafFingerprints": {"disable": ["cloudflare-just-a-moment"]}}, CHALLENGE
    )

    assert result["status"].status is not QueryStatus.WAF


def test_a_site_keeps_the_fingerprint_when_it_does_not_turn_it_off(monkeypatch):
    from sherlock_project.result import QueryStatus

    result = run_site(monkeypatch, {}, CHALLENGE)

    assert result["status"].status is QueryStatus.WAF


def test_a_site_can_enable_a_rule_scoped_to_another_site(monkeypatch, tmp_path):
    from sherlock_project.result import QueryStatus

    extra = write_rules(
        tmp_path / "extra.json",
        [{"id": "only-elsewhere", "note": "elsewhere, 2026-12-23", "body_contains": ["secret-wall"], "sites": ["Elsewhere"]}],
    )
    matcher = load_fingerprints([extra])

    enabled = run_site(
        monkeypatch,
        {"wafFingerprints": {"enable": ["only-elsewhere"]}},
        "<html>secret-wall</html>",
        waf_matcher=matcher,
    )
    plain = run_site(monkeypatch, {}, "<html>secret-wall</html>", waf_matcher=matcher)

    assert enabled["status"].status is QueryStatus.WAF
    assert plain["status"].status is not QueryStatus.WAF


def test_a_custom_file_is_used_by_the_engine(monkeypatch, tmp_path):
    from sherlock_project.result import QueryStatus

    extra = write_rules(
        tmp_path / "extra.json",
        [{"id": "custom-wall", "note": "custom, 2026-12-23", "body_contains": ["custom-marker"]}],
    )
    matcher = load_fingerprints([extra])

    result = run_site(monkeypatch, {}, "<html>custom-marker</html>", waf_matcher=matcher)

    assert result["status"].status is QueryStatus.WAF
    assert "custom" in (result["status"].context or "")


def test_an_unusable_override_in_a_hand_built_manifest_does_not_stop_the_search(monkeypatch):
    from sherlock_project.result import QueryStatus

    result = run_site(monkeypatch, {"wafFingerprints": {"nonsense": True}}, "<html>profile</html>")

    assert result["status"].status is QueryStatus.CLAIMED


def test_overrides_do_not_leak_between_sites(monkeypatch):
    """Each site gets its own view of the matcher."""
    import datetime

    from sherlock_project import sherlock as sherlock_mod
    from sherlock_project.notify import QueryNotify
    from sherlock_project.result import QueryStatus

    class Response:
        text = CHALLENGE
        status_code = 200
        encoding = "utf-8"
        elapsed = datetime.timedelta(seconds=0.1)
        headers = {}

    class Future:
        def result(self):
            return Response()

    monkeypatch.setattr(sherlock_mod.SherlockFuturesSession, "get", lambda self, *a, **k: Future())
    monkeypatch.setattr(sherlock_mod.SherlockFuturesSession, "head", lambda self, *a, **k: Future())
    site_data = {
        "Off": {
            "url": "https://off.example/{}",
            "urlMain": "https://off.example",
            "errorType": "status_code",
            "username_claimed": "blue",
            "wafFingerprints": {"disable": ["cloudflare-just-a-moment"]},
        },
        "On": {
            "url": "https://on.example/{}",
            "urlMain": "https://on.example",
            "errorType": "status_code",
            "username_claimed": "blue",
        },
    }

    results = sherlock_mod.sherlock("blue", site_data, QueryNotify(), timeout=1)

    assert results["Off"]["status"].status is not QueryStatus.WAF
    assert results["On"]["status"].status is QueryStatus.WAF


# ---------------------------------------------------------------------------
# Manifest validation and the CLI
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "overrides,problem",
    [
        ([], "invalid wafFingerprints"),
        ("disable", "invalid wafFingerprints"),
        ({"disabled": ["a"]}, "unknown wafFingerprints key"),
        ({"disable": "a"}, "invalid wafFingerprints.disable"),
        ({"disable": [7]}, "invalid wafFingerprints.disable"),
        ({"enable": [""]}, "invalid wafFingerprints.enable"),
    ],
)
def test_the_manifest_check_rejects_unusable_overrides(overrides, problem):
    from sherlock_project import sites as sites_module

    entry = {
        "url": "https://example.com/{}",
        "urlMain": "https://example.com",
        "errorType": "status_code",
        "username_claimed": "blue",
        "wafFingerprints": overrides,
    }

    assert problem in sites_module._entry_problem(entry)


def test_the_manifest_check_accepts_usable_overrides():
    from sherlock_project import sites as sites_module

    entry = {
        "url": "https://example.com/{}",
        "urlMain": "https://example.com",
        "errorType": "status_code",
        "username_claimed": "blue",
        "wafFingerprints": {"disable": ["a"], "enable": ["b"]},
    }

    assert sites_module._entry_problem(entry) is None


def test_the_schema_documents_the_overrides():
    schema = json.loads(
        (Path(waf.__file__).parent / "resources" / "data.schema.json").read_text(encoding="utf-8")
    )
    properties = schema["patternProperties"]["^(?!\\$).*?$"]["properties"]

    assert "wafFingerprints" in properties
    assert set(properties["wafFingerprints"]["properties"]) == {"disable", "enable"}


def test_the_cli_rejects_an_unusable_fingerprint_file(monkeypatch, capsys, tmp_path):
    import sys

    from sherlock_project import sherlock as sherlock_mod

    broken = write_rules(tmp_path / "broken.json", [{"id": "no-criteria"}])
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sherlock_mod, "sherlock", lambda *a, **k: pytest.fail("searched"))
    monkeypatch.setattr(
        sys, "argv", ["sherlock", "--no-color", "--local", "--waf-fingerprints", broken, "blue"]
    )

    with pytest.raises(SystemExit) as exit_info:
        sherlock_mod.main()

    assert exit_info.value.code == 1
    assert "needs at least one of" in capsys.readouterr().out


def test_the_cli_passes_its_fingerprints_to_the_engine(monkeypatch, tmp_path):
    import sys

    from sherlock_project import sherlock as sherlock_mod

    extra = write_rules(
        tmp_path / "extra.json",
        [{"id": "custom-wall", "note": "custom, 2026-12-23", "body_contains": ["custom-marker"]}],
    )
    captured = {}

    def fake_sherlock(username, site_data, notify, **kwargs):
        captured["matcher"] = kwargs.get("waf_matcher")
        return {}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sherlock_mod, "sherlock", fake_sherlock)
    monkeypatch.setattr(
        sys, "argv", ["sherlock", "--no-color", "--local", "--waf-fingerprints", extra, "blue"]
    )

    sherlock_mod.main()

    assert "custom-wall" in captured["matcher"].rule_ids()
