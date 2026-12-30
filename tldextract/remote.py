"""tldextract helpers for testing and fetching remote resources."""

import re
from ipaddress import AddressValueError, IPv6Address
from urllib.parse import scheme_chars

IP_RE = re.compile(
    r"^(?:(?:[0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])\.)"
    r"{3}(?:[0-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-5])$",
    re.ASCII,
)

scheme_chars_set = set(scheme_chars)

# WHATWG URL "special schemes": in these URLs a backslash is treated the
# same as a forward slash, so it terminates the authority. In other
# schemes a backslash is an ordinary character.
# https://url.spec.whatwg.org/#special-scheme
SPECIAL_SCHEMES = frozenset({"file", "ftp", "http", "https", "ws", "wss"})


def is_special_scheme(scheme: str) -> bool:
    """Return whether ``scheme`` is a WHATWG URL special scheme."""
    return scheme.lower() in SPECIAL_SCHEMES


def lenient_netloc(url: str) -> str:
    """Extract the host portion of a URL-like string.

    Parse more leniently than urllib.parse.{urlparse,urlsplit}, preserving
    casing and brackets around IPv6 addresses.
    """
    rest = _schemeless_url(url)
    scheme, sep, _ = url.partition("://")
    if sep and is_special_scheme(scheme):
        # A backslash ends the authority in special-scheme URLs, e.g.
        # browsers parse https://example.com\@evil.com/ as host
        # example.com with path /@evil.com/. Replacing it before the
        # partitions below is safe for query/fragment backslashes too,
        # since "?" and "#" still cut the authority first in effect.
        rest = rest.replace("\\", "/")
        authority = rest.partition("/")[0].partition("?")[0].partition("#")[0]
    return _host_from_authority(authority)


def _host_from_authority(authority: str, *, special_scheme: bool = False) -> str:
    """Extract a case-preserving host from a parsed URL's authority."""
    if special_scheme:
        # urllib keeps a backslash in the netloc, but in a special-scheme
        # URL it terminates the authority (see SPECIAL_SCHEMES).
        authority = authority.partition("\\")[0]
    after_userinfo = authority.rpartition("@")[-1]

    if after_userinfo and after_userinfo[0] == "[":
        maybe_ipv6 = after_userinfo.partition("]")
        if maybe_ipv6[1] == "]":
            return f"{maybe_ipv6[0]}]"

    hostname = after_userinfo.partition(":")[0].strip()
    without_root_label = hostname.rstrip(".\u3002\uff0e\uff61")
    return without_root_label


def _schemeless_url(url: str) -> str:
    double_slashes_start = url.find("//")
    if double_slashes_start == 0:
        return url[2:]
    if (
        double_slashes_start < 2
        or url[double_slashes_start - 1] != ":"
        or set(url[: double_slashes_start - 1]) - scheme_chars_set
    ):
        return url
    return url[double_slashes_start + 2 :]


def looks_like_ip(maybe_ip: str) -> bool:
    """Check whether the given str looks like an IPv4 address."""
    if not maybe_ip[0].isdecimal():
        return False

    return IP_RE.fullmatch(maybe_ip) is not None


def looks_like_ipv6(maybe_ip: str) -> bool:
    """Check whether the given str looks like an IPv6 address."""
    try:
        IPv6Address(maybe_ip)
    except AddressValueError:
        return False
    return True
