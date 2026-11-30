"""The newest published version of each provider CLI, looked up daily and held in memory."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import httpx

from rcp import limits
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.providers import PROVIDER_IDS, ProviderId, profile_for
from rcp.release_check import failure_reason, first_version, read_bounded, version_numbers
from rcp.runs.provider_auto_update import auto_updated, inside_home

if TYPE_CHECKING:
    from rcp.agents.launcher import ProviderReadiness
    from rcp.providers.base import ProviderLatestSource

_LOG = logging.getLogger(__name__)
_GITHUB_ACCEPT = "application/vnd.github+json"


@dataclass(frozen=True)
class LatestVersion:
    version: str
    first_seen: datetime


def _checks_off() -> bool:
    return os.environ.get("RCP_UPDATE_CHECK") == "off"


class ProviderLatest:
    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._lock = threading.Lock()
        self._known: dict[ProviderId, LatestVersion] = {}
        self._transport = transport
        self._now = now

    def snapshot(self) -> dict[ProviderId, LatestVersion]:
        if _checks_off():
            return {}
        with self._lock:
            return dict(self._known)

    def refresh(self, stop: threading.Event) -> None:
        """Look every source up once; a failure keeps that provider's last good value."""
        if _checks_off():
            return
        for provider in PROVIDER_IDS:
            source = profile_for(provider).native_update.latest
            if stop.is_set():
                return
            if source is None:
                continue
            host = httpx.URL(source.url).host
            try:
                version = asyncio.run(self._lookup(source))
            except (httpx.HTTPError, OSError, ValueError, TimeoutError) as exc:
                reason = failure_reason(exc, host, limits.PROVIDER_LATEST_DEADLINE_SECONDS)
                _LOG.info("Latest %s version lookup at %s failed: %s", provider, host, reason)
                continue
            with self._lock:
                known = self._known.get(provider)
                if known is None or known.version != version:
                    self._known[provider] = LatestVersion(version, self._now())

    async def _lookup(self, source: ProviderLatestSource) -> str:
        headers = {"Accept-Encoding": "identity", "User-Agent": "rcp-provider-latest"}
        if source.shape == "github_release":
            headers["Accept"] = _GITHUB_ACCEPT
        async with asyncio.timeout(limits.PROVIDER_LATEST_DEADLINE_SECONDS):
            async with httpx.AsyncClient(
                timeout=limits.PROVIDER_LATEST_DEADLINE_SECONDS,
                follow_redirects=False,
                trust_env=False,
                headers=headers,
                transport=self._transport,
            ) as client:
                body = await read_bounded(
                    client,
                    source.url,
                    redirect_hosts=frozenset(),
                    max_bytes=limits.PROVIDER_LATEST_MAX_BYTES,
                )
        text = body.decode("utf-8", errors="replace")
        if source.shape == "github_release":
            data = json.loads(text)
            tag = data.get("tag_name") if isinstance(data, dict) else None
            text = tag if isinstance(tag, str) else ""
        version = first_version(text)
        if version is None:
            raise ValueError("no version in the answer")
        return version


def update_available(
    readiness: ProviderReadiness,
    latest: LatestVersion | None,
    *,
    machine_id: str,
    space_kind: str,
    home: str,
    now: datetime,
) -> str | None:
    """The newer version a machine card row should offer, or None."""
    if latest is None or readiness.updating or readiness.version is None:
        return None
    installed = first_version(readiness.version)
    if installed is None or version_numbers(installed) >= version_numbers(latest.version):
        return None
    if readiness.updated_from == readiness.version:
        return None
    binary = readiness.binary_path
    if machine_id == BACKEND_MACHINE_ID and not inside_home(binary, home):
        return None
    grace = timedelta(seconds=limits.PROVIDER_AUTO_UPDATE_INTERVAL_SECONDS)
    if auto_updated(space_kind, machine_id, binary, home) and now - latest.first_seen <= grace:
        return None
    return latest.version
