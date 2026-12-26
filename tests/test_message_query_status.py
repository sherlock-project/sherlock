"""Offline unit tests for message-type query status detection."""

import re

import pytest

from sherlock_project.result import QueryStatus
from sherlock_project.sherlock import check_message_query_status


def test_available_when_not_found_message_present():
    assert (
        check_message_query_status('{"valid":true}', '"valid":true', 200)
        == QueryStatus.AVAILABLE
    )


def test_claimed_when_message_absent_and_response_ok():
    assert (
        check_message_query_status('{"status":"success"}', '"valid":true', 200)
        == QueryStatus.CLAIMED
    )


def test_unknown_on_server_error_instead_of_false_claimed():
    # 502 body lacks the "not found" message; must not be reported as Claimed.
    # Regression for https://github.com/sherlock-project/sherlock/issues/2950
    assert (
        check_message_query_status("Bad Gateway", '"valid":true', 502)
        == QueryStatus.UNKNOWN
    )


def test_supports_list_of_error_messages():
    assert (
        check_message_query_status("user not found", ["no such user", "not found"], 200)
        == QueryStatus.AVAILABLE
    )


@pytest.mark.parametrize("response_text, expected", [
    ('{"valid":false,"usernameTaken":true,"messages":["That username is taken."]}', QueryStatus.CLAIMED),
    ('{"valid":true,"usernameTaken":false,"messages":["Username is valid"]}', QueryStatus.AVAILABLE),
    ('{"valid":false,"usernameTaken":false,"messages":["That username contains a word that is not allowed."]}',
     QueryStatus.AVAILABLE),
    ('{"valid":false,"usernameTaken":false,"messages":["Username must start with a letter or number"]}',
     QueryStatus.AVAILABLE),
])
def test_chess_claims_only_taken_usernames(sites_info, response_text, expected):
    assert check_message_query_status(response_text, sites_info["Chess"]["errorMsg"], 200) == expected


def test_chess_allows_hyphens(sites_info):
    assert re.search(sites_info["Chess"]["regexCheck"], "john-smith")
