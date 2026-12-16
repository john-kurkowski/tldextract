"""Test the caching functionality."""

import logging
import sys
import types
from collections.abc import Hashable
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest
import pytest_mock
from filelock import FileLock, Timeout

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


def test_run_and_cache_lock_permission_error(
    mocker: pytest_mock.MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Warn once and bypass locking when acquiring the lock raises PermissionError."""
    warning = mocker.patch.object(logging.getLogger("tldextract.cache"), "warning")

    def no_permission_acquire(
        self: FileLock, *args: object, **kwargs: object
    ) -> object:
        raise PermissionError(f"[Errno 13] Permission denied: {self.lock_file!r}")

    monkeypatch.setattr(FileLock, "acquire", no_permission_acquire)

    cache = DiskCache(str(tmp_path))
    some_fn = Mock(side_effect=["first", "second"])
    kwargs: dict[str, Hashable] = {"value": 1}

    assert cache.run_and_cache(some_fn, "test_namespace", kwargs, kwargs.keys()) == (
        "first"
    )
    assert cache.run_and_cache(some_fn, "test_namespace", kwargs, kwargs.keys()) == (
        "second"
    )
    assert some_fn.call_count == 2
    assert warning.call_count == 1
    assert warning.call_args[0][0].startswith("unable to cache")


def test_run_and_cache_lock_permission_error_reads_existing_cache(
    mocker: pytest_mock.MockerFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Read an existing cached value when acquiring the lock raises PermissionError."""
    warning = mocker.patch.object(logging.getLogger("tldextract.cache"), "warning")
    cache = DiskCache(str(tmp_path))
    kwargs: dict[str, Hashable] = {"value": 1}
    cache.set("test_namespace", kwargs, "cached value")

    def no_permission_acquire(
        self: FileLock, *args: object, **kwargs: object
    ) -> object:
        raise PermissionError(f"[Errno 13] Permission denied: {self.lock_file!r}")

    monkeypatch.setattr(FileLock, "acquire", no_permission_acquire)

    some_fn = Mock(return_value="fresh value")
    result = cache.run_and_cache(some_fn, "test_namespace", kwargs, kwargs.keys())

    assert result == "cached value"
    some_fn.assert_not_called()
    assert warning.call_count == 1
    assert warning.call_args[0][0].startswith("unable to cache")


def test_run_and_cache_lock_timeout_propagates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Propagate filelock.Timeout instead of treating it as a permission error."""

    def timeout_acquire(self: FileLock, *args: object, **kwargs: object) -> object:
        raise Timeout(self.lock_file)

    monkeypatch.setattr(FileLock, "acquire", timeout_acquire)

    cache = DiskCache(str(tmp_path))
    some_fn = Mock(return_value="value")
    kwargs: dict[str, Hashable] = {"value": 1}

    with pytest.raises(Timeout):
        cache.run_and_cache(some_fn, "test_namespace", kwargs, kwargs.keys())

    some_fn.assert_not_called()
