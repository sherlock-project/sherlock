from argparse import ArgumentTypeError

import pytest
from sherlock_project import sherlock
from sherlock_project.sites import SiteInformation
from sherlock_interactives import Interactives
from sherlock_interactives import InteractivesSubprocessError

def test_remove_nsfw(sites_obj):
    nsfw_target: str = 'Xvideos'
    assert nsfw_target in {site.name: site.information for site in sites_obj}
    sites_obj.remove_nsfw_sites()
    assert nsfw_target not in {site.name: site.information for site in sites_obj}


# Parametrized sites should *not* include Motherless, which is acting as the control
@pytest.mark.parametrize('nsfwsites', [
    ['Xvideos'],
    ['Xvideos', 'Erome'],
])
def test_nsfw_explicit_selection(sites_obj, nsfwsites):
    for site in nsfwsites:
        assert site in {site.name: site.information for site in sites_obj}
    sites_obj.remove_nsfw_sites(do_not_remove=nsfwsites)
    for site in nsfwsites:
        assert site in {site.name: site.information for site in sites_obj}
        assert 'Motherless' not in {site.name: site.information for site in sites_obj}

def test_wildcard_username_expansion():
    assert sherlock.check_for_parameter('test{?}test') is True
    assert sherlock.check_for_parameter('test{.}test') is False
    assert sherlock.check_for_parameter('test{}test') is False
    assert sherlock.check_for_parameter('testtest') is False
    assert sherlock.check_for_parameter('test{?test') is False
    assert sherlock.check_for_parameter('test?}test') is False
    assert sherlock.multiple_usernames('test{?}test') == ["test_test" , "test-test" , "test.test"]


def test_site_information_preserves_explicit_unclaimed_username():
    site = SiteInformation(
        "Example",
        "https://example.com",
        "https://example.com/{}",
        "claimed-user",
        {"urlMain": "https://example.com"},
        False,
        username_unclaimed="available-user",
    )

    assert site.username_unclaimed == "available-user"


@pytest.mark.parametrize('cliargs', [
    '',
    '--site urghrtuight --egiotr',
    '--',
])
def test_no_usernames_provided(cliargs):
    with pytest.raises(InteractivesSubprocessError, match=r"error: the following arguments are required: USERNAMES"):
        Interactives.run_cli(cliargs)

def test_all_queries_failed_warning():
    out = Interactives.run_cli("--timeout 1 --site GitHub --proxy socks5://127.0.0.1:9 fakeuser987654")
    assert "Warning: all 1 site queries failed" in out

def test_timeout_check_rejects_nonfinite_values():
    with pytest.raises(ArgumentTypeError):
        sherlock.timeout_check('inf')
    with pytest.raises(ArgumentTypeError):
        sherlock.timeout_check('nan')


def test_timeout_check_accepts_finite_positive_values():
    assert sherlock.timeout_check('1e5') == 100000.0
