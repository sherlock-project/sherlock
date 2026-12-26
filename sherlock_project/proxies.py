"""Sherlock Proxy Module

This module defines how the proxies a run makes its requests through are
parsed, validated, rotated and printed.

A run may be given a single proxy or a pool of several.  A pool is rotated, so
that the requests of a large run are spread across it, and a proxy that keeps
failing to connect is taken out of rotation instead of failing every remaining
site.  Once a proxy has been asked for, no request leaves through a direct
connection: a failed request is recoverable, a request made from the address
the user wanted to hide is not.
"""
from __future__ import annotations

import os
import re
import threading
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlsplit

# Schemes requests can actually use.  PySocks is a dependency, so the socks
# schemes work too; "socks5h" has the proxy resolve names instead of locally.
SUPPORTED_SCHEMES = ("http", "https", "socks4", "socks4a", "socks5", "socks5h")

# A proxy URL without a port is legal but ambiguous, so every scheme gets the
# port that is conventional for it.
DEFAULT_PORTS = {
    "http": 8080,
    "https": 443,
    "socks4": 1080,
    "socks4a": 1080,
    "socks5": 1080,
    "socks5h": 1080,
}

# How many times in a row a proxy may fail to connect before the pool stops
# handing it out for the rest of the run.
DEFAULT_MAX_CONSECUTIVE_FAILURES = 3

# Credentials of a proxy URL, for a value that is nothing but a proxy.
_CREDENTIALS = re.compile(r"^((?:[A-Za-z][A-Za-z0-9+.-]*://)?).*@")

class ProxySpecError(ValueError):
    """Raised when a proxy definition cannot be used."""


def redact_proxy_credentials(proxy: str) -> str:
    """Return proxy with any user name and password replaced by "***".

    A greedy match: everything up to the last "@" is credentials, so a
    password that itself contains "@" is not partly printed.
    """
    return _CREDENTIALS.sub(r"\1***@", proxy)


class ProxySpec:
    """One proxy, parsed and checked.

    The original text is kept, because that is what requests is given; the
    parsed parts exist so a bad definition is rejected before a run starts
    instead of failing every site with an opaque ProxyError.
    """

    __slots__ = ("text", "scheme", "host", "port", "username", "password")

    def __init__(
        self,
        text: str,
        scheme: str,
        host: str,
        port: int,
        username: Optional[str] = None,
        password: Optional[str] = None,
    ):
        self.text = text
        self.scheme = scheme
        self.host = host
        self.port = port
        self.username = username
        self.password = password

    @property
    def redacted(self) -> str:
        """The proxy as it may be printed."""
        return redact_proxy_credentials(self.text)

    @property
    def proxies(self) -> Dict[str, str]:
        """The mapping requests expects for its proxies argument."""
        return {"http": self.text, "https": self.text}

    @property
    def key(self) -> Tuple[str, str, int, Optional[str], Optional[str]]:
        """Identity used to drop duplicates, ignoring how the URL was written."""
        return (self.scheme, self.host.lower(), self.port, self.username, self.password)

    def __eq__(self, other) -> bool:
        if not isinstance(other, ProxySpec):
            return NotImplemented
        return self.key == other.key

    def __hash__(self) -> int:
        return hash(self.key)

    def __str__(self) -> str:
        return self.redacted

    def __repr__(self) -> str:
        # Deliberately not the default repr: it would print the password.
        return f"ProxySpec({self.redacted!r})"


def parse_proxy(text: str) -> ProxySpec:
    """Parse and validate one proxy definition.

    Accepts a full URL such as "socks5://user:pass@127.0.0.1:1080" and the
    bare "host:port" form requests itself treats as an HTTP proxy.

    Raises ProxySpecError, whose message never contains the credentials, if
    the definition cannot be used.
    """
    if not isinstance(text, str):
        raise ProxySpecError(f"a proxy must be a string, not {type(text).__name__}")

    original = text.strip()
    if not original:
        raise ProxySpecError("a proxy must not be empty")

    shown = redact_proxy_credentials(original)
    if any(character.isspace() for character in original):
        raise ProxySpecError(f"proxy {shown!r} contains whitespace")

    # requests reads "host:port" as an HTTP proxy.  urlsplit would read
    # "host" as the scheme, so add the scheme before splitting.
    candidate = original if "://" in original else "http://" + original
    try:
        parts = urlsplit(candidate)
    except ValueError as error:
        raise ProxySpecError(f"proxy {shown!r} cannot be parsed: {error}") from error

    scheme = parts.scheme.lower()
    if scheme not in SUPPORTED_SCHEMES:
        raise ProxySpecError(
            f"proxy {shown!r} uses the unsupported scheme {scheme!r}; "
            f"supported schemes are {', '.join(SUPPORTED_SCHEMES)}"
        )

    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ProxySpecError(f"proxy {shown!r} has a path, query or fragment")

    try:
        host = parts.hostname
    except ValueError as error:
        raise ProxySpecError(f"proxy {shown!r} has no usable host: {error}") from error
    if not host:
        raise ProxySpecError(f"proxy {shown!r} has no host")

    try:
        port = parts.port
    except ValueError as error:
        raise ProxySpecError(f"proxy {shown!r} has an invalid port: {error}") from error
    if port is None:
        port = DEFAULT_PORTS[scheme]
    elif not 0 < port < 65536:
        raise ProxySpecError(f"proxy {shown!r} has the invalid port {port}")

    username = unquote(parts.username) if parts.username else None
    password = unquote(parts.password) if parts.password else None
    if password is not None and username is None:
        raise ProxySpecError(f"proxy {shown!r} has a password but no user name")

    return ProxySpec(original, scheme, host, port, username, password)


def read_proxy_file(path: str) -> List[str]:
    """Return the proxy definitions listed in path, one per line.

    Blank lines and lines whose first non-blank character is "#" are ignored.
    A "UTF-8 with BOM" file is accepted, because editors on Windows write one.
    """
    if os.path.isdir(path):
        raise ProxySpecError(f"proxy file is a directory: {path}")
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError as error:
        raise ProxySpecError(f"proxy file not found: {path}") from error
    except IsADirectoryError as error:
        raise ProxySpecError(f"proxy file is a directory: {path}") from error
    except PermissionError as error:
        raise ProxySpecError(f"proxy file cannot be read: {path}") from error
    except UnicodeDecodeError as error:
        raise ProxySpecError(f"proxy file is not valid UTF-8: {path}") from error
    except OSError as error:
        raise ProxySpecError(f"proxy file cannot be read: {path}: {error}") from error

    return [
        line.strip()
        for line in lines
        if line.strip() and not line.strip().startswith("#")
    ]


def unique_specs(specs: Iterable[ProxySpec]) -> List[ProxySpec]:
    """Return specs without duplicates, keeping the order they were given in.

    The same proxy written twice (with and without a scheme, say) would
    otherwise take two turns in the rotation.
    """
    unique: List[ProxySpec] = []
    seen = set()
    for spec in specs:
        if spec.key in seen:
            continue
        seen.add(spec.key)
        unique.append(spec)
    return unique


def load_proxy_specs(
    values: Optional[Sequence[str]] = None,
    file_path: Optional[str] = None,
) -> List[ProxySpec]:
    """Return every proxy named by values and by file_path, without duplicates.

    Order is preserved: the pool rotates in the order the proxies were given,
    so a user who lists the fastest proxy first gets it first.
    """
    texts: List[str] = []
    for value in values or ():
        texts.append(value)
    if file_path is not None:
        texts.extend(read_proxy_file(file_path))

    specs: List[ProxySpec] = []
    for text in texts:
        try:
            specs.append(parse_proxy(text))
        except ProxySpecError as error:
            # A mistyped path is a common way to get here, so say so instead
            # of only complaining that the text is not a proxy.
            if isinstance(text, str) and text.strip() and os.path.isfile(text.strip()):
                raise ProxySpecError(
                    f"{error}; {text.strip()!r} is a file, pass it with --proxy-file"
                ) from error
            raise

    specs = unique_specs(specs)
    if not specs:
        raise ProxySpecError("no proxies were given")
    return specs


class ProxyPool:
    """The proxies of a run, handed out one request at a time.

    Rotation is round-robin over the proxies that are still in rotation.  A
    proxy that fails DEFAULT_MAX_CONSECUTIVE_FAILURES times in a row is
    quarantined; a success puts it straight back.  When every proxy has been
    quarantined the pool starts over rather than letting a request out
    directly, because a run given proxies must stay behind them.
    """

    def __init__(
        self,
        specs: Sequence[ProxySpec],
        max_consecutive_failures: int = DEFAULT_MAX_CONSECUTIVE_FAILURES,
    ):
        specs = list(specs)
        if not specs:
            raise ValueError("a proxy pool needs at least one proxy")
        if max_consecutive_failures < 1:
            raise ValueError("max_consecutive_failures must be at least 1")

        self._specs = specs
        self._max_consecutive_failures = max_consecutive_failures
        self._lock = threading.Lock()
        self._index = 0
        self._failures = {spec: 0 for spec in specs}
        self._quarantined = set()
        self.requests_made = 0
        self.restarts = 0

    def __len__(self) -> int:
        return len(self._specs)

    def __iter__(self) -> Iterator[ProxySpec]:
        return iter(self._specs)

    @property
    def specs(self) -> Tuple[ProxySpec, ...]:
        return tuple(self._specs)

    @property
    def max_consecutive_failures(self) -> int:
        return self._max_consecutive_failures

    def available(self) -> int:
        """How many proxies are currently in rotation."""
        with self._lock:
            return len(self._specs) - len(self._quarantined)

    def quarantined(self) -> List[ProxySpec]:
        """The proxies taken out of rotation, in the order they were given."""
        with self._lock:
            return [spec for spec in self._specs if spec in self._quarantined]

    def next(self) -> ProxySpec:
        """Return the proxy the next request should use."""
        with self._lock:
            for _ in range(len(self._specs)):
                spec = self._specs[self._index % len(self._specs)]
                self._index += 1
                if spec in self._quarantined:
                    continue
                self.requests_made += 1
                return spec

            # Everything is quarantined.  Handing out a quarantined proxy is
            # better than going direct, and a run that has just lost its
            # network should get a second chance at all of them.
            self._quarantined.clear()
            self._failures = {spec: 0 for spec in self._specs}
            self.restarts += 1
            spec = self._specs[self._index % len(self._specs)]
            self._index += 1
            self.requests_made += 1
            return spec

    def report(self, spec: ProxySpec, ok: bool) -> None:
        """Record how a request through spec went."""
        with self._lock:
            if spec not in self._failures:
                return
            if ok:
                self._failures[spec] = 0
                self._quarantined.discard(spec)
                return
            self._failures[spec] += 1
            if self._failures[spec] >= self._max_consecutive_failures:
                self._quarantined.add(spec)

    def failures(self, spec: ProxySpec) -> int:
        """How many times in a row spec has failed."""
        with self._lock:
            return self._failures.get(spec, 0)

    def summary(self) -> str:
        """A one-line description of the pool for the caller's output."""
        with self._lock:
            total = len(self._specs)
            down = len(self._quarantined)
        text = f"{total} prox{'y' if total == 1 else 'ies'}"
        if down:
            text += f", {down} taken out of rotation after {self._max_consecutive_failures} failures"
        return text


def load_proxy_pool(
    values: Optional[Sequence[str]] = None,
    file_path: Optional[str] = None,
    max_consecutive_failures: int = DEFAULT_MAX_CONSECUTIVE_FAILURES,
) -> ProxyPool:
    """Build a pool from --proxy values and a --proxy-file path."""
    return ProxyPool(
        load_proxy_specs(values, file_path),
        max_consecutive_failures=max_consecutive_failures,
    )
