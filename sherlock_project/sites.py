"""Sherlock Sites Information Module

This module supports storing information about websites.
This is the raw data that will be used to search for usernames.
"""
from __future__ import annotations

import json
import os
import re
import requests
import secrets
from typing import Optional


MANIFEST_URL = "https://data.sherlockproject.xyz"
EXCLUSIONS_URL = "https://raw.githubusercontent.com/sherlock-project/sherlock/refs/heads/exclusions/false_positive_exclusions.txt"

BUNDLED_MANIFEST_PATH = os.path.join(os.path.dirname(__file__), "resources", "data.json")


def _load_manifest_url(data_file_path):
    """Download and parse a manifest from a URL."""
    # Reference is to a URL.
    try:
        response = requests.get(url=data_file_path, timeout=30)
    except Exception as error:
        raise FileNotFoundError(
            f"Problem while attempting to access data file URL '{data_file_path}':  {error}"
        )

    if response.status_code != 200:
        # Include the status code and a short body snippet so users
        # can tell the difference between e.g. a 404 (URL moved),
        # 5xx (host outage), or a captive-portal HTML page.
        body_snippet = response.text[:200].strip()
        raise FileNotFoundError(
            f"Bad response while accessing data file URL "
            f"'{data_file_path}': HTTP {response.status_code} "
            f"{response.reason}. "
            f"Response body starts with: {body_snippet!r}"
        )
    try:
        site_data = response.json()
    except Exception as error:
        raise ValueError(
            f"Problem parsing json contents at '{data_file_path}':  {error}."
        )

    return site_data


def _load_manifest_file(data_file_path):
    """Read and parse a manifest from a local file."""
    # Reference is to a file.
    try:
        with open(data_file_path, "r", encoding="utf-8") as file:
            try:
                site_data = json.load(file)
            except Exception as error:
                raise ValueError(
                    f"Problem parsing json contents at '{data_file_path}':  {error}."
                )

    except FileNotFoundError:
        raise FileNotFoundError(f"Problem while attempting to access "
                                f"data file '{data_file_path}'."
                                )

    return site_data


SUPPORTED_ERROR_TYPES = {"message", "response_url", "status_code"}
SUPPORTED_REQUEST_METHODS = {"GET", "HEAD", "POST", "PUT"}


def _entry_problem(entry) -> Optional[str]:
    """Return why this version cannot use a manifest entry, or None if it can.

    Unknown extra fields are fine: they are ignored.
    """
    if not isinstance(entry, dict):
        return "not a JSON object"

    for field in ("url", "urlMain", "username_claimed"):
        if not isinstance(entry.get(field), str):
            return f"missing or invalid {field}"

    error_types = entry.get("errorType")
    if isinstance(error_types, str):
        error_types = [error_types]
    if not isinstance(error_types, list) or not error_types:
        return "missing or invalid errorType"
    for error_type in error_types:
        if not isinstance(error_type, str) or error_type not in SUPPORTED_ERROR_TYPES:
            return f"unknown errorType {error_type!r}"

    error_msg = entry.get("errorMsg")
    if "message" in error_types and not (
        isinstance(error_msg, str)
        or (isinstance(error_msg, list) and error_msg and all(isinstance(m, str) for m in error_msg))
    ):
        return "missing or invalid errorMsg"

    error_code = entry.get("errorCode")
    if error_code is not None and not (
        isinstance(error_code, int)
        or (isinstance(error_code, list) and all(isinstance(c, int) for c in error_code))
    ):
        return "invalid errorCode"

    method = entry.get("request_method")
    if method is not None and (not isinstance(method, str) or method not in SUPPORTED_REQUEST_METHODS):
        return f"unknown request_method {method!r}"

    if not isinstance(entry.get("urlProbe", ""), str):
        return "invalid urlProbe"
    if not isinstance(entry.get("headers", {}), dict):
        return "invalid headers"

    try:
        re.compile(entry.get("regexCheck", ""))
    except (re.error, TypeError):
        return "invalid regexCheck"

    return None


def _drop_unusable_entries(site_data, remote=True):
    """Return site_data without the entries this version cannot use.

    The live manifest can be newer than the installed version. An entry written
    in a format this version does not know must not stop the whole run. A local
    manifest can be written for a newer version or edited by hand, so it gets
    the same check.
    """
    problems = {
        name: problem
        for name, entry in site_data.items()
        if name != "$schema" and (problem := _entry_problem(entry)) is not None
    }
    if problems:
        shown = ", ".join(f"{name} ({problem})" for name, problem in list(problems.items())[:5])
        if len(problems) > 5:
            shown += f" and {len(problems) - 5} more"
        hint = "Updating Sherlock may help." if remote else "Fix or remove those entries."
        print(
            f"Warning: Skipping {len(problems)} site(s) this version of Sherlock cannot check: "
            f"{shown}. {hint}"
        )
    usable = {name: entry for name, entry in site_data.items() if name not in problems}
    if problems and not usable.keys() - {"$schema"}:
        raise ValueError("The site list has no entries this version of Sherlock can use.")
    return usable


class SiteInformation:
    def __init__(self, name, url_home, url_username_format, username_claimed,
                information, is_nsfw, username_unclaimed=None):
        """Create Site Information Object.

        Contains information about a specific website.

        Keyword Arguments:
        self                   -- This object.
        name                   -- String which identifies site.
        url_home               -- String containing URL for home of site.
        url_username_format    -- String containing URL for Username format
                                  on site.
                                  NOTE:  The string should contain the
                                         token "{}" where the username should
                                         be substituted.  For example, a string
                                         of "https://somesite.com/users/{}"
                                         indicates that the individual
                                         usernames would show up under the
                                         "https://somesite.com/users/" area of
                                         the website.
        username_claimed       -- String containing username which is known
                                  to be claimed on website.
        username_unclaimed     -- String containing username which is known
                                  to be unclaimed on website.
        information            -- Dictionary containing all known information
                                  about website.
                                  NOTE:  Custom information about how to
                                         actually detect the existence of the
                                         username will be included in this
                                         dictionary.  This information will
                                         be needed by the detection method,
                                         but it is only recorded in this
                                         object for future use.
        is_nsfw                -- Boolean indicating if site is Not Safe For Work.

        Return Value:
        Nothing.
        """

        self.name = name
        self.url_home = url_home
        self.url_username_format = url_username_format

        self.username_claimed = username_claimed
        self.username_unclaimed = (
            username_unclaimed if username_unclaimed is not None else secrets.token_urlsafe(32)
        )
        self.information = information
        self.is_nsfw = is_nsfw


    def __str__(self):
        """Convert Object To String.

        Keyword Arguments:
        self                   -- This object.

        Return Value:
        Nicely formatted string to get information about this object.
        """

        return f"{self.name} ({self.url_home})"


class SitesInformation:
    def __init__(
            self,
            data_file_path: Optional[str] = None,
            honor_exclusions: bool = True,
            do_not_exclude: list[str] | None = None,
        ):
        """Create Sites Information Object.

        Contains information about all supported websites.

        Keyword Arguments:
        self                   -- This object.
        data_file_path         -- String which indicates path to data file.
                                  The file name must end in ".json".

                                  There are 3 possible formats:
                                   * Absolute File Format
                                     For example, "c:/stuff/data.json".
                                   * Relative File Format
                                     The current working directory is used
                                     as the context.
                                     For example, "data.json".
                                   * URL Format
                                     For example,
                                     "https://example.com/data.json", or
                                     "http://example.com/data.json".

                                  An exception will be thrown if the path
                                  to the data file is not in the expected
                                  format, or if there was any problem loading
                                  the file.

                                  If this option is not specified, then a
                                  default site list will be used.

        Return Value:
        Nothing.
        """

        if do_not_exclude is None:
            do_not_exclude = []

        using_default_manifest = not data_file_path
        if using_default_manifest:
            # The default data file is the live data.json which is in the GitHub repo. The reason why we are using
            # this instead of the local one is so that the user has the most up-to-date data. This prevents
            # users from creating issue about false positives which has already been fixed or having outdated data
            data_file_path = MANIFEST_URL

        using_remote_manifest = False
        if data_file_path.lower().startswith(("http://", "https://")):
            using_remote_manifest = True
            try:
                site_data = _load_manifest_url(data_file_path)
                if isinstance(site_data, dict):
                    site_data = _drop_unusable_entries(site_data)
            except (FileNotFoundError, ValueError) as error:
                if not using_default_manifest:
                    raise
                # The default remote manifest is unreachable (offline, outage,
                # captive portal, an old release pointing at a moved URL...).
                # Fall back to the manifest bundled with this release rather
                # than refusing to run at all (#2924).
                print(f"Warning: {error}")
                print("Warning: Falling back to the site list bundled with this version of Sherlock.")
                data_file_path = BUNDLED_MANIFEST_PATH
                site_data = _load_manifest_file(data_file_path)
        else:
            site_data = _load_manifest_file(data_file_path)

        if not isinstance(site_data, dict):
            raise ValueError(
                f"Problem parsing json contents at '{data_file_path}': expected a JSON object."
            )

        site_data.pop('$schema', None)

        if not using_remote_manifest:
            # The downloaded manifest is checked as it arrives, but a local one
            # was used as-is: an entry this version cannot check (for example
            # one without errorType, or with a type added later) then crashed
            # the whole run with a KeyError once the first query reached it.
            site_data = _drop_unusable_entries(site_data, remote=False)

        if honor_exclusions:
            try:
                response = requests.get(url=EXCLUSIONS_URL, timeout=10)
                if response.status_code == 200:
                    exclusions = response.text.splitlines()
                    exclusions = [exclusion.strip() for exclusion in exclusions]

                    for site in do_not_exclude:
                        for exclusion in list(exclusions):
                            if exclusion.casefold() == site.casefold():
                                exclusions.remove(exclusion)

                    for exclusion in exclusions:
                        try:
                            site_data.pop(exclusion, None)
                        except KeyError:
                            pass

                else:
                    # A non-200 response (e.g. 403/404/503) does not raise,
                    # so warn here just like the except below does.
                    print("Warning: Could not load exclusions, continuing without them.")
                    honor_exclusions = False

            except Exception:
                # If there was any problem loading the exclusions, just continue without them
                print("Warning: Could not load exclusions, continuing without them.")
                honor_exclusions = False

        self.sites = {}

        # Add all site information from the json file to internal site list.
        for site_name in site_data:
            try:

                self.sites[site_name] = \
                    SiteInformation(site_name,
                                    site_data[site_name]["urlMain"],
                                    site_data[site_name]["url"],
                                    site_data[site_name]["username_claimed"],
                                    site_data[site_name],
                                    site_data[site_name].get("isNSFW",False)

                                    )
            except KeyError as error:
                raise ValueError(
                    f"Problem parsing json contents at '{data_file_path}':  Missing attribute {error}."
                )
            except TypeError:
                print(f"Encountered TypeError parsing json contents for target '{site_name}' at {data_file_path}\nSkipping target.\n")


    def remove_nsfw_sites(self, do_not_remove: list | None = None):
        """
        Remove NSFW sites from the sites, if isNSFW flag is true for site

        Keyword Arguments:
        self                   -- This object.

        Return Value:
        None
        """
        sites = {}
        if do_not_remove is None:
            do_not_remove = []
        do_not_remove = [site.casefold() for site in do_not_remove]
        for site in self.sites:
            if self.sites[site].is_nsfw and site.casefold() not in do_not_remove:
                continue
            sites[site] = self.sites[site]
        self.sites =  sites

    def site_name_list(self):
        """Get Site Name List.

        Keyword Arguments:
        self                   -- This object.

        Return Value:
        List of strings containing names of sites.
        """

        return sorted([site.name for site in self], key=str.lower)

    def __iter__(self):
        """Iterator For Object.

        Keyword Arguments:
        self                   -- This object.

        Return Value:
        Iterator for sites object.
        """

        for site_name in self.sites:
            yield self.sites[site_name]

    def __len__(self):
        """Length For Object.

        Keyword Arguments:
        self                   -- This object.

        Return Value:
        Length of sites object.
        """
        return len(self.sites)
