"""Phone access: RCP's own rootless Tailscale node for a team server.

A team server whose operator configured no address can still be reached from a
phone. Turning it on downloads Tailscale's checksum-pinned standalone binaries
into the data directory when they are missing; the backend runs ``tailscaled``
as its child in userspace-networking mode, with its state, socket and the
members' Tailscale API access token beside them. Signing the node in, Serve and device share invites make the team
server reachable. The token is stored 0600 and never leaves the backend.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import tarfile
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import httpx

from rcp.limits import (
    PHONE_ACCESS_API_TIMEOUT_SECONDS,
    PHONE_ACCESS_COMMAND_TIMEOUT_SECONDS,
    PHONE_ACCESS_DAEMON_START_TIMEOUT_SECONDS,
    PHONE_ACCESS_DOWNLOAD_TIMEOUT_SECONDS,
    PHONE_ACCESS_LOGIN_URL_TIMEOUT_SECONDS,
    PHONE_ACCESS_MAX_TARBALL_BYTES,
    PHONE_ACCESS_POLL_SECONDS,
    PHONE_ACCESS_SERVE_TIMEOUT_SECONDS,
    PHONE_ACCESS_SIGN_IN_WAIT_SECONDS,
    PHONE_ACCESS_STOP_TIMEOUT_SECONDS,
)

logger = logging.getLogger(__name__)

PhoneAccessStatus = Literal["operator", "off", "signing_in", "needs_token", "ready", "unreachable"]

TAILSCALE_API = "https://api.tailscale.com"
TAILSCALE_BINARIES = ("tailscale", "tailscaled")
_SIGNING_IN = frozenset({"NeedsLogin", "NeedsMachineAuth"})
_HOSTNAME_INVALID = re.compile(r"[^a-z0-9-]+")
_DAEMON_LOG_TAIL_BYTES = 2048


@dataclass(frozen=True)
class TailscaleTarball:
    version: str
    url: str
    sha256: str

    @property
    def directory(self) -> str:
        return self.url.rsplit("/", 1)[-1].removesuffix(".tgz")


TAILSCALE_TARBALL = TailscaleTarball(
    version="1.106.4",
    url="https://pkgs.tailscale.com/stable/tailscale_1.106.4_amd64.tgz",
    sha256="b2ed0c7b6109669d690ceef57e9112a0fc24f45c5cafacdc2ae999a91d1050f1",
)


@dataclass(frozen=True)
class PhoneAccessState:
    status: PhoneAccessStatus
    login_url: str | None = None
    address: str | None = None


class PhoneAccessUnavailable(RuntimeError):
    """Tailscale is not installed here, or its daemon would not start."""


class PhoneAccessRefused(RuntimeError):
    """The node or the Tailscale API cannot do this yet; the message says why."""


def install_tailscale(
    destination: Path,
    tarball: TailscaleTarball = TAILSCALE_TARBALL,
    *,
    transport: httpx.BaseTransport | None = None,
) -> None:
    """Download, verify and place both binaries in the destination directory."""

    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as staging:
        archive_path = Path(staging) / "tailscale.tgz"
        _download(tarball.url, archive_path, transport=transport)
        with archive_path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != tarball.sha256:
            raise ValueError(f"Tailscale {tarball.version} download failed its checksum.")
        with tarfile.open(archive_path, "r:gz") as archive:
            for name in TAILSCALE_BINARIES:
                try:
                    member = archive.getmember(f"{tarball.directory}/{name}")
                except KeyError as exc:
                    raise ValueError(f"The Tailscale archive has no {name}.") from exc
                source = archive.extractfile(member) if member.isfile() else None
                if source is None:
                    raise ValueError(f"The Tailscale archive has no regular {name}.")
                staged = Path(staging) / name
                staged.write_bytes(source.read())
                staged.chmod(0o755)
        for name in TAILSCALE_BINARIES:
            os.replace(Path(staging) / name, destination / name)


def _download(url: str, target: Path, *, transport: httpx.BaseTransport | None) -> None:
    size = 0
    with (
        httpx.Client(
            transport=transport,
            follow_redirects=True,
            timeout=PHONE_ACCESS_DOWNLOAD_TIMEOUT_SECONDS,
        ) as client,
        client.stream("GET", url) as response,
    ):
        response.raise_for_status()
        with target.open("wb") as stream:
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > PHONE_ACCESS_MAX_TARBALL_BYTES:
                    raise ValueError("The Tailscale download exceeds its size limit.")
                stream.write(chunk)


def node_hostname(space_name: str) -> str:
    slug = _HOSTNAME_INVALID.sub("-", space_name.lower()).strip("-")[:63].strip("-")
    return slug or "rcp"


class PhoneAccess:
    """One per team backend: owns the tailscaled child and the stored API token."""

    def __init__(
        self,
        data_dir: Path,
        *,
        tarball: TailscaleTarball = TAILSCALE_TARBALL,
        download_transport: httpx.BaseTransport | None = None,
        api_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.state_dir = data_dir / "phone-access"
        self.binary_dir = self.state_dir / "bin"
        self._tailscale = self.binary_dir / "tailscale"
        self._tailscaled = self.binary_dir / "tailscaled"
        self._tarball = tarball
        self._download_transport = download_transport
        self._api_transport = api_transport
        self._lock = threading.Lock()
        self._daemon: subprocess.Popen[bytes] | None = None
        self._sign_in: subprocess.Popen[bytes] | None = None
        self._served = False
        self.address: str | None = None

    @property
    def _socket(self) -> Path:
        return self.state_dir / "tailscaled.sock"

    @property
    def _node_state(self) -> Path:
        return self.state_dir / "tailscaled.state"

    @property
    def _token_path(self) -> Path:
        return self.state_dir / "api-token"

    @property
    def _daemon_log(self) -> Path:
        return self.state_dir / "tailscaled.log"

    def installed(self) -> bool:
        return all(os.access(path, os.X_OK) for path in (self._tailscale, self._tailscaled))

    def state(self, port: int) -> PhoneAccessState:
        with self._lock:
            return self._refresh(port)

    def start(self, port: int, hostname: str) -> PhoneAccessState:
        """Start or restart the node; while it needs a login, return the login URL."""

        with self._lock:
            if not self.installed():
                self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                try:
                    install_tailscale(
                        self.binary_dir, self._tarball, transport=self._download_transport
                    )
                except (OSError, ValueError, tarfile.TarError, httpx.HTTPError) as exc:
                    raise PhoneAccessUnavailable(f"Could not download Tailscale: {exc}") from exc
            status = self._status()
            if status is None:
                self._start_daemon()
                status = self._wait_for_daemon()
            if status.get("BackendState") in _SIGNING_IN:
                self._request_login(hostname)
            return self._refresh(port)

    def resume(self, port: int) -> None:
        """At backend startup, bring back a node this data directory already holds."""

        try:
            with self._lock:
                if not (self.installed() and self._node_state.exists()):
                    return
                if self._status() is None:
                    self._start_daemon()
                    self._wait_for_daemon()
                self._refresh(port)
        except (OSError, PhoneAccessUnavailable) as exc:
            logger.warning("Phone access did not resume: %s", exc)

    def stop(self) -> None:
        with self._lock:
            for process in (self._sign_in, self._daemon):
                if process is not None and process.poll() is None:
                    _terminate(process)
            self._sign_in = None
            self._daemon = None
            self._served = False
            self.address = None

    def set_token(
        self, token: str, port: int, operator_host: str | None = None
    ) -> PhoneAccessState:
        """Store a token that can see this server's node: RCP's own, or the operator's."""

        with self._lock:
            self._device_id(token, operator_host)
            self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            descriptor = os.open(
                self._token_path.with_suffix(".tmp"),
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW,
                0o600,
            )
            with os.fdopen(descriptor, "w") as stream:
                stream.write(token)
            os.replace(self._token_path.with_suffix(".tmp"), self._token_path)
            if operator_host is not None:
                return self.operator_state(operator_host)
            return self._refresh(port)

    def operator_state(self, operator_host: str) -> PhoneAccessState:
        """The operator's Tailscale node serves the team; only the invite token is RCP's."""

        status: PhoneAccessStatus = "ready" if self._token_path.exists() else "needs_token"
        return PhoneAccessState(status, address=f"https://{operator_host}")

    def create_invite(self, operator_host: str | None = None) -> str:
        """A single-use share invite for the serving node, for one member to accept."""

        with self._lock:
            try:
                token = self._token_path.read_text().strip()
            except FileNotFoundError as exc:
                raise PhoneAccessRefused("Add a Tailscale access token first.") from exc
            node = quote(self._device_id(token, operator_host), safe="")
            response = self._api(
                "POST", f"/api/v2/device/{node}/device-invites", token, json=[{"multiUse": False}]
            )
            if not response.is_success:
                raise PhoneAccessRefused(
                    f"Tailscale refused the share invite (HTTP {response.status_code})."
                )
            try:
                invite_url = response.json()[0]["inviteUrl"]
            except (ValueError, LookupError, TypeError) as exc:
                raise PhoneAccessRefused("Tailscale returned no invite link.") from exc
            if not isinstance(invite_url, str) or not invite_url.startswith("https://"):
                raise PhoneAccessRefused("Tailscale returned no invite link.")
            return invite_url

    def _device_id(self, token: str, operator_host: str | None) -> str:
        if operator_host is None:
            node_id = self._node_id()
            response = self._api("GET", f"/api/v2/device/{quote(node_id, safe='')}", token)
            _require_api_success(response)
            return node_id
        response = self._api("GET", "/api/v2/tailnet/-/devices", token)
        _require_api_success(response)
        try:
            devices = response.json()["devices"]
            return next(
                str(device.get("nodeId") or device["id"])
                for device in devices
                if str(device.get("name", "")).rstrip(".").lower() == operator_host
            )
        except StopIteration as exc:
            raise PhoneAccessRefused(
                f"That token's tailnet has no device named {operator_host}."
            ) from exc
        except (ValueError, LookupError, TypeError, AttributeError) as exc:
            raise PhoneAccessRefused("Tailscale returned an unreadable device list.") from exc

    def _refresh(self, port: int) -> PhoneAccessState:
        state = self._read_state(port)
        self.address = state.address
        return state

    def _read_state(self, port: int) -> PhoneAccessState:
        if not (self.installed() and self._node_state.exists()):
            return PhoneAccessState("off")
        status = self._status()
        if status is None:
            return PhoneAccessState("unreachable")
        backend_state = status.get("BackendState")
        if backend_state in _SIGNING_IN:
            login_url = status.get("AuthURL")
            return PhoneAccessState("signing_in", login_url=login_url or None)
        dns_name = str((status.get("Self") or {}).get("DNSName") or "").rstrip(".")
        if backend_state != "Running" or not dns_name or not self._serve(port):
            return PhoneAccessState("unreachable")
        status_name = "ready" if self._token_path.exists() else "needs_token"
        return PhoneAccessState(status_name, address=f"https://{dns_name}")

    def _serve(self, port: int) -> bool:
        if self._served:
            return True
        try:
            result = self._tailscale_command(
                ("serve", "--bg", str(port)), timeout=PHONE_ACCESS_SERVE_TIMEOUT_SECONDS
            )
        except subprocess.TimeoutExpired:
            logger.warning("tailscale serve did not finish; is HTTPS enabled for the tailnet?")
            return False
        if result.returncode != 0:
            logger.warning("tailscale serve failed: %s", result.stderr.strip()[-500:])
            return False
        self._served = True
        return True

    def _node_id(self) -> str:
        status = self._status() or {}
        node_id = (status.get("Self") or {}).get("ID")
        if status.get("BackendState") != "Running" or not node_id:
            raise PhoneAccessRefused("Phone access is not signed in.")
        return str(node_id)

    def _status(self) -> dict | None:
        if not self.installed():
            return None
        try:
            result = self._tailscale_command(
                ("status", "--json"), timeout=PHONE_ACCESS_COMMAND_TIMEOUT_SECONDS
            )
        except subprocess.TimeoutExpired:
            return None
        if result.returncode != 0:
            return None
        try:
            status = json.loads(result.stdout)
        except ValueError:
            return None
        return status if isinstance(status, dict) else None

    def _tailscale_command(
        self, arguments: tuple[str, ...], *, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(self._tailscale), f"--socket={self._socket}", *arguments],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def _start_daemon(self) -> None:
        if self._daemon is not None and self._daemon.poll() is None:
            _terminate(self._daemon)
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self._daemon_log.open("wb") as log:
            self._daemon = subprocess.Popen(
                [
                    str(self._tailscaled),
                    "--tun=userspace-networking",
                    f"--statedir={self.state_dir}",
                    f"--socket={self._socket}",
                    "--port=0",
                ],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        self._served = False

    def _wait_for_daemon(self) -> dict:
        deadline = time.monotonic() + PHONE_ACCESS_DAEMON_START_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            status = self._status()
            if status is not None:
                return status
            if self._daemon is not None and self._daemon.poll() is not None:
                break
            time.sleep(PHONE_ACCESS_POLL_SECONDS)
        raise PhoneAccessUnavailable(f"tailscaled did not start: {self._daemon_log_tail()}")

    def _daemon_log_tail(self) -> str:
        try:
            with self._daemon_log.open("rb") as stream:
                stream.seek(max(0, stream.seek(0, os.SEEK_END) - _DAEMON_LOG_TAIL_BYTES))
                return stream.read().decode(errors="replace").strip() or "no output"
        except OSError:
            return "no output"

    def _request_login(self, hostname: str) -> None:
        if self._sign_in is None or self._sign_in.poll() is not None:
            self._sign_in = subprocess.Popen(
                [
                    str(self._tailscale),
                    f"--socket={self._socket}",
                    "up",
                    f"--hostname={hostname}",
                    f"--timeout={PHONE_ACCESS_SIGN_IN_WAIT_SECONDS}s",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        deadline = time.monotonic() + PHONE_ACCESS_LOGIN_URL_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            status = self._status() or {}
            if status.get("AuthURL") or status.get("BackendState") == "Running":
                return
            time.sleep(PHONE_ACCESS_POLL_SECONDS)

    def _api(self, method: str, path: str, token: str, **kwargs) -> httpx.Response:
        try:
            with httpx.Client(
                base_url=TAILSCALE_API,
                transport=self._api_transport,
                timeout=PHONE_ACCESS_API_TIMEOUT_SECONDS,
            ) as client:
                return client.request(
                    method, path, headers={"Authorization": f"Bearer {token}"}, **kwargs
                )
        except httpx.HTTPError as exc:
            raise PhoneAccessRefused("The Tailscale API could not be reached.") from exc


def _require_api_success(response: httpx.Response) -> None:
    if response.status_code in {401, 403}:
        raise PhoneAccessRefused("Tailscale did not accept that access token.")
    if not response.is_success:
        raise PhoneAccessRefused(
            f"Tailscale could not check the token (HTTP {response.status_code})."
        )


def _terminate(process: subprocess.Popen[bytes]) -> None:
    process.terminate()
    try:
        process.wait(timeout=PHONE_ACCESS_STOP_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


__all__ = [
    "TAILSCALE_BINARIES",
    "TAILSCALE_TARBALL",
    "PhoneAccess",
    "PhoneAccessRefused",
    "PhoneAccessState",
    "PhoneAccessStatus",
    "PhoneAccessUnavailable",
    "TailscaleTarball",
    "install_tailscale",
    "node_hostname",
]
