#! /usr/bin/env python3

"""
Sherlock: Find Usernames Across Social Networks Module

This module contains the main logic to search for usernames at social
networks.
"""

from __future__ import annotations

import sys

try:
    from sherlock_project.__init__ import import_error_test_var # noqa: F401
except ImportError:
    print("Did you run Sherlock with `python3 sherlock/sherlock.py ...`?")
    print("This is an outdated method. Please see https://sherlockproject.xyz/installation for up to date instructions.")
    sys.exit(1)

import signal
import os
import re
from argparse import ArgumentParser, RawDescriptionHelpFormatter
from json import loads as json_loads
from time import monotonic
from typing import Optional

import requests
from requests.adapters import HTTPAdapter
from requests_futures.sessions import FuturesSession
from urllib3.util.retry import Retry

from sherlock_project.__init__ import (
    __longname__,
    __shortname__,
    __version__,
    forge_api_latest_release,
)

from sherlock_project.result import QueryStatus
from sherlock_project.result import QueryResult
from sherlock_project.notify import QueryNotify
from sherlock_project.notify import QueryNotifyPrint
from sherlock_project.sites import SitesInformation
from sherlock_project import export
from colorama import init
from argparse import ArgumentTypeError


DEFAULT_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64; rv:129.0) Gecko/20100101 Firefox/129.0"
DEFAULT_MAX_WORKERS = 20
DEFAULT_RETRIES = 1

# Statuses that say nothing about whether the account exists: the server
# refused or failed to answer. Retried, and never read as found/not found
# unless the site manifest explicitly lists them in "errorCode".
TRANSIENT_STATUS_CODES = (429, 502, 503, 504)

# As WAFs advance and evolve, they will occasionally block Sherlock and
# lead to false positives and negatives. Fingerprints should be added
# here to filter results that fail to bypass WAFs. Fingerprints should
# be highly targetted. Comment at the end of each fingerprint to
# indicate target and date fingerprinted.
WAF_BODY_FINGERPRINTS = (
    r'.loading-spinner{visibility:hidden}body.no-js .challenge-running{display:none}body.dark{background-color:#222;color:#d9d9d9}body.dark a{color:#fff}body.dark a:hover{color:#ee730a;text-decoration:underline}body.dark .lds-ring div{border-color:#999 transparent transparent}body.dark .font-red{color:#b20f03}body.dark', # 2024-05-13 Cloudflare
    r'<span id="challenge-error-text">', # 2024-11-11 Cloudflare error page
    r'AwsWafIntegration.forceRefreshToken', # 2024-11-11 Cloudfront (AWS)
    r'{return l.onPageView}}),Object.defineProperty(r,"perimeterxIdentifiers",{enumerable:' # 2024-04-09 PerimeterX / Human Security
)


class SherlockFuturesSession(FuturesSession):
    def request(self, method, url, hooks=None, *args, **kwargs):
        """Request URL.

        This extends the FuturesSession request method to calculate a response
        time metric to each request.

        It is taken (almost) directly from the following Stack Overflow answer:
        https://github.com/ross/requests-futures#working-in-the-background

        Keyword Arguments:
        self                   -- This object.
        method                 -- String containing method desired for request.
        url                    -- String containing URL for request.
        hooks                  -- Dictionary containing hooks to execute after
                                  request finishes.
        args                   -- Arguments.
        kwargs                 -- Keyword arguments.

        Return Value:
        Request object.
        """
        # Record the start time for the request.
        if hooks is None:
            hooks = {}
        start = monotonic()

        def response_time(resp, *args, **kwargs):
            """Response Time Hook.

            Keyword Arguments:
            resp                   -- Response object.
            args                   -- Arguments.
            kwargs                 -- Keyword arguments.

            Return Value:
            Nothing.
            """
            resp.elapsed = monotonic() - start


        # Install hook to execute when response completes.
        # Make sure that the time measurement hook is first, so we will not
        # track any later hook's execution time.
        try:
            if isinstance(hooks["response"], list):
                hooks["response"].insert(0, response_time)
            elif isinstance(hooks["response"], tuple):
                # Convert tuple to list and insert time measurement hook first.
                hooks["response"] = list(hooks["response"])
                hooks["response"].insert(0, response_time)
            else:
                # Must have previously contained a single hook function,
                # so convert to list.
                hooks["response"] = [response_time, hooks["response"]]
        except KeyError:
            # No response hook was already defined, so install it ourselves.
            hooks["response"] = [response_time]

        return super(SherlockFuturesSession, self).request(
            method, url, hooks=hooks, *args, **kwargs
        )


def get_response(request_future, error_type, social_network):
    # Default for Response object if some failure occurs.
    response = None

    error_context = "General Unknown Error"
    exception_text = None
    try:
        response = request_future.result()
        if response.status_code:
            # Status code exists in response object
            error_context = None
    except requests.exceptions.HTTPError as errh:
        error_context = "HTTP Error"
        exception_text = str(errh)
    except requests.exceptions.ProxyError as errp:
        error_context = "Proxy Error"
        exception_text = str(errp)
    except requests.exceptions.ConnectionError as errc:
        error_context = "Error Connecting"
        exception_text = str(errc)
    except requests.exceptions.Timeout as errt:
        error_context = "Timeout Error"
        exception_text = str(errt)
    except requests.exceptions.RequestException as err:
        error_context = "Unknown Error"
        exception_text = str(err)
    except UnicodeError as err:
        error_context = "Encoding Error"
        exception_text = str(err)

    return response, error_context, exception_text


def interpolate_string(input_object, username):
    if isinstance(input_object, str):
        return input_object.replace("{}", username)
    elif isinstance(input_object, dict):
        return {k: interpolate_string(v, username) for k, v in input_object.items()}
    elif isinstance(input_object, list):
        return [interpolate_string(i, username) for i in input_object]
    return input_object


def check_for_parameter(username):
    """checks if {?} exists in the username
    if exist it means that sherlock is looking for more multiple username"""
    return "{?}" in username


checksymbols = ["_", "-", "."]


def multiple_usernames(username):
    """replace the parameter with with symbols and return a list of usernames"""
    allUsernames = []
    for i in checksymbols:
        allUsernames.append(username.replace("{?}", i))
    return allUsernames


def detect_waf(response) -> bool:
    """Return True when the response is a bot-protection page, not the site.

    Checks the documented Cloudflare ``cf-mitigated: challenge`` header first
    (cheap, exact), then the body fingerprints above.
    """
    try:
        if response.headers.get("cf-mitigated", "").lower() == "challenge":
            return True
        text = response.text
    except Exception:
        return False
    return any(fingerprint in text for fingerprint in WAF_BODY_FINGERPRINTS)


def classify_response(response, net_info: dict, error_type: list[str]) -> tuple[QueryStatus, Optional[str]]:
    """Decide whether a response means the username is claimed.

    Pure function of the HTTP response and the site's manifest entry, so it
    can be tested offline.

    Return Value:
    Tuple of (QueryStatus, context string or None).
    """
    if detect_waf(response):
        return QueryStatus.WAF, None

    if any(errtype not in ("message", "status_code", "response_url") for errtype in error_type):
        return QueryStatus.UNKNOWN, f"Unknown error type '{error_type}'"

    error_codes = net_info.get("errorCode")
    if isinstance(error_codes, int):
        error_codes = [error_codes]
    error_codes = error_codes or []

    status_code = response.status_code
    # Rate limiting and server failures say nothing about the account. Before
    # this check, a 429/5xx page was read as "found" by message-based sites
    # (the error text is missing from it) and as "not found" by status-based
    # ones. Sites that really use such a code for "no account" list it in
    # their errorCode and keep the old behaviour.
    if status_code not in error_codes:
        if status_code == 429:
            return QueryStatus.UNKNOWN, "Rate limited (HTTP 429)"
        if 500 <= status_code < 600:
            return QueryStatus.UNKNOWN, f"Server error (HTTP {status_code})"
        if status_code >= 600:
            # Non-standard codes, e.g. LinkedIn's 999 for suspected bots.
            return QueryStatus.UNKNOWN, f"Non-standard HTTP status {status_code}"

    query_status = QueryStatus.UNKNOWN

    if "message" in error_type:
        errors = net_info.get("errorMsg")
        if isinstance(errors, str):
            errors = [errors]
        text = response.text
        if any(error in text for error in errors or []):
            query_status = QueryStatus.AVAILABLE
        else:
            query_status = QueryStatus.CLAIMED

    if "status_code" in error_type and query_status is not QueryStatus.AVAILABLE:
        if status_code in error_codes or not 200 <= status_code < 300:
            query_status = QueryStatus.AVAILABLE
        else:
            query_status = QueryStatus.CLAIMED

    if "response_url" in error_type and query_status is not QueryStatus.AVAILABLE:
        # For this detection method, we have turned off the redirect.
        # So, there is no need to check the response URL: it will always
        # match the request.  Instead, we will ensure that the response
        # code indicates that the request was successful (i.e. no 404, or
        # forward to some odd redirect).
        if 200 <= status_code < 300:
            query_status = QueryStatus.CLAIMED
        else:
            query_status = QueryStatus.AVAILABLE

    return query_status, None


def build_session(max_workers: int, retries: int = DEFAULT_RETRIES) -> SherlockFuturesSession:
    """Create the threaded HTTP session used for one search.

    Connection errors, timeouts and transient statuses (429/502/503/504) are
    retried ``retries`` times with exponential backoff. The connection pool
    is sized to the worker count so threads never wait on a full pool.
    """
    underlying_session = requests.session()
    retry = Retry(
        total=None,
        connect=retries,
        read=retries,
        status=retries,
        other=0,
        redirect=None,
        status_forcelist=TRANSIENT_STATUS_CODES,
        allowed_methods=frozenset({"GET", "HEAD", "POST", "PUT"}),
        backoff_factor=0.5,
        # A hostile or misconfigured Retry-After could stall the whole run.
        respect_retry_after_header=False,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry, pool_connections=max_workers, pool_maxsize=max_workers)
    underlying_session.mount("http://", adapter)
    underlying_session.mount("https://", adapter)
    return SherlockFuturesSession(max_workers=max_workers, session=underlying_session)


def sherlock(
    username: str,
    site_data: dict[str, dict[str, str]],
    query_notify: QueryNotify,
    dump_response: bool = False,
    proxy: Optional[str] = None,
    timeout: int = 60,
    max_workers: int = DEFAULT_MAX_WORKERS,
    retries: int = DEFAULT_RETRIES,
) -> dict[str, dict[str, str | QueryResult]]:
    """Run Sherlock Analysis.

    Checks for existence of username on various social media sites.

    Keyword Arguments:
    username               -- String indicating username that report
                              should be created against.
    site_data              -- Dictionary containing all of the site data.
                              It is not modified.
    query_notify           -- Object with base type of QueryNotify().
                              This will be used to notify the caller about
                              query results.
    proxy                  -- String indicating the proxy URL
    timeout                -- Time in seconds to wait before timing out request.
                              Default is 60 seconds.
    max_workers            -- Number of concurrent requests. Default 20.
    retries                -- Retries for connection errors, timeouts and
                              HTTP 429/502/503/504. Default 1.

    Return Value:
    Dictionary containing results from report. Key of dictionary is the name
    of the social network site, and the value is another dictionary with
    the following keys:
        url_main:      URL of main site.
        url_user:      URL of user on site (if account exists).
        status:        QueryResult() object indicating results of test for
                       account existence.
        http_status:   HTTP status code of query which checked for existence on
                       site.
        response_text: Text that came back from request.  May be None if
                       there was an HTTP error when checking for existence.
    """

    # Notify caller that we are starting the query.
    query_notify.start(username)

    # Create multi-threaded session for all requests.
    session = build_session(max(1, min(max_workers, len(site_data) or 1)), retries)

    # A user agent is needed because some sites don't return the correct
    # information since they think that we are bots (Which we actually are...)
    base_headers = {"User-Agent": DEFAULT_USER_AGENT}
    proxies = {"http": proxy, "https": proxy} if proxy is not None else None

    # Results from analysis of all sites
    results_total = {}
    # Pending requests, kept here rather than written into site_data.
    futures = {}

    try:
        # First create futures for all requests. This allows for the requests to run in parallel
        for social_network, net_info in site_data.items():
            # Results from analysis of this specific site
            results_site = {"url_main": net_info.get("urlMain")}
            results_total[social_network] = results_site

            headers = dict(base_headers)
            if "headers" in net_info:
                # Override/append any extra headers required by a given site.
                headers.update(net_info["headers"])

            # URL of user on site (if it exists)
            url = interpolate_string(net_info["url"], username.replace(' ', '%20'))

            # Don't make request if username is invalid for the site
            regex_check = net_info.get("regexCheck")
            if regex_check and re.search(regex_check, username) is None:
                # No need to do the check at the site: this username is not allowed.
                results_site["status"] = QueryResult(
                    username, social_network, url, QueryStatus.ILLEGAL
                )
                results_site["url_user"] = ""
                results_site["http_status"] = ""
                results_site["response_text"] = ""
                query_notify.update(results_site["status"])
                continue

            results_site["url_user"] = url
            url_probe = net_info.get("urlProbe")
            request_method = net_info.get("request_method")
            request_payload = net_info.get("request_payload")

            if request_method is not None:
                if request_method not in ("GET", "HEAD", "POST", "PUT"):
                    raise RuntimeError(f"Unsupported request_method for {url}")
            elif net_info["errorType"] == "status_code":
                # In most cases when we are detecting by status code,
                # it is not necessary to get the entire body:  we can
                # detect fine with just the HEAD response.
                request_method = "HEAD"
            else:
                # Either this detect method needs the content associated
                # with the GET response, or this specific website will
                # not respond properly unless we request the whole page.
                request_method = "GET"

            if request_payload is not None:
                request_payload = interpolate_string(request_payload, username)

            if url_probe is None:
                # Probe URL is normal one seen by people out on the web.
                url_probe = url
            else:
                # There is a special URL for probing existence separate
                # from where the user profile normally can be found.
                url_probe = interpolate_string(url_probe, username)

            # Site forwards request to a different URL if username not
            # found.  Disallow the redirect so we can capture the
            # http status from the original URL request.
            allow_redirects = net_info["errorType"] != "response_url"

            # This future starts running the request in a new thread, doesn't block the main thread
            futures[social_network] = session.request(
                request_method,
                url_probe,
                headers=headers,
                proxies=proxies,
                allow_redirects=allow_redirects,
                timeout=timeout,
                json=request_payload,
            )

        # Collect results in manifest order.
        for social_network, net_info in site_data.items():
            results_site = results_total[social_network]
            if social_network not in futures:
                # We have already determined the user doesn't exist here
                continue
            url = results_site.get("url_user")

            # Get the expected error type
            error_type = net_info["errorType"]
            if isinstance(error_type, str):
                error_type: list[str] = [error_type]

            r, error_text, _exception_text = get_response(
                request_future=futures[social_network], error_type=error_type, social_network=social_network
            )

            # Get response time for response of our request.
            response_time = getattr(r, "elapsed", None)

            # Attempt to get request information
            try:
                http_status = r.status_code
            except Exception:
                http_status = "?"
            try:
                response_text = r.text.encode(r.encoding or "UTF-8")
            except Exception:
                response_text = ""

            if error_text is not None:
                query_status, error_context = QueryStatus.UNKNOWN, error_text
            else:
                query_status, error_context = classify_response(r, net_info, error_type)

            if dump_response:
                print("+++++++++++++++++++++")
                print(f"TARGET NAME   : {social_network}")
                print(f"USERNAME      : {username}")
                print(f"TARGET URL    : {url}")
                print(f"TEST METHOD   : {error_type}")
                if "errorCode" in net_info:
                    print(f"STATUS CODES  : {net_info['errorCode']}")
                print("Results...")
                if r is not None:
                    print(f"RESPONSE CODE : {r.status_code}")
                if "errorMsg" in net_info:
                    print(f"ERROR TEXT    : {net_info['errorMsg']}")
                print(">>>>> BEGIN RESPONSE TEXT")
                try:
                    print(r.text)
                except Exception:
                    pass
                print("<<<<< END RESPONSE TEXT")
                print("VERDICT       : " + str(query_status))
                print("+++++++++++++++++++++")

            # Notify caller about results of query.
            result: QueryResult = QueryResult(
                username=username,
                site_name=social_network,
                site_url_user=url,
                status=query_status,
                query_time=response_time,
                context=error_context,
            )
            query_notify.update(result)

            # Save status of request
            results_site["status"] = result

            # Save results from request
            results_site["http_status"] = http_status
            results_site["response_text"] = response_text
    finally:
        # Cancel anything still queued (e.g. on Ctrl-C) and release threads
        # and sockets instead of leaking one pool per username.
        for future in futures.values():
            future.cancel()
        session.close()

    return results_total


def timeout_check(value):
    """Check Timeout Argument.

    Checks timeout for validity.

    Keyword Arguments:
    value                  -- Time in seconds to wait before timing out request.

    Return Value:
    Floating point number representing the time (in seconds) that should be
    used for the timeout.

    NOTE:  Will raise an exception if the timeout in invalid.
    """

    float_value = float(value)

    if float_value <= 0:
        raise ArgumentTypeError(
            f"Invalid timeout value: {value}. Timeout must be a positive number."
        )

    return float_value


def positive_int(value):
    """argparse type: integer >= 1."""
    int_value = int(value)
    if int_value < 1:
        raise ArgumentTypeError(f"Invalid value: {value}. Must be at least 1.")
    return int_value


def non_negative_int(value):
    """argparse type: integer >= 0."""
    int_value = int(value)
    if int_value < 0:
        raise ArgumentTypeError(f"Invalid value: {value}. Must be 0 or more.")
    return int_value


def parse_version(version: str) -> tuple[int, ...]:
    """'v0.16.2' -> (0, 16, 2). Non-numeric parts (e.g. 'rc1') are ignored."""
    parts = []
    for piece in version.lstrip("vV").split("."):
        digits = re.match(r"\d+", piece)
        if digits is None:
            break
        parts.append(int(digits.group()))
    return tuple(parts)


def check_for_update(verbose: bool = False) -> None:
    """Tell the user when a newer release exists. Never fails the run."""
    try:
        latest_release_json = json_loads(requests.get(forge_api_latest_release, timeout=5).text)
        latest_remote_tag = latest_release_json["tag_name"]
        # Only announce a strictly newer release: a development build ahead
        # of the last tag used to be told to "update" to an older version.
        if parse_version(latest_remote_tag) > parse_version(__version__):
            print(
                f"Update available! {__version__} --> {latest_remote_tag.lstrip('vV')}"
                f"\n{latest_release_json['html_url']}"
            )
    except Exception as error:
        # Offline or rate-limited by the GitHub API: not worth a line of noise.
        if verbose:
            print(f"A problem occurred while checking for an update: {error}")


def handler(signal_received, frame):
    """Exit gracefully without throwing errors

    Source: https://www.devdungeon.com/content/python-catch-sigint-ctrl-c
    """
    # 128 + SIGINT, the conventional status for "interrupted by the user",
    # so scripts can tell a cancelled run from a completed one.
    sys.exit(130)


def main():
    parser = ArgumentParser(
        formatter_class=RawDescriptionHelpFormatter,
        description=f"{__longname__} (Version {__version__})",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"{__shortname__} v{__version__}",
        help="Display version information and dependencies.",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        "-d",
        "--debug",
        action="store_true",
        dest="verbose",
        default=False,
        help="Display extra debugging information and metrics.",
    )
    parser.add_argument(
        "--folderoutput",
        "-fo",
        dest="folderoutput",
        help="If using multiple usernames, the output of the results will be saved to this folder.",
    )
    parser.add_argument(
        "--output",
        "-o",
        dest="output",
        help="If using single username, the output of the result will be saved to this file.",
    )
    parser.add_argument(
        "--csv",
        action="store_true",
        dest="csv",
        default=False,
        help="Create Comma-Separated Values (CSV) File.",
    )
    parser.add_argument(
        "--xlsx",
        action="store_true",
        dest="xlsx",
        default=False,
        help="Create the standard file for the modern Microsoft Excel spreadsheet (xlsx).",
    )
    parser.add_argument(
        "--site",
        action="append",
        metavar="SITE_NAME",
        dest="site_list",
        default=[],
        help="Limit analysis to just the listed sites. Add multiple options to specify more than one site.",
    )
    parser.add_argument(
        "--proxy",
        "-p",
        metavar="PROXY_URL",
        action="store",
        dest="proxy",
        default=None,
        help="Make requests over a proxy. e.g. socks5://127.0.0.1:1080",
    )
    parser.add_argument(
        "--dump-response",
        action="store_true",
        dest="dump_response",
        default=False,
        help="Dump the HTTP response to stdout for targeted debugging.",
    )
    parser.add_argument(
        "--json",
        "-j",
        metavar="JSON_FILE",
        dest="json_file",
        default=None,
        help="Load data from a JSON file or an online, valid, JSON file. Upstream PR numbers also accepted.",
    )
    parser.add_argument(
        "--timeout",
        action="store",
        metavar="TIMEOUT",
        dest="timeout",
        type=timeout_check,
        default=60,
        help="Time (in seconds) to wait for response to requests (Default: 60)",
    )
    parser.add_argument(
        "--print-all",
        action="store_true",
        dest="print_all",
        default=False,
        help="Output sites where the username was not found.",
    )
    parser.add_argument(
        "--print-found",
        action="store_true",
        dest="print_found",
        default=True,
        help="Output sites where the username was found (also if exported as file).",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        dest="no_color",
        default=False,
        help="Don't color terminal output",
    )
    parser.add_argument(
        "username",
        nargs="+",
        metavar="USERNAMES",
        action="store",
        help="One or more usernames to check with social networks. Check similar usernames using {?} (replace to '_', '-', '.').",
    )
    parser.add_argument(
        "--browse",
        "-b",
        action="store_true",
        dest="browse",
        default=False,
        help="Browse to all results on default browser.",
    )

    parser.add_argument(
        "--local",
        "-l",
        action="store_true",
        default=False,
        help="Force the use of the local data.json file.",
    )

    parser.add_argument(
        "--nsfw",
        action="store_true",
        default=False,
        help="Include checking of NSFW sites from default list.",
    )

    parser.add_argument(
        "--txt",
        action="store_true",
        dest="output_txt",
        default=False,
        help="Enable creation of a txt file",
    )

    parser.add_argument(
        "--ignore-exclusions",
        action="store_true",
        dest="ignore_exclusions",
        default=False,
        help="Ignore upstream exclusions (may return more false positives)",
    )

    parser.add_argument(
        "--export-json",
        action="store_true",
        dest="export_json",
        default=False,
        help="Create a JSON report with every site's status, HTTP code, timing and error context.",
    )

    parser.add_argument(
        "--html",
        action="store_true",
        dest="html",
        default=False,
        help="Create a self-contained HTML report (works offline, no external assets).",
    )

    parser.add_argument(
        "--retries",
        action="store",
        metavar="N",
        dest="retries",
        type=non_negative_int,
        default=DEFAULT_RETRIES,
        help=f"Retries for connection errors, timeouts and HTTP 429/502/503/504 (Default: {DEFAULT_RETRIES})",
    )

    parser.add_argument(
        "--max-workers",
        action="store",
        metavar="N",
        dest="max_workers",
        type=positive_int,
        default=DEFAULT_MAX_WORKERS,
        help=f"Number of sites queried at the same time (Default: {DEFAULT_MAX_WORKERS})",
    )

    parser.add_argument(
        "--no-update-check",
        action="store_true",
        dest="no_update_check",
        default=bool(os.environ.get("SHERLOCK_NO_UPDATE_CHECK")),
        help="Skip the check for a newer release (also: SHERLOCK_NO_UPDATE_CHECK=1).",
    )

    args = parser.parse_args()

    # If the user presses CTRL-C, exit gracefully without throwing errors
    signal.signal(signal.SIGINT, handler)

    # Check for newer version of Sherlock. If it exists, let the user know about it
    if not args.no_update_check:
        check_for_update(verbose=args.verbose)

    # Make prompts
    if args.proxy is not None:
        print("Using the proxy: " + args.proxy)

    if args.no_color:
        # Disable color output.
        init(strip=True, convert=False)
    else:
        # Enable color output.
        init(autoreset=True)

    # Check if both output methods are entered as input.
    if args.output is not None and args.folderoutput is not None:
        print("You can only use one of the output methods.")
        sys.exit(1)

    # Check validity for single username output.
    if args.output is not None and len(args.username) != 1:
        print("You can only use --output with a single username")
        sys.exit(1)

    # Create object with all information about sites we are aware of.
    try:
        if args.local:
            sites = SitesInformation(
                os.path.join(os.path.dirname(__file__), "resources/data.json"),
                honor_exclusions=False,
            )
        else:
            json_file_location = args.json_file
            if args.json_file:
                # If --json parameter is a number, interpret it as a pull request number
                if args.json_file.isnumeric():
                    pull_number = args.json_file
                    pull_url = f"https://api.github.com/repos/sherlock-project/sherlock/pulls/{pull_number}"
                    pull_request_raw = requests.get(pull_url, timeout=10).text
                    pull_request_json = json_loads(pull_request_raw)

                    # Check if it's a valid pull request
                    if "message" in pull_request_json:
                        print(f"ERROR: Pull request #{pull_number} not found.")
                        sys.exit(1)

                    head_commit_sha = pull_request_json["head"]["sha"]
                    json_file_location = f"https://raw.githubusercontent.com/sherlock-project/sherlock/{head_commit_sha}/sherlock_project/resources/data.json"

            sites = SitesInformation(
                data_file_path=json_file_location,
                honor_exclusions=not args.ignore_exclusions,
                do_not_exclude=args.site_list,
            )
    except Exception as error:
        print(f"ERROR:  {error}")
        sys.exit(1)

    if not args.nsfw:
        sites.remove_nsfw_sites(do_not_remove=args.site_list)

    # Create original dictionary from SitesInformation() object.
    # Eventually, the rest of the code will be updated to use the new object
    # directly, but this will glue the two pieces together.
    site_data_all = {site.name: site.information for site in sites}
    if args.site_list == []:
        # Not desired to look at a sub-set of sites
        site_data = site_data_all
    else:
        # User desires to selectively run queries on a sub-set of the site list.
        # Make sure that the sites are supported & build up pruned site database.
        site_data = {}
        site_missing = []
        for site in args.site_list:
            counter = 0
            for existing_site in site_data_all:
                if site.lower() == existing_site.lower():
                    site_data[existing_site] = site_data_all[existing_site]
                    counter += 1
            if counter == 0:
                # Build up list of sites not supported for future error message.
                site_missing.append(f"'{site}'")

        if site_missing:
            print(f"Error: Desired sites not found: {', '.join(site_missing)}.")

        if not site_data:
            sys.exit(1)

    # Create notify object for query results.
    query_notify = QueryNotifyPrint(
        result=None, verbose=args.verbose, print_all=args.print_all, browse=args.browse
    )

    # Run report on all specified users.
    all_usernames = []
    for username in args.username:
        if check_for_parameter(username):
            for name in multiple_usernames(username):
                all_usernames.append(name)
        else:
            all_usernames.append(username)
    only_found = args.print_found and not args.print_all
    for username in all_usernames:
        results = sherlock(
            username,
            site_data,
            query_notify,
            dump_response=args.dump_response,
            proxy=args.proxy,
            timeout=args.timeout,
            max_workers=args.max_workers,
            retries=args.retries,
        )

        folder = args.folderoutput
        if args.output_txt:
            export.write_txt(export.output_path(username, "txt", folder, args.output), results)
        if args.csv:
            export.write_csv(export.output_path(username, "csv", folder), username, results, only_found)
        if args.xlsx:
            # Previously always written to the current directory, ignoring
            # --folderoutput, and with a broken response-time column.
            export.write_xlsx(export.output_path(username, "xlsx", folder), username, results, only_found)
        if args.export_json:
            export.write_json(export.output_path(username, "json", folder), username, results)
        if args.html:
            export.write_html(export.output_path(username, "html", folder), username, results)

        print()
    query_notify.finish()


if __name__ == "__main__":
    main()
