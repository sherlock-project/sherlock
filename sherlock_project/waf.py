"""WAF and bot-challenge detection.

Sherlock asks a server whether a username exists. When the server answers with
a bot challenge instead of the page, the answer says nothing about the
username: the "not found" marker is missing from the challenge page, so the
username looks claimed, and the "found" marker is missing too, so a real
profile can look free. Both are false results, and the tool has no way to tell
them apart from a real page without fingerprints.

The fingerprints used to live in a list inside ``sherlock.py``, with a comment
at the end of each line naming the site and the date it was captured. This
module moves them into ``resources/waf_fingerprints.json`` so that:

- adding a fingerprint does not mean editing the query loop,
- every fingerprint carries its own id, note, date and the criteria it matches,
- a test can build a page from each rule and prove that the rule still matches
  it, so a fingerprint that quietly stops working fails a test instead of
  turning into false results,
- a rule can be limited to particular sites, so a generic marker on one site
  cannot hide a real result on another.

A rule matches when every criterion it declares matches: any of its
``body_contains`` strings appears in the body, every ``headers`` entry is
present with the given value, the status code is one of ``statuses``, and the
site name is one of ``sites`` when that list is not empty.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from typing import Mapping


FINGERPRINTS_PATH = os.path.join(
    os.path.dirname(__file__), "resources", "waf_fingerprints.json"
)

#: Criteria a rule may declare. At least one is required.
CRITERIA = ("body_contains", "headers", "statuses")


class FingerprintError(ValueError):
    """A fingerprint file cannot be used as written."""


def _string_tuple(value, field_name: str, rule_id: str) -> tuple[str, ...]:
    """Read a list of strings, or raise a message naming the rule."""
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if not isinstance(value, (list, tuple)):
        raise FingerprintError(
            f"rule {rule_id!r}: {field_name} must be a string or a list of strings"
        )
    result = []
    for item in value:
        if not isinstance(item, str) or item == "":
            raise FingerprintError(
                f"rule {rule_id!r}: {field_name} must contain non-empty strings"
            )
        result.append(item)
    return tuple(result)


def _status_tuple(value, rule_id: str) -> tuple[int, ...]:
    if value is None:
        return ()
    if isinstance(value, int):
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise FingerprintError(f"rule {rule_id!r}: statuses must be an integer or a list")
    result = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int):
            raise FingerprintError(f"rule {rule_id!r}: statuses must be integers")
        result.append(item)
    return tuple(result)


def _header_tuple(value, rule_id: str) -> tuple[tuple[str, str], ...]:
    if value is None:
        return ()
    if not isinstance(value, Mapping):
        raise FingerprintError(f"rule {rule_id!r}: headers must be an object")
    result = []
    for name, expected in value.items():
        if not isinstance(name, str) or name == "":
            raise FingerprintError(f"rule {rule_id!r}: header names must be non-empty strings")
        if not isinstance(expected, str):
            raise FingerprintError(
                f"rule {rule_id!r}: header {name!r} must have a string value"
            )
        result.append((name, expected))
    return tuple(result)


@dataclass(frozen=True)
class WafRule:
    """One fingerprint: what it looks like, where it came from, when."""

    id: str
    note: str = ""
    body_contains: tuple[str, ...] = ()
    headers: tuple[tuple[str, str], ...] = ()
    statuses: tuple[int, ...] = ()
    sites: tuple[str, ...] = ()

    @property
    def has_criteria(self) -> bool:
        return bool(self.body_contains or self.headers or self.statuses)

    def applies_to(self, site_name: str | None) -> bool:
        """Whether this rule is allowed to speak for a site."""
        if not self.sites:
            return True
        if site_name is None:
            return False
        return site_name.casefold() in {name.casefold() for name in self.sites}

    def matches_body(self, text: str | None) -> bool:
        if not self.body_contains:
            return True
        if not text:
            return False
        return any(marker in text for marker in self.body_contains)

    def matches_headers(self, headers: Mapping[str, str] | None) -> bool:
        if not self.headers:
            return True
        if not headers:
            return False
        # Response headers are case-insensitive by name; requests exposes them
        # through a CaseInsensitiveDict, but a plain dict arrives from tests and
        # from other callers, so compare names without regard to case.
        normalised = {str(name).lower(): str(value) for name, value in headers.items()}
        return all(
            normalised.get(name.lower(), "").lower() == expected.lower()
            for name, expected in self.headers
        )

    def matches_status(self, status_code: int | None) -> bool:
        if not self.statuses:
            return True
        return status_code in self.statuses

    def matches(self, response, site_name: str | None = None) -> bool:
        """Whether this rule describes the given response for the given site."""
        if not self.applies_to(site_name):
            return False
        if not self.has_criteria:
            return False
        text = getattr(response, "text", None)
        headers = getattr(response, "headers", None)
        status_code = getattr(response, "status_code", None)
        return (
            self.matches_body(text)
            and self.matches_headers(headers)
            and self.matches_status(status_code)
        )

    def to_dict(self) -> dict:
        """The rule as it appears in the fingerprint file."""
        payload: dict = {"id": self.id, "note": self.note}
        if self.body_contains:
            payload["body_contains"] = list(self.body_contains)
        if self.headers:
            payload["headers"] = dict(self.headers)
        if self.statuses:
            payload["statuses"] = list(self.statuses)
        if self.sites:
            payload["sites"] = list(self.sites)
        return payload


def rule_from_dict(payload) -> WafRule:
    """Build a :class:`WafRule`, raising :class:`FingerprintError` if unusable."""
    if not isinstance(payload, Mapping):
        raise FingerprintError(f"a rule must be an object, not {type(payload).__name__}")
    rule_id = payload.get("id")
    if not isinstance(rule_id, str) or rule_id.strip() == "":
        raise FingerprintError("a rule must have a non-empty string id")
    note = payload.get("note", "")
    if not isinstance(note, str):
        raise FingerprintError(f"rule {rule_id!r}: note must be a string")
    rule = WafRule(
        id=rule_id,
        note=note,
        body_contains=_string_tuple(payload.get("body_contains"), "body_contains", rule_id),
        headers=_header_tuple(payload.get("headers"), rule_id),
        statuses=_status_tuple(payload.get("statuses"), rule_id),
        sites=_string_tuple(payload.get("sites"), "sites", rule_id),
    )
    if not rule.has_criteria:
        raise FingerprintError(
            f"rule {rule_id!r}: needs at least one of {', '.join(CRITERIA)}"
        )
    return rule


@dataclass(frozen=True)
class SiteOverrides:
    """What one site's manifest entry says about its fingerprints.

    A site sometimes needs a rule the other sites must not use (its challenge
    page looks like every other page), or must not use a rule the others need
    (its real profile pages contain the marker). The manifest entry carries
    that as ``wafFingerprints``, so the exception lives with the site instead
    of in the matcher.
    """

    disable: tuple[str, ...] = ()
    enable: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, payload) -> "SiteOverrides":
        if payload is None:
            return cls()
        if not isinstance(payload, Mapping):
            raise FingerprintError(
                f"wafFingerprints must be an object, not {type(payload).__name__}"
            )
        unknown = set(payload) - {"disable", "enable"}
        if unknown:
            raise FingerprintError(
                f"unknown wafFingerprints key(s): {', '.join(sorted(map(str, unknown)))}"
            )
        return cls(
            disable=_string_tuple(payload.get("disable"), "disable", "wafFingerprints"),
            enable=_string_tuple(payload.get("enable"), "enable", "wafFingerprints"),
        )

    @property
    def is_empty(self) -> bool:
        return not self.disable and not self.enable


@dataclass
class WafMatcher:
    """A set of fingerprints, matched in order."""

    rules: tuple[WafRule, ...] = ()

    @classmethod
    def from_dict(cls, payload) -> "WafMatcher":
        if not isinstance(payload, Mapping):
            raise FingerprintError("the fingerprint file must be a JSON object")
        rules = payload.get("rules")
        if not isinstance(rules, list) or not rules:
            raise FingerprintError("the fingerprint file must list at least one rule")
        built = tuple(rule_from_dict(entry) for entry in rules)
        seen: set[str] = set()
        for rule in built:
            if rule.id in seen:
                raise FingerprintError(f"duplicate rule id {rule.id!r}")
            seen.add(rule.id)
        return cls(rules=built)

    @classmethod
    def from_file(cls, path: str | None = None) -> "WafMatcher":
        path = path or FINGERPRINTS_PATH
        try:
            with open(path, encoding="utf-8") as handle:
                payload = json.load(handle)
        except FileNotFoundError:
            raise FingerprintError(f"fingerprint file {path!r} does not exist") from None
        except json.JSONDecodeError as error:
            raise FingerprintError(f"fingerprint file {path!r} is not valid JSON: {error}") from None
        return cls.from_dict(payload)

    def __len__(self) -> int:
        return len(self.rules)

    def __iter__(self):
        return iter(self.rules)

    def rule_ids(self) -> tuple[str, ...]:
        return tuple(rule.id for rule in self.rules)

    def rule(self, rule_id: str) -> WafRule:
        for rule in self.rules:
            if rule.id == rule_id:
                return rule
        raise KeyError(rule_id)

    def match(self, response, site_name: str | None = None) -> WafRule | None:
        """Return the first rule that describes this response, or None."""
        for rule in self.rules:
            if rule.matches(response, site_name):
                return rule
        return None

    def unknown_rule_ids(self, overrides: SiteOverrides) -> tuple[str, ...]:
        """Rule ids an override names that this matcher does not know.

        A typo in a manifest entry would otherwise do nothing at all, which is
        the hardest kind of exception to notice.
        """
        known = {rule.id.casefold() for rule in self.rules}
        return tuple(
            rule_id
            for rule_id in (*overrides.disable, *overrides.enable)
            if rule_id.casefold() not in known
        )

    def for_site(self, site_name: str, overrides: SiteOverrides | None = None) -> "WafMatcher":
        """Return this matcher with one site's overrides applied.

        ``disable`` wins over ``enable`` for the same id: a site that turns a
        rule off means it, whatever else the entry says.
        """
        if overrides is None or overrides.is_empty:
            return self
        disabled = {rule_id.casefold() for rule_id in overrides.disable}
        enabled = {rule_id.casefold() for rule_id in overrides.enable}
        rules = []
        for rule in self.rules:
            rule_key = rule.id.casefold()
            if rule_key in disabled:
                continue
            if rule_key in enabled and not rule.applies_to(site_name):
                rules.append(replace(rule, sites=rule.sites + (site_name,)))
                continue
            rules.append(rule)
        return WafMatcher(rules=tuple(rules))

    def match_text(self, text: str | None, site_name: str | None = None) -> WafRule | None:
        """Match a body without a response object, for tests and fixtures."""
        for rule in self.rules:
            if not rule.applies_to(site_name):
                continue
            if rule.statuses or rule.headers:
                continue
            if rule.matches_body(text):
                return rule
        return None


def merge_matchers(base: "WafMatcher", extra: "WafMatcher") -> "WafMatcher":
    """Merge two matchers, letting ``extra`` replace rules of the same id.

    A rule that arrives with an id the base already has replaces it in place,
    so a caller can correct a shipped fingerprint without losing the order it
    was matched in. New ids are appended in the order they arrive.
    """
    replacements = {rule.id: rule for rule in extra.rules}
    rules = [replacements.pop(rule.id, rule) for rule in base.rules]
    rules.extend(rule for rule in extra.rules if rule.id in replacements)
    return WafMatcher(rules=tuple(rules))


def load_fingerprints(paths=None) -> WafMatcher:
    """Load the shipped fingerprints, then any additional files in order.

    ``paths`` is a file, or an iterable of files, in the same format as the
    shipped one. A rule whose id matches a shipped rule replaces it; anything
    else is added.
    """
    if paths is None:
        paths = ()
    elif isinstance(paths, (str, os.PathLike)):
        paths = (paths,)
    matcher = WafMatcher.from_file(FINGERPRINTS_PATH)
    for path in paths:
        matcher = merge_matchers(matcher, WafMatcher.from_file(str(path)))
    return matcher


#: The fingerprints this version of Sherlock knows about.
FINGERPRINTS = load_fingerprints()
