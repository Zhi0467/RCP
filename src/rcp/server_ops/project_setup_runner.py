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
from collections.abc import Callable
from contextlib import AbstractContextManager

from rcp.server_ops.cli import CallerIdentity, PreparedServerCommand, ServerEventEmitter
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


def _start_daemon(name: str, target: Callable[[], None]) -> None:
    threading.Thread(target=target, name=name, daemon=True).start()


class _AdmittedControl:
    def __init__(self, control: ProjectProvisionControl, admit: Admission) -> None:
        self._control = control
        self._admit = admit

    def project_provision_plan(self, *, request_id: str) -> ServerControlProjectPlanResult:
        try:
            with self._admit("project setup plan"):
                return self._control.project_provision_plan(request_id=request_id)
        except MaintenanceAdmissionClosed as exc:
            raise ProjectProvisionRefused(str(exc)) from exc

    def advance_project_provision(
        self,
        *,
        request_id: str,
        boundary_sha256: str,
        target_id: str,
    ) -> ServerControlProjectStepResult:
        try:
            with self._admit("project setup step"):
                return self._control.advance_project_provision(
                    request_id=request_id,
                    boundary_sha256=boundary_sha256,
                    target_id=target_id,
                )
        except MaintenanceAdmissionClosed as exc:
            raise ProjectProvisionRefused(str(exc)) from exc


class ProjectSetupRunner:
    """At most one live setup walk per request, started by its authorizer.

    ``start`` plans synchronously, so every refusal the plan raises reaches the
    caller. A run that stops early leaves its reason in the durable request
    (diagnostic or operator action) and in the log. Runs are daemon threads
    abandoned at shutdown; every step is durable, so the next start resumes.
    """

    def __init__(
        self,
        control: ProjectProvisionControl,
        *,
        admit: Admission,
        identity: CallerIdentity,
        start_thread: ThreadStarter = _start_daemon,
    ) -> None:
        self._control = _AdmittedControl(control, admit)
        self._identity = identity
        self._start_thread = start_thread
        self._guard = threading.Lock()
        self._running: set[str] = set()

    def start(self, request_id: str) -> None:
        with self._guard:
            if request_id in self._running:
                return
            prepared = prepare_project_provision_command(
                ServerCommandRequest(command="server project provision", request_id=request_id),
                self._identity,
                control=self._control,
            )
            self._running.add(request_id)
        try:
            self._start_thread(
                f"rcp-project-setup-{request_id[:8]}",
                lambda: self._run(request_id, prepared),
            )
        except BaseException:
            self._finish(request_id)
            raise

    def is_running(self, request_id: str) -> bool:
        with self._guard:
            return request_id in self._running

    def _run(self, request_id: str, prepared: PreparedServerCommand) -> None:
        try:
            emitter = ServerEventEmitter(prepared.plan, machine_readable=True, stream=io.StringIO())
            prepared.execute(emitter, io.BytesIO())
            last = emitter.events[-1]
            if last.event == "step" and last.step.state != "succeeded":
                logger.info(
                    "project setup %s stopped at %s: %s",
                    request_id,
                    last.step.phase,
                    last.step.message,
                )
        except ServerControlError as exc:
            logger.info("project setup %s stopped: %s", request_id, exc)
        except Exception:
            logger.exception("project setup %s failed", request_id)
        finally:
            self._finish(request_id)

    def _finish(self, request_id: str) -> None:
        with self._guard:
            self._running.discard(request_id)


__all__ = ["ProjectSetupRunner"]
