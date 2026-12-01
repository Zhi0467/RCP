from __future__ import annotations

import argparse
import fcntl
import ipaddress
import json
import logging
import os
import signal
import socket
import stat
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import NoReturn, TextIO

import uvicorn
from fastapi import FastAPI

from rcp import __version__
from rcp.api import create_app
from rcp.api.app import default_data_dir
from rcp.api.host_guard import HostGuardConfig
from rcp.limits import (
    BROWSER_OPEN_DELAY_SECONDS,
    SERVER_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS,
    SERVER_HEALTH_REQUEST_TIMEOUT_SECONDS,
    SERVER_KEEP_ALIVE_TIMEOUT_SECONDS,
    SERVER_LOCK_DEFAULT_TIMEOUT_SECONDS,
    SERVER_LOCK_OWNER_READ_ATTEMPTS,
    SERVER_LOCK_POLL_INTERVAL_SECONDS,
    SERVER_SHUTDOWN_TIMEOUT_SECONDS,
    SERVER_THREAD_DRAIN_TIMEOUT_SECONDS,
)
from rcp.migrate_cli import _print_version, _run_migrate
from rcp.server_ops.cli import add_server_parser, run_server_command
from rcp.server_ops.maintenance import MaintenanceIdentity
from rcp.server_runtime import (
    ServerMetadata,
    ServerMetadataError,
    capture_installed_release_identity,
    data_dir_identity,
    installed_control_socket_path,
    published_server_metadata,
    read_server_metadata,
)
from rcp.source_checkout import source_checkout_lock
from rcp.storage import AppStore
from rcp.team_access import team_access_url
from rcp.web_assets import WebBuildError, prepared_web_assets

RELOAD_PROJECT_ENV = "RCP_RELOAD_PROJECT"
RELOAD_METADATA_ENV = "RCP_RELOAD_SERVER_METADATA"
RELOAD_ACCEPTANCE_AGENT_ENV = "RCP_RELOAD_ACCEPTANCE_AGENT"
_LOCKED_MESSAGE = "Another RCP process is already using this app data directory."

EXIT_REFUSED_VERSION = 20
EXIT_REFUSED_UNAVAILABLE = 21
EXIT_REFUSED_OCCUPIED = 22
EXIT_REFUSED_WRONG_DATA = 23


class InstanceLockHeld(RuntimeError):
    pass


class ExistingServerError(RuntimeError):
    pass


class ExistingServerUnavailable(ExistingServerError):
    pass


class LaunchRefused(ExistingServerUnavailable):
    def __init__(
        self,
        outcome: str,
        exit_code: int,
        message: str,
        *,
        metadata: ServerMetadata | None = None,
    ) -> None:
        super().__init__(message)
        self.outcome = outcome
        self.exit_code = exit_code
        self.metadata = metadata


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="rcp")
    parser.add_argument(
        "--version",
        dest="show_version",
        action="store_true",
        help="Show the RCP version and build identity, then exit",
    )
    # Version has no subparser, so its machine-readable option must live here.
    parser.add_argument(
        "--machine-readable",
        action="store_true",
        default=False,
        help=argparse.SUPPRESS,
    )
    subcommands = parser.add_subparsers(dest="command")
    for name in ("serve", "open"):
        command = subcommands.add_parser(name)
        command.add_argument(
            "project",
            nargs="?",
            help="Optional project root, .research directory, or manifest.toml to register and open",
        )
        command.add_argument("--host", default="127.0.0.1")
        command.add_argument("--port", type=int, default=8421)
        command.add_argument(
            "--web-assets",
            choices=("source", "prebuilt"),
            default="source",
            help="Build from the checkout or require an already packaged frontend bundle",
        )
        command.add_argument(
            "--force",
            action="store_true",
            help="Replace an existing server without asking about active work",
        )
        if name == "serve":
            command.add_argument(
                "--owner-secret-stdin", action="store_true", help=argparse.SUPPRESS
            )
            command.add_argument("--maintenance-id", help=argparse.SUPPRESS)
            command.add_argument("--maintenance-boundary", help=argparse.SUPPRESS)
            command.add_argument(
                "--acceptance-agent",
                action="store_true",
                help=("Use the explicit local CPU-only acceptance agent instead of a provider"),
            )
            command.add_argument(
                "--reload",
                action="store_true",
                help="Reload Python and rebuild the frontend when their sources change",
            )
            command.add_argument(
                "--reuse-existing",
                action="store_true",
                help="Reuse a compatible owner or refuse; never replace it",
            )
            command.add_argument(
                "--machine-readable",
                action="store_true",
                help="Write the launch outcome as one JSON object on stdout",
            )
            command.add_argument(
                "--owner",
                choices=("cli", "desktop"),
                default="cli",
                help=argparse.SUPPRESS,
            )
    space = subcommands.add_parser("space")
    space_commands = space.add_subparsers(dest="space_command", required=True)
    init = space_commands.add_parser("init")
    init.add_argument(
        "--team",
        action="store_true",
        required=True,
        help="Initialize an explicitly named team space",
    )
    init.add_argument("--name", required=True, help="Human-readable team space name")
    migrate = subcommands.add_parser(
        "migrate",
        help="Inspect or apply storage migrations without serving",
    )
    migrate.add_argument(
        "--data-dir",
        type=Path,
        help="RCP app data directory (defaults to RCP_DATA_DIR or the platform default)",
    )
    migrate.add_argument(
        "--check",
        action="store_true",
        help="Inspect migration compatibility without changing the database",
    )
    # Repeat the flag so argparse accepts the conventional post-subcommand form.
    migrate.add_argument(
        "--machine-readable",
        action="store_true",
        default=False,
        help="Emit the result as one JSON event record",
    )
    add_server_parser(subcommands)
    return parser


def reload_app() -> FastAPI:
    """Rebuild the app inside uvicorn's reloader, which imports it on every restart."""
    _configure_logging()
    raw_metadata = os.environ.get(RELOAD_METADATA_ENV)
    metadata = ServerMetadata.from_dict(json.loads(raw_metadata)) if raw_metadata else None
    return create_app(
        os.environ.get(RELOAD_PROJECT_ENV) or None,
        instance_metadata=metadata,
        request_host_guard=HostGuardConfig(
            port=metadata.port if metadata else 8421, team_access_url=team_access_url()
        ),
        acceptance_agent=os.environ.get(RELOAD_ACCEPTANCE_AGENT_ENV) == "1",
    )


def main() -> None:
    if sys.argv[1:2] == ["_opencode-session-fork"]:
        from rcp.providers.opencode.remote import opencode_session_fork_main

        opencode_session_fork_main(sys.argv[2:])
        return
    if len(sys.argv) >= 4 and sys.argv[1] == "_agy-run":
        from rcp.providers.agy.remote import agy_run

        agy_run(sys.argv[2:])
        return
    if len(sys.argv) >= 4 and sys.argv[1] == "_codex-home-run":
        from rcp.providers.codex.homes import _run

        _run(Path(sys.argv[2]), sys.argv[3:])
        return
    if sys.argv[1:] == ["_terminal-shell"]:
        from rcp.terminals.pty_shell import main as terminal_shell

        terminal_shell()
        return
    parser = build_parser()
    args = parser.parse_args()
    if args.show_version:
        _print_version(machine_readable=args.machine_readable)
        return
    if args.command is None:
        parser.error("a command is required")
    if args.command == "server":
        exit_code = run_server_command(args)
        if exit_code:
            raise SystemExit(exit_code)
        return
    selected_data_dir = (
        args.data_dir
        if args.command == "migrate" and args.data_dir is not None
        else default_data_dir()
    )
    data_dir = selected_data_dir.expanduser().resolve()
    if args.command == "migrate":
        exit_code = _run_migrate(
            args,
            data_dir,
            instance_lock=instance_lock,
            lock_held_error=InstanceLockHeld,
        )
        if exit_code:
            raise SystemExit(exit_code)
        return
    if args.command == "space":
        _run_space_command(args, data_dir)
        return
    maintenance_id = getattr(args, "maintenance_id", None)
    maintenance_boundary = getattr(args, "maintenance_boundary", None)
    if maintenance_id is not None or maintenance_boundary is not None:
        if maintenance_id is None or maintenance_boundary is None:
            parser.error("maintenance requires both identity and boundary")
        try:
            MaintenanceIdentity(maintenance_id, maintenance_boundary)
        except ValueError as exc:
            parser.error(str(exc))
        if args.force or args.reload or args.reuse_existing:
            parser.error("maintenance cannot replace, reuse, or reload another process")
    _require_team_bind_is_loopback(args, data_dir)
    if args.command == "serve" and args.reuse_existing:
        if args.force:
            raise SystemExit("--reuse-existing and --force cannot be used together.")
        _launch_automatically(args, data_dir)
        return

    try:
        with instance_lock(data_dir) as ownership:
            _serve_as_owner(args, data_dir, ownership=ownership)
    except InstanceLockHeld:
        if args.command == "open":
            try:
                metadata, _ = _probe_owner(data_dir)
                _open_existing_server(
                    metadata.host,
                    metadata.port,
                    args.project,
                    expected=metadata,
                )
                return
            except ExistingServerUnavailable as exc:
                print(f"The lock-owning RCP server is unavailable: {exc}", file=sys.stderr)
        _replace_existing_server(args, data_dir)


def _run_space_command(args: argparse.Namespace, data_dir: Path) -> None:
    if args.space_command != "init" or not args.team:  # pragma: no cover - argparse owns this
        raise SystemExit("Only explicit team-space initialization is supported.")
    if not sys.stdout.isatty():
        raise SystemExit(
            "Team-space initialization requires an interactive terminal so its bootstrap "
            "code cannot be redirected into a service log."
        )
    database_path = data_dir / "rcp.sqlite3"
    recovering = database_path.exists()
    try:
        store, bootstrap_code = AppStore.initialize_team_space(
            database_path,
            args.name,
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    with closing(store):
        try:
            database_path.chmod(0o600)
        except OSError as exc:
            raise SystemExit(
                "Team-space initialization could not restrict the database to its owner."
            ) from exc
        action = "Recovered unclaimed" if recovering else "Initialized"
        print(f"{action} team space {store.space_name!r} ({store.space_id}).")
        print("One-time bootstrap code (shown once):")
        print(bootstrap_code)


def _launch_automatically(args: argparse.Namespace, data_dir: Path) -> None:
    try:
        with instance_lock(data_dir) as ownership:
            _serve_as_owner(args, data_dir, ownership=ownership)
            return
    except InstanceLockHeld:
        pass
    except OSError as exc:
        refusal = LaunchRefused(
            "refused-occupied",
            EXIT_REFUSED_OCCUPIED,
            f"Cannot bind {_base_url(args.host, args.port)}: {exc}",
        )
        _exit_refused(args, refusal)

    try:
        metadata, health = _probe_owner(data_dir)
        if metadata.app_version != __version__:
            raise LaunchRefused(
                "refused-version",
                EXIT_REFUSED_VERSION,
                f"The running RCP version is {metadata.app_version}; this app is {__version__}.",
                metadata=metadata,
            )
        requested_agent_mode = (
            "acceptance" if getattr(args, "acceptance_agent", False) else "provider"
        )
        running_agent_mode = health.get("agent_mode")
        if running_agent_mode not in {"acceptance", "provider"}:
            raise LaunchRefused(
                "refused-unavailable",
                EXIT_REFUSED_UNAVAILABLE,
                "The running RCP server does not report a recognized agent mode.",
                metadata=metadata,
            )
        if running_agent_mode != requested_agent_mode:
            raise LaunchRefused(
                "refused-unavailable",
                EXIT_REFUSED_UNAVAILABLE,
                (
                    f"The running RCP server uses {running_agent_mode!r} agent mode; "
                    f"this launch requested {requested_agent_mode!r}."
                ),
                metadata=metadata,
            )
        if args.project:
            webbrowser.open(_project_locator_url(metadata.host, metadata.port, args.project))
    except LaunchRefused as refusal:
        _exit_refused(args, refusal)
    except ExistingServerUnavailable as exc:
        _exit_refused(
            args,
            LaunchRefused(
                "refused-unavailable",
                EXIT_REFUSED_UNAVAILABLE,
                str(exc),
            ),
        )
    _emit_launch_outcome(args, "reused", metadata=metadata, owned=False)


def _require_team_bind_is_loopback(args: argparse.Namespace, data_dir: Path) -> None:
    """Refuse a routable bind for a team space.

    This runs before the singleton takeover, not inside it: a mistyped host must
    leave a healthy server running rather than shut it down and then refuse.
    """
    database_path = data_dir / "rcp.sqlite3"
    if not database_path.exists():
        return
    # A running server keeps its connections open, so read through its WAL.
    with closing(AppStore.open_read_only(database_path)) as store:
        if store.space_kind != "team":
            return
    host = getattr(args, "host", None)
    if host is None:
        return
    try:
        loopback = ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        loopback = host.casefold() == "localhost"
    if not loopback:
        raise SystemExit(
            "A team space may bind only to a loopback host. Use the encrypted SSH "
            "connection for remote access; member credentials must never cross plaintext HTTP."
        )


def _serve_as_owner(
    args: argparse.Namespace, data_dir: Path, *, ownership: TextIO | None = None
) -> None:
    _require_team_bind_is_loopback(args, data_dir)
    with source_checkout_lock():
        control_socket = installed_control_socket_path(data_dir)
        release_identity = (
            capture_installed_release_identity() if control_socket is not None else None
        )
        metadata = ServerMetadata.create(
            data_dir,
            host=args.host,
            port=args.port,
            owner_kind=getattr(args, "owner", "cli"),
            control_socket=control_socket,
            running_commit=release_identity.commit if release_identity is not None else None,
            web_build_id=release_identity.web_build_id if release_identity is not None else None,
        )
        try:
            with (
                _reserved_server_socket(args.host, args.port) as server_socket,
                published_server_metadata(data_dir, metadata),
            ):
                store = AppStore(data_dir / "rcp.sqlite3")
                code = None
                if store.space_kind == "personal":
                    if getattr(args, "owner_secret_stdin", False):
                        secret = sys.stdin.readline(66).rstrip("\r\n")
                        if not secret or len(secret) > 64:
                            raise SystemExit("Invalid owner secret on stdin.")
                        store.enroll_owner_secret(secret, ownership=ownership)
                    code = store.create_owner_sign_in_code()
                    if not getattr(args, "machine_readable", False):
                        print(
                            f"RCP sign-in: {_base_url(args.host, args.port)}/#owner-code={code}",
                            flush=True,
                        )
                _run_server(
                    args,
                    metadata,
                    server_fd=server_socket.fileno(),
                    on_ready=lambda: _emit_launch_outcome(
                        args, "owned", metadata=metadata, owned=True, owner_sign_in_code=code
                    ),
                )
            _drain_worker_threads()
        except OSError as exc:
            if getattr(args, "machine_readable", False):
                _exit_refused(
                    args,
                    LaunchRefused(
                        "refused-occupied",
                        EXIT_REFUSED_OCCUPIED,
                        f"Cannot bind {_base_url(args.host, args.port)}: {exc}",
                    ),
                )
            raise SystemExit(f"Cannot bind {_base_url(args.host, args.port)}: {exc}") from exc


def _drain_worker_threads(*, timeout: float = SERVER_THREAD_DRAIN_TIMEOUT_SECONDS) -> None:
    """Wait briefly for request threads, then end the process while it still owns its locks.

    A worker blocked in a bounded remote call (an rsync of the canonical mirror,
    for example) can outlive uvicorn's shutdown. Letting this frame return would
    release the instance lock while that thread still writes the mirror, so the
    replacement would race it. Ending the process releases every lock at death
    and keeps the takeover budget bounded.
    """

    deadline = time.monotonic() + timeout
    main = threading.main_thread()
    for thread in threading.enumerate():
        if thread is main or thread.daemon:
            continue
        thread.join(timeout=max(0.0, deadline - time.monotonic()))
    stuck = [
        thread.name
        for thread in threading.enumerate()
        if thread is not main and not thread.daemon and thread.is_alive()
    ]
    if stuck:
        print(
            f"Ending the server with {len(stuck)} request thread(s) still running: "
            + ", ".join(stuck),
            file=sys.stderr,
            flush=True,
        )
        sys.stderr.flush()
        os._exit(0)


def _configure_logging() -> None:
    """Send the application's own log lines to stderr, where the service journal reads them.

    uvicorn configures only its own loggers, so without this every `rcp.*`
    record below WARNING is dropped and a WARNING reaches stderr only through
    Python's last-resort handler. One handler on the package logger, once.
    """
    package = logging.getLogger("rcp")
    if package.handlers:
        return
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    package.addHandler(handler)
    package.setLevel(logging.INFO)


def _run_server(
    args: argparse.Namespace,
    metadata: ServerMetadata,
    *,
    server_fd: int | None = None,
    on_ready: Callable[[], None] | None = None,
) -> None:
    _configure_logging()
    reload = args.command == "serve" and args.reload
    try:
        with prepared_web_assets(
            watch=reload,
            mode=getattr(args, "web_assets", "source"),
        ):
            uvicorn_options: dict[str, object] = {
                "host": args.host,
                "port": args.port,
                "timeout_graceful_shutdown": SERVER_GRACEFUL_SHUTDOWN_TIMEOUT_SECONDS,
                "timeout_keep_alive": SERVER_KEEP_ALIVE_TIMEOUT_SECONDS,
            }
            if server_fd is not None:
                uvicorn_options["fd"] = server_fd
            if reload:
                # uvicorn can only restart an app it imports itself, so reload runs
                # through the factory above and carries the project and identity in
                # the environment. Watch only the Python package; Vite owns web.
                os.environ[RELOAD_PROJECT_ENV] = args.project or ""
                os.environ[RELOAD_METADATA_ENV] = json.dumps(metadata.as_dict())
                os.environ[RELOAD_ACCEPTANCE_AGENT_ENV] = (
                    "1" if getattr(args, "acceptance_agent", False) else "0"
                )
                if on_ready:
                    on_ready()
                uvicorn.run(
                    "rcp.__main__:reload_app",
                    factory=True,
                    reload=True,
                    reload_dirs=[str(Path(__file__).resolve().parents[1])],
                    **uvicorn_options,
                )
                return
            app = create_app(
                args.project,
                instance_metadata=metadata,
                request_host_guard=HostGuardConfig(
                    port=metadata.port, team_access_url=team_access_url()
                ),
                acceptance_agent=getattr(args, "acceptance_agent", False),
                maintenance_identity=(
                    MaintenanceIdentity(args.maintenance_id, args.maintenance_boundary)
                    if getattr(args, "maintenance_id", None) is not None
                    else None
                ),
            )
            if args.command == "open":
                url = _project_url(args.host, args.port, app.state.default_project_id)
                threading.Timer(BROWSER_OPEN_DELAY_SECONDS, lambda: webbrowser.open(url)).start()
            if on_ready:
                on_ready()
            uvicorn.run(app, **uvicorn_options)
    except WebBuildError as exc:
        raise SystemExit(str(exc)) from exc


def _replace_existing_server(args: argparse.Namespace, data_dir: Path) -> None:
    pid = _lock_owner_pid(data_dir)
    warning = _replacement_warning(data_dir)
    if warning and not getattr(args, "force", False) and not _confirm_replacement(warning):
        raise SystemExit("The existing RCP server was left running.")
    print(
        f"Replacing the existing RCP server (PID {pid}) and preserving recoverable work...",
        file=sys.stderr,
    )
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except PermissionError as exc:
        raise SystemExit(f"Cannot stop the existing RCP server (PID {pid}): {exc}") from exc

    try:
        with instance_lock(data_dir, timeout=SERVER_SHUTDOWN_TIMEOUT_SECONDS) as ownership:
            _serve_as_owner(args, data_dir, ownership=ownership)
    except InstanceLockHeld as exc:
        raise SystemExit(
            "The existing RCP server did not stop after a graceful shutdown request."
        ) from exc


def _replacement_warning(data_dir: Path) -> str | None:
    try:
        metadata, health = _probe_owner(data_dir)
    except ExistingServerUnavailable as exc:
        return (
            "The current RCP owner could not be verified and may still be doing work: "
            f"{exc}. Replace it?"
        )
    raw_active = health.get("active_agent_tasks")
    label = "RCP.app" if metadata.owner_kind == "desktop" else "RCP"
    if not isinstance(raw_active, int) or isinstance(raw_active, bool) or raw_active < 0:
        return f"{label} may still be doing work; its activity is private. Replace it?"
    active = raw_active
    if active == 0:
        return None
    noun = "task" if active == 1 else "tasks"
    return f"{label} is running {active} agent {noun}. Replace it?"


def _confirm_replacement(message: str) -> bool:
    if not sys.stdin.isatty():
        return False
    try:
        return input(f"{message} [y/N] ").strip().casefold() in {"y", "yes"}
    except EOFError:
        return False


def _probe_owner(data_dir: Path) -> tuple[ServerMetadata, dict[str, object]]:
    expected_data_dir_id = data_dir_identity(data_dir)
    try:
        metadata = read_server_metadata(data_dir)
    except ServerMetadataError as exc:
        raise ExistingServerUnavailable(str(exc)) from exc
    if metadata.data_dir_id != expected_data_dir_id:
        raise LaunchRefused(
            "refused-wrong-data",
            EXIT_REFUSED_WRONG_DATA,
            "The lock owner's metadata identifies a different RCP data directory.",
            metadata=metadata,
        )
    if metadata.pid != _lock_owner_pid(data_dir):
        raise ExistingServerUnavailable("server metadata does not match the lock owner")
    try:
        health = _request_json(f"{metadata.base_url}/api/health")
    except ExistingServerError as exc:
        raise ExistingServerUnavailable(
            f"no healthy server answered at {metadata.base_url}: {exc}"
        ) from exc
    if health.get("status") != "ok":
        raise ExistingServerUnavailable("the lock owner returned an invalid health response")
    if health.get("instance_id") != metadata.instance_id:
        raise ExistingServerUnavailable("the responding server is not the recorded lock owner")
    if health.get("data_dir_id") != expected_data_dir_id:
        raise LaunchRefused(
            "refused-wrong-data",
            EXIT_REFUSED_WRONG_DATA,
            "The responding server uses a different RCP data directory.",
            metadata=metadata,
        )
    if health.get("version") != metadata.app_version:
        raise ExistingServerUnavailable("the server health and ownership metadata disagree")
    return metadata, health


def _lock_owner_pid(data_dir: Path) -> int:
    path = data_dir / "rcp.lock"
    for _ in range(SERVER_LOCK_OWNER_READ_ATTEMPTS):
        try:
            raw_pid = path.read_text(encoding="utf-8").strip()
            pid = int(raw_pid)
        except (FileNotFoundError, ValueError):
            time.sleep(SERVER_LOCK_POLL_INTERVAL_SECONDS)
            continue
        if pid > 0 and pid != os.getpid():
            return pid
        break
    raise ExistingServerUnavailable(
        "the instance lock is held, but its process identity could not be read"
    )


def _open_existing_server(
    host: str,
    port: int,
    project: str | None,
    *,
    expected: ServerMetadata | None = None,
) -> None:
    base_url = _base_url(host, port)
    try:
        health = _request_json(f"{base_url}/api/health")
    except ExistingServerError as exc:
        raise ExistingServerUnavailable(f"no healthy server answered at {base_url}: {exc}") from exc
    if health.get("status") != "ok":
        raise ExistingServerUnavailable(
            f"the server at {base_url} returned an invalid health response"
        )
    if expected and (
        health.get("instance_id") != expected.instance_id
        or health.get("version") != expected.app_version
        or health.get("data_dir_id") != expected.data_dir_id
    ):
        raise ExistingServerUnavailable("the server identity changed while opening it")

    current_instance_id = health.get("instance_id")
    if not isinstance(current_instance_id, str) or not current_instance_id:
        raise ExistingServerUnavailable("the server health omitted its instance identity")
    webbrowser.open(_project_locator_url(host, port, project))


def _project_locator_url(host: str, port: int, project: str | None) -> str:
    url = _base_url(host, port)
    if project:
        # Relative locators belong to the CLI's cwd, not the server's cwd.
        locator = str(Path(project).expanduser().resolve()) if ":" not in project else project
        url += "/?" + urllib.parse.urlencode({"project-locator": locator})
    return url


def _project_url(host: str, port: int, project_id: str | None) -> str:
    url = _base_url(host, port)
    if project_id:
        url += f"/#/projects/{urllib.parse.quote(project_id, safe='')}"
    return url


def _base_url(host: str, port: int) -> str:
    url_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"http://{url_host}:{port}"


def _request_json(
    url: str,
    *,
    payload: dict[str, object] | None = None,
    headers: dict[str, str] | None = None,
) -> dict[str, object]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request_headers = dict(headers or {})
    if data is not None:
        request_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(
        url,
        data=data,
        headers=request_headers,
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(
            request, timeout=SERVER_HEALTH_REQUEST_TIMEOUT_SECONDS
        ) as response:
            value = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
            detail = body.get("detail") if isinstance(body, dict) else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            detail = None
        raise ExistingServerError(str(detail or f"HTTP {exc.code}")) from exc
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ExistingServerError(str(exc)) from exc
    if not isinstance(value, dict):
        raise ExistingServerError("response was not a JSON object")
    return value


def _emit_launch_outcome(
    args: argparse.Namespace,
    outcome: str,
    *,
    metadata: ServerMetadata,
    owned: bool,
    owner_sign_in_code: str | None = None,
) -> None:
    if not getattr(args, "machine_readable", False):
        return
    print(
        json.dumps(
            {
                "outcome": outcome,
                "base_url": metadata.base_url,
                "instance_id": metadata.instance_id,
                "version": metadata.app_version,
                "owned": owned,
                **({"owner_sign_in_code": owner_sign_in_code} if owner_sign_in_code else {}),
            },
            sort_keys=True,
        ),
        flush=True,
    )


def _exit_refused(args: argparse.Namespace, refusal: LaunchRefused) -> NoReturn:
    metadata = refusal.metadata
    if getattr(args, "machine_readable", False):
        print(
            json.dumps(
                {
                    "outcome": refusal.outcome,
                    "base_url": (
                        metadata.base_url if metadata else _base_url(args.host, args.port)
                    ),
                    "instance_id": metadata.instance_id if metadata else None,
                    "version": __version__,
                    "owned": False,
                    "reason": str(refusal),
                },
                sort_keys=True,
            ),
            flush=True,
        )
    else:
        print(str(refusal), file=sys.stderr)
    raise SystemExit(refusal.exit_code)


@contextmanager
def _reserved_server_socket(host: str, port: int) -> Iterator[socket.socket]:
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    last_error: OSError | None = None
    for family, socktype, protocol, _, address in addresses:
        server_socket = socket.socket(family, socktype, protocol)
        try:
            server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server_socket.bind(address)
            server_socket.listen()
            server_socket.set_inheritable(True)
        except OSError as exc:
            last_error = exc
            server_socket.close()
            continue
        try:
            yield server_socket
        finally:
            server_socket.close()
        return
    if last_error is not None:
        raise last_error
    raise OSError(f"No address is available for {host}:{port}.")


@contextmanager
def instance_lock(
    data_dir: Path,
    *,
    timeout: float = SERVER_LOCK_DEFAULT_TIMEOUT_SECONDS,
    expected_owner: tuple[int, int] | None = None,
) -> Iterator[TextIO]:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "rcp.lock"
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "r+", encoding="utf-8") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise OSError("The RCP instance lock is not a regular file.")
        if expected_owner is not None:
            if info.st_size == 0 and (info.st_uid, info.st_gid) == (os.geteuid(), os.getegid()):
                os.fchown(handle.fileno(), *expected_owner)
                info = os.fstat(handle.fileno())
            if (info.st_uid, info.st_gid) != expected_owner:
                raise OSError("The RCP instance lock has unsafe ownership.")
        os.fchmod(handle.fileno(), 0o600)
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise InstanceLockHeld(_LOCKED_MESSAGE) from exc
                time.sleep(SERVER_LOCK_POLL_INTERVAL_SECONDS)
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()}\n")
        handle.flush()
        try:
            yield handle
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


if __name__ == "__main__":
    main()
