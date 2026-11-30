from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from rcp.agents.launcher import ProviderReadiness
from rcp.limits import PROVIDER_AUTO_UPDATE_INTERVAL_SECONDS
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.provider_latest import LatestVersion, ProviderLatest, update_available
from rcp.providers import profile_for

BODIES = {
    "api.github.com/repos/openai/codex/releases/latest": json.dumps(
        {"tag_name": "rust-v0.172.0", "assets": []}
    ).encode(),
    "downloads.claude.ai/claude-code-releases/latest": b"2.1.332\n",
    "api.github.com/repos/anomalyco/opencode/releases/latest": json.dumps(
        {"tag_name": "v1.19.6"}
    ).encode(),
    "antigravity-cli-auto-updater-974169037036.us-central1.run.app/": (
        b"Antigravity CLI auto updater is running! Stable Version: 1.5.20. Rolled out to 100%"
    ),
}
NOW = datetime(2026, 11, 30, tzinfo=UTC)
HOME = "/home/lab"


def _key(request: httpx.Request) -> str:
    return f"{request.url.host}{request.url.path}"


def _latest(
    bodies: dict[str, object], requests: list[str] | None = None, now=lambda: NOW
) -> ProviderLatest:
    def handle(request: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(_key(request))
        body = bodies.get(_key(request))
        if isinstance(body, int):
            return httpx.Response(body)
        return (
            httpx.Response(200, stream=httpx.ByteStream(body))
            if isinstance(body, bytes)
            else httpx.Response(404)
        )

    return ProviderLatest(transport=httpx.MockTransport(handle), now=now)


@pytest.fixture(autouse=True)
def checks_on(monkeypatch):
    monkeypatch.delenv("RCP_UPDATE_CHECK", raising=False)


def test_each_source_parses_its_recorded_body():
    accepts: dict[str, str | None] = {}

    def handle(request: httpx.Request) -> httpx.Response:
        accepts[request.url.host] = request.headers.get("accept")
        return httpx.Response(200, stream=httpx.ByteStream(BODIES[_key(request)]))

    latest = ProviderLatest(transport=httpx.MockTransport(handle), now=lambda: NOW)
    latest.refresh(threading.Event())
    assert accepts["api.github.com"] == "application/vnd.github+json"
    assert accepts["downloads.claude.ai"] != "application/vnd.github+json"
    assert {provider: value.version for provider, value in latest.snapshot().items()} == {
        "codex": "0.172.0",
        "claude": "2.1.332",
        "opencode": "1.19.6",
        "agy": "1.5.20",
    }


def test_every_source_is_declared_on_its_profile():
    for provider in ("codex", "claude", "opencode", "agy"):
        source = profile_for(provider).native_update.latest
        assert source is not None
        assert f"{httpx.URL(source.url).host}{httpx.URL(source.url).path}" in BODIES


def test_failed_fetch_keeps_last_good_value_and_its_first_seen():
    bodies = dict(BODIES)
    latest = _latest(bodies)
    latest.refresh(threading.Event())
    first = latest.snapshot()["claude"]
    bodies["downloads.claude.ai/claude-code-releases/latest"] = 503
    latest.refresh(threading.Event())
    assert latest.snapshot()["claude"] == first


def test_unparseable_body_records_nothing():
    latest = _latest(BODIES | {"downloads.claude.ai/claude-code-releases/latest": b"soon"})
    latest.refresh(threading.Event())
    assert "claude" not in latest.snapshot()


def test_a_new_version_resets_first_seen():
    bodies = dict(BODIES)
    clock = [NOW]
    latest = _latest(bodies, now=lambda: clock[0])
    latest.refresh(threading.Event())
    clock[0] = NOW + timedelta(hours=5)
    latest.refresh(threading.Event())
    assert latest.snapshot()["claude"].first_seen == NOW
    bodies["downloads.claude.ai/claude-code-releases/latest"] = b"2.1.340"
    latest.refresh(threading.Event())
    assert latest.snapshot()["claude"] == LatestVersion("2.1.340", NOW + timedelta(hours=5))


def test_off_makes_no_fetch_and_hides_known_versions(monkeypatch):
    requests: list[str] = []
    latest = _latest(BODIES, requests)
    latest.refresh(threading.Event())
    monkeypatch.setenv("RCP_UPDATE_CHECK", "off")
    requests.clear()
    latest.refresh(threading.Event())
    assert requests == []
    assert latest.snapshot() == {}


def test_redirects_are_refused():
    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/moved":
            return httpx.Response(200, stream=httpx.ByteStream(b"9.9.9"))
        return httpx.Response(302, headers={"location": f"https://{request.url.host}/moved"})

    latest = ProviderLatest(transport=httpx.MockTransport(handle), now=lambda: NOW)
    latest.refresh(threading.Event())
    assert latest.snapshot() == {}


def test_stop_ends_refresh_between_sources():
    stop = threading.Event()
    requests: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(_key(request))
        stop.set()
        return httpx.Response(200, stream=httpx.ByteStream(BODIES[_key(request)]))

    ProviderLatest(transport=httpx.MockTransport(handle), now=lambda: NOW).refresh(stop)
    assert len(requests) == 1


def _row(version: str | None = "codex-cli 0.171.0", **changes) -> ProviderReadiness:
    return ProviderReadiness(
        provider="codex",
        installed=True,
        authenticated=True,
        version=version,
        binary_path=f"{HOME}/.local/bin/codex",
    ).model_copy(update=changes)


def _tag(row: ProviderReadiness, *, machine_id="gpu-1", space_kind="personal", seen=NOW):
    return update_available(
        row,
        LatestVersion("0.172.0", seen),
        machine_id=machine_id,
        space_kind=space_kind,
        home=HOME,
        now=NOW,
    )


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (_row(), "0.172.0"),
        (_row("codex-cli 0.172.0"), None),
        (_row("codex-cli 0.180.0"), None),
        (_row("codex nightly"), None),
        (_row(None), None),
        (_row(updating=True), None),
        (_row(update_warning="2 turns are using Codex."), "0.172.0"),
        (_row(updated_from="codex-cli 0.171.0"), None),
        (_row(updated_from="codex-cli 0.160.0"), "0.172.0"),
    ],
)
def test_remote_row_tag(row, expected):
    assert _tag(row) == expected


def test_no_known_latest_means_no_tag():
    assert (
        update_available(
            _row(), None, machine_id="gpu-1", space_kind="personal", home=HOME, now=NOW
        )
        is None
    )


def test_personal_backend_home_row_is_tagged_and_out_of_home_is_not():
    assert _tag(_row(), machine_id=BACKEND_MACHINE_ID) == "0.172.0"
    outside = _row(binary_path="/opt/homebrew/bin/codex")
    assert _tag(outside, machine_id=BACKEND_MACHINE_ID) is None
    assert _tag(outside) == "0.172.0"


def test_team_backend_home_row_waits_one_auto_update_interval():
    interval = timedelta(seconds=PROVIDER_AUTO_UPDATE_INTERVAL_SECONDS)
    team = {"machine_id": BACKEND_MACHINE_ID, "space_kind": "team"}
    assert _tag(_row(), seen=NOW - interval + timedelta(minutes=1), **team) is None
    assert _tag(_row(), seen=NOW - interval, **team) is None
    assert _tag(_row(), seen=NOW - interval - timedelta(minutes=1), **team) == "0.172.0"
    assert _tag(_row(), space_kind="team", seen=NOW) == "0.172.0"
