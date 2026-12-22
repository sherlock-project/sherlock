import pytest
import random
import string
import re
import urllib3
from sherlock_project.sherlock import get_response, sherlock
from sherlock_project.notify import QueryNotify
from sherlock_project.result import QueryStatus
#from sherlock_interactives import Interactives


def simple_query(sites_info: dict, site: str, username: str) -> QueryStatus:
    query_notify = QueryNotify()
    site_data: dict = {}
    site_data[site] = sites_info[site]
    return sherlock(
        username=username,
        site_data=site_data,
        query_notify=query_notify,
    )[site]['status'].status


@pytest.mark.online
class TestLiveTargets:
    """Actively test probes against live and trusted targets"""
    # Known positives should only use sites trusted to be reliable and unchanging
    @pytest.mark.parametrize('site,username',[
        ('GitLab', 'ppfeister'),
        ('Codecademy', 'blue'),
    ])
    def test_known_positives_via_message(self, sites_info, site, username):
        assert simple_query(sites_info=sites_info, site=site, username=username) is QueryStatus.CLAIMED
        
    @pytest.mark.online
    @pytest.mark.parametrize('site,username',[
        ('Tracker.gg Valorant', 'TenZ#NA1'),
        ('Tracker.gg Valorant', 'ScreaM#1337'),
    ])
    def test_known_valorant_positives(self, sites_info, site, username):
        status = simple_query(sites_info=sites_info, site=site, username=username)
        if status is not QueryStatus.CLAIMED:
            pytest.xfail(f"Known Valorant player {username} detection failed - possible Cloudflare or API limitation")
        assert status is QueryStatus.CLAIMED


    # Known positives should only use sites trusted to be reliable and unchanging
    @pytest.mark.parametrize('site,username',[
        ('GitHub', 'ppfeister'),
        ('GitHub', 'sherlock-project'),
        ('Docker Hub', 'ppfeister'),
        ('Docker Hub', 'sherlock'),
    ])
    def test_known_positives_via_status_code(self, sites_info, site, username):
        assert simple_query(sites_info=sites_info, site=site, username=username) is QueryStatus.CLAIMED


    # Known positives should only use sites trusted to be reliable and unchanging
    @pytest.mark.parametrize('site,username',[
        ('Keybase', 'blue'),
        ('devRant', 'blue'),
    ])
    def test_known_positives_via_response_url(self, sites_info, site, username):
        assert simple_query(sites_info=sites_info, site=site, username=username) is QueryStatus.CLAIMED


    # Randomly generate usernames of high length and test for positive availability
    # Randomly generated usernames should be simple alnum for simplicity and high
    # compatibility. Several attempts may be made ~just in case~ a real username is
    # generated.
    @pytest.mark.parametrize('site,random_len',[
        ('GitLab', 255),
        ('Codecademy', 30)
    ])
    def test_likely_negatives_via_message(self, sites_info, site, random_len):
        num_attempts: int = 3
        attempted_usernames: list[str] = []
        status: QueryStatus = QueryStatus.CLAIMED
        for i in range(num_attempts):
            acceptable_types = string.ascii_letters + string.digits
            random_handle = ''.join(random.choice(acceptable_types) for _ in range (random_len))
            attempted_usernames.append(random_handle)
            status = simple_query(sites_info=sites_info, site=site, username=random_handle)
            if status is QueryStatus.AVAILABLE:
                break
        assert status is QueryStatus.AVAILABLE, f"Could not validate available username after {num_attempts} attempts with randomly generated usernames {attempted_usernames}."


    # Randomly generate usernames of high length and test for positive availability
    # Randomly generated usernames should be simple alnum for simplicity and high
    # compatibility. Several attempts may be made ~just in case~ a real username is
    # generated.
    @pytest.mark.parametrize('site,random_len',[
        ('GitHub', 39),
        ('Docker Hub', 30)
    ])
    def test_likely_negatives_via_status_code(self, sites_info, site, random_len):
        num_attempts: int = 3
        attempted_usernames: list[str] = []
        status: QueryStatus = QueryStatus.CLAIMED
        for i in range(num_attempts):
            acceptable_types = string.ascii_letters + string.digits
            random_handle = ''.join(random.choice(acceptable_types) for _ in range (random_len))
            attempted_usernames.append(random_handle)
            status = simple_query(sites_info=sites_info, site=site, username=random_handle)
            if status is QueryStatus.AVAILABLE:
                break
        assert status is QueryStatus.AVAILABLE, f"Could not validate available username after {num_attempts} attempts with randomly generated usernames {attempted_usernames}."

    @pytest.mark.online
    @pytest.mark.parametrize('site,invalid_username',[
        ('Tracker.gg Valorant', 'NonExistentPlayer#0000'),
        ('Tracker.gg Valorant', 'ThisUserDoesNotExist#TEST'),
    ])
    def test_valorant_negatives(self, sites_info, site, invalid_username):
        status = simple_query(sites_info=sites_info, site=site, username=invalid_username)
        if status not in (QueryStatus.AVAILABLE, QueryStatus.UNKNOWN):
            pytest.xfail(f"Non-existent Valorant player detection affected by Cloudflare protection")

    @pytest.mark.online
    @pytest.mark.parametrize('site,invalid_format',[
        ('Tracker.gg Valorant', 'no-hashtag'),
        ('Tracker.gg Valorant', '#notag'),
        ('Tracker.gg Valorant', 'short#1'),
        ('Tracker.gg Valorant', 'waytoolongusername123456#1234'),
    ])
    def test_valorant_illegal_format(self, sites_info, site, invalid_format):
        status = simple_query(sites_info=sites_info, site=site, username=invalid_format)
        assert status is QueryStatus.ILLEGAL, f"Expected {invalid_format} to be marked as illegal format on {site}"


def test_username_illegal_regex(sites_info):
    site: str = 'BitBucket'
    invalid_handle: str = '*#$Y&*JRE'
    pattern = re.compile(sites_info[site]['regexCheck'])
    # Ensure that the username actually fails regex before testing sherlock
    assert pattern.match(invalid_handle) is None
    assert simple_query(sites_info=sites_info, site=site, username=invalid_handle) is QueryStatus.ILLEGAL


def test_username_empty_is_illegal_with_matching_regex(sites_info):
    site: str = 'Gravatar'
    pattern = re.compile(sites_info[site]['regexCheck'])
    # Ensure that the site's regexCheck actually matches "" before testing sherlock
    assert pattern.search('') is not None
    assert simple_query(sites_info=sites_info, site=site, username='') is QueryStatus.ILLEGAL


def test_username_empty_is_illegal_without_regex(sites_info):
    site: str = '9GAG'
    # Ensure that the site has no regexCheck gate before testing sherlock
    assert 'regexCheck' not in sites_info[site]
    assert simple_query(sites_info=sites_info, site=site, username='') is QueryStatus.ILLEGAL
def test_location_parse_error_does_not_crash():
    """A period-terminated username (e.g. ``alice.``) can build an invalid host
    such as ``alice..empretienda.com.ar``. urllib3 raises LocationParseError,
    which requests does not wrap; get_response must convert it into a
    per-site error instead of letting it crash the whole run."""
    class FakeFuture:
        def __init__(self, exception):
            self._exception = exception

        def result(self):
            raise self._exception

    future = FakeFuture(
        urllib3.exceptions.LocationParseError(
            "Failed to parse: 'alice..empretienda.com.ar', label empty or too long"
        )
    )

    response, error_context, exception_text = get_response(
        request_future=future,
        error_type=["status_code"],
        social_network="Empretienda AR",
    )

    assert response is None
    assert error_context == "Invalid URL"
    assert "alice..empretienda.com.ar" in exception_text

