from __future__ import annotations

import hashlib
import io
import json
import stat
import sys
import tarfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from rcp.api import create_app
from rcp.api.host_guard import HostGuardConfig
from rcp.phone_access import PhoneAccess, TailscaleTarball
from rcp.storage import AppStore

NODE_ID = "nFake1CNTRL"
ADDRESS = "https://lab.tail0000.ts.net"
LOGIN_URL = "https://login.tailscale.com/a/fake"
INVITE_URL = "https://login.tailscale.com/admin/invite/fake"
TOKEN = "tskey-api-secret-value"

FAKE_TAILSCALED = """
import os, pathlib, sys, time
state = pathlib.Path(next(a for a in sys.argv if a.startswith("--statedir=")).split("=", 1)[1])
(state / "tailscaled.state").touch()
(state / "fake-daemon-pid").write_text(str(os.getpid()))
while True:
    time.sleep(1)
"""

FAKE_TAILSCALE = """
import json, os, pathlib, sys
socket = pathlib.Path(sys.argv[1].split("=", 1)[1])
state, command = socket.parent, sys.argv[2:]
with (state / "fake-calls").open("a") as log:
    log.write(" ".join(command) + "\\n")
try:
    os.kill(int((state / "fake-daemon-pid").read_text()), 0)
except (OSError, ValueError):
    sys.exit(1)
if command[0] == "up":
    (state / "fake-auth-url").touch()
elif command[0] == "status":
    if (state / "fake-logged-in").exists():
        print(json.dumps({"BackendState": "Running",
                          "Self": {"ID": "%s", "DNSName": "lab.tail0000.ts.net."}}))
    else:
        url = "%s" if (state / "fake-auth-url").exists() else ""
        print(json.dumps({"BackendState": "NeedsLogin", "AuthURL": url}))
"""


FAKE_SOURCES = {
    "tailscaled": f"#!{sys.executable}\n{FAKE_TAILSCALED}",
    "tailscale": f"#!{sys.executable}\n{FAKE_TAILSCALE % (NODE_ID, LOGIN_URL)}",
}


def _fake_binaries(directory: Path) -> None:
    directory.mkdir(parents=True)
    for name, source in FAKE_SOURCES.items():
        (directory / name).write_text(source)
        (directory / name).chmod(0o755)


def _fake_tarball() -> tuple[TailscaleTarball, httpx.MockTransport]:
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w:gz") as archive:
        for name, source in {**FAKE_SOURCES, "systemd/tailscaled.service": ""}.items():
            member = tarfile.TarInfo(f"tailscale_9.9.9_amd64/{name}")
            member.size = len(source.encode())
            archive.addfile(member, io.BytesIO(source.encode()))
    body = payload.getvalue()
    tarball = TailscaleTarball(
        "9.9.9", "https://pkgs.example/tailscale_9.9.9_amd64.tgz", hashlib.sha256(body).hexdigest()
    )
    return tarball, httpx.MockTransport(lambda _request: httpx.Response(200, content=body))


def _tailscale_api(request: httpx.Request) -> httpx.Response:
    if request.headers["authorization"] != f"Bearer {TOKEN}":
        return httpx.Response(401)
    if request.method == "GET" and request.url.path == f"/api/v2/device/{NODE_ID}":
        return httpx.Response(200, json={"nodeId": NODE_ID})
    if request.method == "POST" and request.url.path == f"/api/v2/device/{NODE_ID}/device-invites":
        assert json.loads(request.content) == [{"multiUse": False}]
        return httpx.Response(200, json=[{"deviceId": NODE_ID, "inviteUrl": INVITE_URL}])
    return httpx.Response(404)


@pytest.fixture
def team(tmp_path, monkeypatch):
    monkeypatch.delenv("RCP_TEAM_ACCESS_URL", raising=False)
    monkeypatch.setattr("rcp.team_access.INSTALLED_TEAM_CONFIG_PATH", tmp_path / "team.toml")
    store, bootstrap = AppStore.initialize_team_space(tmp_path / "rcp.sqlite3", "Team Lab")
    _, token = store.enroll_team_member(bootstrap, "Alice")
    _fake_binaries(tmp_path / "phone-access" / "bin")
    phone_access = PhoneAccess(tmp_path, api_transport=httpx.MockTransport(_tailscale_api))
    app = create_app(
        data_dir=tmp_path,
        request_host_guard=HostGuardConfig(port=8421),
        phone_access=phone_access,
    )
    client = TestClient(app, base_url="https://127.0.0.1:8421")
    assert client.post("/api/team/session/exchange", json={"token": token}).status_code == 200
    yield client, phone_access
    phone_access.stop()


def test_member_turns_phone_access_on_and_invites_a_phone(team) -> None:
    client, phone_access = team
    state_dir = phone_access.state_dir
    assert client.get("/api/team/phone-access").json()["status"] == "off"
    assert client.post("/api/team/devices/pairings", json={}).json()["connect_url"] is None

    signing_in = client.post("/api/team/phone-access/start", json={}).json()
    assert signing_in == {"status": "signing_in", "login_url": LOGIN_URL, "address": None}
    assert "up --hostname=team-lab" in (state_dir / "fake-calls").read_text()
    assert client.post("/api/team/phone-access/invites", json={}).status_code == 409

    (state_dir / "fake-logged-in").touch()
    needs_token = client.get("/api/team/phone-access").json()
    assert needs_token == {"status": "needs_token", "login_url": None, "address": ADDRESS}
    assert "serve --bg 8421" in (state_dir / "fake-calls").read_text()
    pairing = client.post("/api/team/devices/pairings", json={}).json()
    assert pairing["connect_url"] == f"{ADDRESS}/#pair={pairing['code']}"

    refused = client.put("/api/team/phone-access/token", json={"token": "tskey-api-wrong"})
    assert refused.status_code == 409
    accepted = client.put("/api/team/phone-access/token", json={"token": TOKEN})
    assert accepted.json() == {"status": "ready", "login_url": None, "address": ADDRESS}
    assert stat.S_IMODE((state_dir / "api-token").stat().st_mode) == 0o600
    invite = client.post("/api/team/phone-access/invites", json={})
    assert invite.json() == {"invite_url": INVITE_URL}
    for response in (refused, accepted, invite, client.get("/api/team/phone-access")):
        assert TOKEN not in response.text


def test_host_guard_follows_the_signed_in_node(team) -> None:
    client, phone_access = team
    client.post("/api/team/phone-access/start", json={})
    phone_name = TestClient(client.app, base_url=ADDRESS)
    assert phone_name.get("/api/health").status_code == 421

    (phone_access.state_dir / "fake-logged-in").touch()
    client.get("/api/team/phone-access")
    assert phone_name.get("/api/health").status_code == 200
    assert (
        TestClient(client.app, base_url="https://other.tail0000.ts.net")
        .get("/api/health")
        .status_code
        == 421
    )

    phone_access.stop()
    assert client.get("/api/team/phone-access").json()["status"] == "unreachable"
    assert phone_name.get("/api/health").status_code == 421


def test_backend_restart_brings_a_signed_in_node_back(team, tmp_path) -> None:
    client, phone_access = team
    client.post("/api/team/phone-access/start", json={})
    (phone_access.state_dir / "fake-logged-in").touch()
    phone_access.stop()

    restarted = PhoneAccess(tmp_path)
    try:
        restarted.resume(8421)
        assert restarted.address == ADDRESS
        calls = (phone_access.state_dir / "fake-calls").read_text().splitlines()
        assert calls[-1] == "serve --bg 8421"
    finally:
        restarted.stop()


def test_turning_on_downloads_verified_binaries_when_absent(team, tmp_path) -> None:
    client, _ = team
    tarball, transport = _fake_tarball()
    fresh = PhoneAccess(tmp_path / "fresh", tarball=tarball, download_transport=transport)
    client.app.state.phone_access = fresh
    try:
        assert client.get("/api/team/phone-access").json()["status"] == "off"
        started = client.post("/api/team/phone-access/start", json={}).json()
        assert started == {"status": "signing_in", "login_url": LOGIN_URL, "address": None}
        for name in ("tailscale", "tailscaled"):
            assert stat.S_IMODE((fresh.binary_dir / name).stat().st_mode) == 0o755
        assert sorted(path.name for path in fresh.binary_dir.iterdir()) == [
            "tailscale",
            "tailscaled",
        ]
    finally:
        fresh.stop()

    tampered = TailscaleTarball(tarball.version, tarball.url, "0" * 64)
    client.app.state.phone_access = PhoneAccess(
        tmp_path / "tampered", tarball=tampered, download_transport=transport
    )
    refused = client.post("/api/team/phone-access/start", json={})
    assert refused.status_code == 503
    assert refused.json()["detail"].startswith("Could not download Tailscale")
    assert client.get("/api/team/phone-access").json()["status"] == "off"


def test_operator_address_takes_precedence(team, monkeypatch) -> None:
    client, _ = team
    monkeypatch.setenv("RCP_TEAM_ACCESS_URL", "https://operator.example")
    assert client.get("/api/team/phone-access").json() == {
        "status": "operator",
        "login_url": None,
        "address": None,
    }
    assert client.post("/api/team/phone-access/start", json={}).status_code == 409


def test_operator_tailscale_address_invites_through_the_operator_node(team, monkeypatch) -> None:
    client, phone_access = team
    monkeypatch.setenv("RCP_TEAM_ACCESS_URL", "https://wth.tail0000.ts.net")

    def operator_api(request: httpx.Request) -> httpx.Response:
        if request.headers["authorization"] != f"Bearer {TOKEN}":
            return httpx.Response(401)
        if request.url.path == "/api/v2/tailnet/-/devices":
            devices = [
                {"id": "1", "nodeId": "nOther", "name": "laptop.tail0000.ts.net"},
                {"id": "2", "nodeId": "nOperator", "name": "wth.tail0000.ts.net"},
            ]
            return httpx.Response(200, json={"devices": devices})
        if request.url.path == "/api/v2/device/nOperator/device-invites":
            return httpx.Response(200, json=[{"inviteUrl": INVITE_URL}])
        return httpx.Response(404)

    client.app.state.phone_access = PhoneAccess(
        phone_access.state_dir.parent / "operator", api_transport=httpx.MockTransport(operator_api)
    )
    address = "https://wth.tail0000.ts.net"
    assert client.get("/api/team/phone-access").json() == {
        "status": "needs_token",
        "login_url": None,
        "address": address,
    }
    assert client.post("/api/team/phone-access/start", json={}).status_code == 409
    assert client.put("/api/team/phone-access/token", json={"token": "wrong"}).status_code == 409
    accepted = client.put("/api/team/phone-access/token", json={"token": TOKEN})
    assert accepted.json() == {"status": "ready", "login_url": None, "address": address}
    assert client.post("/api/team/phone-access/invites", json={}).json() == {
        "invite_url": INVITE_URL
    }
