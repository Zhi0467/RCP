"""One bounded public release lookup and its process-local, thread-safe cache."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import threading
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict

from rcp import limits
from rcp.operator_commands import OperatorRoute
from rcp.source_checkout import source_checkout_root

_LOG = logging.getLogger(__name__)
REPOSITORY = "Zhi0467/RCP"
API_BASE = f"https://api.github.com/repos/{REPOSITORY}/releases"
_VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", re.ASCII)
_COMMIT = re.compile(r"[0-9a-f]{40}", re.ASCII)
_ASSET_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]*", re.ASCII)
_SUPERVISOR_WHEEL = re.compile(rf"rcp_supervisor-({_VERSION.pattern})-py3-none-any\.whl", re.ASCII)
_GITHUB_HOSTS = frozenset(
    {
        "api.github.com",
        "github.com",
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com",
        "github-releases.githubusercontent.com",
    }
)

ReleaseStatus = Literal[
    "update_available", "current", "pinned", "unchecked", "failed", "off", "unknown"
]


class UpdateNotice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    space: Literal["team", "personal"]
    status: ReleaseStatus
    current_version: str | None
    latest_version: str | None = None
    checked_at: datetime | None = None
    last_success_at: datetime | None = None
    #: Why the last lookup failed, in a few safe words; cleared by a success.
    failure_reason: str | None = None
    companion_ready: bool = False
    download_url: str | None = None
    source_checkout: bool = False
    #: The source checkout sits exactly on the latest release commit. A checkout
    #: past it keeps the same base version, so only this can rule out a downgrade.
    source_at_release: bool = False
    update_command: str | None = None


def base_version(version: str | None) -> str | None:
    if version is None:
        return None
    base = version.partition("+")[0]
    return base if _VERSION.fullmatch(base) else None


def version_numbers(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


def first_version(text: str) -> str | None:
    """The first `X.Y.Z` in free text such as `codex-cli 0.172.0` or `rust-v0.172.0`."""
    match = re.search(r"(?<![0-9.])" + _VERSION.pattern, text)
    return match[0] if match else None


def _allowed_redirect(url: str, hosts: frozenset[str]) -> bool:
    parsed = urlsplit(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname in hosts
        and parsed.port in (None, 443)
        and parsed.username is None
        and parsed.password is None
        and not parsed.fragment
    )


async def read_bounded(
    client: httpx.AsyncClient, url: str, *, redirect_hosts: frozenset[str], max_bytes: int
) -> bytes:
    """One uncompressed body of at most `max_bytes`, following only HTTPS redirects
    to `redirect_hosts`."""
    for _ in range(limits.RELEASE_CHECK_MAX_REDIRECTS + 1):
        async with client.stream("GET", url) as response:
            if response.is_redirect:
                target = str(response.url.join(response.headers["location"]))
                if not _allowed_redirect(target, redirect_hosts):
                    raise ValueError(f"redirect from {response.url.host} is not allowed")
                url = target
                continue
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity") != "identity":
                raise ValueError("unexpected content encoding")
            body = bytearray()
            async for chunk in response.aiter_raw():
                body.extend(chunk)
                if len(body) > max_bytes:
                    raise ValueError("response exceeds its size limit")
            return bytes(body)
    raise ValueError("too many redirects")


async def _metadata(client: httpx.AsyncClient, url: str) -> dict:
    data = json.loads(
        await read_bounded(
            client,
            url,
            redirect_hosts=_GITHUB_HOSTS,
            max_bytes=limits.RELEASE_CHECK_MAX_BYTES,
        )
    )
    if not isinstance(data, dict):
        raise ValueError("release metadata is not an object")
    return data


class _UnknownVersion(ValueError):
    pass


def failure_reason(
    exc: BaseException,
    source: str = "GitHub",
    deadline: float = limits.RELEASE_CHECK_DEADLINE_SECONDS,
) -> str:
    """A short reason safe to show and log: no response body, headers, or URL query."""

    if isinstance(exc, httpx.HTTPStatusError):
        response = exc.response
        if (
            response.status_code in (403, 429)
            and response.headers.get("x-ratelimit-remaining") == "0"
        ):
            return f"{source} rate limit reached (HTTP {response.status_code})"
        return f"{source} answered HTTP {response.status_code}"
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return f"no answer from {source} within {deadline} s"
    detail = (str(exc).splitlines() or [""])[0][:200] or type(exc).__name__
    if isinstance(exc, httpx.TransportError | OSError):
        return f"could not reach {source}: {detail}"
    # Our own validation messages, or a JSON decode error position.
    return detail


def _stable(data: dict) -> tuple[str, str]:
    tag, commit = data.get("tag_name"), data.get("target_commitish")
    if not isinstance(tag, str) or not tag.startswith("v") or not _VERSION.fullmatch(tag[1:]):
        raise _UnknownVersion("release version is malformed")
    if (
        data.get("draft") is not False
        or data.get("prerelease") is not False
        or not isinstance(commit, str)
        or not _COMMIT.fullmatch(commit)
    ):
        raise ValueError("release is not an exact published stable identity")
    return tag[1:], commit


def _checkout_head() -> str | None:
    root = source_checkout_root()
    if root is None:
        return None
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=limits.RELEASE_CHECK_DEADLINE_SECONDS,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip()


def _supervisor_version(data: dict) -> str | None:
    """The supervisor version a release bundles, from its one supervisor wheel."""
    assets = data.get("assets")
    if not isinstance(assets, list):
        return None
    versions = {
        match[1]
        for asset in assets
        if isinstance(asset, dict)
        and isinstance(asset.get("name"), str)
        and (match := _SUPERVISOR_WHEEL.fullmatch(asset["name"]))
    }
    return versions.pop() if len(versions) == 1 else None


def _companion_ready(data: dict, version: str, commit: str) -> bool:
    if (
        data.get("draft") is not False
        or data.get("tag_name") != f"desktop-v{version}"
        or data.get("target_commitish") != commit
    ):
        return False
    assets = data.get("assets")
    if not isinstance(assets, list):
        return False
    uploaded = {
        asset["name"]
        for asset in assets
        if isinstance(asset, dict)
        and isinstance(asset.get("name"), str)
        and _ASSET_NAME.fullmatch(asset["name"])
        and asset.get("state") == "uploaded"
    }
    return any(name.endswith(".zip") and f"{name}.sha256" in uploaded for name in uploaded)


class ReleaseCheck:
    def __init__(
        self,
        space: Literal["team", "personal"],
        current_version: str | None,
        *,
        pinned: bool = False,
        source_checkout: bool = False,
        supervisor_version: str | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._check_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pinned = pinned
        self._confirmed: tuple[str, str] | None = None
        # The installed receipt's supervisor version is a lower bound: a supervisor
        # updated since then only makes the extra step a harmless no-op.
        self._installed_supervisor = base_version(supervisor_version)
        self._release_supervisor: str | None = None
        self._notice = UpdateNotice(
            space=space,
            status="unchecked",
            current_version=base_version(current_version),
            source_checkout=source_checkout,
        )

    def snapshot(self) -> UpdateNotice:
        with self._lock:
            notice = self._notice
            release_supervisor = self._release_supervisor
        status = notice.status
        if os.environ.get("RCP_UPDATE_CHECK") == "off":
            status = "off"
        elif self._pinned:
            status = "pinned"
        elif notice.current_version is None:
            status = "unknown"
        command = None
        if status == "update_available":
            # Both are typed at the human's own prompt on this machine.
            route = OperatorRoute()
            if notice.space == "team":
                command = route.command(["rcp", "server", "update"], root=True)
                # The update refuses until the supervisor is at least the release's.
                if release_supervisor is not None and (
                    self._installed_supervisor is None
                    or version_numbers(release_supervisor)
                    > version_numbers(self._installed_supervisor)
                ):
                    supervisor = route.command(["rcp", "server", "supervisor", "update"], root=True)
                    command = f"{supervisor} && {command}"
            elif notice.source_checkout:
                command = route.command(["scripts/update-from-source", f"v{notice.latest_version}"])
        return notice.model_copy(update={"status": status, "update_command": command})

    def check(self, *, companion: bool = True) -> UpdateNotice:
        """One bounded cycle; called by the poller or the explicit CLI doctor."""
        with self._check_lock:
            return self._check(companion)

    def fresh(self, max_age_seconds: float) -> UpdateNotice:
        """The cache, first looked up again when its last check is older than the bound.

        Routes call this so opening a space never shows a result hours old. A
        reader that finds a lookup already running takes the cache rather than
        holding a request worker for it; one lookup serves them all.
        """
        if self._is_fresh(max_age_seconds) or not self._check_lock.acquire(blocking=False):
            return self.snapshot()
        try:
            if self._is_fresh(max_age_seconds):
                return self.snapshot()
            return self._check(companion=True)
        finally:
            self._check_lock.release()

    def _is_fresh(self, max_age_seconds: float) -> bool:
        with self._lock:
            checked = self._notice.checked_at
        return checked is not None and (
            (datetime.now(UTC) - checked).total_seconds() < max_age_seconds
        )

    def _check(self, companion: bool) -> UpdateNotice:
        if os.environ.get("RCP_UPDATE_CHECK") == "off":
            return self.snapshot()
        checked = datetime.now(UTC)
        try:
            version, commit, ready, supervisor = asyncio.run(self._lookup(companion))
        except (httpx.HTTPError, OSError, ValueError, TimeoutError, KeyError) as exc:
            reason = failure_reason(exc)
            _LOG.warning("Release check failed (%s): %s", type(exc).__name__, reason)
            with self._lock:
                self._notice = self._notice.model_copy(
                    update={
                        "status": "unknown" if isinstance(exc, _UnknownVersion) else "failed",
                        "checked_at": checked,
                        "failure_reason": reason,
                    }
                )
        else:
            at_release = self._notice.source_checkout and _checkout_head() == commit
            with self._lock:
                self._release_supervisor = supervisor
                current = self._notice.current_version
                newer = current is not None and version_numbers(version) > version_numbers(current)
                self._notice = self._notice.model_copy(
                    update={
                        "status": "update_available" if newer else "current",
                        "latest_version": version,
                        "checked_at": checked,
                        "last_success_at": datetime.now(UTC),
                        "failure_reason": None,
                        "companion_ready": ready,
                        "source_at_release": at_release,
                        "download_url": f"https://github.com/{REPOSITORY}/releases/tag/desktop-v{version}"
                        if ready
                        else None,
                    }
                )
        return self.snapshot()

    async def _lookup(self, companion: bool) -> tuple[str, str, bool, str | None]:
        async with asyncio.timeout(limits.RELEASE_CHECK_DEADLINE_SECONDS):
            async with httpx.AsyncClient(
                timeout=limits.RELEASE_CHECK_DEADLINE_SECONDS,
                follow_redirects=False,
                trust_env=False,
                headers={
                    "Accept": "application/vnd.github+json",
                    "Accept-Encoding": "identity",
                    "User-Agent": "rcp-release-check",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            ) as client:
                latest = await _metadata(client, f"{API_BASE}/latest")
                version, commit = _stable(latest)
                ready = self._confirmed == (version, commit)
                current = self.snapshot().current_version
                if (
                    companion
                    and not ready
                    and current is not None
                    and version_numbers(version) > version_numbers(current)
                ):
                    try:
                        data = await _metadata(client, f"{API_BASE}/tags/desktop-v{version}")
                    except httpx.HTTPStatusError as exc:
                        if exc.response.status_code != 404:
                            raise
                    else:
                        ready = _companion_ready(data, version, commit)
                        if ready:
                            self._confirmed = (version, commit)
                return version, commit, ready, _supervisor_version(latest)

    def start(self) -> None:
        if self._thread is not None or os.environ.get("RCP_UPDATE_CHECK") == "off":
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._poll, name="rcp-release-check", daemon=True)
        self._thread.start()

    def _poll(self) -> None:
        if self._stop.wait(limits.RELEASE_CHECK_START_DELAY_SECONDS):
            return
        while not self._stop.is_set():
            self.check()
            if self._stop.wait(limits.RELEASE_CHECK_INTERVAL_SECONDS):
                return

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None
