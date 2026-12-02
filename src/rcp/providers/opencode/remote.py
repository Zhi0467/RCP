"""OpenCode's turn boundaries, as an execution host reads them.

Shipped as source text to execution hosts by `rcp.providers.remote_bundle`,
after the shared bases, so it may import only the standard library. The guarded
import serves the local copy. OpenCode keeps its sessions in one SQLite
database rather than in files. Its session format prepares native forks; RCP
does not index its sessions yet.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import selectors
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING or "SessionFormat" not in globals():
    from rcp.providers.session_format import SessionFormat

if "OPENCODE_SESSION_FORK_TIMEOUT_SECONDS" not in globals():
    from rcp.limits import OPENCODE_SESSION_FORK_TIMEOUT_SECONDS
else:
    OPENCODE_SESSION_FORK_TIMEOUT_SECONDS = globals()["OPENCODE_SESSION_FORK_TIMEOUT_SECONDS"]

if "TurnFence" not in globals():
    from rcp.providers.turn_fence import TurnFence


#: The line RCP's launch wrapper prints once `opencode run` has exited.
EXIT_MARKER = "rcp.provider_exit"
FORK_SESSION_MARKER = ".rcp-fork-session"


class OpenCodeRunTurnFence(TurnFence):
    """`opencode run --format json`, ended by RCP's report of its exit."""

    def _output(self, value: dict) -> None:
        # OpenCode itself prints nothing at the end of a turn, and an error is
        # followed by its exit anyway. The launch wrapper adds this line once the
        # process has exited.
        if value.get("type") == EXIT_MARKER:
            self.terminal = True


class _OpenCodeForkServer:
    def __init__(self, *, binary, cwd, environment):
        self.deadline = time.monotonic() + OPENCODE_SESSION_FORK_TIMEOUT_SECONDS
        self.password = secrets.token_urlsafe()
        self.process = subprocess.Popen(
            [binary, "serve", "--pure", "--hostname", "127.0.0.1", "--port", "0"],
            cwd=cwd,
            env={
                **(environment if environment is not None else os.environ),
                "OPENCODE_SERVER_PASSWORD": self.password,
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        self.url = ""

    def remaining(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("OpenCode session fork timed out.")
        return remaining

    def __enter__(self):
        try:
            assert self.process.stdout is not None
            with selectors.DefaultSelector() as selector:
                selector.register(self.process.stdout, selectors.EVENT_READ)
                output = b""
                while not self.url:
                    if not selector.select(self.remaining()):
                        raise TimeoutError("OpenCode session fork timed out.")
                    chunk = os.read(self.process.stdout.fileno(), 4096)
                    if not chunk:
                        raise ValueError("OpenCode fork server exited before listening.")
                    output = (output + chunk)[-16384:]
                    match = re.search(rb"listening on\s+(http://127\.0\.0\.1:\d+)", output)
                    if match:
                        self.url = match.group(1).decode()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *args):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=max(0, self.deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.process.stdout is not None:
            self.process.stdout.close()

    def request(self, method, path, body=None):
        token = base64.b64encode(f"opencode:{self.password}".encode()).decode()
        request = urllib.request.Request(
            self.url + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Basic {token}", "Content-Type": "application/json"},
            method=method,
        )
        with urllib.request.urlopen(request, timeout=self.remaining()) as response:
            return json.load(response)


class OpenCodeSessionFormat(SessionFormat):
    """Prepare a verified native fork on the machine that owns the session."""

    def prepare_session_fork(
        self,
        *,
        source_session_id: str,
        source_cwd: Path,
        cwd: Path,
        cut: str | None = None,
        binary: str | None = None,
        environment: dict[str, str] | None = None,
    ) -> None:
        if cut is None:
            return
        marker = cwd / FORK_SESSION_MARKER
        origin = cwd / f"{FORK_SESSION_MARKER}-origin"
        identity = {"source": source_session_id, "cut": cut}
        if marker.exists() and origin.exists():
            if json.loads(origin.read_text()) != identity:
                raise ValueError("The prepared OpenCode fork names a different source or cut.")
            if marker.read_text().strip():
                return
        if binary is None:
            raise ValueError("OpenCode session fork requires its resolved binary.")
        source = urllib.parse.quote(source_session_id, safe="")
        with _OpenCodeForkServer(binary=binary, cwd=source_cwd, environment=environment) as server:
            for attempt in range(2):
                messages = server.request("GET", f"/session/{source}/message")
                positions = [i for i, item in enumerate(messages) if item["info"]["id"] == cut]
                if not positions:
                    raise ValueError("The OpenCode fork cut is absent from the source session.")
                position = positions[0]
                successor = messages[position + 1] if position + 1 < len(messages) else None
                body = {"messageID": successor["info"]["id"]} if successor else {}
                child = server.request("POST", f"/session/{source}/fork", body)["id"]
                if not isinstance(child, str) or not child or child == source_session_id:
                    raise ValueError("OpenCode did not create a distinct fork session.")
                child_path = urllib.parse.quote(child, safe="")
                if successor is None:
                    retained = server.request("GET", f"/session/{child_path}/message")
                    if len(retained) != position + 1:
                        server.request("DELETE", f"/session/{child_path}")
                        if attempt == 0:
                            continue
                        raise ValueError("OpenCode fork did not retain the requested prefix.")
                temporary = marker.with_name(marker.name + ".tmp")
                origin.write_text(json.dumps(identity))
                temporary.write_text(child)
                temporary.replace(marker)
                return


def opencode_session_fork_main(argv):
    parser = argparse.ArgumentParser()
    for name in ("source-session-id", "source-cwd", "cwd", "cut", "binary"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    OpenCodeSessionFormat().prepare_session_fork(
        source_session_id=args.source_session_id,
        source_cwd=Path(args.source_cwd),
        cwd=Path(args.cwd),
        cut=args.cut,
        binary=args.binary,
        environment=dict(os.environ),
    )
