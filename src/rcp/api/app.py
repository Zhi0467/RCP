from __future__ import annotations

import asyncio
import logging
import os
import pwd
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import aclosing, asynccontextmanager, contextmanager, suppress
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Literal

from fastapi import (
    FastAPI,
    HTTPException,
    Request,
)
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from rcp import __version__
from rcp.agents import AcceptanceAgentLauncher, AgentLauncher, ProviderReadiness
from rcp.agents.command_protocol import SpawnArguments
from rcp.agents.git_access import provider_git_access
from rcp.agents.group_context import build_group_context
from rcp.agents.project_repositories import resolve_read_scope, write_repositories
from rcp.agents.provider_accounts import ProviderAccounts
from rcp.agents.provider_environment import ProviderCredentialStore
from rcp.api.agent_schedules import router as agent_schedules_router
from rcp.api.agent_threads import router as agent_threads_router
from rcp.api.approval_cards import membership_router as approval_cards_membership_router
from rcp.api.approval_cards import router as approval_cards_router
from rcp.api.artifacts import ArtifactMoved
from rcp.api.artifacts import agent_router as agent_artifacts_router
from rcp.api.artifacts import router as artifacts_router
from rcp.api.bulletin import router as bulletin_router
from rcp.api.chat_code import project_router as project_code_router
from rcp.api.chat_code import router as chat_code_router
from rcp.api.chats import agent_router as agent_metadata_router
from rcp.api.chats import router as chats_router
from rcp.api.client_events import ClientEventLimiter
from rcp.api.client_events import router as client_events_router
from rcp.api.comments import router as comments_router
from rcp.api.compression import ResponseCompression
from rcp.api.consolidation import router as consolidation_router
from rcp.api.dependencies import (
    ApiServices,
    HealthComposition,
    ServerStatusComposition,
    require_agent_project_membership,
    require_project_membership,
)
from rcp.api.digest import router as digest_router
from rcp.api.episode_branches import (
    ensure_episode_graph_target as _ensure_episode_graph_target,
)
from rcp.api.episode_branches import (
    graph_branch_summary as _graph_branch_summary,
)
from rcp.api.episode_routes import router as episode_router
from rcp.api.episodes import (
    _episode_for_http,
    serialize_episode,
)
from rcp.api.experiment_controls import _experiment_control_response
from rcp.api.experiments import resume_work_experiment
from rcp.api.experiments import router as experiments_router
from rcp.api.health import router as health_router
from rcp.api.history import router as history_router
from rcp.api.host_guard import HostGuard, HostGuardConfig
from rcp.api.identity import IdentityAccess, TrustedPrincipalResolver
from rcp.api.identity import mutation_origin_matches as _team_mutation_origin_matches
from rcp.api.index import membership_router as index_membership_router
from rcp.api.index import router as index_router
from rcp.api.machine_power import router as machine_power_router
from rcp.api.notifications import router as notifications_router
from rcp.api.owner import router as owner_router
from rcp.api.paper import PaperUploadBodyLimit, is_paper_upload
from rcp.api.paper import router as paper_router
from rcp.api.paper_compile import assets_router as paper_assets_router
from rcp.api.paper_compile import router as paper_compile_router
from rcp.api.paper_git import router as paper_git_router
from rcp.api.paper_live import router as paper_live_router
from rcp.api.paper_turns import router as paper_turns_router
from rcp.api.project_groups import router as project_groups_router
from rcp.api.project_provisioning import router as project_provisioning_router
from rcp.api.project_state import router as project_state_router
from rcp.api.proposal_refresh import router as proposal_refresh_router
from rcp.api.provider_login import router as provider_login_router
from rcp.api.provider_update import router as provider_update_router
from rcp.api.questions import router as questions_router
from rcp.api.result_views import router as result_views_router
from rcp.api.server_status import router as server_status_router
from rcp.api.service_connections import router as service_connections_router
from rcp.api.share_links import router as share_links_router
from rcp.api.space_comments import router as space_comments_router
from rcp.api.space_machines import router as space_machines_router
from rcp.api.sync import router as sync_router
from rcp.api.task_requests import _resolved_graph_request, resolved_agent_surface
from rcp.api.tasks import agent_router as agent_tasks_router
from rcp.api.tasks import router as tasks_router
from rcp.api.team import router as team_router
from rcp.api.terminals import router as terminals_router
from rcp.api.update_notice import router as update_notice_router
from rcp.api.voice import router as voice_router
from rcp.api.voice import thread_router as voice_thread_router
from rcp.api.watchers import agent_router as agent_watchers_router
from rcp.api.watchers import router as watchers_router
from rcp.api.work_episodes import MemberEpisodeControls
from rcp.artifact_import import import_project_artifacts
from rcp.attachments import ChatAttachmentStore
from rcp.background import (
    AgentTaskExecution,
    AgentTaskRequest,
    BackgroundAgentTasks,
    StartupEffectBlocked,
    StartupEffectFence,
)
from rcp.build_identity import build_identity
from rcp.compute_jobs.probe import (
    machine_compute_routes,
    probe_compute_backend,
    refresh_compute_probes,
)
from rcp.compute_jobs.reconcile import reconcile_compute_jobs
from rcp.config import load_manifest
from rcp.consolidation import ConsolidationPoller
from rcp.core.transition_models import GraphTargetRef
from rcp.dependency_check import DependencyChecker
from rcp.digest import DigestProjector
from rcp.history import PatchRejected, ReplayHalted
from rcp.history.store import GRAPH_HISTORY_DIRECTORY, graph_history_cache
from rcp.keyed_locks import ExperimentAdmission, KeyedLocks
from rcp.limits import (
    ARTIFACT_IMPORT_RETRY_SECONDS,
    PROVIDER_AUTO_UPDATE_INTERVAL_SECONDS,
    PROVIDER_LATEST_CHECK_INTERVAL_SECONDS,
    PROVIDER_SESSION_SWEEP_INTERVAL_SECONDS,
    RUN_STAGE_RETENTION_DAYS,
    SERVER_CONTROL_UPDATE_MAINTENANCE_TIMEOUT_SECONDS,
    SERVER_CONTROL_UPDATE_VERIFY_TIMEOUT_SECONDS,
    TEAM_PUBLIC_AUTH_REQUEST_MAX_BYTES,
)
from rcp.live_artifact_runtime import reconcile_artifact_live_snapshots
from rcp.machine_cards import BACKEND_MACHINE_ID, LoginKey, card, host_of
from rcp.machine_power import MachinePowerController, demand_snapshot
from rcp.notifications import NotificationSender
from rcp.paper.compile import PaperCompiler
from rcp.paper.engines import EngineStore
from rcp.paper.git_poller import PaperGitPoller
from rcp.paper.git_sync import PaperGit, shared_deploy_key
from rcp.phone_access import PhoneAccess
from rcp.phone_listener import PhoneListener
from rcp.projects import ProjectCatalog, ProjectDisplayCache, fill_space_machines
from rcp.provider_latest import ProviderLatest
from rcp.provider_skills import ProviderSkillInventoryManager
from rcp.providers import configured_runtime_id
from rcp.release_check import ReleaseCheck
from rcp.runs.agent_threads import task_owner
from rcp.runs.approval_cards import settle_interrupted_approval_cards
from rcp.runs.auto_research import (
    AutoResearchCommandContext,
    AutoResearchCommandDispatcher,
    AutoResearchCommandEffectResult,
    AutoResearchRunRequest,
)
from rcp.runs.auto_research_admission import (
    reconcile_committed_auto_research_dispatches,
    reconcile_reserved_auto_research_roots,
    require_auto_research_child_profile_pick,
)
from rcp.runs.auto_research_child_reconcile import (
    reconcile_pending_auto_research_child_admissions,
)
from rcp.runs.auto_research_delivery import (
    deliver_auto_research_watchers,
    reconcile_pending_auto_research_lifecycle,
    reconcile_pending_auto_research_mail,
)
from rcp.runs.auto_research_effects import auto_research_command_effects
from rcp.runs.auto_research_experiments import AutoResearchExperimentCoordinator
from rcp.runs.auto_research_forks import archive_settled_auto_research_forks
from rcp.runs.auto_research_recovery import reconcile_orphaned_auto_research_failures
from rcp.runs.branch_merge_request import BranchMergeRunRequest
from rcp.runs.episode_mailbox import (
    reconcile_bulletin_mentions,
    reconcile_chat_mail_recipient,
    reconcile_parent_holds,
    reconcile_pending_chat_mail,
    reconcile_settled_chat_mail,
    wake_bulletin_mentions,
)
from rcp.runs.episodes.reconcile import EpisodeReconciler
from rcp.runs.experiment_admission import (
    WorkExperimentResume,
    reconcile_reserved_experiment_branch_roots,
)
from rcp.runs.experiment_loop import (
    check_in_experiment,
    deliver_experiment_watchers,
)
from rcp.runs.merge_effects import reconcile_merge_effects, settle_merge_effects
from rcp.runs.paper_turns import end_settled_paper_turns
from rcp.runs.provider_auto_update import auto_update_providers
from rcp.runs.provider_session_sweep import sweep_provider_sessions
from rcp.runs.provider_sign_in import ProviderSignInRunner
from rcp.runs.provider_update import ProviderUpdateRunner
from rcp.runs.recorded_turn import RecordedProviderTurn
from rcp.runs.remote_finalization import recorded_finalizer, resume_recorded_command_mailbox
from rcp.runs.shared import (
    _protected_hidden_reads,
    _protected_run_stage_roots,
    _sweep_stale_stages,
)
from rcp.runs.task_policy import (
    load_stored_request,
    task_experiment_episode_id,
    task_graph_capable,
)
from rcp.runs.tasks.auto_research_child_work import stream_auto_research_child_work_run
from rcp.runs.tasks.auto_research_stream import (
    resume_auto_research_command_mailbox,
    stream_auto_research_orchestrator_run,
    stream_auto_research_worker_run,
)
from rcp.runs.tasks.branch_merge import stream_branch_merge_task
from rcp.runs.tasks.discuss import stream_discuss_run
from rcp.runs.tasks.episode_report import EpisodeReportRunRequest, stream_episode_report_run
from rcp.runs.tasks.experiment_loop import stream_experiment_loop_task
from rcp.runs.tasks.work import _apply_work_patch, _validate_work_patch_live, stream_work_run
from rcp.runs.transition_event_reconciliation import reconcile_accepted_graph_boundaries
from rcp.runs.watcher_admission import start_plain_watcher_wake
from rcp.runs.work_experiment_commands import (
    raise_pending_experiment_cards,
    raise_plan_cards,
)
from rcp.server_ops.backup import BackupArchiveReceipt, latest_protected_backup_receipt
from rcp.server_ops.backup_capture import BackupCaptureCoordinator
from rcp.server_ops.control import (
    SERVER_CONTROL_OPERATIONS,
    ServerControlBackupCaptureResult,
    ServerControlComputeProbeResult,
    ServerControlError,
    ServerControlMaintenanceResult,
    ServerControlMemberAdvanceResult,
    ServerControlMemberPlanResult,
    ServerControlPeer,
    ServerControlProbeResult,
    ServerControlProjectPlanResult,
    ServerControlProjectStepResult,
    ServerControlProjectTransferActivationResult,
    ServerControlProjectTransferUploadResult,
    ServerControlProviderCheckResult,
    ServerControlProviderPlanResult,
    ServerControlRequest,
    ServerControlServer,
)
from rcp.server_ops.doctor import (
    LinuxServerDoctorMachine,
    ServerDoctorReport,
    read_installed_release_identity,
)
from rcp.server_ops.layout import DEFAULT_SERVER_LAYOUT, ServerLayout
from rcp.server_ops.maintenance import (
    MaintenanceAdmissionClosed,
    MaintenanceCoordinator,
    MaintenanceIdentity,
    MaintenanceRefused,
    RuntimeAdmissionGate,
)
from rcp.server_ops.members import MemberRemovalCoordinator
from rcp.server_ops.paper_lifecycle import register_paper_live, unregister_paper_live
from rcp.server_ops.project_provision import ProjectProvisionCoordinator
from rcp.server_ops.project_setup_runner import ProjectSetupRunner
from rcp.server_ops.provider_readiness import ProviderReadinessCoordinator
from rcp.server_ops.provider_update import run_provider_process_as_self
from rcp.server_runtime import ServerMetadata, data_dir_identity, remove_server_metadata
from rcp.service import (
    ProjectService,
    RunRequest,
)
from rcp.setup import ProjectSetupManager
from rcp.source_checkout import source_checkout_root
from rcp.sources import (
    REMOTE_SOURCE_CACHE_LIMITS,
    SESSION_SLICE_CACHE_LIMITS,
    RebuildableCache,
    discover_project_cache_roots,
    legacy_shared_cache_roots,
)
from rcp.ssh_agent import BackendSSHAgent
from rcp.storage import (
    AgentTaskKind,
    AgentTaskRecord,
    AppStore,
    EpisodeRecord,
    TeamAuthenticationError,
)
from rcp.storage.comments import CommentError
from rcp.storage.models import MACHINE_LOGIN_ID
from rcp.sync_coordinator import SyncCoordinator
from rcp.terminals import TerminalManager
from rcp.transfer.target import (
    TargetTransferActivationCoordinator,
    TargetTransferUploadCoordinator,
)
from rcp.transport import RemoteRunStage, StateUnavailable, fence_canonical_lock_waits
from rcp.transport.remote_stage_root import sweep_hidden_reads
from rcp.transport.ssh import sweep_control_sockets
from rcp.watchers import (
    GraphWatcherRetryRegistry,
    WatcherDelivery,
    WatcherPoller,
    WatcherRetryWorker,
)
from rcp.web_assets import web_dist_path

logger = logging.getLogger(__name__)


class TeamPublicAuthBodyLimit:
    """Bound unauthenticated credential requests before JSON parsing."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") not in {
            "/api/owner/exchange",
            "/api/owner/redeem",
            "/api/team/enroll",
            "/api/team/session/exchange",
            "/api/team/devices/pair",
        }:
            await self.app(scope, receive, send)
            return

        messages: list[Message] = []
        total = 0
        more_body = True
        while more_body:
            message = await receive()
            messages.append(message)
            if message["type"] != "http.request":
                more_body = False
                continue
            total += len(message.get("body", b""))
            if total > TEAM_PUBLIC_AUTH_REQUEST_MAX_BYTES:
                response = JSONResponse(
                    status_code=413,
                    content={
                        "detail": {
                            "code": "team_auth_request_too_large",
                            "message": "The team authentication request is too large.",
                        }
                    },
                )
                await response(scope, receive, send)
                return
            more_body = message.get("more_body", False)

        message_index = 0

        async def replay() -> Message:
            nonlocal message_index
            if message_index >= len(messages):
                return {"type": "http.request", "body": b"", "more_body": False}
            message = messages[message_index]
            message_index += 1
            return message

        await self.app(scope, replay, send)


class _LazyProjectService:
    """Compatibility handle that opens the default project only when inspected."""

    def __init__(self, catalog: ProjectCatalog, project_id: str) -> None:
        object.__setattr__(self, "_catalog", catalog)
        object.__setattr__(self, "_project_id", project_id)

    def _resolve(self) -> ProjectService:
        return self._catalog.open(self._project_id)

    def __getattr__(self, name: str):
        return getattr(self._resolve(), name)

    def __setattr__(self, name: str, value) -> None:
        setattr(self._resolve(), name, value)


def create_app(
    manifest_path: str | None = None,
    data_dir: Path | None = None,
    *,
    instance_metadata: ServerMetadata | None = None,
    request_host_guard: HostGuardConfig | None = None,
    acceptance_agent: bool = False,
    trusted_principal_resolver: TrustedPrincipalResolver | None = None,
    startup_effect_fence: StartupEffectFence | None = None,
    maintenance_identity: MaintenanceIdentity | None = None,
    server_layout: ServerLayout = DEFAULT_SERVER_LAYOUT,
    server_doctor_reader: Callable[[], ServerDoctorReport] | None = None,
    server_protected_backup_reader: (
        Callable[[ServerDoctorReport], BackupArchiveReceipt | None] | None
    ) = None,
    server_restore_completed_at_reader: Callable[[], datetime | None] | None = None,
    server_status_clock: Callable[[], datetime] | None = None,
    phone_access: PhoneAccess | None = None,
) -> FastAPI:
    # macOS exposes /tmp through /private/tmp. Keep every cache and manifest
    # pointer in the same canonical spelling so relative canonical-state paths
    # do not fail after an otherwise successful remote chat.
    app_data = (data_dir or default_data_dir()).expanduser().resolve()
    identity = instance_metadata or ServerMetadata.create(
        app_data,
        host="127.0.0.1",
        port=8421,
        owner_kind="embedded",
    )
    if identity.data_dir_id != data_dir_identity(app_data):
        raise ValueError("Server metadata does not identify this RCP data directory.")
    runtime_admission_gate = RuntimeAdmissionGate(closed=maintenance_identity is not None)
    background_admission_gate = RuntimeAdmissionGate(closed=maintenance_identity is not None)
    if maintenance_identity is not None:
        if startup_effect_fence is not None:
            raise ValueError("Explicit maintenance owns its startup-effect fence.")
        startup_effect_fence = StartupEffectFence(
            f"server maintenance {maintenance_identity.maintenance_id}"
        )
    store = AppStore(app_data / "rcp.sqlite3")
    # Approval cards claimed before this instant belong to an earlier process.
    process_started_at = store.now()
    space_id = store.space_id
    space_kind = store.space_kind
    control_server: ServerControlServer | None = None
    provider_readiness_coordinator: ProviderReadinessCoordinator | None = None
    project_provision_coordinator: ProjectProvisionCoordinator | None = None
    project_setup_runner: ProjectSetupRunner | None = None
    target_transfer_upload_coordinator: TargetTransferUploadCoordinator | None = None
    target_transfer_activation_coordinator: TargetTransferActivationCoordinator | None = None
    backup_capture_coordinator: BackupCaptureCoordinator | None = None
    member_removal_coordinator: MemberRemovalCoordinator | None = None
    maintenance_coordinator: MaintenanceCoordinator | None = None
    deploy_key_agent = BackendSSHAgent(server_layout.credentials_root)
    startup_effect_runtime_event = threading.Event()
    startup_effect_release_error: list[str | None] = [None]

    def capture_sqlite_for_control() -> ServerControlBackupCaptureResult:
        assert backup_capture_coordinator is not None
        publication = backup_capture_coordinator.capture_sqlite()
        receipt = publication.receipt
        return ServerControlBackupCaptureResult(
            instance_id=identity.instance_id,
            pid=identity.pid,
            data_dir_id=identity.data_dir_id,
            space_id=space_id,
            capture_id=receipt.capture_id,
            receipt_path=str(publication.receipt_path),
            receipt_sha256=publication.receipt_sha256,
            snapshot_sha256=receipt.sqlite_snapshot.sha256,
            status=receipt.status,
            project_count=len(receipt.projects),
            uncaptured_project_count=sum(
                project.status == "uncaptured" for project in receipt.projects
            ),
        )

    def maintenance_control_result() -> ServerControlMaintenanceResult:
        assert maintenance_coordinator is not None
        closed = runtime_admission_gate.closed or background_admission_gate.closed
        boundary = maintenance_coordinator.identity if closed else None
        return ServerControlMaintenanceResult(
            instance_id=identity.instance_id,
            pid=identity.pid,
            data_dir_id=identity.data_dir_id,
            space_id=space_id,
            maintenance_id=boundary.maintenance_id if boundary else None,
            boundary_sha256=boundary.boundary_sha256 if boundary else None,
            closed=closed,
            quiescent=maintenance_coordinator.quiescent,
            capture=maintenance_coordinator.capture if closed else None,
            verification_sha256=maintenance_coordinator.verification_sha256 if closed else None,
        )

    if identity.control_socket is not None:
        if space_kind != "team" or identity.owner_kind != "cli":
            raise ValueError(
                "A private control socket is available only to an installed CLI-owned team service."
            )

        def dispatch_server_control(
            request: ServerControlRequest,
            _peer: ServerControlPeer,
        ) -> (
            ServerControlProbeResult
            | ServerControlMemberPlanResult
            | ServerControlMemberAdvanceResult
            | ServerControlProviderPlanResult
            | ServerControlProviderCheckResult
            | ServerControlProjectPlanResult
            | ServerControlProjectStepResult
            | ServerControlProjectTransferActivationResult
            | ServerControlProjectTransferUploadResult
            | ServerControlBackupCaptureResult
            | ServerControlMaintenanceResult
            | ServerControlComputeProbeResult
        ):
            root_operations = {
                "maintenance_enter",
                "maintenance_status",
                "maintenance_verify",
                "maintenance_release",
            }
            continuation_operations = {"project_transfer_upload_complete"}
            if request.operation not in {
                "probe",
                *root_operations,
                *continuation_operations,
            }:
                try:
                    background_admission_gate.require_open(
                        f"server-control operation {request.operation}"
                    )
                except MaintenanceAdmissionClosed as exc:
                    raise ServerControlError("operation_refused", str(exc)) from exc
            if (
                startup_effect_fence is not None
                and startup_effect_fence.active
                and request.operation not in {"probe", *root_operations, *continuation_operations}
            ):
                startup_effect_fence.require_open(f"server-control operation {request.operation}")
            if request.operation in root_operations and _peer.uid != 0:
                raise ServerControlError(
                    "operation_refused",
                    "This maintenance operation requires the root server coordinator.",
                )
            if request.operation in root_operations and maintenance_coordinator is None:
                raise ServerControlError(
                    "operation_refused",
                    "This process does not expose an application maintenance boundary.",
                )
            match request.operation:
                case "probe":
                    return ServerControlProbeResult(
                        instance_id=identity.instance_id,
                        pid=identity.pid,
                        data_dir_id=identity.data_dir_id,
                        space_id=space_id,
                        operations=tuple(
                            operation
                            for operation in SERVER_CONTROL_OPERATIONS
                            if (request.protocol_version >= 10 or operation not in root_operations)
                            and (
                                request.protocol_version >= 12
                                or operation != "compute_backend_probe"
                            )
                        ),
                        pending_member_removals=(
                            member_removal_coordinator.pending_snapshots()
                            if member_removal_coordinator is not None
                            else ()
                        ),
                    )
                case "member_removal_plan":
                    assert member_removal_coordinator is not None
                    assert request.selector_id is not None
                    return member_removal_coordinator.plan(request.selector_id)
                case "member_removal_advance":
                    assert member_removal_coordinator is not None
                    assert request.selector_id is not None
                    assert request.boundary_sha256 is not None
                    return member_removal_coordinator.advance(
                        request.selector_id,
                        boundary_sha256=request.boundary_sha256,
                    )
                case "compute_backend_probe":
                    assert request.selector_id is not None and request.machine_id is not None
                    assert request.compute_route is not None
                    record = store.project(request.selector_id)
                    if record is None or record.home_space_id != store.space_id:
                        raise ServerControlError("operation_refused", "Project not found.")
                    try:
                        manifest = load_manifest(record.locator)
                        if request.machine_id not in manifest.machines:
                            raise ValueError(f"unknown execution machine: {request.machine_id}")
                    except (OSError, ValueError) as exc:
                        raise ServerControlError("operation_refused", str(exc)) from exc
                    compute = store.machine_compute(request.machine_id)
                    offered = machine_compute_routes(
                        compute, execution=request.machine_id == manifest.base_machine
                    )
                    if request.compute_route not in offered:
                        raise ServerControlError(
                            "operation_refused",
                            f"{card(store, request.machine_id).name} does not offer the "
                            f"{request.compute_route} route.",
                        )
                    probe = probe_compute_backend(
                        card(store, request.machine_id),
                        request.compute_route,
                        data_dir=app_data,
                    )
                    return ServerControlComputeProbeResult(
                        instance_id=identity.instance_id,
                        pid=identity.pid,
                        data_dir_id=identity.data_dir_id,
                        space_id=space_id,
                        selector_kind="project",
                        selector_id=record.project_id,
                        machine_id=request.machine_id,
                        compute_route=request.compute_route,
                        probe=store.record_compute_backend_probe(
                            record.project_id, probe, request.compute_route
                        ),
                    )
                case "provider_readiness_plan":
                    assert provider_readiness_coordinator is not None
                    assert request.selector_kind is not None and request.selector_id is not None
                    return provider_readiness_coordinator.plan(
                        request.selector_kind,
                        request.selector_id,
                    )
                case "provider_readiness_check":
                    assert provider_readiness_coordinator is not None
                    assert request.selector_kind is not None and request.selector_id is not None
                    assert request.boundary_sha256 is not None and request.target_id is not None
                    return provider_readiness_coordinator.check(
                        request.selector_kind,
                        request.selector_id,
                        boundary_sha256=request.boundary_sha256,
                        target_id=request.target_id,
                    )
                case "project_provision_plan":
                    assert project_provision_coordinator is not None
                    assert request.selector_id is not None
                    return project_provision_coordinator.plan(request.selector_id)
                case "project_provision_step":
                    assert project_provision_coordinator is not None
                    assert request.selector_id is not None
                    assert request.boundary_sha256 is not None and request.target_id is not None
                    return project_provision_coordinator.advance(
                        request.selector_id,
                        boundary_sha256=request.boundary_sha256,
                        target_id=request.target_id,
                    )
                case "project_transfer_upload_plan":
                    assert target_transfer_upload_coordinator is not None
                    assert request.selector_id is not None
                    try:
                        return target_transfer_upload_coordinator.plan(request.selector_id)
                    except ValueError as exc:
                        raise ServerControlError("operation_refused", str(exc)) from exc
                case "project_transfer_upload_complete":
                    assert target_transfer_upload_coordinator is not None
                    assert request.selector_id is not None
                    assert request.boundary_sha256 is not None
                    try:
                        return target_transfer_upload_coordinator.complete(
                            request.selector_id,
                            lease_boundary_sha256=request.boundary_sha256,
                        )
                    except ValueError as exc:
                        raise ServerControlError("operation_refused", str(exc)) from exc
                case "project_transfer_activate":
                    assert target_transfer_activation_coordinator is not None
                    assert request.selector_id is not None
                    assert request.boundary_sha256 is not None
                    try:
                        activation = target_transfer_activation_coordinator.activate(
                            request.selector_id,
                            lease_boundary_sha256=request.boundary_sha256,
                        )
                    except ValueError as exc:
                        raise ServerControlError("operation_refused", str(exc)) from exc
                    return ServerControlProjectTransferActivationResult(
                        instance_id=identity.instance_id,
                        pid=identity.pid,
                        data_dir_id=identity.data_dir_id,
                        space_id=space_id,
                        target_request_id=activation.target_request_id,
                        source_request_id=activation.source_request_id,
                        project_id=activation.project_id,
                        archive_sha256=activation.archive_sha256,
                        upload_lease_boundary_sha256=(activation.upload_lease_boundary_sha256),
                        archive_manifest_sha256=activation.archive_manifest_sha256,
                        target_manifest_sha256=activation.target_manifest_sha256,
                        publication_sha256=activation.publication_sha256,
                        activated_at=activation.activated_at,
                    )
                case "backup_sqlite_capture":
                    return capture_sqlite_for_control()
                case (
                    "maintenance_enter"
                    | "maintenance_status"
                    | "maintenance_verify"
                    | "maintenance_release"
                ):
                    assert maintenance_coordinator is not None
                    assert request.selector_id is not None and request.boundary_sha256 is not None
                    boundary = MaintenanceIdentity(request.selector_id, request.boundary_sha256)
                    try:
                        if request.operation == "maintenance_enter":
                            assert target_transfer_upload_coordinator is not None
                            # This serial socket must remain available for upload completion.
                            if not target_transfer_upload_coordinator.uploads_idle():
                                raise MaintenanceRefused(
                                    "An active project transfer upload must complete before maintenance."
                                )
                            maintenance_coordinator.enter(
                                boundary, timeout=SERVER_CONTROL_UPDATE_MAINTENANCE_TIMEOUT_SECONDS
                            )
                        elif request.operation == "maintenance_verify":
                            assert (
                                request.proof_path is not None and request.proof_sha256 is not None
                            )
                            maintenance_coordinator.verify(
                                boundary,
                                proof_path=Path(request.proof_path),
                                proof_sha256=request.proof_sha256,
                            )
                        elif request.operation == "maintenance_release":
                            maintenance_coordinator.release(
                                boundary, timeout=SERVER_CONTROL_UPDATE_VERIFY_TIMEOUT_SECONDS
                            )
                        elif runtime_admission_gate.closed or background_admission_gate.closed:
                            maintenance_coordinator.require_identity(boundary)
                    except (MaintenanceRefused, ValueError) as exc:
                        raise ServerControlError("operation_refused", str(exc)) from exc
                    return maintenance_control_result()
            raise AssertionError(f"Unhandled server control operation {request.operation!r}")

        control_server = ServerControlServer(
            Path(identity.control_socket),
            instance_id=identity.instance_id,
            owner_uid=os.geteuid(),
            owner_gid=os.getegid(),
            handler=dispatch_server_control,
        )
    identity_access = IdentityAccess(
        store,
        space_id=space_id,
        space_kind=space_kind,
        trusted_principal_resolver=trusted_principal_resolver,
    )
    set_team_session_cookie = identity_access.set_team_session_cookie
    resolve_team_user = identity_access.resolve_team_user
    provider_credentials = ProviderCredentialStore.for_data_dir(app_data)
    # One account owner for the launcher, sign-in, and skill probing.
    provider_accounts = ProviderAccounts(store, provider_credentials)
    launcher = (
        AcceptanceAgentLauncher(accounts=provider_accounts)
        if acceptance_agent
        else AgentLauncher(accounts=provider_accounts, readiness_snapshots=store)
    )
    # A restored data directory carries login state but no token: the backup
    # excludes `providers`; reset accounts whose implementation requires a
    # managed credential before anything can launch on one that is gone.
    provider_accounts.reset_logins_without_credentials()
    provider_sign_ins = ProviderSignInRunner(store, launcher, provider_accounts)
    # No sign-in survives this process, so an account must not still say one is
    # running; a member would have no code to finish and no way to move on.
    provider_sign_ins.settle_interrupted_sign_ins()
    if control_server is not None:
        provider_readiness_coordinator = ProviderReadinessCoordinator(
            store,
            launcher,
            identity,
        )
        project_provision_coordinator = ProjectProvisionCoordinator(
            store,
            identity,
            provider_readiness_coordinator,
        )

        @contextmanager
        def admit_project_setup(effect: str) -> Iterator[None]:
            if startup_effect_fence is not None and startup_effect_fence.active:
                try:
                    startup_effect_fence.require_open(effect)
                except StartupEffectBlocked as exc:
                    raise MaintenanceAdmissionClosed(str(exc)) from exc
            with background_admission_gate.mutation(effect):
                yield

        project_setup_runner = ProjectSetupRunner(
            project_provision_coordinator,
            admit=admit_project_setup,
        )
        target_transfer_upload_coordinator = TargetTransferUploadCoordinator(
            store,
            app_data,
            identity,
        )
        backup_capture_coordinator = BackupCaptureCoordinator(store, app_data, identity)
    agent_mode: Literal["acceptance", "provider"] = "acceptance" if acceptance_agent else "provider"
    # One gate, so a skill probe and a turn cannot rotate one login together.
    provider_skills = ProviderSkillInventoryManager(
        store,
        accounts=provider_accounts,
        credential_gate=launcher.credential_gate,
        process_environment=launcher.process_environment,
    )
    catalog = ProjectCatalog(app_data, store, launcher, provider_skills)
    catalog.remote_machine_upgrades_allowed = lambda: (
        startup_effect_fence is None or not startup_effect_fence.active
    )

    paper_live = catalog.paper_live
    attachment_store = ChatAttachmentStore(app_data / "chat-attachments")

    ensure_episode_graph_target = partial(
        _ensure_episode_graph_target,
        catalog=catalog,
    )
    graph_branch_summary = partial(
        _graph_branch_summary,
        store=store,
        catalog=catalog,
    )

    project_display_cache = ProjectDisplayCache(
        store,
        catalog,
        serialize_episode=lambda project_id, episode, projection_snapshot: serialize_episode(
            store,
            project_id,
            episode,
            branch_summary=graph_branch_summary,
            projection_snapshot=projection_snapshot,
        ).model_dump(mode="json"),
        project_experiment_control=lambda state, experiment_id, runtime, episode, report_episode_id: (
            _experiment_control_response(
                state,
                experiment_id,
                runtime,
                episode,
                latest_report_episode_id=report_episode_id,
            ).model_dump(mode="json")
        ),
        logger=logger,
    )
    sync_coordinator = SyncCoordinator(
        catalog, on_capture=project_display_cache.rebuild_cached_snapshot
    )

    def refresh_cached_project_after_stream(
        project_id: str,
        kind: AgentTaskKind,
        request: AgentTaskRequest,
        execution: AgentTaskExecution,
    ) -> None:
        if kind != "space_chat":
            project_display_cache.refresh_cached_project_after_stream(
                project_id, kind, request, execution
            )
            return
        for bound_project_id in store.space_turn_project_ids(execution.operation_id):
            project_display_cache.refresh_cached_project_after_stream(
                bound_project_id, kind, request, execution
            )

    setup = ProjectSetupManager(app_data, catalog, launcher)
    if control_server is not None:
        target_transfer_activation_coordinator = TargetTransferActivationCoordinator(
            store,
            catalog,
            setup,
            app_data,
        )
    default_record = (
        catalog.register(manifest_path, identity_action="adopted") if manifest_path else None
    )
    default_project_id = default_record.project_id if default_record else None
    default_project_name = default_record.name if default_record else None
    default_state_machine_id = (
        default_record.state_machine_id if default_record is not None else BACKEND_MACHINE_ID
    )
    default_state_host = host_of(store, default_state_machine_id)
    default_service = (
        _LazyProjectService(catalog, default_project_id) if default_project_id is not None else None
    )
    # FastAPI may enter and exit the synchronous admission dependency on
    # different worker threads, so this must remain a primitive Lock, not RLock.
    experiment_operation_lock = KeyedLocks()
    artifact_mutation_locks = KeyedLocks()

    @contextmanager
    def paper_admission(project_id: str) -> Iterator[None]:
        with (
            runtime_admission_gate.mutation("Paper change"),
            experiment_operation_lock(project_id),
        ):
            store.require_project_accepts_new_work(project_id)
            yield

    paper_git = PaperGit(
        store,
        paper_live,
        app_data,
        paper_admission,
        partial(shared_deploy_key, store, server_layout),
    )
    paper_git_poller = PaperGitPoller(
        paper_git, admission=background_admission_gate, startup_effect_fence=startup_effect_fence
    )
    experiment_admission = ExperimentAdmission(
        experiment_operation_lock,
        _experiment_control_node_id,
    )
    graph_watcher_retry = GraphWatcherRetryRegistry()

    def auto_research_dispatcher(
        service: ProjectService,
        execution: AgentTaskExecution,
        task: AgentTaskRecord,
        request: AutoResearchRunRequest,
    ) -> AutoResearchCommandDispatcher:
        """The command surface an Auto-research turn serves, at launch or after a relaunch."""

        if request.run_on is None:
            raise ValueError("An Auto-research turn has no pinned execution machine.")
        if request.run_on not in service.manifest.machines:
            raise ValueError(f"unknown execution machine: {request.run_on}")
        # Resolved once for this launch, from the group its prompt shows.
        read_scope = resolve_read_scope(
            service._project_id,
            service.manifest.repositories,
            build_group_context(service, execution.store, request.run_on),
        )

        def validate_auto_research_patch(context, arguments) -> AutoResearchCommandEffectResult:
            validated = _validate_work_patch_live(
                service,
                arguments.patch,
                run_truth_scope=list(context.request.run_truth_scope or ()),
                read_scope=read_scope,
                source_operation_id=context.task.operation_id,
                profile=("orchestrator" if context.request.role == "orchestrator" else "ordinary"),
            )
            result = validated.model_dump(mode="json")
            if validated.status == "valid":
                return AutoResearchCommandEffectResult(result=result)
            diagnostic = (
                validated.messages[0]
                if validated.messages
                else f"Auto-research Patch validation is {validated.status}."
            )
            return AutoResearchCommandEffectResult(
                status=validated.status,
                message=diagnostic,
                result=result,
            )

        def apply_auto_research_patch(context, patch_text, source_effect_id):
            result, failure = _apply_work_patch(
                service,
                execution,
                patch_text,
                run_truth_scope=list(
                    context.request.run_truth_scope or write_repositories(service.history.state())
                ),
                read_scope=read_scope,
                profile="orchestrator",
                source_operation_id=context.task.operation_id,
                source_effect_id=source_effect_id,
            )
            if failure is not None:
                return None, failure.message, failure.correctable
            return result, None, False

        def merge_owned_branch(context, arguments, command_key):
            from rcp.runs.branch_merge_admission import start_owned_branch_merge

            try:
                result = start_owned_branch_merge(
                    background_tasks,
                    service,
                    episode=context.episode,
                    dispatcher_operation_id=context.task.operation_id,
                    branch_id=arguments.branch_id,
                    command_key=command_key,
                )
            except ValueError as exc:
                code = str(exc)
                if not code.isascii() or not code.isidentifier():
                    raise
                return AutoResearchCommandEffectResult(
                    status="invalid", message=code, result={"code": code}
                )
            return AutoResearchCommandEffectResult(result=result)

        effects = auto_research_command_effects(
            store=store,
            background=background_tasks,
            validate=validate_auto_research_patch,
            worker_request_factory=lambda context, arguments, instruction, worker_id: (
                _auto_research_worker_request(
                    service,
                    context,
                    arguments,
                    instruction,
                    worker_id,
                )
            ),
            graph_state=service.history.state,
            apply_patch=apply_auto_research_patch,
            merge=merge_owned_branch,
            on_graph_applied=lambda: evaluate_graph_wake_boundary(
                task.project_id,
                None,
                graph_target=task.graph_target,
                source="Auto-research in-turn Apply",
            ),
            experiment_coordinator=auto_research_experiment_coordinator,
            branch_head=lambda target: service.for_graph_target(target).history.head_ref(),
        )
        return AutoResearchCommandDispatcher(store, effects)

    async def background_task_stream(
        project_id: str,
        kind: AgentTaskKind,
        request: AgentTaskRequest,
        execution: AgentTaskExecution,
    ) -> AsyncIterator[str]:
        task = store.agent_task(execution.operation_id)
        if task is None or task.project_id != project_id:
            raise ValueError("The agent stream lost its durable project task.")
        if task.graph_target.kind == "branch" and kind != "branch_merge":
            branch = store.graph_branch(project_id, task.graph_target.branch_id or "")
            if branch is None:
                raise ValueError("graph_branch_missing")
            episode = store.episode(branch.owner_episode_id) if branch.owner_episode_id else None
            if (
                episode is not None
                and episode.mode == "experiment_loop"
                and task.episode_id == episode.episode_id
            ):
                await asyncio.to_thread(ensure_episode_graph_target, episode)
        owner = await asyncio.to_thread(task_owner, store, task, catalog=catalog)
        if kind == "space_chat":
            from rcp.runs.space_chat import SpaceThreadOwner, stream_space_chat_run

            if not isinstance(owner, SpaceThreadOwner) or not isinstance(request, RunRequest):
                raise TypeError("Space turns require their member-owned Work request")
            async with aclosing(
                stream_space_chat_run(
                    owner,
                    launcher,
                    request,
                    app_data,
                    execution,
                    project_git_access=lambda admitted_id, service: provider_git_access(
                        service.manifest,
                        project_id=admitted_id,
                        run_on=service.manifest.base_machine,
                        member=task.authorized_by,
                        store=store,
                        data_dir=app_data,
                        layout=server_layout,
                    ),
                )
            ) as stream:
                async for frame in stream:
                    yield frame
            return
        if not isinstance(owner, ProjectService):
            raise TypeError("Project task has no project service")
        service = owner
        profile = service.resolve_agent_profile(
            resolved_agent_surface(
                store,
                kind,
                request,
                parent_operation_id=task.parent_operation_id,
            ),
            provider=request.provider,
            model=request.model,
            reasoning=request.reasoning,
            fast=request.fast,
        )
        execution.runtime_id = configured_runtime_id(profile.provider, profile.runtime)
        execution.git_access = provider_git_access(
            service.manifest,
            project_id=project_id,
            run_on=service.manifest.base_machine,
            member=task.authorized_by,
            store=store,
            data_dir=app_data,
            layout=server_layout,
        )
        if kind == "branch_merge":
            if not isinstance(request, BranchMergeRunRequest):
                raise TypeError("A branch merge task requires its pinned merge request.")
            episode = store.episode(request.episode_id) if request.episode_id else None
            if (
                request.episode_id is not None
                and (episode is None or episode.project_id != project_id)
            ) or (episode is None and request.merge_binding is None):
                raise ValueError("The branch merge task lost its Auto-research episode.")
            async with aclosing(
                stream_branch_merge_task(
                    service,
                    launcher,
                    request,
                    app_data,
                    episode=episode,
                    task=task,
                    execution=execution,
                )
            ) as stream:
                async for frame in stream:
                    yield frame
            return
        if kind == "artifact_edit":
            from rcp.runs.tasks.artifact_edit import stream_artifact_edit_run

            assert isinstance(request, RunRequest)
            async with aclosing(
                stream_artifact_edit_run(service, launcher, request, app_data, execution)
            ) as stream:
                async for frame in stream:
                    yield frame
            return
        if kind == "episode_report":
            if not isinstance(request, EpisodeReportRunRequest):
                raise TypeError("An episode report task requires its frozen report request.")
            async with aclosing(
                stream_episode_report_run(service, launcher, request, execution)
            ) as stream:
                async for frame in stream:
                    yield frame
            return
        if kind == "auto_research":
            if not isinstance(request, AutoResearchRunRequest):
                raise TypeError("An Auto-research task requires its operational run request.")
            dispatcher = auto_research_dispatcher(service, execution, task, request)
            stream_auto_research = (
                stream_auto_research_orchestrator_run
                if request.role == "orchestrator"
                else stream_auto_research_worker_run
            )
            async with aclosing(
                stream_auto_research(
                    service,
                    launcher,
                    request,
                    app_data,
                    execution,
                    command_dispatcher=dispatcher,
                )
            ) as stream:
                async for frame in stream:
                    yield frame
            return
        assert isinstance(request, RunRequest)
        if kind in {"node_chat", "project_chat"}:
            if request.mode == "work":
                child_route = store.auto_research_child_work_for_operation(execution.operation_id)
                if child_route is not None:
                    async with aclosing(
                        stream_auto_research_child_work_run(
                            service,
                            launcher,
                            request,
                            app_data,
                            execution,
                            route=child_route,
                        )
                    ) as stream:
                        async for frame in stream:
                            yield frame
                    return
                if request.patch_kind == "experiment_loop":
                    async with aclosing(
                        stream_experiment_loop_task(
                            service,
                            launcher,
                            request,
                            app_data,
                            execution=execution,
                        )
                    ) as stream:
                        async for frame in stream:
                            yield frame
                    return
                async with aclosing(
                    stream_work_run(
                        service,
                        launcher,
                        request,
                        app_data,
                        execution=execution,
                    )
                ) as stream:
                    async for frame in stream:
                        yield frame
                return
            async with aclosing(
                stream_discuss_run(
                    service,
                    launcher,
                    request,
                    app_data,
                    execution=execution,
                )
            ) as stream:
                async for frame in stream:
                    yield frame
            return
        raise ValueError(f"Unknown provider task kind: {kind}")

    async def background_recorded_task_stream(
        project_id: str,
        kind: AgentTaskKind,
        request: AgentTaskRequest,
        execution: AgentTaskExecution,
        recorded: RecordedProviderTurn,
    ) -> AsyncIterator[str]:
        """Apply one host-recorded pass through its task owner's finalizer."""

        finalizer = recorded_finalizer(store, execution.operation_id)
        if finalizer is None:
            raise ValueError(f"No recorded-result owner is registered for {kind}.")
        task = store.agent_task(execution.operation_id)
        if task is None or task.project_id != project_id:
            raise ValueError("Recorded finalization lost its durable project task.")
        service = await asyncio.to_thread(task_owner, store, task, catalog=catalog)
        if not isinstance(service, ProjectService):
            raise ValueError("Space turns have no remote recorded finalizer")
        async with aclosing(
            finalizer(service, launcher, request, app_data, execution, recorded)
        ) as stream:
            async for frame in stream:
                yield frame

    def background_resume_command_mailbox(execution: AgentTaskExecution):
        task = store.agent_task(execution.operation_id)
        if task is None:
            raise ValueError("Command mailbox recovery lost its durable task.")

        def service_for_validation() -> ProjectService:
            service = task_owner(store, task, catalog=catalog)
            if not isinstance(service, ProjectService):
                raise ValueError("Space turns have no remote command mailbox")
            return service

        if task.kind == "auto_research":
            request = load_stored_request(
                AutoResearchRunRequest, task.request, operation_id=task.operation_id
            )
            return resume_auto_research_command_mailbox(
                service_for_validation,
                execution,
                request,
                lambda service: auto_research_dispatcher(service, execution, task, request),
            )
        return resume_recorded_command_mailbox(service_for_validation, execution)

    def raise_experiment_cards_from_work(execution: AgentTaskExecution) -> None:
        raise_plan_cards(execution, catalog)

    def resume_experiment_from_work(resume: WorkExperimentResume) -> EpisodeRecord:
        return resume_work_experiment(catalog, background_tasks, experiment_operation_lock, resume)

    # One per process: admission and the machine card share its cache.
    dependency_checker = DependencyChecker(space_kind=lambda: store.space_kind)
    background_tasks = BackgroundAgentTasks(
        store,
        background_task_stream,
        on_stream_closed=refresh_cached_project_after_stream,
        startup_effect_fence=startup_effect_fence,
        runtime_admission_gate=background_admission_gate,
        recorded_stream=background_recorded_task_stream,
        resume_command_mailbox=background_resume_command_mailbox,
        dependency_checker=dependency_checker,
        experiment_card_raiser=raise_experiment_cards_from_work,
        experiment_resumer=resume_experiment_from_work,
        episode_controls=MemberEpisodeControls(
            catalog, lambda: background_tasks, experiment_operation_lock, experiment_admission
        ),
        paper_live=paper_live,
        launcher=launcher,
    )

    @contextmanager
    def thread_project_admission(project_id: str) -> Iterator[None]:
        with experiment_operation_lock(project_id):
            store.require_project_accepts_new_work(project_id)
            yield

    def reconcile_thread_handoffs() -> None:
        from rcp.runs.agent_thread_commands import dispatch_thread_handoffs

        # Its own guard: startup and settlement owners after it must still run.
        try:
            dispatch_thread_handoffs(
                store, catalog, background_tasks, project_admission=thread_project_admission
            )
        except Exception:
            logger.exception("Could not reconcile agent thread handoffs")

    def refresh_stale_proposals(project_id: str) -> None:
        """Queue automatic Proposal refreshes off the publishing or settling thread."""
        from rcp.api.proposal_refresh import admit_light_refresh, proposal_refresh_chat
        from rcp.runs.approval_cards import RaisedProposal
        from rcp.runs.proposal_auto_refresh import queue_stale_proposal_refreshes
        from rcp.runs.proposal_refresh import proposal_refresh_key

        def start_refresh_chat(item: RaisedProposal) -> None:
            assert item.task is not None and item.task.authorized_by is not None
            proposal_id = item.proposal.id
            branch_id = item.target.graph_target.branch_id
            admit_light_refresh(
                project_id,
                proposal_refresh_key(proposal_id, branch_id),
                lambda state: proposal_refresh_chat(state, proposal_id, branch_id),
                authorized_by=item.task.authorized_by,
                branch_id=branch_id,
                store=store,
                catalog=catalog,
                attachment_store=attachment_store,
                background_tasks=background_tasks,
            )

        def sweep() -> None:
            if queue_stale_proposal_refreshes(store, catalog, project_id, start_refresh_chat):
                reconcile_thread_handoffs()

        background_tasks.schedule_deferred_pass(f"proposal_auto_refresh:{project_id}", 0, sweep)

    machine_power = (
        MachinePowerController(
            store, demand_reader=lambda: demand_snapshot(store, background_tasks)
        )
        if space_kind == "personal"
        else None
    )
    if control_server is not None:
        member_removal_coordinator = MemberRemovalCoordinator(
            store,
            background_tasks,
            identity,
            layout=server_layout,
        )

    def _branch_service(graph_target: GraphTargetRef, project_id: str) -> ProjectService:
        # Continuations retain the branch's stable lineage owner.
        return catalog.open_execution(project_id).for_graph_target(
            graph_target,
            expected_episode_id=(
                store.branch_owner(project_id, graph_target.branch_id or "")
                if graph_target.kind == "branch"
                else None
            ),
        )

    auto_research_experiment_coordinator = AutoResearchExperimentCoordinator(
        store,
        background_tasks,
        project_service=lambda project_id, episode_id: _branch_service(
            _episode_for_http(store, catalog, project_id, episode_id).graph_target,
            project_id,
        ),
        operation_lock=experiment_operation_lock,
    )

    def restart_child_worker_request(
        context: AutoResearchCommandContext,
        arguments: SpawnArguments,
        instruction: str,
        worker_id: str,
    ) -> RunRequest:
        service = _branch_service(
            context.child_graph_target or context.episode.graph_target, context.task.project_id
        )
        return _auto_research_worker_request(
            service,
            context,
            arguments,
            instruction,
            worker_id,
        )

    def restart_child_seat_node_type(
        project_id: str,
        episode_id: str,
        node_id: str,
    ) -> str | None:
        episode = store.episode(episode_id)
        if episode is None or episode.project_id != project_id:
            raise ValueError("Auto-research child admission lost its branch episode.")
        service = catalog.open_execution(project_id).for_graph_target(
            episode.graph_target,
            expected_episode_id=(
                store.branch_owner(project_id, episode.graph_target.branch_id or "")
                if episode.graph_target.kind == "branch"
                else None
            ),
        )
        node = service.history.state().nodes.get(node_id)
        return node.type if node is not None else None

    # Reconciliation runs on the 5s watcher poll, so a stuck admission would log
    # a dozen identical warnings a minute. Keep only each active admission's last
    # reason: log transitions (including A -> B -> A) and forget settled entries.
    reported_child_deferrals: dict[str, tuple[str, str]] = {}
    reported_child_deferrals_lock = threading.Lock()

    def reconcile_auto_research_children(episode_id: str | None = None):
        reconciliation = reconcile_pending_auto_research_child_admissions(
            store,
            background_tasks,
            auto_research_experiment_coordinator,
            worker_request_factory=restart_child_worker_request,
            seat_node_type=restart_child_seat_node_type,
            project_service=catalog.open_execution,
            episode_id=episode_id,
        )
        current_deferrals = {
            deferral.admission_id: (deferral.episode_id, deferral.reason)
            for deferral in reconciliation.deferrals
        }
        with reported_child_deferrals_lock:
            if episode_id is None:
                stale_ids = set(reported_child_deferrals) - set(current_deferrals)
            else:
                stale_ids = {
                    admission_id
                    for admission_id, (reported_episode_id, _reason) in (
                        reported_child_deferrals.items()
                    )
                    if reported_episode_id == episode_id and admission_id not in current_deferrals
                }
            for admission_id in stale_ids:
                reported_child_deferrals.pop(admission_id, None)
            changed_deferrals = [
                deferral
                for deferral in reconciliation.deferrals
                if reported_child_deferrals.get(deferral.admission_id)
                != (deferral.episode_id, deferral.reason)
            ]
            for deferral in changed_deferrals:
                reported_child_deferrals[deferral.admission_id] = (
                    deferral.episode_id,
                    deferral.reason,
                )
        for deferral in changed_deferrals:
            logger.warning(
                "Auto-research child admission %s (%s) in episode %s is still unreflected "
                "and blocks finish: %s",
                deferral.admission_id,
                deferral.child_kind,
                deferral.episode_id,
                deferral.reason,
            )
        archive_settled_auto_research_forks(
            store, catalog.open_execution, episode_id=episode_id, logger=logger
        )
        return reconciliation

    episode_reconciler = EpisodeReconciler(store, background_tasks, logger=logger)
    reconcile_auto_research_wrapup = episode_reconciler.reconcile_auto_research_wrapup
    reconcile_auto_research_episode = episode_reconciler.reconcile_auto_research_episode
    reconcile_auto_research_recovery_pass = episode_reconciler.reconcile_auto_research_recovery_pass
    reconcile_experiment_episode = episode_reconciler.reconcile_experiment_episode

    watcher_delivery = WatcherDelivery(
        store,
        retry=graph_watcher_retry,
        graph_project_service=lambda project_id, target: catalog.open_execution(
            project_id
        ).for_graph_target(
            target,
            expected_episode_id=(
                store.branch_owner(project_id, target.branch_id or "")
                if target.kind == "branch"
                else None
            ),
        ),
        episode_owners={
            "experiment_loop": lambda agent_id, episode, ready, fence: deliver_experiment_watchers(
                agent_id,
                episode,
                ready,
                fence,
                tasks=background_tasks,
                graph_project_service=lambda project_id, target: catalog.open_execution(
                    project_id
                ).for_graph_target(target),
                experiment_operation_lock=experiment_operation_lock,
            ),
            "auto_research": lambda agent_id, episode, ready, fence: deliver_auto_research_watchers(
                background_tasks, agent_id, episode, ready, fence
            ),
        },
        plain_wake=lambda agent_id, ready, authorized_by, fence: start_plain_watcher_wake(
            background_tasks, agent_id, ready, authorized_by, fence
        ),
        plain_check_in=lambda agent_id, due, authorized_by: start_plain_watcher_wake(
            background_tasks, agent_id, due, authorized_by, check_in=True
        ),
        experiment_check_in=lambda agent_id, episode, due: check_in_experiment(
            background_tasks, agent_id, episode, due
        ),
        state_unavailable=lambda exc: isinstance(exc, StateUnavailable),
        task_graph_capable=task_graph_capable,
        task_experiment_episode_id=task_experiment_episode_id,
        reconcile_experiment_episode=episode_reconciler.reconcile_experiment_episode,
        reconcile_graph_boundaries=reconcile_accepted_graph_boundaries,
        logger=logger,
    )
    evaluate_graph_wake_boundary = watcher_delivery.evaluate_graph_wake_boundary
    request_startup_sweep = watcher_delivery.request_startup_sweep
    retry_graph_wakes_after_poll = watcher_delivery.retry_graph_wakes_after_poll

    def reconcile_question_answers(project_id: str | None = None) -> dict[str, str]:
        from rcp.runs.chat import reconcile_chat_question_answers
        from rcp.runs.experiment_questions import reconcile_experiment_question_answers

        statuses = reconcile_chat_question_answers(
            store,
            background_tasks,
            catalog.open_execution,
            project_id=project_id,
        )
        statuses.update(
            reconcile_experiment_question_answers(background_tasks, project_id=project_id)
        )
        return statuses

    def after_task_settled(
        project_id: str,
        kind: AgentTaskKind,
        request: AgentTaskRequest,
        execution: AgentTaskExecution,
    ) -> None:
        if kind == "branch_merge":
            try:
                settle_merge_effects(
                    background_tasks, catalog.open_execution(project_id), execution.operation_id
                )
            except Exception:
                logger.exception(
                    "Could not publish merge effects for task %s", execution.operation_id
                )
        from rcp.runs.questions import record_work_question_receipts

        # `finally`, because the Auto-research half ran even when the generic
        # half raised while the engine owned both. It keeps its own diagnostic
        # and still lets the generic failure reach the engine's receipt.
        try:
            settled = store.agent_task(execution.operation_id)
            if settled is not None and settled.status == "succeeded":
                record_work_question_receipts(execution)
            reconcile_thread_handoffs()
            if kind == "space_chat":
                for bound_project_id in store.space_turn_project_ids(execution.operation_id):
                    watcher_delivery.evaluate_graph_wake_boundary(
                        bound_project_id, None, graph_target=GraphTargetRef(), source="space turn"
                    )
                return
            reconcile_question_answers(project_id)
            refresh_stale_proposals(project_id)
            watcher_delivery.evaluate_graph_conditions_after_task(
                project_id,
                kind,
                request,
                execution,
            )
            for episode in store.episodes(project_id, limit=None):
                if episode.mode == "auto_research":
                    try:
                        reconcile_auto_research_children(episode.episode_id)
                        reconcile_pending_auto_research_lifecycle(
                            background_tasks,
                            episode_id=episode.episode_id,
                        )
                        reconcile_pending_auto_research_mail(
                            background_tasks,
                            episode_id=episode.episode_id,
                        )
                    except Exception as exc:
                        logger.warning(
                            "Could not reconcile Auto-research episode %s after task "
                            "settlement: %s",
                            episode.episode_id,
                            exc,
                        )
        finally:
            try:
                if isinstance(request, AutoResearchRunRequest):
                    episode_reconciler.settle_auto_research_task(request, execution)
                elif (
                    isinstance(request, BranchMergeRunRequest) and request.merge_binding is not None
                ):
                    owner_id = request.merge_binding.dispatcher_episode_id
                    if owner_id is not None:
                        reconcile_auto_research_episode(
                            owner_id,
                            source="fork merge settlement",
                            operation_id=execution.operation_id,
                        )
            finally:
                try:
                    reconcile_settled_chat_mail(background_tasks, execution.operation_id)
                except Exception:
                    logger.exception("Could not reconcile chat mailbox after task settlement")
                try:
                    reconcile_parent_holds(background_tasks)
                except Exception:
                    logger.exception("Could not reconcile parent question holds after settlement")
                if member_removal_coordinator is not None:
                    member_removal_coordinator.reconcile_pending()

    background_tasks.on_task_settled = after_task_settled

    def wake_input_committed(project_id: str, kind: str, ref: str) -> None:
        if kind == "parent_question_holds":
            reconcile_parent_holds(background_tasks)
        elif kind == "chat_mail":
            background_tasks.schedule_deferred_pass(
                f"chat_mail:{project_id}:{ref}",
                0,
                lambda: reconcile_chat_mail_recipient(background_tasks, project_id, ref),
            )
        else:
            background_tasks.schedule_deferred_pass(
                f"bulletin_post:{project_id}:{ref}",
                0,
                lambda: wake_bulletin_mentions(background_tasks, project_id, ref),
            )

    store.on_wake_input = wake_input_committed
    background_tasks.on_auto_research_admission_exhausted = lambda episode: (
        reconcile_auto_research_episode(
            episode.episode_id,
            source="budget exhaustion",
            operation_id=episode.root_operation_id,
        )
    )

    graph_watcher_retry_worker = WatcherRetryWorker(retry_graph_wakes_after_poll)

    def reconcile_episodes() -> int:
        reconcile_auto_research_recovery_pass()
        auto_research_episode_ids: list[str] = []
        checked = 0
        for project in store.projects():
            if store.pending_merge_effect_tasks(
                project.project_id
            ) or store.legacy_merge_effect_tasks(project.project_id):
                try:
                    reconcile_merge_effects(
                        background_tasks, catalog.open_execution(project.project_id)
                    )
                except Exception:
                    logger.exception(
                        "Could not publish merge effects for project %s", project.project_id
                    )
            for episode in store.episodes(project.project_id, limit=None):
                checked += 1
                if episode.mode == "auto_research":
                    auto_research_episode_ids.append(episode.episode_id)
                    try:
                        reconcile_auto_research_children(episode.episode_id)
                        reconcile_auto_research_episode(
                            episode.episode_id,
                            source="watcher poll",
                        )
                    except Exception as exc:
                        logger.warning(
                            "Could not reconcile Auto-research episode %s after watcher poll: %s",
                            episode.episode_id,
                            exc,
                        )
                elif episode.mode == "experiment_loop":
                    reconcile_experiment_episode(
                        episode.episode_id,
                        source="watcher poll",
                    )
        for episode_id in auto_research_episode_ids:
            try:
                reconcile_pending_auto_research_lifecycle(
                    background_tasks,
                    episode_id=episode_id,
                )
                reconcile_pending_auto_research_mail(
                    background_tasks,
                    episode_id=episode_id,
                )
            except Exception as exc:
                logger.warning(
                    "Could not deliver pending Auto-research episode %s after watcher poll: %s",
                    episode_id,
                    exc,
                )

        return checked

    from rcp.runs.provider_login import provider_login_changed, resume_limited_turns

    def resume_account(login: LoginKey) -> dict[str, int]:
        released = provider_login_changed(
            background_tasks,
            key=login,
            reconcile_episodes=reconcile_episodes,
            watcher_delivery=watcher_delivery,
        )
        # Handoffs deferred on a signed-out account deliver on its release.
        reconcile_thread_handoffs()
        return released

    def resume_setting(member_id: str, provider: str, machine_id: str) -> dict[str, int]:
        released = provider_login_changed(
            background_tasks,
            member_id=member_id,
            provider=provider,
            machine_id=machine_id,
            reconcile_episodes=reconcile_episodes,
            watcher_delivery=watcher_delivery,
        )
        reconcile_thread_handoffs()
        return released

    provider_sign_ins.resume_account = resume_account
    provider_sign_ins.resume_setting = resume_setting

    live_artifact_pass_lock = threading.Lock()
    live_artifact_shutdown = threading.Event()

    def reconcile_project_live_artifacts(project_id: str) -> None:
        # Startup and watcher callbacks share one admitted owner. Shutdown must
        # drain this lock even if the watcher's bounded stop join has expired.
        with live_artifact_pass_lock:
            if live_artifact_shutdown.is_set():
                return
            with background_admission_gate.mutation("live artifact reconciliation"):
                reconcile_compute_jobs(store, project_id=project_id, data_dir=app_data)
                reconcile_artifact_live_snapshots(store, catalog, project_id)

    def drain_live_artifact_pass() -> None:
        with live_artifact_pass_lock:
            pass

    def after_watcher_poll() -> None:
        watcher_delivery.deliver_ready_watchers(source="watcher poll")
        watcher_delivery.deliver_check_ins()
        provider_sign_ins.reconcile_recovery()
        try:
            resume_limited_turns(
                background_tasks,
                catalog=catalog,
                experiment_admission=experiment_admission,
                operation_lock=experiment_operation_lock,
            )
        except Exception:
            logger.exception("Could not reconcile limited turns")
        # Expired cards answer their questions; delivery wakes each asking thread.
        for project_id in store.expire_approval_cards():
            reconcile_question_answers(project_id)
        graph_watcher_retry_worker.signal()
        reconcile_episodes()
        for project in store.projects():
            if project.home_space_id != store.space_id:
                continue
            try:
                reconcile_project_live_artifacts(project.project_id)
            except MaintenanceAdmissionClosed:
                return
            except Exception:
                logger.exception(
                    "Could not reconcile live artifacts for project %s", project.project_id
                )

    watcher_poller = WatcherPoller(
        store,
        on_poll_completed=after_watcher_poll,
    )
    consolidation_poller = ConsolidationPoller(
        store,
        background_tasks,
        service_for=catalog.open,
        admission=background_admission_gate,
        startup_effect_fence=startup_effect_fence,
    )
    health_composition = HealthComposition(
        instance_metadata=identity,
        agent_mode=agent_mode,
        default_project_name=default_project_name,
        space_id=space_id,
        space_kind=space_kind,
    )

    if server_doctor_reader is None:
        doctor_machine = LinuxServerDoctorMachine(server_layout)
        server_doctor_reader = doctor_machine.inspect

    if server_restore_completed_at_reader is None:
        # Restore journals belong to the root-owned supervisor. Its public
        # projection does not publish a completed-restore timestamp.
        def server_restore_completed_at_reader() -> datetime | None:
            return None

    if server_protected_backup_reader is None:

        def server_protected_backup_reader(
            report: ServerDoctorReport,
        ) -> BackupArchiveReceipt | None:
            if report.installation_id is None or report.backup_destination is None:
                return None
            return latest_protected_backup_receipt(
                Path(report.backup_destination),
                installation_id=report.installation_id,
                expected_uid=os.geteuid(),
            )

    current_version = build_identity().base_version
    pinned = False
    supervisor_version = None
    if space_kind == "team":
        current_version, pinned, supervisor_version = read_installed_release_identity(server_layout)
    provider_latest = ProviderLatest()
    release_check = ReleaseCheck(
        space_kind,
        current_version,
        pinned=pinned,
        source_checkout=source_checkout_root() is not None,
        supervisor_version=supervisor_version,
    )

    server_status_composition = ServerStatusComposition(
        doctor_reader=server_doctor_reader,
        protected_backup_reader=server_protected_backup_reader,
        restore_completed_at_reader=server_restore_completed_at_reader,
        clock=server_status_clock or (lambda: datetime.now(UTC)),
    )

    def terminal_member_active(project_id: str, member_id: str) -> bool:
        member = store.space_user(member_id)
        return (
            member is not None
            and member.removal_started_at is None
            and member.removed_at is None
            and store.is_project_member(project_id, member_id)
        )

    terminals = TerminalManager(app_data, membership_check=terminal_member_active, store=store)
    notification_sender = NotificationSender(
        store,
        catalog,
        admission=background_admission_gate,
        startup_effect_fence=startup_effect_fence,
    )
    digest_projector = DigestProjector(
        store,
        catalog,
        admission=background_admission_gate,
        startup_effect_fence=startup_effect_fence,
    )

    def signal_graph_observers(project_id: str, revision: int) -> None:
        notification_sender.signal(project_id, revision)
        digest_projector.signal(project_id, revision)
        refresh_stale_proposals(project_id)

    def signal_branch_observers(project_id: str, target: str, revision: int) -> None:
        digest_projector.signal_branch(project_id, target, revision)
        refresh_stale_proposals(project_id)

    catalog.on_accepted_transition = signal_graph_observers
    catalog.on_accepted_branch_transition = signal_branch_observers
    phone_listener = (
        PhoneListener(store, notification_sender.resolve) if space_kind == "personal" else None
    )
    if space_kind == "team" and phone_access is None:
        phone_access = PhoneAccess(app_data)
    services = ApiServices(
        store=store,
        catalog=catalog,
        identity_access=identity_access,
        launcher=launcher,
        setup=setup,
        attachment_store=attachment_store,
        watcher_poller=watcher_poller,
        artifact_mutation_locks=artifact_mutation_locks,
        project_display_cache=project_display_cache,
        sync_coordinator=sync_coordinator,
        watcher_delivery=watcher_delivery,
        experiment_operation_lock=experiment_operation_lock,
        background_tasks=background_tasks,
        experiment_admission=experiment_admission,
        health_composition=health_composition,
        server_status_composition=server_status_composition,
        release_check=release_check,
        provider_latest=provider_latest,
        provider_credentials=provider_credentials,
        provider_sign_ins=provider_sign_ins,
        provider_updates=ProviderUpdateRunner(
            store,
            launcher,
            guard=partial(background_admission_gate.mutation, "provider CLI update"),
        ),
        episode_reconciliation=reconcile_episodes,
        terminals=terminals,
        notification_sender=notification_sender,
        phone_listener=phone_listener,
    )

    async def warm_provider_capabilities() -> None:
        try:
            targets = await asyncio.to_thread(catalog.provider_targets)

            def mark_refreshing() -> None:
                for provider, machine_id, binary in targets:
                    provider_skills.mark_refreshing(provider, machine_id, binary)

            def probe(provider: str, machine_id: str, binary: str | None) -> None:
                try:
                    readiness = launcher.readiness(
                        LoginKey(provider, machine_id, MACHINE_LOGIN_ID), binary=binary
                    )
                except Exception as exc:
                    # An unexpected readiness exception still has to finish
                    # this startup generation. Feeding the diagnostic through
                    # the inventory manager preserves any last-good skills as
                    # stale instead of leaving the target stuck refreshing.
                    readiness = ProviderReadiness(
                        provider=provider,
                        installed=False,
                        authenticated=False,
                        binary_path=binary,
                        path_state=(
                            "missing" if machine_id == BACKEND_MACHINE_ID else "unreachable"
                        ),
                        reason=str(exc),
                    )
                    provider_skills.refresh(
                        provider, machine_id, binary, readiness, reuse_cached=True
                    )
                    raise
                provider_skills.refresh(provider, machine_id, binary, readiness, reuse_cached=True)

            # Mark the whole startup inventory before beginning any provider
            # process so the UI never mistakes a prior process's cache for a
            # completed refresh in this one. All SQLite and CLI/SSH work stays
            # off the event loop.
            await asyncio.to_thread(mark_refreshing)

            results = await asyncio.gather(
                *(
                    asyncio.to_thread(probe, provider, machine_id, binary)
                    for provider, machine_id, binary in targets
                ),
                return_exceptions=True,
            )
            for target, result in zip(targets, results, strict=True):
                if isinstance(result, Exception):
                    logger.warning("Could not warm provider capability %s: %s", target, result)
        except Exception as exc:
            # Warming is an optimization; readiness remains authoritative and
            # can retry an individual capability when explicitly requested.
            logger.warning("Could not warm provider capabilities: %s", exc)

    async def sweep_stale_control_sockets() -> None:
        # A master killed rather than idled out leaves its socket behind, and a
        # socket named for one stage is never asked for again, so OpenSSH's own
        # stale-socket cleanup never runs on it. Not tied to the default
        # project's state host: every project's stages and lock holders keep
        # their sockets in this one directory, and an install whose default
        # project is local still has remote ones.
        await asyncio.to_thread(sweep_control_sockets)

    async def sweep_remote_run_stages() -> None:
        try:
            await asyncio.to_thread(
                RemoteRunStage(default_state_host).sweep,
                protected_roots=_protected_run_stage_roots(store, default_state_machine_id),
                protected_hidden_reads=_protected_hidden_reads(store),
            )
        except Exception as exc:
            # Stale scratch cleanup is best-effort and must not delay app
            # availability when the project's remote machine is unavailable.
            logger.warning("Could not sweep remote run stages: %s", exc)

    async def reconcile_running_compute_jobs() -> None:
        for project in store.projects():
            if project.home_space_id != store.space_id:
                continue
            work = asyncio.create_task(
                asyncio.to_thread(reconcile_project_live_artifacts, project.project_id)
            )
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                # A cancelled to_thread await leaves its writer alive. Retain
                # process ownership until the admitted pass has settled.
                with suppress(Exception):
                    await work
                raise
            except MaintenanceAdmissionClosed:
                return
            except Exception:
                logger.exception(
                    "Could not reconcile compute jobs for project %s", project.project_id
                )

    async def probe_compute_routes() -> None:
        # Readiness is checked here rather than on request, so a route that
        # cannot run (no user manager, unreachable Slurm) is already reported
        # with its fix when someone opens Runs or Settings.
        for record in store.projects():
            if record.home_space_id != store.space_id:
                continue
            try:
                manifest = await asyncio.to_thread(load_manifest, record.locator)
                await asyncio.to_thread(
                    refresh_compute_probes,
                    store,
                    manifest,
                    record.project_id,
                    data_dir=app_data,
                )
            except Exception as exc:
                logger.warning(
                    "Could not check compute routes for project %s: %s", record.project_id, exc
                )

    startup_maintenance: list[asyncio.Task[None]] = []
    runtime_loop: list[asyncio.AbstractEventLoop | None] = [None]
    artifact_import_tasks: dict[str, asyncio.Task[None]] = {}
    provider_session_sweep_tasks: list[asyncio.Task[None]] = []
    provider_session_sweep_off_logged: list[bool] = []
    canonical_data_dir = app_data in {
        platform_data_dir().expanduser().resolve(),
        server_layout.data_dir.expanduser().resolve(),
    }

    def import_artifact_pass(project_id: str) -> float | None:
        with background_admission_gate.mutation("legacy artifact import"):
            return import_project_artifacts(
                store,
                project_id,
                workspace=lambda: catalog.open(project_id).history.workspace,
            )

    async def import_project_artifacts_in_background(project_id: str) -> None:
        while not background_admission_gate.closed:
            work = asyncio.create_task(asyncio.to_thread(import_artifact_pass, project_id))
            try:
                delay = await asyncio.shield(work)
            except asyncio.CancelledError:
                # Cancelling to_thread does not stop its thread. Keep ownership
                # until its admitted mutation has reached a durable boundary.
                with suppress(Exception):
                    await work
                raise
            except MaintenanceAdmissionClosed:
                return
            except Exception:
                logger.exception("Could not import artifacts for project %s", project_id)
                delay = ARTIFACT_IMPORT_RETRY_SECONDS
            if delay is None or background_admission_gate.closed:
                return
            await asyncio.sleep(delay)

    def provider_session_sweep_pass(stop: threading.Event) -> None:
        try:
            sweep_provider_sessions(
                store,
                stop=stop,
                guard=partial(background_admission_gate.mutation, "provider session sweep"),
            )
        except MaintenanceAdmissionClosed:
            raise
        except Exception:
            logger.exception("Could not sweep provider sessions")
        protected = _protected_hidden_reads(store)
        if protected is not None and not stop.is_set():
            sweep_hidden_reads(RUN_STAGE_RETENTION_DAYS, set(protected))

    def provider_auto_update_pass(stop: threading.Event) -> None:
        try:
            auto_update_providers(
                store,
                launcher,
                account=pwd.getpwuid(os.geteuid()),
                runner=run_provider_process_as_self,
                stop=stop,
                guard=partial(background_admission_gate.mutation, "provider CLI update"),
            )
        except MaintenanceAdmissionClosed:
            raise
        except Exception:
            logger.exception("Could not update provider CLIs")

    async def run_daily_pass_periodically(
        daily_pass: Callable[[threading.Event], None], interval: float
    ) -> None:
        while not background_admission_gate.closed:
            stop = threading.Event()
            work = asyncio.create_task(asyncio.to_thread(daily_pass, stop))
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                stop.set()
                with suppress(Exception):
                    await work
                raise
            except MaintenanceAdmissionClosed:
                return
            except Exception:
                logger.exception("A daily maintenance pass failed")
            await asyncio.sleep(interval)

    def schedule_provider_session_sweeps() -> None:
        if background_admission_gate.closed or any(
            not task.done() for task in provider_session_sweep_tasks
        ):
            return
        if not canonical_data_dir:
            if not provider_session_sweep_off_logged:
                provider_session_sweep_off_logged.append(True)
                logger.info(
                    "Provider session and hidden-read sweeps are off: %s is not this "
                    "machine's canonical data directory, and its hosts may serve another backend",
                    app_data,
                )
            return
        passes = [
            (provider_session_sweep_pass, PROVIDER_SESSION_SWEEP_INTERVAL_SECONDS),
            (provider_latest.refresh, PROVIDER_LATEST_CHECK_INTERVAL_SECONDS),
        ]
        if space_kind == "team":
            passes.append((provider_auto_update_pass, PROVIDER_AUTO_UPDATE_INTERVAL_SECONDS))
        provider_session_sweep_tasks[:] = [
            asyncio.create_task(run_daily_pass_periodically(daily_pass, interval))
            for daily_pass, interval in passes
        ]
        startup_maintenance.extend(provider_session_sweep_tasks)

    def schedule_artifact_imports() -> None:
        if background_admission_gate.closed:
            return
        for record in store.projects():
            if record.home_space_id != store.space_id:
                continue
            previous = artifact_import_tasks.get(record.project_id)
            if previous is not None and not previous.done():
                continue
            task = asyncio.create_task(import_project_artifacts_in_background(record.project_id))
            artifact_import_tasks[record.project_id] = task
            startup_maintenance.append(task)

    def pause_update_runtime_owners(timeout: float) -> None:
        """Stop process-owned pollers and wait for already-scheduled async reads."""

        watcher_poller.stop()
        consolidation_poller.stop(timeout=timeout)
        paper_git_poller.stop(timeout=timeout)
        graph_watcher_retry_worker.stop(timeout=timeout)
        notification_sender.stop(timeout=timeout)
        digest_projector.stop(timeout=timeout)
        if phone_listener is not None:
            phone_listener.stop(timeout=timeout)
        if digest_projector.is_running():
            raise MaintenanceRefused("Timed out stopping digest projection at the update boundary.")
        if notification_sender.is_running():
            raise MaintenanceRefused(
                "Timed out stopping notification delivery at the update boundary."
            )
        if watcher_poller.is_running() or graph_watcher_retry_worker.is_running():
            raise MaintenanceRefused("Timed out stopping watcher polling at the update boundary.")
        if consolidation_poller.is_running() or paper_git_poller.is_running():
            raise MaintenanceRefused(
                "Timed out stopping consolidation polling at the update boundary."
            )
        loop = runtime_loop[0]
        if loop is None or loop.is_closed():
            raise MaintenanceRefused("The app runtime loop is unavailable at the update boundary.")

        async def wait_for_scheduled_reads() -> None:
            await sync_coordinator.stop()
            await terminals.end_all(reason="server_maintenance")
            for task in (*artifact_import_tasks.values(), *provider_session_sweep_tasks):
                task.cancel()
            pending = {task for task in startup_maintenance if not task.done()}
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        future = asyncio.run_coroutine_threadsafe(wait_for_scheduled_reads(), loop)
        try:
            future.result(timeout=timeout)
        except TimeoutError as exc:
            raise MaintenanceRefused(
                "Timed out waiting for scheduled runtime reads to settle."
            ) from exc

    def resume_update_runtime_owners() -> None:
        graph_watcher_retry_worker.start()
        watcher_poller.start()
        consolidation_poller.start()
        paper_git_poller.start()
        notification_sender.start()
        digest_projector.start()
        if phone_listener is not None:
            phone_listener.resume()
        loop = runtime_loop[0]
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(sync_coordinator.start)
            loop.call_soon_threadsafe(schedule_artifact_imports)
            loop.call_soon_threadsafe(schedule_provider_session_sweeps)

    if control_server is not None:
        assert target_transfer_upload_coordinator is not None
        maintenance_coordinator = MaintenanceCoordinator(
            identity=maintenance_identity,
            admission=runtime_admission_gate,
            background_admission=background_admission_gate,
            background=background_tasks,
            capture_sqlite=capture_sqlite_for_control,
            catalog=catalog,
            store=store,
            startup_effect_fence=startup_effect_fence,
            runtime_started=startup_effect_runtime_event,
            runtime_error=lambda: startup_effect_release_error[0],
            pause_runtime_owners=pause_update_runtime_owners,
            resume_runtime_owners=resume_update_runtime_owners,
        )

    def prepare_added_codex_homes() -> None:
        from rcp.runs.provider_login import login_homes_to_prepare

        # An expired login, or a removal pending cleanup, can own the only copy of
        # a rollout. Prepare those homes before recovery selects a usable credential.
        for login in login_homes_to_prepare(store, "codex"):
            if login.machine_id == BACKEND_MACHINE_ID and not any(
                path.is_dir()
                for path in (
                    provider_credentials.login_home("codex", login.login_id),
                    provider_credentials.account_dir("codex", login.machine_id, login.login_id)
                    / "codex-home",
                )
            ):
                continue
            try:
                with launcher.credential_gate.hold_blocking(login):
                    launcher.process_environment(login)
            except Exception as exc:
                # Remote placement diagnostics may contain shell/environment data.
                logger.warning(
                    "Could not prepare a Codex home at startup (%s).", type(exc).__name__
                )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        live_artifact_shutdown.clear()
        startup_maintenance.clear()
        artifact_import_tasks.clear()
        runtime_loop[0] = asyncio.get_running_loop()
        paper_engines = EngineStore(app_data)
        paper_compiler = PaperCompiler(paper_live, paper_engines, app_data)
        app.state.paper_engines = paper_engines
        app.state.paper_compiler = paper_compiler
        control_started = False
        runtime_started = False
        runtime_start_lock = asyncio.Lock()

        async def start_deferred_runtime() -> None:
            nonlocal control_started, runtime_started
            async with runtime_start_lock:
                if runtime_started:
                    return
                # This is the one ordinary startup sequence. Normal startup calls
                # it immediately; a cutover candidate calls it after the shared
                # effect fence opens. Recovery must precede every other owner.
                # Hold the Mac awake before any recovery owner relaunches work.
                if machine_power is not None:
                    machine_power.start()
                    app.state.machine_power_started = True
                await asyncio.to_thread(deploy_key_agent.start)
                await terminals.start()
                await asyncio.to_thread(paper_git.reconcile)
                sync_coordinator.start()
                # Records must name cards by id before recovery reads them.
                await asyncio.to_thread(fill_space_machines, store, app_data)
                await asyncio.to_thread(catalog.migrate_papers)
                await paper_live.start()
                register_paper_live(store, paper_live)
                await asyncio.to_thread(project_display_cache.rebuild_retired_local_caches)
                await asyncio.to_thread(prepare_added_codex_homes)
                background_tasks.recover_at_startup()
                await asyncio.to_thread(end_settled_paper_turns, store, paper_live)
                await asyncio.to_thread(reconcile_thread_handoffs)
                for project in store.projects():
                    if project.machine_ids_pending:
                        continue
                    if store.pending_merge_effect_tasks(
                        project.project_id
                    ) or store.legacy_merge_effect_tasks(project.project_id):
                        try:
                            service = await asyncio.to_thread(
                                catalog.open_execution, project.project_id
                            )
                            await asyncio.to_thread(
                                reconcile_merge_effects, background_tasks, service
                            )
                        except Exception:
                            logger.exception(
                                "Could not recover merge publication for project %s",
                                project.project_id,
                            )
                from rcp.runs.branch_merge_admission import recover_branch_merge_task
                from rcp.runs.episodes.merge import reconcile_episode_merge

                for task in store.recoverable_bound_merge_tasks():
                    try:
                        service = await asyncio.to_thread(task_owner, store, task, catalog=catalog)
                        if not isinstance(service, ProjectService):
                            raise ValueError("Merge recovery requires a project owner")
                        await asyncio.to_thread(
                            recover_branch_merge_task, background_tasks, service, task
                        )
                    except Exception as exc:
                        logger.warning(
                            "Could not recover fork merge %s: %s", task.operation_id, exc
                        )
                try:
                    await asyncio.to_thread(reconcile_parent_holds, background_tasks)
                except Exception:
                    logger.exception("Could not reconcile parent-held questions at startup")
                try:
                    await asyncio.to_thread(reconcile_pending_chat_mail, background_tasks)
                except Exception:
                    logger.exception("Could not reconcile chat mailbox at startup")
                try:
                    await asyncio.to_thread(reconcile_bulletin_mentions, background_tasks)
                except Exception:
                    logger.exception("Could not reconcile Bulletin mentions at startup")
                for project in store.projects():
                    for episode in store.episodes(project.project_id, limit=None):
                        state = store.episode_isolation_state(
                            project.project_id, episode.episode_id
                        )
                        if state is None or state.merge_reservation is None:
                            continue
                        try:
                            service = await asyncio.to_thread(
                                catalog.open_execution, project.project_id
                            )
                            await asyncio.to_thread(
                                reconcile_episode_merge,
                                service,
                                store,
                                episode,
                            )
                        except Exception as exc:
                            logger.warning(
                                "Could not reconcile episode merge %s: %s", episode.episode_id, exc
                            )
                if member_removal_coordinator is not None:
                    member_removal_coordinator.reconcile_pending()
                background_tasks.accept_watcher_notifications()
                store.prune_operational_storage()
                await asyncio.to_thread(
                    reconcile_reserved_auto_research_roots,
                    background_tasks,
                    ensure_episode_graph_target,
                )
                await asyncio.to_thread(
                    reconcile_reserved_experiment_branch_roots,
                    background_tasks,
                    ensure_episode_graph_target,
                )
                await asyncio.to_thread(
                    reconcile_committed_auto_research_dispatches,
                    background_tasks,
                )
                child_reconciliation = await asyncio.to_thread(
                    reconcile_auto_research_children,
                )
                if child_reconciliation.cancelled:
                    logger.warning(
                        "Cancelled %s unlaunchable Auto-research child admission(s) at startup.",
                        child_reconciliation.cancelled,
                    )
                orphaned_endings = await asyncio.to_thread(
                    reconcile_orphaned_auto_research_failures,
                    background_tasks,
                )
                for ending in orphaned_endings:
                    await asyncio.to_thread(
                        reconcile_auto_research_wrapup,
                        ending,
                        source="startup failure recovery",
                    )
                try:
                    await asyncio.to_thread(
                        reconcile_pending_auto_research_lifecycle,
                        background_tasks,
                    )
                    await asyncio.to_thread(
                        reconcile_pending_auto_research_mail,
                        background_tasks,
                    )
                except Exception as exc:
                    logger.warning(
                        "Could not reconcile pending Auto-research lifecycle or mail at "
                        "startup: %s",
                        exc,
                    )
                for project in store.projects():
                    for episode in store.episodes(project.project_id, limit=None):
                        if episode.mode == "auto_research":
                            try:
                                await asyncio.to_thread(
                                    reconcile_auto_research_episode,
                                    episode.episode_id,
                                    source="startup",
                                )
                            except Exception as exc:
                                logger.warning(
                                    "Could not reconcile Auto-research episode %s at startup: %s",
                                    episode.episode_id,
                                    exc,
                                )
                        elif episode.mode == "experiment_loop":
                            await asyncio.to_thread(
                                reconcile_experiment_episode,
                                episode.episode_id,
                                source="startup",
                            )
                await asyncio.to_thread(reconcile_auto_research_recovery_pass)
                await asyncio.to_thread(
                    settle_interrupted_approval_cards,
                    store,
                    service_for=catalog.open,
                    claimed_before=process_started_at,
                )
                await asyncio.to_thread(store.expire_approval_cards)
                await asyncio.to_thread(
                    raise_pending_experiment_cards,
                    store,
                    background_tasks.recorded_execution,
                )
                await asyncio.to_thread(background_tasks.restart_pending_episodes)
                await asyncio.to_thread(reconcile_question_answers)
                # Work parked on a login that is now unusable resolves to whichever
                # signed-in login the queue picks, without waiting for a sign-in event.
                from rcp.runs.provider_login import resume_provider_account

                # `provider_logins` also yields an implicit machine login with no row.
                pairs = {
                    (state.provider, state.machine_id) for state in store.provider_login_states()
                }
                logins = [
                    LoginKey(provider, machine_id, row.login_id)
                    for provider, machine_id in sorted(pairs)
                    for row in store.provider_logins(provider, machine_id)
                ]
                for login in logins:
                    try:
                        # Automatic: an exhausted auth-retry chain stays exhausted.
                        await asyncio.to_thread(
                            resume_provider_account,
                            background_tasks,
                            login,
                            watcher_delivery=watcher_delivery,
                            automatic=True,
                        )
                    except Exception as exc:
                        logger.warning(
                            "Could not release parked work for %s at startup: %s", login, exc
                        )
                if member_removal_coordinator is not None:
                    await asyncio.to_thread(member_removal_coordinator.reconcile_pending)
                protected_roots = _protected_run_stage_roots(store, BACKEND_MACHINE_ID)
                if protected_roots is not None:
                    _sweep_stale_stages(
                        app_data / "run-stage",
                        now=time.time(),
                        protected_roots=protected_roots,
                    )
                attachment_store.sweep()
                cache_roots = [
                    *discover_project_cache_roots(app_data),
                    legacy_shared_cache_roots(app_data),
                ]
                for source_root, slice_root in cache_roots:
                    RebuildableCache(
                        source_root,
                        REMOTE_SOURCE_CACHE_LIMITS,
                        layout="files",
                    ).sweep()
                    RebuildableCache(
                        slice_root,
                        SESSION_SLICE_CACHE_LIMITS,
                        layout="directories",
                    ).sweep()
                for source_root, _slice_root in discover_project_cache_roots(app_data):
                    graph_history_cache(source_root.parent / GRAPH_HISTORY_DIRECTORY).sweep()
                startup_maintenance.append(asyncio.create_task(warm_provider_capabilities()))
                startup_maintenance.append(asyncio.create_task(sweep_stale_control_sockets()))
                if default_state_host:
                    startup_maintenance.append(asyncio.create_task(sweep_remote_run_stages()))
                startup_maintenance.append(asyncio.create_task(reconcile_running_compute_jobs()))
                schedule_provider_session_sweeps()
                startup_maintenance.append(asyncio.create_task(probe_compute_routes()))
                schedule_artifact_imports()
                # Episode health is local, so its notification baseline is taken
                # before serving. Startup graph sweeps and graph notification
                # reconciliation read remote graphs, so both run on their
                # workers after readiness.
                await asyncio.to_thread(notification_sender.observe_episodes)
                await asyncio.to_thread(request_startup_sweep)
                graph_watcher_retry_worker.start()
                graph_watcher_retry_worker.signal()
                watcher_poller.start()
                consolidation_poller.start()
                paper_git_poller.start()
                notification_sender.start()
                digest_projector.start()
                if phone_listener is not None:
                    await asyncio.to_thread(phone_listener.resume)
                if phone_access is not None:
                    threading.Thread(
                        target=phone_access.resume,
                        args=(identity.port,),
                        name="phone-access-resume",
                        daemon=True,
                    ).start()
                if control_server is not None and not control_started:
                    control_server.start()
                    control_started = True
                release_check.start()
                runtime_started = True
                app.state.startup_effect_runtime_started = True
                startup_effect_runtime_event.set()

        release_task: asyncio.Task[None] | None = None
        fenced_startup = startup_effect_fence is not None and startup_effect_fence.active
        # Preserve ordinary startup's fail-fast boundary: if recovery fails, do
        # not run the shutdown path over state that never completed startup.
        if not fenced_startup:
            try:
                await start_deferred_runtime()
            except BaseException:
                await sync_coordinator.stop()
                await asyncio.to_thread(paper_git_poller.stop)
                paper_live.fence()
                await asyncio.to_thread(background_tasks.shutdown)
                await paper_compiler.close()
                await paper_engines.close()
                await paper_live.close()
                unregister_paper_live(store, paper_live)
                await asyncio.to_thread(
                    deploy_key_agent.stop_after_workers_drained, background_tasks.runtime_is_idle
                )
                await terminals.close()
                if machine_power is not None and app.state.machine_power_started:
                    app.state.machine_power_started = False
                    await asyncio.to_thread(machine_power.stop)
                store.close()
                raise
        try:
            if fenced_startup:
                await asyncio.to_thread(fill_space_machines, store, app_data, rewrite_remote=False)
                await asyncio.to_thread(project_display_cache.rebuild_retired_local_caches)
                app.state.startup_recovery_plan = background_tasks.plan_startup_recovery().as_dict()
                if control_server is not None:
                    control_server.start()
                    control_started = True
                released = asyncio.Event()
                loop = asyncio.get_running_loop()

                def notify_release() -> None:
                    if not loop.is_closed():
                        loop.call_soon_threadsafe(released.set)

                startup_effect_fence.on_release(notify_release)

                async def resume_after_release() -> None:
                    await released.wait()
                    try:
                        await start_deferred_runtime()
                    except BaseException as exc:
                        await sync_coordinator.stop()
                        await asyncio.to_thread(paper_git_poller.stop)
                        paper_live.fence()
                        await asyncio.to_thread(background_tasks.shutdown)
                        await paper_compiler.close()
                        await paper_engines.close()
                        await paper_live.close()
                        unregister_paper_live(store, paper_live)
                        await asyncio.to_thread(
                            deploy_key_agent.stop_after_workers_drained,
                            background_tasks.runtime_is_idle,
                        )
                        startup_effect_release_error[0] = str(exc)
                        app.state.startup_effect_release_error = startup_effect_release_error[0]
                        logger.exception("Deferred startup failed after the effect fence opened.")

                release_task = asyncio.create_task(resume_after_release())
                app.state.startup_effect_release_task = release_task
            yield
        finally:
            if release_task is not None and not release_task.done():
                release_task.cancel()
                with suppress(asyncio.CancelledError):
                    await release_task
            await asyncio.to_thread(paper_git_poller.stop)
            paper_live.fence()
            live_artifact_shutdown.set()
            # Request threads blocked behind a contended canonical lock would
            # otherwise outlive uvicorn's grace and hold the instance lock past
            # the replacement window.
            fence_canonical_lock_waits()
            if control_started and control_server is not None:
                control_server.stop()
            if project_setup_runner is not None:
                await asyncio.to_thread(project_setup_runner.stop)
            for task in startup_maintenance:
                task.cancel()
            for task in startup_maintenance:
                with suppress(asyncio.CancelledError):
                    await task
            await sync_coordinator.stop()
            await asyncio.to_thread(drain_live_artifact_pass)
            try:
                await terminals.close()
            except Exception:
                logger.exception("Terminal shutdown cleanup failed; startup will retry it.")
            await asyncio.to_thread(services.provider_updates.stop)
            await asyncio.to_thread(release_check.stop)
            watcher_poller.stop()
            await asyncio.to_thread(consolidation_poller.stop)
            graph_watcher_retry_worker.stop()
            await asyncio.to_thread(notification_sender.stop)
            await asyncio.to_thread(digest_projector.stop)
            if phone_listener is not None:
                await asyncio.to_thread(phone_listener.stop)
            if phone_access is not None:
                await asyncio.to_thread(phone_access.stop)
            try:
                await asyncio.to_thread(background_tasks.shutdown)
                await paper_compiler.close()
                await paper_engines.close()
                await paper_live.close()
                unregister_paper_live(store, paper_live)
            finally:
                await asyncio.to_thread(
                    deploy_key_agent.stop_after_workers_drained, background_tasks.runtime_is_idle
                )
                # Hold the Mac awake until workers have drained.
                if machine_power is not None and app.state.machine_power_started:
                    app.state.machine_power_started = False
                    await asyncio.to_thread(machine_power.stop)
            # A frozen backend never runs reload workers, so it removes its own
            # metadata here in case a signal exit skips the CLI's ``finally``.
            # Source reload workers share metadata owned by the outer supervisor,
            # so they must leave it in place across worker restarts.
            if getattr(sys, "frozen", False):
                remove_server_metadata(app_data, instance_id=identity.instance_id)
            runtime_loop[0] = None
            # Persistent connections keep the WAL open; closing checkpoints it.
            store.close()

    app = FastAPI(title="RCP", version=__version__, lifespan=lifespan)
    app.state.services = services
    app.state.server_layout = server_layout
    app.state.catalog = catalog
    app.state.paper_git = paper_git
    app.state.paper_git_poller = paper_git_poller
    app.state.paper_live = paper_live
    app.state.provider_skills = provider_skills
    app.state.setup = setup
    app.state.default_project_id = default_project_id
    app.state.service = default_service
    app.state.data_dir = app_data
    app.state.background_tasks = background_tasks
    app.state.phone_access = phone_access
    app.state.machine_power = machine_power
    app.state.machine_power_started = False
    app.state.client_event_limiter = ClientEventLimiter()
    app.state.reconcile_question_answers = reconcile_question_answers
    app.state.reconcile_thread_handoffs = reconcile_thread_handoffs
    app.state.sync_coordinator = sync_coordinator
    app.state.watcher_poller = watcher_poller
    app.state.consolidation_poller = consolidation_poller
    app.state.graph_watcher_retry_worker = graph_watcher_retry_worker
    app.state.notification_sender = notification_sender
    app.state.digest_projector = digest_projector
    app.state.instance_metadata = identity
    app.state.server_control = control_server
    app.state.project_provision_coordinator = project_provision_coordinator
    app.state.project_setup_runner = project_setup_runner
    app.state.space_id = space_id
    app.state.space_kind = space_kind
    app.state.launcher = launcher
    app.state.dependency_checker = dependency_checker
    app.state.agent_mode = agent_mode
    app.state.startup_effect_fence = startup_effect_fence
    app.state.startup_recovery_plan = None
    app.state.startup_effect_runtime_started = False
    app.state.startup_effect_runtime_event = startup_effect_runtime_event
    app.state.startup_effect_release_task = None
    app.state.startup_effect_release_error = None
    app.state.maintenance_identity = maintenance_identity
    app.state.maintenance_coordinator = maintenance_coordinator
    app.state.runtime_admission_gate = runtime_admission_gate
    app.state.background_admission_gate = background_admission_gate
    app.add_middleware(ResponseCompression)
    app.add_middleware(TeamPublicAuthBodyLimit)
    app.add_middleware(PaperUploadBodyLimit)

    @app.middleware("http")
    async def enforce_update_maintenance(request: Request, call_next):
        try:
            with runtime_admission_gate.mutation(f"HTTP {request.method} {request.scope['path']}"):
                return await call_next(request)
        except MaintenanceAdmissionClosed as exc:
            return JSONResponse(
                status_code=503,
                content={
                    "detail": {
                        "code": "server_maintenance",
                        "message": str(exc),
                    }
                },
                headers={"Retry-After": "5"},
            )

    @app.middleware("http")
    async def require_current_instance(request: Request, call_next):
        project_prefix = "/api/projects/"
        path = request.scope["path"]
        if path.startswith(project_prefix):
            project_id, separator, rest = path[len(project_prefix) :].partition("/")
            canonical_project_id = catalog.resolve_project_id(project_id)
            if canonical_project_id != project_id:
                canonical_path = f"{project_prefix}{canonical_project_id}"
                if separator:
                    canonical_path = f"{canonical_path}/{rest}"
                request.scope["path"] = canonical_path
                path = canonical_path

        public_team_api_paths = {
            "/api/health",
            "/api/team/enroll",
            "/api/team/session/exchange",
            "/api/team/devices/pair",
        }
        session_ending_paths = {
            "/api/team/session/logout",
            "/api/team/credential/rotate",
            "/api/team/credential/revoke",
        }
        path_parts = path.split("/")
        notification_delivery = path_parts[1:4] == ["api", "notifications", "devices"] and (
            (request.method == "GET" and len(path_parts) == 6 and path_parts[5] == "pending")
            or (request.method == "POST" and len(path_parts) == 7 and path_parts[5] == "items")
        )
        native_team_transfer_path = (
            len(path_parts) == 7
            and path_parts[1:5] == ["api", "native", "project-transfers", "target-requests"]
            and (
                (request.method == "GET" and path_parts[6:] == ["activation-proof"])
                or (request.method == "POST" and path_parts[6:] == ["cleanup-acknowledgment"])
            )
        )
        public_owner_route = (request.method in {"GET", "HEAD"} and path == "/api/health") or (
            request.method == "POST" and path in {"/api/owner/exchange", "/api/owner/redeem"}
        )
        if (
            space_kind == "personal"
            and request.method != "OPTIONS"
            and (
                path == "/api"
                or path.startswith("/api/")
                or path in {"/docs", "/redoc", "/openapi.json"}
            )
            and not public_owner_route
        ):
            try:
                await asyncio.to_thread(
                    identity_access.resolve_owner_user,
                    request,
                    touch_session=not notification_delivery,
                )
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
            if request.method not in {"GET", "HEAD"}:
                origin = request.headers.get("origin")
                if origin is not None and not _team_mutation_origin_matches(request, origin):
                    return JSONResponse(
                        status_code=403, content={"detail": {"code": "owner_origin_invalid"}}
                    )

        if (
            space_kind == "team"
            and request.method != "OPTIONS"
            and (path == "/api" or path.startswith("/api/"))
            and path not in public_team_api_paths
            and not native_team_transfer_path
        ):
            try:
                await asyncio.to_thread(
                    resolve_team_user, request, touch_session=not notification_delivery
                )
            except HTTPException as exc:
                return JSONResponse(
                    status_code=exc.status_code,
                    content={"detail": exc.detail},
                    headers=exc.headers,
                )
            if trusted_principal_resolver is None and request.method not in {
                "GET",
                "HEAD",
                "OPTIONS",
            }:
                origin = request.headers.get("origin")
                if origin is not None and not _team_mutation_origin_matches(request, origin):
                    return JSONResponse(
                        status_code=403,
                        content={
                            "detail": {
                                "code": "team_origin_invalid",
                                "message": "The request origin does not match this team server.",
                            }
                        },
                    )
                media_type = request.headers.get("content-type", "").partition(";")[0].strip()
                attachment_upload = request.method == "POST" and (
                    (
                        len(path_parts) == 7
                        and path_parts[1:3] == ["api", "projects"]
                        and path_parts[4] == "chats"
                        and path_parts[6] == "attachments"
                    )
                    or (
                        len(path_parts) == 5
                        and path_parts[1:3] == ["api", "agent-threads"]
                        and path_parts[4] == "attachments"
                    )
                )
                transcription_upload = (
                    request.method == "POST"
                    and len(path_parts) == 5
                    and path_parts[1:3] == ["api", "service-connections"]
                    and path_parts[4] == "transcribe"
                )
                allowed_media_type = (
                    media_type.lower() == "application/json"
                    or (
                        (attachment_upload or is_paper_upload(request.method, path))
                        and media_type.lower() == "multipart/form-data"
                    )
                    or (transcription_upload and media_type.lower() in {"audio/webm", "audio/mp4"})
                )
                if not allowed_media_type:
                    return JSONResponse(
                        status_code=415,
                        content={
                            "detail": {
                                "code": (
                                    "audio_type_unsupported"
                                    if transcription_upload
                                    else "team_json_required"
                                ),
                                "message": (
                                    "Unsupported audio type."
                                    if transcription_upload
                                    else "Authenticated team mutations require JSON, except for "
                                    "bounded attachment, Paper, and transcription uploads."
                                ),
                            }
                        },
                    )
        if (
            space_kind == "personal"
            and request.method == "POST"
            and (path == "/api" or path.startswith("/api/"))
        ):
            # A cross-site page can send a POST without a CORS preflight
            # only with a simple content type (PUT, PATCH, and DELETE always
            # preflight), so refuse those except the bounded attachment and
            # Paper multipart routes, as in a team space.
            media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
            attachment_upload = request.method == "POST" and (
                (
                    len(path_parts) == 7
                    and path_parts[1:3] == ["api", "projects"]
                    and path_parts[4] == "chats"
                    and path_parts[6] == "attachments"
                )
                or (
                    len(path_parts) == 5
                    and path_parts[1:3] == ["api", "agent-threads"]
                    and path_parts[4] == "attachments"
                )
            )
            simple = media_type in {
                "",
                "application/x-www-form-urlencoded",
                "multipart/form-data",
                "text/plain",
            }
            if simple and not (
                (attachment_upload or is_paper_upload(request.method, path))
                and media_type == "multipart/form-data"
            ):
                return JSONResponse(
                    status_code=415,
                    content={
                        "detail": {
                            "code": "personal_simple_request_refused",
                            "message": "Changes require a JSON request.",
                        }
                    },
                )
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            pinned_instance = request.headers.get("X-RCP-Instance-ID")
            if pinned_instance and pinned_instance != identity.instance_id:
                response = JSONResponse(
                    status_code=409,
                    content={
                        "detail": {
                            "code": "backend_instance_replaced",
                            "message": (
                                "RCP was replaced by another backend instance. Refresh before "
                                "making changes."
                            ),
                        },
                        "instance_id": identity.instance_id,
                    },
                )
                session = getattr(request.state, "team_session", None)
                if (
                    isinstance(session, str)
                    and path not in session_ending_paths
                    and not notification_delivery
                ):
                    set_team_session_cookie(response, session)
                return response
        response = await call_next(request)
        owner_session = getattr(request.state, "owner_session", None)
        if (
            isinstance(owner_session, str)
            and path != "/api/owner/logout"
            and not notification_delivery
        ):
            identity_access.set_owner_session_cookie(
                response, owner_session, secure=request.url.scheme == "https"
            )
        session = getattr(request.state, "team_session", None)
        if (
            isinstance(session, str)
            and path not in session_ending_paths
            and not notification_delivery
        ):
            set_team_session_cookie(response, session)
        return response

    @app.exception_handler(PatchRejected)
    async def patch_rejected(_: Request, exc: PatchRejected) -> JSONResponse:
        status = 409 if any(item.code == "stale-node-edit" for item in exc.report.messages) else 422
        return JSONResponse(
            status_code=status,
            content={"detail": [item.model_dump(mode="json") for item in exc.report.messages]},
        )

    @app.exception_handler(CommentError)
    async def comment_error(_: Request, exc: CommentError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": {"code": exc.code, "message": str(exc)}},
        )

    @app.exception_handler(ArtifactMoved)
    async def artifact_moved(request: Request, exc: ArtifactMoved) -> RedirectResponse:
        path = request.url.path.replace(f"/{exc.alias_id}", f"/{exc.artifact_id}", 1)
        query = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(path + query, status_code=308)

    @app.exception_handler(StateUnavailable)
    async def state_unavailable(_: Request, exc: StateUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.exception_handler(ReplayHalted)
    async def replay_halted(_: Request, exc: ReplayHalted) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={
                "detail": str(exc),
                "failed_revision": exc.failed_revision,
                "coherent_revision": exc.coherent_revision,
                "code": exc.code,
            },
        )

    @app.exception_handler(TeamAuthenticationError)
    async def team_authentication_error(_: Request, exc: TeamAuthenticationError) -> JSONResponse:
        status_by_code = {
            "enrollment_code_invalid": 401,
            "team_token_invalid": 401,
            "enrollment_code_consumed": 409,
            "enrollment_code_expired": 410,
            "enrollment_code_locked": 429,
            "device_pairing_code_invalid": 401,
            "device_pairing_code_consumed": 409,
            "device_pairing_code_expired": 410,
            "device_pairing_code_locked": 429,
            "owner_code_consumed": 409,
            "owner_code_expired": 410,
            "owner_code_locked": 429,
        }
        return JSONResponse(
            status_code=status_by_code.get(exc.code, 401),
            content={"detail": {"code": exc.code, "message": str(exc)}},
        )

    # Exposed so the route-enumeration test can prove membership is attached,
    # rather than trusting that every project route was declared in one place.
    app.state.project_membership_dependency = require_project_membership
    app.state.agent_membership_dependency = require_agent_project_membership

    app.include_router(provider_login_router)
    app.include_router(provider_update_router)
    app.include_router(service_connections_router)
    app.include_router(voice_router)
    app.include_router(voice_thread_router)
    app.include_router(space_machines_router)
    app.include_router(health_router)
    app.include_router(server_status_router)
    app.include_router(update_notice_router)
    app.include_router(client_events_router)
    app.include_router(owner_router)
    app.include_router(team_router)
    app.include_router(notifications_router)
    app.include_router(digest_router)
    app.include_router(bulletin_router)
    app.include_router(comments_router)
    app.include_router(share_links_router)
    app.include_router(machine_power_router)
    app.include_router(index_router)
    app.include_router(project_groups_router)
    app.include_router(index_membership_router)
    app.include_router(project_provisioning_router)
    from rcp.api.research_views import router as research_views_router
    from rcp.api.resource_watermarks import router as resource_watermarks_router

    app.include_router(resource_watermarks_router)
    app.include_router(project_state_router)
    app.include_router(episode_router)
    app.include_router(experiments_router)
    app.include_router(chats_router)
    app.include_router(chat_code_router)
    app.include_router(project_code_router)
    app.include_router(agent_metadata_router)
    app.include_router(agent_threads_router)
    app.include_router(space_comments_router)
    app.include_router(questions_router)
    app.include_router(approval_cards_router)
    app.include_router(approval_cards_membership_router)
    app.include_router(agent_schedules_router)
    app.include_router(consolidation_router)
    app.include_router(proposal_refresh_router)
    app.include_router(history_router)
    app.include_router(paper_router)
    app.include_router(paper_git_router)
    app.include_router(paper_live_router)
    app.include_router(paper_turns_router)
    app.include_router(paper_compile_router)
    app.include_router(paper_assets_router)
    app.include_router(result_views_router)
    app.include_router(artifacts_router)
    app.include_router(agent_artifacts_router)
    app.include_router(research_views_router)
    app.include_router(sync_router)
    app.include_router(tasks_router)
    app.include_router(agent_tasks_router)
    app.include_router(watchers_router)
    app.include_router(agent_watchers_router)
    app.include_router(terminals_router)

    web_dist = web_dist_path()

    @app.get("/open", include_in_schema=False)
    def open_share_link() -> Response:
        page = web_dist / "index.html"
        if not page.is_file():
            raise HTTPException(status_code=404, detail="Not found")
        return FileResponse(page, headers={"Cache-Control": "no-cache"})

    if web_dist.exists():
        app.mount("/", _WebPages(directory=web_dist, html=True), name="web")

    if request_host_guard is not None:
        if space_kind == "team" and request_host_guard.team_access_url is None:
            logger.warning(
                "Team server has no configured public origin; only loopback and "
                "desktop-relay hosts are accepted."
            )
        app.add_middleware(
            HostGuard,
            port=request_host_guard.port,
            team_access_url=request_host_guard.team_access_url,
            phone_access_address=(lambda: phone_access.address) if phone_access else None,
        )
    return app


class _WebPages(StaticFiles):
    """Pages revalidate on every load so an updated server is never hidden.

    Without Cache-Control, WebKit keeps an old index.html "fresh" for 10% of its
    age, hours after an update. Hashed assets keep their default caching.
    """

    async def get_response(self, path: str, scope) -> Response:
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            # A page navigation onto a path the app does not serve (a stray relative
            # link, a typed URL) returns to the app instead of stranding it on JSON.
            if exc.status_code == 404 and _is_page_navigation(scope):
                return RedirectResponse("/", status_code=303)
            raise
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Cache-Control"] = "no-cache"
        return response


def _is_page_navigation(scope) -> bool:
    headers = Headers(scope=scope)
    mode = headers.get("sec-fetch-mode")
    return mode == "navigate" if mode else "text/html" in headers.get("accept", "")


def _experiment_control_node_id(
    request: RunRequest | dict[str, object],
) -> str | None:
    if isinstance(request, RunRequest):
        patch_kind = request.patch_kind
        node_id = request.control_node_id
    else:
        patch_kind = request.get("patch_kind")
        node_id = request.get("control_node_id")
    if patch_kind != "experiment_loop":
        return None
    if not isinstance(node_id, str) or not node_id:
        raise ValueError("A bounded experiment-loop task must name its control node.")
    return node_id


def _auto_research_worker_request(
    service: ProjectService,
    _context: AutoResearchCommandContext,
    arguments: SpawnArguments,
    instruction: str,
    worker_id: str,
) -> RunRequest:
    """Resolve a spawned child through the node-Work profile and the orchestrator's pick."""

    target = _context.child_graph_target or _context.episode.graph_target
    service = service.for_graph_target(target)
    if (
        arguments.seat_node_id is not None
        and arguments.seat_node_id not in service.history.state().nodes
    ):
        raise ValueError("The worker seat must name an existing node on its target.")
    reasoning = require_auto_research_child_profile_pick(
        service,
        member_id=_context.episode.authorized_by.user_id
        if _context.episode.authorized_by
        else None,
        provider=arguments.provider,
        model=arguments.model,
        reasoning=arguments.reasoning,
        kind="project_chat" if arguments.project else "node_chat",
    )
    resolved = _resolved_graph_request(
        service,
        "project_chat" if arguments.project else "node_chat",
        RunRequest(
            chat_id=worker_id,
            chat_scope="project" if arguments.project else "node",
            node_id=arguments.seat_node_id,
            message=instruction,
            mode="work",
            trigger="orchestrator",
            patch_kind="work",
            provider=arguments.provider,
            model=arguments.model,
            reasoning=reasoning,
            fast=_context.request.fast,
        ),
    )
    # A worker writes no more than the orchestrator was authorized to write.
    if _context.request.run_truth_scope:
        resolved = resolved.model_copy(
            update={"run_truth_scope": list(_context.request.run_truth_scope)}
        )
    return resolved


def default_data_dir() -> Path:
    override = os.environ.get("RCP_DATA_DIR")
    if override:
        return Path(override).expanduser()
    return platform_data_dir()


def platform_data_dir() -> Path:
    """The desktop's own data directory, which `RCP_DATA_DIR` never moves."""
    return Path.home() / "Library" / "Application Support" / "research-control-panel"
