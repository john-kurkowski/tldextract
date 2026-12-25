"""Test the caching functionality."""

import sys
import tempfile
import types
from collections.abc import Hashable
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest
import pytest_mock
import requests
import responses
from requests_file import FileAdapter

import tldextract
import tldextract.cache
from tldextract.cache import DiskCache, get_cache_dir, get_pkg_unique_identifier


def test_disk_cache(tmp_path: Path) -> None:
    """Test DiskCache class basic use."""
    cache = DiskCache(str(tmp_path))
    cache.set("testing", "foo", "bar")
    assert cache.get("testing", "foo") == "bar"

    cache.clear()

    with pytest.raises(KeyError):
        cache.get("testing", "foo")

    cache.set("testing", "foo", "baz")
    assert cache.get("testing", "foo") == "baz"


def test_get_pkg_unique_identifier(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test generating a unique identifier for the version of this package."""
    monkeypatch.setattr(sys, "version_info", (3, 10, 1, "final", 0))
    monkeypatch.setattr(sys, "prefix", "/home/john/.pyenv/versions/myvirtualenv")

    mock_version_module = types.ModuleType("tldextract._version", "mocked module")
    cast(Any, mock_version_module).version = "1.2.3"
    monkeypatch.setitem(sys.modules, "tldextract._version", mock_version_module)

    assert (
        get_pkg_unique_identifier()
        == "3.10.1.final__myvirtualenv__f01a7b__tldextract-1.2.3"
    )


def test_get_cache_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test finding the cache directory."""
    pkg_identifier = "3.10.1.final__myvirtualenv__f01a7b__tldextract-1.2.3"
    monkeypatch.setattr(
        tldextract.cache, "get_pkg_unique_identifier", lambda: pkg_identifier
    )

    # with no HOME set, fallback to attempting to use package directory itself
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.delenv("TLDEXTRACT_CACHE", raising=False)
    assert get_cache_dir().endswith(str(Path("tldextract", ".suffix_cache")))

    # with home set, but not anything else specified, use XDG_CACHE_HOME default
    monkeypatch.setenv("HOME", "/home/john")
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.delenv("TLDEXTRACT_CACHE", raising=False)
    assert get_cache_dir() == str(
        Path("/home/john", ".cache/python-tldextract", pkg_identifier)
    )

    # if XDG_CACHE_HOME is set, use it
    monkeypatch.setenv("HOME", "/home/john")
    monkeypatch.setenv("XDG_CACHE_HOME", "/my/alt/cache")
    monkeypatch.delenv("TLDEXTRACT_CACHE", raising=False)

    assert get_cache_dir() == str(
        Path("/my/alt/cache/python-tldextract", pkg_identifier)
    )

    # if TLDEXTRACT_CACHE is set, use it
    monkeypatch.setenv("HOME", "/home/john")
    monkeypatch.setenv("XDG_CACHE_HOME", "/my/alt/cache")
    monkeypatch.setenv("TLDEXTRACT_CACHE", "/alt-tld-cache")

    assert get_cache_dir() == "/alt-tld-cache"


def test_run_and_cache(tmp_path: Path) -> None:
    """Test cache hits and misses.

    Repeated cache requests with the same arguments should hit the cache and
    not increment the call count of the underlying function.
    """
    cache = DiskCache(str(tmp_path))

    return_value1 = "unique return value"
    some_fn = Mock(return_value=return_value1)
    kwargs1: dict[str, Hashable] = {"value": 1}

    assert some_fn.call_count == 0

    call1 = cache.run_and_cache(some_fn, "test_namespace", kwargs1, kwargs1.keys())
    assert call1 == return_value1
    assert some_fn.call_count == 1

    call2 = cache.run_and_cache(some_fn, "test_namespace", kwargs1, kwargs1.keys())
    assert call2 == return_value1
    assert some_fn.call_count == 1

    kwargs2: dict[str, Hashable] = {"value": 2}
    return_value2 = "another return value"
    some_fn.return_value = return_value2

    call3 = cache.run_and_cache(some_fn, "test_namespace", kwargs2, kwargs2.keys())
    assert call3 == return_value2
    assert some_fn.call_count == 2


@responses.activate
def test_cached_fetch_url_decodes_utf8_without_charset_header(tmp_path: Path) -> None:
    """Decode PSL responses as UTF-8 even when Content-Type omits charset."""
    url = "https://psl.example/public_suffix_list.dat"
    psl_text = "// comment\nрф\n中国\ncom\n"
    responses.add(
        responses.GET,
        url,
        body=psl_text.encode("utf-8"),
        content_type="text/plain",
    )

    cache = DiskCache(str(tmp_path / "cache"))
    with requests.Session() as session:
        assert cache.cached_fetch_url(session, url, timeout=5) == psl_text

    extract = tldextract.TLDExtract(
        cache_dir=str(tmp_path / "extract-cache"),
        suffix_list_urls=(url,),
        fallback_to_snapshot=False,
    )
    assert extract("президент.рф").suffix == "рф"
    assert extract("example.xn--p1ai").suffix == "xn--p1ai"
    assert extract("example.中国").suffix == "中国"


def test_cached_fetch_url_closes_file_response(tmp_path: Path) -> None:
    """Close file:// responses immediately after reading so handles do not leak."""
    captured: list[requests.Response] = []

    class RecordingFileAdapter(FileAdapter):
        def send(
            self, request: requests.PreparedRequest, *args: Any, **kwargs: Any
        ) -> requests.Response:
            response = super().send(request, *args, **kwargs)
            captured.append(response)
            return response

    with tempfile.TemporaryDirectory(dir=tmp_path) as temp_dir:
        psl_path = Path(temp_dir) / "public_suffix_list.dat"
        psl_path.write_text("рф\ncom\n", encoding="utf-8", newline="\n")

        cache = DiskCache(None)
        with requests.Session() as session:
            session.mount("file://", RecordingFileAdapter())
            text = cache.cached_fetch_url(session, psl_path.as_uri(), timeout=None)

        assert text == "рф\ncom\n"
        assert len(captured) == 1
        assert captured[0].raw.closed

        extract = tldextract.TLDExtract(
            cache_dir=None,
            suffix_list_urls=(psl_path.as_uri(),),
            fallback_to_snapshot=False,
        )
        assert extract("президент.рф").suffix == "рф"


@responses.activate
def test_cached_fetch_url_closes_response_on_http_error(
    tmp_path: Path, mocker: pytest_mock.MockerFixture
) -> None:
    """Close HTTP responses even when raise_for_status() raises HTTPError."""
    url = "https://psl.example/missing.dat"
    responses.add(responses.GET, url, status=500, body="error")
    close_spy = mocker.spy(requests.Response, "close")

    cache = DiskCache(str(tmp_path))
    with requests.Session() as session, pytest.raises(requests.HTTPError):
        cache.cached_fetch_url(session, url, timeout=5)

    close_spy.assert_called_once()
