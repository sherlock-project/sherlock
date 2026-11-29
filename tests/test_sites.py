from sherlock_project.sites import SiteInformation


def test_site_information_honors_explicit_unclaimed_username():
    site = SiteInformation(
        "Example",
        "https://example.com",
        "https://example.com/{}",
        "claimed",
        {},
        False,
        username_unclaimed="known-unclaimed",
    )

    assert site.username_unclaimed == "known-unclaimed"


def test_site_information_generates_fresh_default_unclaimed_username():
    first = SiteInformation(
        "First",
        "https://first.example",
        "https://first.example/{}",
        "claimed",
        {},
        False,
    )
    second = SiteInformation(
        "Second",
        "https://second.example",
        "https://second.example/{}",
        "claimed",
        {},
        False,
    )

    assert first.username_unclaimed != second.username_unclaimed
    assert len(first.username_unclaimed) > 14
