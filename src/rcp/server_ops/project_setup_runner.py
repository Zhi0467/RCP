"""Run one authorized request's server setup inside the team service.

The walk is the CLI's own ``prepare_project_provision_command`` against the
in-process coordinator, so a member's Set up and an admin's
``rcp server project provision`` advance the same durable steps under the same
per-request lock. Each step passes the maintenance admission gate.
"""

from __future__ import annotations

import io
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass

from rcp.limits import PROJECT_SETUP_SHUTDOWN_TIMEOUT_SECONDS
from rcp.server_ops.cli import PreparedServerCommand, ServerEventEmitter
from rcp.server_ops.control import (
    ServerControlError,
    ServerControlProjectPlanResult,
    ServerControlProjectStepResult,
)
from rcp.server_ops.maintenance import MaintenanceAdmissionClosed
from rcp.server_ops.models import ServerCommandRequest
from rcp.server_ops.project_provision import (
    ProjectProvisionControl,
    ProjectProvisionRefused,
    prepare_project_provision_command,
)

logger = logging.getLogger(__name__)

Admission = Callable[[str], AbstractContextManager[None]]
ThreadStarter = Callable[[str, Callable[[], None]], None]

_UNEXPECTED_STOP = (
    "Server setup stopped unexpectedly. Resume setup, or ask an admin to read the backend log."
)


def _start_daemon(name: str, target: Callable[[], None]) -> None:
    threading.Thread(target=target, name=name, daemon=True).start()


@dataclass(frozen=True)
class _SetupStop:
    revision: int
    message: str


class _AdmittedControl:
    def __init__(
        self,
        control: ProjectProvisionControl,
        admit: Admission,
        observe: Callable[[str, int], None],
    ) -> None:
        self._control = control
        self._admit = admit
        self._observe = observe

    def project_provision_plan(self, *, request_id: str) -> ServerControlProjectPlanResult:
        try:
            with self._admit("project setup plan"):
                result = self._control.project_provision_plan(request_id=request_id)
        except MaintenanceAdmissionClosed as exc:
            raise ProjectProvisionRefused(str(exc)) from exc
        self._observe(request_id, result.revision)
        return result

    def advance_project_provision(
        self,
        *,
        request_id: str,
        boundary_sha256: str,
        target_id: str,
    ) -> ServerControlProjectStepResult:
        try:
            with self._admit("project setup step"):
                result = self._control.advance_project_provision(
                    request_id=request_id,
                    boundary_sha256=boundary_sha256,
                    target_id=target_id,
                )
        except MaintenanceAdmissionClosed as exc:
            raise ProjectProvisionRefused(str(exc)) from exc
        self._observe(request_id, result.revision)
        return result


class ProjectSetupRunner:
    """At most one live setup walk per request, started by its authorizer.

    ``start`` plans synchronously, so every refusal the plan raises reaches the
    caller. A run that stops early keeps its reason, bound to the request
    revision it last saw, so the page shows it until the request moves on.
    ``stop`` closes admission and waits, bounded, for in-flight steps before
    the store closes; every step is durable, so the next start resumes.
    """

    def __init__(
        self,
        control: ProjectProvisionControl,
        *,
        admit: Admission,
        start_thread: ThreadStarter = _start_daemon,
    ) -> None:
        self._admit_outer = admit
        self._control = _AdmittedControl(control, self._admit, self._observe)
        self._start_thread = start_thread
        self._guard = threading.Condition()
        self._closed = False
        self._running: set[str] = set()
        self._revisions: dict[str, int] = {}
        self._stops: dict[str, _SetupStop] = {}

    def start(self, request_id: str) -> None:
        with self._guard:
            if request_id in self._running:
                return
            prepared = prepare_project_provision_command(
                ServerCommandRequest(command="server project provision", request_id=request_id),
                control=self._control,
            )
            self._stops.pop(request_id, None)
            self._running.add(request_id)
        try:
            self._start_thread(
                f"rcp-project-setup-{request_id[:8]}",
                lambda: self._run(request_id, prepared),
            )
        except BaseException:
            self._finish(request_id, None)
            raise

    def is_running(self, request_id: str) -> bool:
        with self._guard:
            return request_id in self._running

    def stop_reason(self, request_id: str, revision: int) -> str | None:
        """Why the last run stopped, while the request is still at that revision."""

        with self._guard:
            stop = self._stops.get(request_id)
        return stop.message if stop is not None and stop.revision == revision else None

    def stop(self, timeout: float = PROJECT_SETUP_SHUTDOWN_TIMEOUT_SECONDS) -> bool:
        """Refuse new steps and wait for running walks; True when none remain."""

        deadline = time.monotonic() + timeout
        with self._guard:
            self._closed = True
            while self._running:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning(
                        "project setup still running at shutdown: %s", sorted(self._running)
                    )
                    return False
                self._guard.wait(remaining)
        return True

    @contextmanager
    def _admit(self, effect: str) -> Iterator[None]:
        with self._guard:
            if self._closed:
                raise MaintenanceAdmissionClosed(
                    "The backend is shutting down. Resume setup after it restarts."
                )
        with self._admit_outer(effect):
            yield

    def _observe(self, request_id: str, revision: int) -> None:
        with self._guard:
            self._revisions[request_id] = revision

    def _run(self, request_id: str, prepared: PreparedServerCommand) -> None:
        stopped: str | None = _UNEXPECTED_STOP
        try:
            emitter = ServerEventEmitter(prepared.plan, machine_readable=True, stream=io.StringIO())
            prepared.execute(emitter, io.BytesIO())
            last = emitter.events[-1]
            stopped = None
            if last.event == "step" and last.step.state != "succeeded":
                stopped = last.step.message
                logger.info(
                    "project setup %s stopped at %s: %s", request_id, last.step.phase, stopped
                )
        except ServerControlError as exc:
            stopped = str(exc)
            logger.info("project setup %s stopped: %s", request_id, exc)
        except Exception:
            logger.exception("project setup %s failed", request_id)
        finally:
            self._finish(request_id, stopped)

    def _finish(self, request_id: str, stopped: str | None) -> None:
        with self._guard:
            self._running.discard(request_id)
            revision = self._revisions.pop(request_id, None)
            if stopped is not None and revision is not None:
                self._stops[request_id] = _SetupStop(revision, stopped)
            self._guard.notify_all()


__all__ = ["ProjectSetupRunner"]
