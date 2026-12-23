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

import csv
import math
import threading
import signal
import pandas as pd
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
import os
import re
from urllib.parse import quote, urlparse
from argparse import ArgumentParser, RawDescriptionHelpFormatter
from difflib import get_close_matches
from json import loads as json_loads
from typing import Optional, Sequence, Union

import requests
import urllib3
from requests_futures.sessions import FuturesSession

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
from sherlock_project.proxies import (  # noqa: F401  (redaction is imported for callers of this module)
    ProxyPool,
    ProxySpec,
    ProxySpecError,
    load_proxy_pool,
    load_proxy_specs,
    parse_proxy,
    redact_proxy_credentials,
    unique_specs,
)
from colorama import init, Fore, Style
from argparse import ArgumentTypeError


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
        if hooks is None:
            hooks = {}
        total_elapsed = 0.0

        def response_time(resp, *args, **kwargs):
            """Response Time Hook.

            Keyword Arguments:
            resp                   -- Response object.
            args                   -- Arguments.
            kwargs                 -- Keyword arguments.

            Return Value:
            Nothing.
            """
            # requests sets resp.elapsed for each hop, timed from when the
            # worker actually sends it, so time spent waiting in the thread
            # pool queue is not counted. Sum the hops to cover redirects.
            nonlocal total_elapsed
            total_elapsed += resp.elapsed.total_seconds()
            resp.elapsed = total_elapsed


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
    except requests.exceptions.Timeout as errt:
        error_context = "Timeout Error"
        exception_text = str(errt)
    except requests.exceptions.ConnectionError as errc:
        error_context = "Error Connecting"
        exception_text = str(errc)
    except requests.exceptions.RequestException as err:
        error_context = "Unknown Error"
        exception_text = str(err)
    except urllib3.exceptions.LocationParseError as err:
        # Raised when the username produces an unresolvable URL (e.g. "alice."
        # yields the host "alice..empretienda.com.ar"). requests does not wrap
        # this exception, so without this handler a single invalid site would
        # crash the entire run.
        error_context = "Invalid URL"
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


def safe_result_filename(username: str) -> str:
    """Reduce a username to a single, safe filename component.

    Result files are named after the username, so a username containing path
    separators (for example "../poc" or an absolute path) would otherwise make
    the result file escape the output folder. Both "/" and "\\" are treated as
    separators on every platform. ":" is replaced, because on Windows "D:name"
    points to another drive and "name:x" to an alternate data stream.

    Raises ValueError if nothing usable remains (e.g. "..", "." or "a/").
    """
    filename = username.replace("\\", "/").split("/")[-1].replace(":", "_")
    if filename in ("", ".", "..") or "\x00" in filename:
        raise ValueError(f"username {username!r} cannot be used to name a result file")
    return filename


def url_host_is_valid(url: str) -> bool:
    """Return False when the host name of url cannot be a valid DNS name.

    Each dot-separated label must be 1-63 characters long and the whole name
    at most 253 characters, otherwise urllib3 refuses to connect with
    LocationParseError ("label empty or too long").
    """
    try:
        host = urlparse(url).hostname
    except ValueError:
        # For example "[" or "]" in a username that is part of the host name.
        return False
    # "%" means the username put an encoded character in the host name.
    if not host or "%" in host:
        return False
    if len(host) > 253:
        return False
    return all(0 < len(label) <= 63 for label in host.split("."))


def check_for_parameter(username):
    """checks if {?} exists in the username
    if exist it means that sherlock is looking for more multiple username"""
    return "{?}" in username


checksymbols = ["_", "-", "."]


def read_input_file(path):
    if path == "-":
        text = sys.stdin.read()
    else:
        with open(path, encoding="utf-8") as input_file:
            text = input_file.read()

    usernames = []
    for line in text.removeprefix("\ufeff").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            usernames.append(line)
    return usernames


def merge_usernames(*groups):
    return list(dict.fromkeys(name for group in groups for name in group))


def multiple_usernames(username):
    """replace the parameter with with symbols and return a list of usernames"""
    allUsernames = []
    for i in checksymbols:
        allUsernames.append(username.replace("{?}", i))
    return allUsernames


def check_message_query_status(response_text, errors, status_code) -> QueryStatus:
    """Determine the query status for a "message"-type site.

    The absence of the "not found" message is only meaningful when the server
    actually answered the request. On a server error (HTTP 5xx), a rate limit
    (HTTP 429) or a refusal (HTTP 403) the body cannot be trusted, so the status
    is UNKNOWN rather than a false CLAIMED.
    """
    if isinstance(errors, str):
        errors = [errors]
    if any(error in response_text for error in errors):
        return QueryStatus.AVAILABLE
    # 429 Too Many Requests: the body is a rate-limit notice, not the
    # profile page, so a missing "not found" marker proves nothing.
    # 403 Forbidden: a block page is not the profile page either.
    if status_code >= 500 or status_code in (403, 429):
        return QueryStatus.UNKNOWN
    return QueryStatus.CLAIMED


def server_did_not_answer(status_code, error_codes=None) -> bool:
    """Return True for a rate limit (HTTP 429) or server error (HTTP 5xx).

    Such a response says nothing about the username, unless the site lists the
    code in errorCode as its answer for a missing user.
    """
    if error_codes is not None and status_code in error_codes:
        return False
    return status_code == 429 or 500 <= status_code < 600


def proxy_check(value):
    """Validate a --proxy argument at parse time."""
    try:
        return parse_proxy(value)
    except ProxySpecError as error:
        # ArgumentTypeError keeps the message, which a bare ValueError loses
        # inside argparse.
        raise ArgumentTypeError(str(error)) from error


def proxy_file_check(value):
    """Read and validate a --proxy-file argument at parse time."""
    try:
        return load_proxy_specs(file_path=value)
    except ProxySpecError as error:
        raise ArgumentTypeError(str(error)) from error


def _as_proxy_pool(proxy, proxies) -> Optional[ProxyPool]:
    """Return the proxies of a run as one pool, or None when none were given.

    Raises ProxySpecError if any definition is unusable, so a typo is reported
    once before the run instead of failing every site with a proxy error.
    """
    if isinstance(proxy, ProxyPool):
        return proxy
    values = []
    if proxy is not None:
        values.extend([proxy] if isinstance(proxy, str) else list(proxy))
    if proxies:
        values.extend(proxies)
    if not values:
        return None
    return load_proxy_pool(values)


def sherlock(
    username: str,
    site_data: dict[str, dict[str, str]],
    query_notify: QueryNotify,
    dump_response: bool = False,
    proxy: Optional[Union[str, Sequence[str], ProxyPool]] = None,
    timeout: int = 60,
    proxies: Optional[Sequence[str]] = None,
) -> dict[str, dict[str, str | QueryResult]]:
    """Run Sherlock Analysis.

    Checks for existence of username on various social media sites.

    Keyword Arguments:
    username               -- String indicating username that report
                              should be created against.
    site_data              -- Dictionary containing all of the site data.
    query_notify           -- Object with base type of QueryNotify().
                              This will be used to notify the caller about
                              query results.
    proxy                  -- A proxy URL, a sequence of proxy URLs, or a
                              ProxyPool.  With more than one proxy the
                              requests of the run are rotated over them.
    timeout                -- Time in seconds to wait before timing out request.
                              Default is 60 seconds.
    proxies                -- Further proxy URLs to rotate over, in addition
                              to proxy.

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

    # Build the pool before any request is made: a bad proxy definition is
    # then one clear error instead of a Proxy Error on every site.
    proxy_pool = _as_proxy_pool(proxy, proxies)

    # Notify caller that we are starting the query.
    query_notify.start(username)

    # Limit number of workers to 20.
    # This is probably vastly overkill.
    max_workers = min(20, max(1, len(site_data)))

    with requests.session() as underlying_session, SherlockFuturesSession(
        max_workers=max_workers, session=underlying_session
    ) as session:
        return _sherlock_queries(
            username, site_data, query_notify, dump_response, proxy_pool, timeout, session
        )


def _sherlock_queries(
    username: str,
    site_data: dict[str, dict[str, str]],
    query_notify: QueryNotify,
    dump_response: bool,
    proxy_pool: Optional[ProxyPool],
    timeout: int,
    session: SherlockFuturesSession,
) -> dict[str, dict[str, str | QueryResult]]:
    # Results from analysis of all sites
    results_total = {}
    request_futures = {}

    # Which proxy each site's request went through, so a failure can be
    # attributed to the proxy that caused it.
    proxy_used: dict[str, ProxySpec] = {}

    head_fallbacks = {}

    # First create futures for all requests. This allows for the requests to run in parallel
    for social_network, net_info in site_data.items():
        # Results from analysis of this specific site
        results_site = {"url_main": net_info.get("urlMain")}

        # Record URL of main site

        # A user agent is needed because some sites don't return the correct
        # information since they think that we are bots (Which we actually are...)
        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:129.0) Gecko/20100101 Firefox/129.0",
        }

        if "headers" in net_info:
            # Override/append any extra headers required by a given site.
            headers.update(net_info["headers"])

        # URL of user on site (if it exists)
        # Encode it, so that "?", "#" or "/" in a username cannot turn the URL
        # into that of another user and give a false positive.
        encoded_username = quote(username, safe="")
        url = interpolate_string(net_info["url"], encoded_username)

        # Don't make request if username is invalid for the site
        # An empty username is invalid for every site, even if the site's
        # regexCheck happens to match it or the site has no regexCheck at all
        regex_check = net_info.get("regexCheck")
        # A username can also produce a URL whose host name is not valid
        # (e.g. "alice." or a 70 character name on https://{}.example.com).
        # urllib3 raises LocationParseError for those, so skip them as
        # illegal for this site instead of sending the request (#2970).
        if username == "" or (
            regex_check and re.search(regex_check, username) is None
        ) or not url_host_is_valid(url) or (
            net_info.get("urlProbe") is not None
            and not url_host_is_valid(interpolate_string(net_info["urlProbe"], encoded_username))
        ):
            # No need to do the check at the site: this username is not allowed.
            results_site["status"] = QueryResult(
                username, social_network, url, QueryStatus.ILLEGAL
            )
            results_site["url_user"] = ""
            results_site["http_status"] = ""
            results_site["response_text"] = ""
            query_notify.update(results_site["status"])
        else:
            # URL of user on site (if it exists)
            results_site["url_user"] = url
            url_probe = net_info.get("urlProbe")
            request_method = net_info.get("request_method")
            request_payload = net_info.get("request_payload")
            request = None

            # `errorType` is either one detection method or a list of them
            # (data.schema.json allows both).  Normalise it once so the two
            # checks below cannot disagree about a site that declares the list
            # form.
            error_types = net_info["errorType"]
            if isinstance(error_types, str):
                error_types = [error_types]

            if request_method is not None:
                if request_method == "GET":
                    request = session.get
                elif request_method == "HEAD":
                    request = session.head
                elif request_method == "POST":
                    request = session.post
                elif request_method == "PUT":
                    request = session.put
                else:
                    raise RuntimeError(f"Unsupported request_method for {url}")

            if request_payload is not None:
                request_payload = interpolate_string(request_payload, username)

            if url_probe is None:
                # Probe URL is normal one seen by people out on the web.
                url_probe = url
            else:
                # There is a special URL for probing existence separate
                # from where the user profile normally can be found.
                url_probe = interpolate_string(url_probe, encoded_username)

            if request is None:
                if error_types == ["status_code"]:
                    # In most cases when we are detecting by status code,
                    # it is not necessary to get the entire body:  we can
                    # detect fine with just the HEAD response.
                    request = session.head
                else:
                    # Either this detect method needs the content associated
                    # with the GET response, or this specific website will
                    # not respond properly unless we request the whole page.
                    request = session.get

            if "response_url" in error_types:
                # Site forwards request to a different URL if username not
                # found.  Disallow the redirect so we can capture the
                # http status from the original URL request.
                allow_redirects = False
            else:
                # Allow whatever redirect that the site wants to do.
                # The final result of the request will be what is available.
                allow_redirects = True

            # This future starts running the request in a new thread, doesn't block the main thread
            request_kwargs = {
                "headers": headers,
                "allow_redirects": allow_redirects,
                "timeout": timeout,
                "json": request_payload,
            }
            if proxy_pool is not None:
                # One proxy per request.  The pool rotates, so a run over a
                # long site list is spread over every proxy it was given.
                proxy_used[social_network] = proxy_pool.next()
                request_kwargs["proxies"] = proxy_used[social_network].proxies
            future = request(url=url_probe, **request_kwargs)

            if request == session.head and request_method is None:
                head_fallbacks[social_network] = (url_probe, request_kwargs)

            # Store future in data for access later
            request_futures[social_network] = future

        # Add this site's results into final dictionary with all the other results.
        results_total[social_network] = results_site

    # Open the file containing account links
    for social_network, net_info in site_data.items():
        # Retrieve results again
        results_site = results_total.get(social_network)

        # Retrieve other site information again
        url = results_site.get("url_user")
        status = results_site.get("status")
        if status is not None:
            # We have already determined the user doesn't exist here
            continue

        # Get the expected error type
        error_type = net_info["errorType"]
        if isinstance(error_type, str):
            error_type: list[str] = [error_type]

        # Retrieve future and ensure it has finished
        future = request_futures[social_network]
        r, error_text, exception_text = get_response(
            request_future=future, error_type=error_type, social_network=social_network
        )

        if (
            social_network in head_fallbacks
            and r is not None
            and r.status_code in (405, 501)
        ):
            url_probe, request_kwargs = head_fallbacks[social_network]
            r, error_text, exception_text = get_response(
                request_future=session.get(url=url_probe, **request_kwargs),
                error_type=error_type,
                social_network=social_network,
            )

        # Tell the pool how the proxy it handed out did.  A proxy that keeps
        # failing to connect is taken out of rotation, so one dead entry does
        # not fail the remaining sites.  A site that merely times out is not
        # counted against the proxy.
        proxy_spec = proxy_used.get(social_network)
        if proxy_spec is not None:
            proxy_pool.report(
                proxy_spec,
                ok=error_text not in ("Proxy Error", "Error Connecting"),
            )

        # Get response time for response of our request.
        try:
            response_time = r.elapsed
        except AttributeError:
            response_time = None

        # Attempt to get request information
        try:
            http_status = r.status_code
        except Exception:
            http_status = "?"
        try:
            response_text = r.text.encode(r.encoding or "UTF-8")
        except Exception:
            response_text = ""

        query_status = QueryStatus.UNKNOWN
        error_context = None

        # As WAFs advance and evolve, they will occasionally block Sherlock and
        # lead to false positives and negatives. Fingerprints should be added
        # here to filter results that fail to bypass WAFs. Fingerprints should
        # be highly targeted. Comment at the end of each fingerprint to
        # indicate target and date fingerprinted.
        WAFHitMsgs = [
            r'.loading-spinner{visibility:hidden}body.no-js .challenge-running{display:none}body.dark{background-color:#222;color:#d9d9d9}body.dark a{color:#fff}body.dark a:hover{color:#ee730a;text-decoration:underline}body.dark .lds-ring div{border-color:#999 transparent transparent}body.dark .font-red{color:#b20f03}body.dark', # 2024-05-13 Cloudflare
            r'<span id="challenge-error-text">', # 2024-11-11 Cloudflare error page
            r'AwsWafIntegration.forceRefreshToken', # 2024-11-11 Cloudfront (AWS)
            r'{return l.onPageView}}),Object.defineProperty(r,"perimeterxIdentifiers",{enumerable:', # 2024-04-09 PerimeterX / Human Security
            r'name="jsc_token"', # 2026-11-08 Reddit JS challenge page (#3183)
            r"fetch('/validate-captcha', {", # 2026-11-17 DDoS-Guard captcha page, baby.ru (#3236)
            r'Client does not have access rights to the content so server is rejecting to give proper response.', # 2026-11-10 DDoS-Guard 403 page, AniWorld (#3202)
            r'SlardarWAF', # 2025-05-17 TikTok SlardarWAF / ByteDance (#2958)
            r'<title>Client Challenge</title>', # 2026-11-10 bot challenge page served with HTTP 200, Houzz (#3224)
            r'window.POW_CHALLENGE_DATA=', # 2026-12-21 proof-of-work page served with HTTP 202, Airliners and fixya
            r'<h1>Just a moment...</h1>', # 2026-12-21 bot check page served with HTTP 200, Realmeye
            r'<title>Security Verification</title>', # 2026-12-21 bot check page served with HTTP 200, Apple Developer
            r'onload="onCaptchaScriptLoaded()"', # 2026-12-21 Yandex SmartCaptcha page served with HTTP 200, igromania
        ]

        WAFHitHeaders = {
            "cf-mitigated": "challenge", # 2026-04-05 Cloudflare challenge header on HEAD/GET
        }

        if error_text is not None:
            error_context = error_text
            # With several proxies in play, "Proxy Error" alone does not say
            # which one is at fault.  The redacted form keeps the credentials
            # out of the result file.
            if proxy_spec is not None and error_text in ("Proxy Error", "Error Connecting"):
                error_context = f"{error_text} via {proxy_spec.redacted}"

        elif any(hitMsg in r.text for hitMsg in WAFHitMsgs):
            query_status = QueryStatus.WAF

        elif any(
            (getattr(r, "headers", None) or {}).get(header_name, "").lower() == expected_value
            for header_name, expected_value in WAFHitHeaders.items()
        ):
            query_status = QueryStatus.WAF

        else:
            if any(errtype not in ["message", "status_code", "response_url"] for errtype in error_type):
                error_context = f"Unknown error type '{error_type}' for {social_network}"
                query_status = QueryStatus.UNKNOWN
            else:
                error_codes = net_info.get("errorCode")
                # Type consistency, allowing for both singlets and lists in manifest
                if isinstance(error_codes, int):
                    error_codes = [error_codes]
                no_answer = server_did_not_answer(r.status_code, error_codes)

                if "message" in error_type:
                    query_status = check_message_query_status(
                        r.text, net_info.get("errorMsg"), r.status_code
                    )
                    # A site that also checks the status code must not turn
                    # this refusal into "not found", unless it lists the code.
                    if r.status_code == 403 and 403 not in (error_codes or []):
                        no_answer = True

                if "status_code" in error_type and query_status is not QueryStatus.AVAILABLE:
                    query_status = QueryStatus.CLAIMED

                    if error_codes is not None and r.status_code in error_codes:
                        query_status = QueryStatus.AVAILABLE
                    elif no_answer:
                        query_status = QueryStatus.UNKNOWN
                    elif r.status_code >= 300 or r.status_code < 200:
                        query_status = QueryStatus.AVAILABLE

                if "response_url" in error_type and query_status is not QueryStatus.AVAILABLE:
                    # For this detection method, we have turned off the redirect.
                    # So, there is no need to check the response URL: it will always
                    # match the request.  Instead, we will ensure that the response
                    # code indicates that the request was successful (i.e. no 404, or
                    # forward to some odd redirect).
                    if 200 <= r.status_code < 300:
                        query_status = QueryStatus.CLAIMED
                    elif no_answer:
                        query_status = QueryStatus.UNKNOWN
                    else:
                        query_status = QueryStatus.AVAILABLE

        if dump_response:
            print("+++++++++++++++++++++")
            print(f"TARGET NAME   : {social_network}")
            print(f"USERNAME      : {username}")
            print(f"TARGET URL    : {url}")
            print(f"TEST METHOD   : {error_type}")
            try:
                print(f"STATUS CODES  : {net_info['errorCode']}")
            except KeyError:
                pass
            print("Results...")
            try:
                print(f"RESPONSE CODE : {r.status_code}")
            except Exception:
                pass
            try:
                print(f"ERROR TEXT    : {net_info['errorMsg']}")
            except KeyError:
                pass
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

        # Add this site's results into final dictionary with all of the other results.
        results_total[social_network] = results_site
    return results_total


def timeout_check(value):
    """Check Timeout Argument.

    Checks timeout for validity. The timeout must be a finite, positive
    number.

    Keyword Arguments:
    value                  -- Time in seconds to wait before timing out request.

    Return Value:
    Floating point number representing the time (in seconds) that should be
    used for the timeout.

    NOTE:  Will raise an exception if the timeout in invalid.
    """

    try:
        float_value = float(value)
    except (TypeError, ValueError) as exc:
        raise ArgumentTypeError(
            f"Invalid timeout value: {value}. Timeout must be a positive number."
        ) from exc

    if not math.isfinite(float_value) or float_value <= 0:
        raise ArgumentTypeError(
            f"Invalid timeout value: {value}. Timeout must be a finite, positive number."
        )

    # Values above the platform's maximum wait time (about 292 years) make
    # socket.settimeout() raise OverflowError deep inside urllib3, which
    # would crash the whole run instead of being reported per site.
    if float_value > threading.TIMEOUT_MAX:
        raise ArgumentTypeError(
            f"Invalid timeout value: {value}. Timeout must not exceed "
            f"{int(threading.TIMEOUT_MAX)} seconds."
        )

    return float_value


def handler(signal_received, frame):
    """Exit immediately and quietly on Ctrl-C (SIGINT).

    Requests run in non-daemon ThreadPoolExecutor workers. A plain sys.exit()
    makes the interpreter join those threads at shutdown, so Sherlock keeps
    running until every in-flight request finishes or times out (up to
    --timeout seconds, 60 by default), and Python 3.13+ also prints a
    "Exception ignored on threading shutdown" traceback on a second Ctrl-C.
    Flush what has been printed so far and leave without waiting (#2756).

    Source: https://www.devdungeon.com/content/python-catch-sigint-ctrl-c
    """
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(130)


def pull_request_manifest_url(status_code: int, payload) -> str:
    """Return the raw manifest URL for a GitHub pull request API response.

    HTTP 404 means that pull request does not exist.
    Any other non-200 response is a fetch failure. GitHub puts rate-limit
    and authentication errors in a ``message`` field, so that field alone
    does not mean the pull request is missing.
    """
    if status_code == 404:
        raise LookupError(f"HTTP {status_code}")

    if status_code != 200 or not isinstance(payload, dict):
        message = payload.get("message") if isinstance(payload, dict) else None
        if isinstance(message, str) and message != "":
            raise RuntimeError(f"HTTP {status_code}: {message}")
        raise RuntimeError(f"HTTP {status_code}")

    try:
        sha = payload["head"]["sha"]
    except (KeyError, TypeError) as error:
        raise RuntimeError(
            f"HTTP {status_code}: response did not include a head SHA."
        ) from error
    if not isinstance(sha, str) or sha == "":
        raise RuntimeError(f"HTTP {status_code}: response did not include a head SHA.")

    return (
        "https://raw.githubusercontent.com/sherlock-project/sherlock/"
        f"{sha}/sherlock_project/resources/data.json"
    )


def report_path(username, extension, output=None, folderoutput=None, prefix=""):
    """Return the path of the result file for a username and report format."""
    if output:
        return output
    filename = safe_result_filename(f"{prefix}{safe_result_filename(username)}.{extension}")
    if folderoutput:
        return os.path.join(folderoutput, filename)
    return filename


def _report_rows(results, print_found, print_all):
    """Yield (site, result) pairs that belong in the csv/xlsx reports."""
    for site, result in results.items():
        if print_found and not print_all and result["status"].status != QueryStatus.CLAIMED:
            continue
        yield site, result


def write_txt_report(result_file, username, results, print_found=True, print_all=False):
    with open(result_file, "w", encoding="utf-8") as file:
        exists_counter = 0
        for website_name in results:
            dictionary = results[website_name]
            if dictionary.get("status").status == QueryStatus.CLAIMED:
                exists_counter += 1
                file.write(dictionary["url_user"] + "\n")
        file.write(f"Total Websites Username Detected On : {exists_counter}\n")


def write_csv_report(result_file, username, results, print_found=True, print_all=False):
    with open(result_file, "w", newline="", encoding="utf-8") as csv_report:
        writer = csv.writer(csv_report)
        writer.writerow(
            ["username", "name", "url_main", "url_user", "exists", "http_status", "response_time_s"]
        )
        for site, result in _report_rows(results, print_found, print_all):
            response_time_s = result["status"].query_time
            writer.writerow(
                [
                    spreadsheet_safe(username),
                    spreadsheet_safe(site),
                    spreadsheet_safe(result["url_main"]),
                    spreadsheet_safe(result["url_user"]),
                    str(result["status"].status),
                    result["http_status"],
                    "" if response_time_s is None else response_time_s,
                ]
            )


def xlsx_safe(value):
    """Remove characters that are illegal in XLSX (XML 1.0) content.

    Usernames (and site data) can contain control characters which openpyxl
    writes verbatim, producing a spreadsheet that Excel cannot open. Strip
    them so the report stays readable. Non-string values pass through
    unchanged.
    """
    if isinstance(value, str):
        return ILLEGAL_CHARACTERS_RE.sub("", value)
    return value


def xlsx_hyperlink(url):
    """Build a HYPERLINK formula for a URL.

    Double quotes inside the URL (e.g. from an unusual username) would
    otherwise terminate the formula's string literal and corrupt the cell.
    """
    safe_url = xlsx_safe(url).replace('"', '""')
    return f'=HYPERLINK("{safe_url}")'


def spreadsheet_safe(value):
    """Neutralize spreadsheet formula injection (OWASP recommendation).

    Cells whose text begins with one of = + - @ or a tab/carriage return
    are interpreted as formulas when the report is opened in a spreadsheet
    program. Prefix such text with an apostrophe so it stays literal.
    """
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return value


def xlsx_cell(value):
    """Make a plain-text XLSX cell value safe: legal XML, not a formula."""
    return spreadsheet_safe(xlsx_safe(value))


def write_xlsx_report(result_file, username, results, print_found=True, print_all=False):
    rows = list(_report_rows(results, print_found, print_all))
    response_times = [r["status"].query_time for _, r in rows]
    DataFrame = pd.DataFrame(
        {
            "username": [xlsx_cell(username)] * len(rows),
            "name": [xlsx_cell(site) for site, _ in rows],
            "url_main": [xlsx_hyperlink(r["url_main"]) for _, r in rows],
            "url_user": [xlsx_hyperlink(r["url_user"]) for _, r in rows],
            "exists": [str(r["status"].status) for _, r in rows],
            "http_status": [r["http_status"] for _, r in rows],
            "response_time_s": ["" if t is None else t for t in response_times],
        }
    )
    # Pass an open file, because pandas rejects file names without an Excel
    # extension and --output can be any name.
    with open(result_file, "wb") as xlsx_report:
        DataFrame.to_excel(xlsx_report, sheet_name="sheet1", index=False, engine="openpyxl")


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
        action="append",
        dest="proxy",
        type=proxy_check,
        default=[],
        help=(
            "Make requests over a proxy. e.g. socks5://127.0.0.1:1080. "
            "Repeat the option to rotate the requests over several proxies."
        ),
    )
    parser.add_argument(
        "--proxy-file",
        metavar="PROXY_FILE",
        action="append",
        dest="proxy_file",
        type=proxy_file_check,
        default=[],
        help=(
            "Read proxies from a file, one per line, and rotate over them. "
            "Blank lines and lines starting with # are ignored."
        ),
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
        nargs="*",
        metavar="USERNAMES",
        action="store",
        help="One or more usernames to check with social networks. Check similar usernames using {?} (replace to '_', '-', '.').",
    )
    parser.add_argument(
        "--input-file",
        metavar="FILE",
        dest="input_file",
        help="Read usernames from FILE, one per line (use - for standard input). Blank lines and lines starting with # are skipped.",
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
        "--filename-prefix",
        dest="filename_prefix",
        default="",
        help="Add a prefix to the output file names.",
    )

    parser.add_argument(
        "--ignore-exclusions",
        action="store_true",
        dest="ignore_exclusions",
        default=False,
        help="Ignore upstream exclusions (may return more false positives)",
    )

    args, unknown_args = parser.parse_known_args()

    if args.input_file is not None:
        try:
            file_usernames = read_input_file(args.input_file)
        except (OSError, UnicodeDecodeError) as error:
            parser.error(f"could not read {args.input_file}: {error}")
        args.username = merge_usernames(args.username, file_usernames)
    else:
        args.username = merge_usernames(args.username)

    if not args.username:
        parser.error("the following arguments are required: USERNAMES")
    if unknown_args:
        parser.error(f"unrecognized arguments: {' '.join(unknown_args)}")

    # If the user presses CTRL-C, exit gracefully without throwing errors
    signal.signal(signal.SIGINT, handler)

    # Check for newer version of Sherlock. If it exists, let the user know about it
    try:
        latest_release_raw = requests.get(forge_api_latest_release, timeout=10).text
        latest_release_json = json_loads(latest_release_raw)
        latest_remote_tag = latest_release_json["tag_name"]

        if latest_remote_tag[1:] != __version__:
            print(
                f"Update available! {__version__} --> {latest_remote_tag[1:]}"
                f"\n{latest_release_json['html_url']}"
            )

    except Exception as error:
        print(f"A problem occurred while checking for an update: {error}")

    # Make prompts
    proxy_specs = unique_specs(
        list(args.proxy) + [spec for group in args.proxy_file for spec in group]
    )
    proxy_pool = ProxyPool(proxy_specs) if proxy_specs else None
    if proxy_pool is not None:
        if len(proxy_pool) == 1:
            print("Using the proxy: " + str(proxy_pool.specs[0]))
        else:
            print("Using proxies:")
            for spec in proxy_pool:
                print("  " + spec.redacted)
            print(f"({proxy_pool.summary()})")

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

    # Expand any {?} wildcards up front, so that every username-based check
    # below (and the --output guard in particular) sees the real list of
    # usernames before any network request is made.
    all_usernames = []
    for username in args.username:
        if check_for_parameter(username):
            for name in multiple_usernames(username):
                all_usernames.append(name)
        else:
            all_usernames.append(username)
    all_usernames = merge_usernames(all_usernames)

    # Check validity for single username output. A single {?} argument
    # expands into several usernames, which would overwrite each other.
    if args.output is not None and len(all_usernames) != 1:
        print(
            "You can only use --output with a single username "
            "(a {?} wildcard expands to more than one)."
        )
        sys.exit(1)

    # Check that --output is only combined with a single output format.
    if args.output is not None and sum((args.output_txt, args.csv, args.xlsx)) > 1:
        print("You can only use --output with a single output format")
        sys.exit(1)

    # Result files are named after the username (except when --output names
    # the file directly). Make sure every such username reduces to a safe,
    # single filename component before searching, so "../x" or "/abs/path"
    # cannot write outside the working/output directory.
    if args.output is None and (args.output_txt or args.csv or args.xlsx):
        filenames = {}
        for username in all_usernames:
            try:
                filename = safe_result_filename(username)
            except ValueError as error:
                print(f"Error: {error}.")
                sys.exit(1)
            # Two usernames with the same file name would overwrite each other.
            other = filenames.setdefault(os.path.normcase(filename), username)
            if other != username:
                print(
                    f"Error: usernames {other!r} and {username!r} would both be "
                    f"saved as '{filename}'. Search for them separately."
                )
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
                    response = requests.get(pull_url, timeout=10)
                    try:
                        payload = json_loads(response.text)
                    except ValueError:
                        payload = None
                    try:
                        json_file_location = pull_request_manifest_url(
                            response.status_code, payload
                        )
                    except LookupError:
                        print(f"ERROR: Pull request #{pull_number} not found.")
                        sys.exit(1)
                    except RuntimeError as error:
                        print(
                            f"ERROR: Could not load pull request #{pull_number}: {error}"
                        )
                        sys.exit(1)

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
                site_missing.append(site)

        if site_missing:
            print(f"Error: Desired sites not found: {', '.join(repr(site) for site in site_missing)}.")
            canonical_names = {name.lower(): name for name in site_data_all}
            for missing_site in site_missing:
                matches = get_close_matches(missing_site.lower(), canonical_names, n=3, cutoff=0.8)
                if matches:
                    suggestions = ', '.join(repr(canonical_names[name]) for name in matches)
                    print(f"For {missing_site!r}: Did you mean {suggestions}?")

    if not site_data:
        if not args.site_list:
            print("Error: No sites available to search.")
        sys.exit(1)

    # Create notify object for query results.
    query_notify = QueryNotifyPrint(
        result=None, verbose=args.verbose, print_all=args.print_all, browse=args.browse
    )

    # Run report on all specified users.
    write_failed = False
    for username in all_usernames:
        results = sherlock(
            username,
            site_data,
            query_notify,
            dump_response=args.dump_response,
            proxy=proxy_pool,
            timeout=args.timeout,
        )

        # Sites that do not allow the username were never queried.
        total_queries = sum(
            1 for site in results if results[site].get("status").status is not QueryStatus.ILLEGAL
        )
        failed_queries = sum(
            1 for site in results if results[site].get("status").status in (QueryStatus.UNKNOWN, QueryStatus.WAF)
        )
        if total_queries > 0 and failed_queries == total_queries and not args.print_all:
            print(
                Style.BRIGHT + Fore.RED + "[" +
                Fore.YELLOW + "!" +
                Fore.RED + f"] Warning: all {total_queries} site queries failed (errors/timeouts) "
                f"- check network/proxy, or use --print-all for per-site details." +
                Style.RESET_ALL,
                file=sys.stderr,
            )

        # --output on its own (no format flag) keeps its historical meaning of
        # "write the text report to this file".
        write_txt = args.output_txt or (
            args.output is not None and not args.csv and not args.xlsx
        )

        for extension, enabled, writer in (
            ("txt", write_txt, write_txt_report),
            ("csv", args.csv, write_csv_report),
            ("xlsx", args.xlsx, write_xlsx_report),
        ):
            if not enabled:
                continue
            result_file = report_path(username, extension, args.output, args.folderoutput, args.filename_prefix)
            try:
                if args.folderoutput:
                    os.makedirs(args.folderoutput, exist_ok=True)
                writer(result_file, username, results, args.print_found, args.print_all)
            except OSError as error:
                # Fail soft: report the problem and carry on with the remaining
                # formats and usernames instead of aborting the whole run.
                write_failed = True
                print(
                    f"Error: could not write {extension} report to '{result_file}': {error}",
                    file=sys.stderr,
                )

        print()
        query_notify.finish()

    if write_failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
