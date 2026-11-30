from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Request

from rcp.agents import AgentLauncher
from rcp.agents.provider_environment import ProviderCredentialStore
from rcp.api.identity import IdentityAccess
from rcp.attachments import ChatAttachmentStore
from rcp.background import BackgroundAgentTasks
from rcp.core.transition_models import GraphTargetRef
from rcp.keyed_locks import ExperimentAdmission, KeyedLocks
from rcp.limits import REMOTE_STATE_RECONCILE_WINDOW_SECONDS
from rcp.notifications import NotificationSender
from rcp.phone_listener import PhoneListener
from rcp.projects import ProjectCatalog, ProjectDisplayCache
from rcp.provider_latest import ProviderLatest
from rcp.release_check import ReleaseCheck
from rcp.runs.provider_sign_in import ProviderSignInRunner
from rcp.runs.provider_update import ProviderUpdateRunner
from rcp.server_ops.backup import BackupArchiveReceipt
from rcp.server_ops.doctor import ServerDoctorReport
from rcp.server_runtime import ServerMetadata
from rcp.service import ProjectService
from rcp.setup import ProjectSetupManager
from rcp.storage import AppStore, SpaceKind
from rcp.storage.agent_threads import private_artifact_owner
from rcp.sync_coordinator import SyncCoordinator
from rcp.terminals import TerminalManager
from rcp.transport import StateUnavailable
from rcp.watchers import WatcherDelivery, WatcherPoller


@dataclass(frozen=True, slots=True)
class HealthComposition:
    """Startup identity and mode values exposed to the health route."""

    instance_metadata: ServerMetadata
    agent_mode: Literal["acceptance", "provider"]
    default_project_name: str | None
    space_id: str
    space_kind: SpaceKind


@dataclass(frozen=True, slots=True)
class ServerStatusComposition:
    """Concrete read owners used by the read-only Server Settings route."""

    doctor_reader: Callable[[], ServerDoctorReport]
    protected_backup_reader: Callable[[ServerDoctorReport], BackupArchiveReceipt | None]
    restore_completed_at_reader: Callable[[], datetime | None]
    clock: Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class ApiServices:
    """Composition-only runtime services exposed to API dependencies."""

    store: AppStore
    catalog: ProjectCatalog
    identity_access: IdentityAccess
    attachment_store: ChatAttachmentStore
    watcher_poller: WatcherPoller
    artifact_mutation_locks: KeyedLocks
    project_display_cache: ProjectDisplayCache
    sync_coordinator: SyncCoordinator
    watcher_delivery: WatcherDelivery
    experiment_operation_lock: KeyedLocks
    background_tasks: BackgroundAgentTasks
    experiment_admission: ExperimentAdmission
    launcher: AgentLauncher
    setup: ProjectSetupManager
    health_composition: HealthComposition
    server_status_composition: ServerStatusComposition
    release_check: ReleaseCheck
    provider_latest: ProviderLatest
    provider_credentials: ProviderCredentialStore
    provider_sign_ins: ProviderSignInRunner
    provider_updates: ProviderUpdateRunner
    episode_reconciliation: Callable[[], int]
    terminals: TerminalManager
    notification_sender: NotificationSender
    phone_listener: PhoneListener | None


def _api_services(request: Request) -> ApiServices:
    services = getattr(request.app.state, "services", None)
    if not isinstance(services, ApiServices):
        raise RuntimeError("API services have not been configured.")
    return services


def get_release_check(request: Request) -> ReleaseCheck:
    return _api_services(request).release_check


def get_provider_latest(request: Request) -> ProviderLatest:
    return _api_services(request).provider_latest


def get_store(request: Request) -> AppStore:
    return _api_services(request).store


def get_notification_sender(request: Request) -> NotificationSender:
    return _api_services(request).notification_sender


def get_phone_listener(request: Request) -> PhoneListener | None:
    return _api_services(request).phone_listener


def get_catalog(request: Request) -> ProjectCatalog:
    return _api_services(request).catalog


def get_identity_access(request: Request) -> IdentityAccess:
    return _api_services(request).identity_access


def get_launcher(request: Request) -> AgentLauncher:
    return _api_services(request).launcher


def get_provider_credentials(request: Request) -> ProviderCredentialStore:
    return _api_services(request).provider_credentials


def get_provider_sign_ins(request: Request) -> ProviderSignInRunner:
    return _api_services(request).provider_sign_ins


def get_provider_updates(request: Request) -> ProviderUpdateRunner:
    return _api_services(request).provider_updates


def get_episode_reconciliation(request: Request) -> Callable[[], int]:
    return _api_services(request).episode_reconciliation


def get_setup(request: Request) -> ProjectSetupManager:
    return _api_services(request).setup


def get_health_composition(request: Request) -> HealthComposition:
    return _api_services(request).health_composition


def get_server_status_composition(request: Request) -> ServerStatusComposition:
    return _api_services(request).server_status_composition


def get_attachment_store(request: Request) -> ChatAttachmentStore:
    return _api_services(request).attachment_store


def get_artifact_mutation_locks(request: Request) -> KeyedLocks:
    return _api_services(request).artifact_mutation_locks


def get_project_display_cache(request: Request) -> ProjectDisplayCache:
    return _api_services(request).project_display_cache


def get_sync_coordinator(request: Request) -> SyncCoordinator:
    return _api_services(request).sync_coordinator


SyncCoordinatorDependency = Annotated[SyncCoordinator, Depends(get_sync_coordinator)]


def get_watcher_delivery(request: Request) -> WatcherDelivery:
    return _api_services(request).watcher_delivery


def get_experiment_operation_lock(request: Request) -> KeyedLocks:
    return _api_services(request).experiment_operation_lock


def get_background_tasks(request: Request) -> BackgroundAgentTasks:
    return _api_services(request).background_tasks


def get_experiment_admission(request: Request) -> ExperimentAdmission:
    return _api_services(request).experiment_admission


def get_project_service(catalog: ProjectCatalog, project_id: str) -> ProjectService:
    try:
        return catalog.open_display(project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc
    except (FileNotFoundError, OSError, ValueError, StateUnavailable) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def get_project_writer(catalog: ProjectCatalog, project_id: str) -> ProjectService:
    """Open the authoritative owner for a write; it never needs a display generation."""
    try:
        return catalog.open(project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc
    except (FileNotFoundError, OSError, ValueError, StateUnavailable) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def get_graph_service(
    catalog: ProjectCatalog,
    project_id: str,
    branch_id: str | None = None,
    *,
    initialize: bool = True,
    refresh_max_age_seconds: float = REMOTE_STATE_RECONCILE_WINDOW_SECONDS,
    write: bool = False,
) -> ProjectService:
    """Resolve the normal graph owner on an exact project-owned branch or main."""

    service = (get_project_writer if write else get_project_service)(catalog, project_id)
    if branch_id is None:
        return service
    try:
        return service.for_graph_target(
            GraphTargetRef(kind="branch", branch_id=branch_id),
            initialize=initialize,
            refresh_max_age_seconds=refresh_max_age_seconds,
        )
    except (KeyError, ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Episode graph not found") from exc
    except StateUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def require_registered_project(catalog: ProjectCatalog, project_id: str) -> None:
    try:
        catalog.card(project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc


def require_agent_project_membership(request: Request, project_id: str | None = None) -> None:
    """An agent route that names a project admits only that project's members."""

    if project_id is not None:
        require_project_membership(project_id, request)


def require_project_membership(project_id: str, request: Request) -> str:
    canonical = get_catalog(request).resolve_project_id(project_id)
    member = get_identity_access(request).acting_user(request)
    if not get_store(request).is_project_member(canonical, member.user_id):
        # A refusal is indistinguishable from an unknown project. A 403 would
        # confirm the project exists, which is the one thing a non-member must
        # not learn.
        raise HTTPException(status_code=404, detail="Project not found")
    store = get_store(request)
    artifact_id = request.path_params.get("artifact_id")
    if artifact_id and (artifact := store.artifact(str(artifact_id))) is not None:
        with store.connection() as connection:
            owner = private_artifact_owner(connection, artifact)
        if owner is not None and owner != member.user_id:
            raise HTTPException(status_code=404, detail="Artifact not found")
    chat_id = request.path_params.get("chat_id")
    operation_id = request.path_params.get("operation_id")
    question_id = request.path_params.get("question_id")
    if operation_id and (task := store.agent_task(str(operation_id))) is not None:
        chat_id = task.request.get("chat_id")
    if (
        question_id
        and (question := store.get_question(str(question_id))) is not None
        and question.origin.owner_kind == "chat"
    ):
        chat_id = question.origin.owner_id
    if isinstance(chat_id, str):
        owner = store.private_chat_owner(chat_id)
        if owner is not None and owner != member.user_id:
            raise HTTPException(status_code=404, detail="Conversation not found")
    return canonical


@contextmanager
def project_write_admission(project_id: str, request: Request) -> Iterator[str]:
    """Hold the one process-local admission fence across a human mutation."""

    canonical = get_catalog(request).resolve_project_id(project_id)
    with get_experiment_operation_lock(request)(canonical):
        try:
            get_store(request).require_project_accepts_new_work(canonical)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        yield canonical


def require_project_write_admission(project_id: str, request: Request) -> Iterator[str]:
    """Dependency form of the project write-admission fence."""

    with project_write_admission(project_id, request) as canonical:
        yield canonical


__all__ = [
    "SyncCoordinatorDependency",
    "get_sync_coordinator",
    "ApiServices",
    "HealthComposition",
    "ServerStatusComposition",
    "get_attachment_store",
    "get_artifact_mutation_locks",
    "get_background_tasks",
    "get_catalog",
    "get_identity_access",
    "get_launcher",
    "get_experiment_operation_lock",
    "get_experiment_admission",
    "get_health_composition",
    "get_server_status_composition",
    "get_project_service",
    "get_graph_service",
    "get_project_display_cache",
    "get_setup",
    "get_store",
    "get_watcher_delivery",
    "project_write_admission",
    "require_registered_project",
    "require_project_membership",
    "require_project_write_admission",
]
