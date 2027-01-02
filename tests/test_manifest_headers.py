import pytest

from sherlock_project import sites

BASE_ENTRY = {
    "url": "https://example.com/{}",
    "urlMain": "https://example.com",
    "username_claimed": "taken",
    "errorType": "status_code",
}


@pytest.mark.parametrize(
    "bad_headers",
    [
        None,
        ["Accept"],
        {"X-Test": 123},
        {"X-Test": None},
        {"X-Test": ["a"]},
        {1: "value"},
    ],
)
def test_entry_problem_rejects_invalid_headers(bad_headers) -> None:
    entry = {**BASE_ENTRY, "headers": bad_headers}
    assert sites._entry_problem(entry) == "invalid headers"


def test_entry_problem_accepts_string_headers() -> None:
    entry = {**BASE_ENTRY, "headers": {"Accept": "application/json", "X-Test": "1"}}
    assert sites._entry_problem(entry) is None
