from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from functools import partial
from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from rcp.agents import AgentLauncher
from rcp.api.dependencies import (
    get_background_tasks,
    get_catalog,
    get_experiment_operation_lock,
    get_identity_access,
    get_launcher,
    get_project_display_cache,
    get_project_service,
    get_project_writer,
    get_setup,
    get_store,
    require_project_membership,
)
from rcp.api.episode_branches import graph_branch_summary
from rcp.api.episodes import (
    EpisodeResponse,
    child_experiment_on_owned_branch,
    episode_on_branch,
    serialize_episode,
    space_auto_research_episode_projection,
)
from rcp.api.experiment_controls import ExperimentControlResponse, _experiment_control_response
from rcp.api.identity import IdentityAccess
from rcp.api.project_groups import (
    ProjectGroupAssignmentRequest,
    project_group_http_error,
)
from rcp.api.team_shell_protocol import (
    acknowledge_team_shell_protocol,
    team_shell_protocol_mismatch,
)
from rcp.background import BackgroundAgentTasks
from rcp.compute_jobs.reconcile import reconcile_compute_jobs
from rcp.control import ExperimentNode, experiment_node
from rcp.core.models import CLOSED_EXPERIMENT_STATUSES, AuthorizedHuman, GraphState
from rcp.core.transition_models import GraphHeadRef, GraphTargetRef
from rcp.digest import digest_counts
from rcp.episode_health import episode_report_stalled
from rcp.history import ProjectIdentityConflict
from rcp.history.branches import BranchHistoryManager
from rcp.history.store import GRAPH_HISTORY_DIRECTORY, graph_history_cache
from rcp.keyed_locks import KeyedLocks
from rcp.limits import REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS, SPACE_RUNS_COMPLETED_TTL
from rcp.loop_status import (
    EpisodeLoopMetadata,
    EpisodeStarter,
    LoopCheckout,
    episode_loop_metadata_from_snapshot,
)
from rcp.machine_cards import BACKEND_MACHINE_ID, LoginKey
from rcp.projects import ProjectCatalog, ProjectDisplayCache
from rcp.providers import PROVIDER_IDS
from rcp.run_presentation import RunPresentation, RunTone, episode_run_state, run_display
from rcp.runs.project_deletion import (
    ProjectDeletionStopsChanged,
    deletion_preview,
    stop_project_work,
)
from rcp.runs.space_chat import space_skill_selection
from rcp.service import ProjectService
from rcp.setup import ProjectSetupManager, ProjectSetupRequest
from rcp.skill_registry import SkillKind, official_registry
from rcp.sources import (
    REMOTE_SOURCE_CACHE_LIMITS,
    SESSION_SLICE_CACHE_LIMITS,
    RebuildableCache,
    discover_project_cache_roots,
    legacy_shared_cache_roots,
)
from rcp.storage import (
    AppStore,
    AutoResearchSpaceRunProjectionSnapshot,
    EpisodeArchiveState,
    EpisodeRecord,
    ExperimentControlProjectionSnapshot,
    ExperimentEpisodeProjectionSnapshot,
    ExperimentLoopRuntime,
    NodeStatusGraphCondition,
    ProjectActiveTaskConflict,
)
from rcp.storage.episodes import _LIVE_EPISODE_STATUSES
from rcp.storage.models import MACHINE_LOGIN_ID
from rcp.storage.project_groups import ProjectGroupError
from rcp.transport import StateUnavailable

logger = logging.getLogger(__name__)

# Loops a person still has to see: live ones, and exhausted or paused ones waiting on them.
_UNAVAILABLE_ROW_STATUSES = (*_LIVE_EPISODE_STATUSES, "needs_action")

router = APIRouter()
membership_router = APIRouter(dependencies=[Depends(require_project_membership)])

CatalogDependency = Annotated[ProjectCatalog, Depends(get_catalog)]
DisplayCacheDependency = Annotated[ProjectDisplayCache, Depends(get_project_display_cache)]
IdentityDependency = Annotated[IdentityAccess, Depends(get_identity_access)]
LauncherDependency = Annotated[AgentLauncher, Depends(get_launcher)]
SetupDependency = Annotated[ProjectSetupManager, Depends(get_setup)]
StoreDependency = Annotated[AppStore, Depends(get_store)]
BackgroundTasksDependency = Annotated[BackgroundAgentTasks, Depends(get_background_tasks)]
ExperimentOperationLockDependency = Annotated[
    KeyedLocks,
    Depends(get_experiment_operation_lock),
]


def _require_personal_project_entry(store: StoreDependency) -> None:
    if store.space_kind == "team":
        raise HTTPException(
            status_code=409,
            detail=(
                "Existing-checkout setup belongs to a personal space. "
                "Create a team-project provisioning request instead."
            ),
        )


PersonalProjectEntryDependency = Annotated[None, Depends(_require_personal_project_entry)]


class ProjectRegisterRequest(BaseModel):
    locator: str


class ExperimentLoopIndexEntryResponse(BaseModel):
    project_id: str
    project_name: str
    project_reachable: bool | None
    graph_target: GraphTargetRef
    graph_head: GraphHeadRef | None
    parent_episode_id: str | None
    parent_watching: bool
    node: ExperimentNode
    control: ExperimentControlResponse
    episode: EpisodeResponse


class UnavailableExperimentLoopResponse(BaseModel):
    project_id: str
    project_name: str
    graph_target: GraphTargetRef
    control_node_id: str
    episode_id: str
    detail: str


class ExperimentLoopIndexResponse(BaseModel):
    entries: list[ExperimentLoopIndexEntryResponse]
    unavailable: list[UnavailableExperimentLoopResponse]


SpaceRunMode = Literal["experiment_loop", "auto_research"]
SpaceRunSection = Literal["actionable", "running", "completed"]


class SpaceRunIndexEntryResponse(BaseModel):
    """One backend-decided run summary for the space project index."""

    episode_id: str
    project_id: str
    project_name: str
    project_reachable: bool | None
    mode: SpaceRunMode
    title: str
    graph_target: GraphTargetRef
    #: The target's one display name; rows span projects, so the client cannot resolve it.
    graph_branch_name: str = "main"
    parent_episode_id: str | None
    experiment_id: str | None
    started_at: str
    last_activity_at: str
    health_label: str
    health_tone: RunTone
    run_section: SpaceRunSection
    archived: bool = False
    can_archive: bool = False
    authorized_by: AuthorizedHuman | None = None
    started_by: EpisodeStarter = Field(default_factory=lambda: EpisodeStarter(kind="unknown"))
    auto_research_parent_episode_id: str | None = None
    checkout: LoopCheckout = Field(default_factory=lambda: LoopCheckout(kind="shared"))


@router.get("/api/projects")
def projects(
    request: Request,
    response: Response,
    *,
    catalog: CatalogDependency,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> list[dict[str, object]]:
    selected_protocol = acknowledge_team_shell_protocol(request, response)
    user_id = identity_access.acting_user(request).user_id
    visible = store.member_project_ids(user_id)
    counts = digest_counts(store, visible, user_id)
    return [
        {**card, "digest_count": counts.get(card["id"], 0)}
        for card in catalog.cards(team_shell_protocol=selected_protocol)
        if card["id"] in visible
    ]


@router.get("/api/episodes", response_model=ExperimentLoopIndexResponse)
def experiment_episodes(
    request: Request,
    mode: Literal["experiment_loop"] = Query(...),
    *,
    catalog: CatalogDependency,
    project_display_cache: DisplayCacheDependency,
    identity_access: IdentityDependency,
    store: StoreDependency,
    experiment_operation_lock: ExperimentOperationLockDependency,
) -> ExperimentLoopIndexResponse:
    # An unfiltered answer would publish research and not just project names.
    # Start from durable loop parents rather than graph nodes: a branch may
    # create an Experiment that does not exist on main at all.
    visible = store.member_project_ids(identity_access.acting_user(request).user_id)
    return _experiment_episode_entries(
        catalog=catalog,
        project_display_cache=project_display_cache,
        store=store,
        experiment_operation_lock=experiment_operation_lock,
        visible=visible,
    )


@membership_router.get(
    "/api/projects/{project_id}/experiment-episodes",
    response_model=ExperimentLoopIndexResponse,
)
def project_experiment_episodes(
    project_id: str,
    mode: Literal["experiment_loop"] = Query(...),
    *,
    catalog: CatalogDependency,
    project_display_cache: DisplayCacheDependency,
    store: StoreDependency,
    experiment_operation_lock: ExperimentOperationLockDependency,
) -> ExperimentLoopIndexResponse:
    return _experiment_episode_entries(
        catalog=catalog,
        project_display_cache=project_display_cache,
        store=store,
        experiment_operation_lock=experiment_operation_lock,
        visible={catalog.resolve_project_id(project_id)},
    )


def _experiment_episode_entries(
    *,
    catalog: ProjectCatalog,
    project_display_cache: ProjectDisplayCache,
    store: AppStore,
    experiment_operation_lock: KeyedLocks,
    visible: set[str],
    archive_states_by_project: dict[str, dict[str, EpisodeArchiveState]] | None = None,
) -> ExperimentLoopIndexResponse:
    """Build the exact Experiment index once for both index projections."""

    entries: list[ExperimentLoopIndexEntryResponse] = []
    unavailable: list[UnavailableExperimentLoopResponse] = []
    branch_summary = partial(
        graph_branch_summary,
        store=store,
        catalog=catalog,
        refresh_max_age_seconds=REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS,
    )
    for record in store.projects():
        if record.project_id not in visible:
            continue
        read_models = store.project_experiment_control_projection_snapshots(record.project_id)
        if not read_models:
            continue
        settle_ids = [
            experiment_id
            for experiment_id, read_model in read_models.items()
            if read_model.runtime.stop_requested
            and not read_model.runtime.stop_settled
            and not read_model.runtime.task_active
        ]
        if settle_ids:
            # This GET is the only index path that performs lifecycle repair.
            # Re-read under the same canonical project lock as Run/Stop so a
            # concurrent admission cannot race the quiescence decision.
            with experiment_operation_lock(record.project_id):
                read_models = store.project_experiment_control_projection_snapshots(
                    record.project_id
                )
                for (experiment_id, _target_key), read_model in read_models.items():
                    runtime = read_model.runtime
                    episode_snapshot = read_model.episode
                    if (
                        runtime.stop_requested
                        and not runtime.stop_settled
                        and not runtime.task_active
                        and episode_snapshot is not None
                    ):
                        episode = episode_snapshot.episode
                        store.settle_experiment_loop_stop(
                            record.project_id,
                            experiment_id,
                            episode_id=episode.episode_id,
                            graph_target=episode.graph_target,
                        )
                read_models = store.project_experiment_control_projection_snapshots(
                    record.project_id
                )

        archive_states = store.episode_archive_states(record.project_id)
        if archive_states_by_project is not None:
            archive_states_by_project[record.project_id] = archive_states
        current: list[
            tuple[
                ExperimentEpisodeProjectionSnapshot,
                ExperimentLoopRuntime,
                ExperimentControlProjectionSnapshot,
            ]
        ] = []
        for (control_node_id, _target_key), read_model in read_models.items():
            episode_snapshot = read_model.episode
            if episode_snapshot is None:
                continue
            runtime = read_model.runtime
            episode = episode_snapshot.episode
            if (
                episode.project_id != record.project_id
                or episode.mode != "experiment_loop"
                or episode.control_node_id != control_node_id
            ):
                raise ValueError("Experiment runtime does not identify its exact durable episode.")
            current.append((episode_snapshot, runtime, read_model))
        current.sort(
            key=lambda item: (item[0].episode.created_at, item[0].episode.episode_id),
            reverse=True,
        )

        cache_status, cached = catalog.cached_snapshot_status(record.project_id)
        # An unusable cache makes this project's main loops unreadable, not the index.
        main_cache_unusable = cache_status == "invalid" or (
            cache_status == "missing" and record.revision is not None
        )
        grouped: dict[
            str,
            list[
                tuple[
                    ExperimentEpisodeProjectionSnapshot,
                    ExperimentLoopRuntime,
                    ExperimentControlProjectionSnapshot,
                ]
            ],
        ] = {}
        for episode_snapshot, runtime, read_model in current:
            grouped.setdefault(episode_snapshot.episode.graph_target.key, []).append(
                (episode_snapshot, runtime, read_model)
            )

        main_read_models = {
            episode_snapshot.episode.control_node_id: read_model
            for episode_snapshot, _runtime, read_model in grouped.get("main", [])
            if episode_snapshot.episode.control_node_id is not None
        }
        completed_cached = (
            project_display_cache.complete_cached_transition_control(
                record.project_id,
                cached,
                main_read_models,
            )
            if cached is not None
            else None
        )
        reachable = _cached_project_reachable(completed_cached)
        if record.reachable is False:
            reachable = False

        main_service: ProjectService | None = None
        for group in grouped.values():
            target = group[0][0].episode.graph_target
            graph_head = None
            try:
                if target.kind == "main":
                    # ProjectDisplayCache is deliberately a main-only display snapshot.
                    # Preserve its graph/runtime publication fence for ordinary loops;
                    # branch state is always read through its exact history service.
                    if main_cache_unusable:
                        raise StateUnavailable(
                            f"Cached project snapshot is unavailable for {record.project_id}."
                        )
                    state = _cached_graph_state(completed_cached)
                    if state is None:
                        continue
                else:
                    if main_service is None:
                        main_service = get_project_service(catalog, record.project_id)
                    target_service = (
                        main_service
                        if target.kind == "main"
                        else main_service.for_graph_target(
                            target,
                            initialize=False,
                            refresh_max_age_seconds=REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS,
                        )
                    )
                    materialization = target_service.history.current_materialization(
                        refresh_max_age_seconds=REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS
                    )
                    state = materialization.state
                    graph_head = target_service.history.head_ref(materialization)
                    if graph_head.target != target:
                        raise ValueError(
                            "Experiment graph projection returned a different target head."
                        )
            except (KeyError, OSError, StateUnavailable, ValueError, HTTPException) as exc:
                live_episodes = [
                    item[0].episode
                    for item in group
                    if item[0].episode.status in _UNAVAILABLE_ROW_STATUSES
                ]
                for episode in live_episodes:
                    assert episode.control_node_id is not None
                    unavailable.append(
                        UnavailableExperimentLoopResponse(
                            project_id=record.project_id,
                            project_name=record.name,
                            graph_target=target,
                            control_node_id=episode.control_node_id,
                            episode_id=episode.episode_id,
                            detail=str(exc),
                        )
                    )
                logger.warning(
                    "Unavailable %s Experiment target %s in project %s: %s",
                    "live" if live_episodes else "historical",
                    target.key,
                    record.project_id,
                    exc,
                )
                continue

            for episode_snapshot, runtime, read_model in group:
                episode = episode_snapshot.episode
                archive_state = archive_states.get(
                    episode.episode_id,
                    EpisodeArchiveState(archived=False, can_archive=False),
                )
                node_id = episode.control_node_id
                assert node_id is not None
                node = experiment_node(state, node_id)
                if node is None:
                    continue
                route = store.auto_research_child_experiment(episode.episode_id)
                parent_episode_id = route.auto_research_episode_id if route is not None else None
                parent_watching = parent_episode_id is not None and any(
                    watcher.open
                    and check.removed_at is None
                    and check.completed_at is None
                    and check.graph_target == target
                    and isinstance(check.condition, NodeStatusGraphCondition)
                    and check.condition.node_id == node.id
                    and set(check.condition.status_in).issubset(CLOSED_EXPERIMENT_STATUSES)
                    for watcher in store.episode_watchers(parent_episode_id)
                    for check in watcher.checks
                )
                if target.kind == "main":
                    controls = (
                        completed_cached.get("experiment_control") if completed_cached else None
                    )
                    if not isinstance(controls, dict) or node.id not in controls:
                        raise ValueError("Completed project snapshot lost Experiment control.")
                    control = ExperimentControlResponse.model_validate(controls[node.id])
                    serialized_episode = control.episode
                    if (
                        serialized_episode is None
                        or serialized_episode.episode_id != episode.episode_id
                    ):
                        raise ValueError(
                            "Completed project control lost its exact Experiment episode."
                        )
                    serialized_episode = serialized_episode.model_copy(
                        update=archive_state.model_dump()
                    )
                    control = control.model_copy(update={"episode": serialized_episode})
                else:
                    try:
                        assert target.branch_id is not None
                        bound = (
                            child_experiment_on_owned_branch(store, episode)
                            if route is not None
                            else episode_on_branch(
                                store,
                                episode.isolation_owner_episode_id or episode.episode_id,
                                target.branch_id,
                            )
                        )
                        if not bound:
                            raise ValueError("Branch-target Experiment lost its graph binding.")
                        serialized_episode = serialize_episode(
                            store,
                            record.project_id,
                            episode,
                            branch_summary=branch_summary,
                            projection_snapshot=episode_snapshot,
                            archive_state=archive_state,
                        )
                        control = _experiment_control_response(
                            state,
                            node.id,
                            runtime,
                            serialized_episode,
                            latest_report_episode_id=read_model.latest_report_episode_id,
                        )
                    except (KeyError, OSError, StateUnavailable, ValueError, HTTPException) as exc:
                        if episode.status in _UNAVAILABLE_ROW_STATUSES:
                            unavailable.append(
                                UnavailableExperimentLoopResponse(
                                    project_id=record.project_id,
                                    project_name=record.name,
                                    graph_target=target,
                                    control_node_id=node_id,
                                    episode_id=episode.episode_id,
                                    detail=str(exc),
                                )
                            )
                        logger.warning(
                            "Unavailable %s Experiment episode %s on %s: %s",
                            "live" if episode.status in _UNAVAILABLE_ROW_STATUSES else "historical",
                            episode.episode_id,
                            target.key,
                            exc,
                        )
                        continue
                entries.append(
                    ExperimentLoopIndexEntryResponse(
                        project_id=record.project_id,
                        project_name=record.name,
                        project_reachable=reachable,
                        graph_target=target,
                        graph_head=graph_head,
                        parent_episode_id=parent_episode_id,
                        parent_watching=parent_watching,
                        node=node,
                        control=control,
                        episode=serialized_episode,
                    )
                )
    return ExperimentLoopIndexResponse(entries=entries, unavailable=unavailable)


@router.get("/api/space/runs", response_model=list[SpaceRunIndexEntryResponse])
def space_runs(
    request: Request,
    *,
    catalog: CatalogDependency,
    project_display_cache: DisplayCacheDependency,
    identity_access: IdentityDependency,
    store: StoreDependency,
    experiment_operation_lock: ExperimentOperationLockDependency,
) -> list[SpaceRunIndexEntryResponse]:
    """Publish current, recent, and explicitly archived visible-space parents."""

    return space_run_entries(
        identity_access.acting_user(request).user_id,
        catalog=catalog,
        project_display_cache=project_display_cache,
        store=store,
        experiment_operation_lock=experiment_operation_lock,
    )


def space_run_entries(
    user_id: str,
    *,
    catalog: ProjectCatalog,
    project_display_cache: ProjectDisplayCache,
    store: AppStore,
    experiment_operation_lock: KeyedLocks,
) -> list[SpaceRunIndexEntryResponse]:
    """The member's Space Runs rows, newest first; the one owner of episode health text."""

    visible = store.member_project_ids(user_id)
    records = {
        record.project_id: record for record in store.projects() if record.project_id in visible
    }
    archive_states_by_project: dict[str, dict[str, EpisodeArchiveState]] = {}
    as_of = datetime.fromisoformat(store.now()).astimezone(UTC)
    completed_since = (as_of - SPACE_RUNS_COMPLETED_TTL).isoformat()
    experiment_index = _experiment_episode_entries(
        catalog=catalog,
        project_display_cache=project_display_cache,
        store=store,
        experiment_operation_lock=experiment_operation_lock,
        visible=visible,
        archive_states_by_project=archive_states_by_project,
    )
    entries = [_space_experiment_run(entry) for entry in experiment_index.entries]
    # One unreadable loop is one degraded row; the rest of the space stays listed.
    unavailable_episodes = [
        episode
        for item in experiment_index.unavailable
        if (episode := store.episode(item.episode_id)) is not None
    ]
    unavailable_metadata = (
        store.episode_loop_metadata_snapshots(unavailable_episodes) if unavailable_episodes else {}
    )
    for episode in unavailable_episodes:
        record = records[episode.project_id]
        route = store.auto_research_child_experiment(episode.episode_id)
        entries.append(
            _space_unavailable_run(
                episode,
                metadata=episode_loop_metadata_from_snapshot(
                    episode, unavailable_metadata[episode.episode_id]
                ),
                project_name=record.name,
                project_reachable=record.reachable,
                # The index read this project's archive states after its loops.
                archive_state=archive_states_by_project[episode.project_id][episode.episode_id],
                parent_episode_id=route.auto_research_episode_id if route else None,
            )
        )
    for project_id in records:
        if project_id not in archive_states_by_project:
            archive_states_by_project[project_id] = store.episode_archive_states(project_id)
    auto_research_snapshots = store.auto_research_space_run_projection_snapshots(
        set(records),
        completed_since=completed_since,
    )
    auto_research_metadata = (
        store.episode_loop_metadata_snapshots(
            [snapshot.episode for snapshot in auto_research_snapshots]
        )
        if auto_research_snapshots
        else {}
    )
    for snapshot in auto_research_snapshots:
        episode = snapshot.episode
        if episode.status == "wrapping_up" and (stored := store.episode(episode.episode_id)):
            snapshot = snapshot.model_copy(
                update={"report_stalled": episode_report_stalled(store, stored)}
            )
        record = records[episode.project_id]
        entry = _space_auto_research_run(
            snapshot,
            metadata=episode_loop_metadata_from_snapshot(
                episode, auto_research_metadata[episode.episode_id]
            ),
            project_name=record.name,
            project_reachable=record.reachable,
            archive_state=archive_states_by_project[episode.project_id].get(
                episode.episode_id,
                EpisodeArchiveState(archived=False, can_archive=False),
            ),
        )
        entries.append(entry)
    indexed_ids = {entry.episode_id for entry in entries}
    experiment_titles = {
        (entry.project_id, entry.graph_target.key, entry.node.id): entry.node.title
        for entry in experiment_index.entries
    }
    for record in records.values():
        if not any(
            state.archived for state in archive_states_by_project[record.project_id].values()
        ):
            continue
        # A chain's newest member stands for the run; an archived source is not its own row.
        archived = [
            episode
            for episode in store.archived_episodes(record.project_id)
            if episode.episode_id not in indexed_ids
            and store.episode_continuation(episode.episode_id) is None
        ]
        if not archived:
            continue
        # Historical rows need a title, not today's control for the same node.
        # Reuse exact-target index titles and the existing main display cache;
        # an old branch without an indexed node stays an explicit history row.
        _cache_status, cached = catalog.cached_snapshot_status(record.project_id)
        main_state = _cached_graph_state(cached)
        metadata_snapshots = store.episode_loop_metadata_snapshots(archived)
        for episode in archived:
            title = experiment_titles.get(
                (record.project_id, episode.graph_target.key, episode.control_node_id)
            )
            if title is None and episode.graph_target.kind == "main" and main_state is not None:
                node = experiment_node(main_state, episode.control_node_id)
                if node is not None:
                    title = node.title
            metadata_snapshot = metadata_snapshots[episode.episode_id]
            route = metadata_snapshot.route if episode.mode == "experiment_loop" else None
            if route is not None and (
                route.project_id != record.project_id
                or route.control_node_id != episode.control_node_id
                or (
                    episode.graph_target.kind == "branch"
                    and metadata_snapshot.parent_graph_target != episode.graph_target
                    and episode.graph_target.branch_id
                    not in {
                        branch.branch_id
                        for branch in store.branches_owned_by(
                            record.project_id, route.auto_research_episode_id
                        )
                    }
                )
            ):
                raise ValueError("Archived Experiment route does not identify its durable episode.")
            entries.append(
                _space_archived_run(
                    episode,
                    metadata=episode_loop_metadata_from_snapshot(episode, metadata_snapshot),
                    project_name=record.name,
                    project_reachable=record.reachable,
                    title=title,
                    parent_episode_id=(route.auto_research_episode_id if route else None),
                )
            )
    branch_names = {
        project_id: store.branch_names(project_id)
        for project_id in {
            entry.project_id for entry in entries if entry.graph_target.kind == "branch"
        }
    }
    entries = [
        entry
        if entry.graph_target.kind == "main"
        else entry.model_copy(
            update={
                "graph_branch_name": branch_names[entry.project_id].get(
                    entry.graph_target.branch_id or "", (entry.graph_target.branch_id or "")[:8]
                )
            }
        )
        for entry in entries
    ]
    # An Auto-research child is listed on its orchestrator's run, never alone.
    return sorted(
        (
            entry
            for entry in entries
            if entry.auto_research_parent_episode_id is None
            and _space_run_is_visible(entry, as_of=as_of)
        ),
        key=lambda entry: (entry.started_at, entry.episode_id),
        reverse=True,
    )


def _space_experiment_run(
    entry: ExperimentLoopIndexEntryResponse,
) -> SpaceRunIndexEntryResponse:
    control = entry.control
    assert control.presentation is not None
    return SpaceRunIndexEntryResponse(
        episode_id=entry.episode.episode_id,
        project_id=entry.project_id,
        project_name=entry.project_name,
        project_reachable=entry.project_reachable,
        mode="experiment_loop",
        title=entry.node.title,
        graph_target=entry.graph_target,
        parent_episode_id=entry.parent_episode_id,
        experiment_id=entry.node.id,
        started_at=entry.episode.created_at,
        last_activity_at=(
            entry.episode.ended_at or entry.episode.updated_at
            if control.run_section == "completed"
            else entry.control.operational.current_last_activity_at or entry.episode.updated_at
        ),
        health_label=control.presentation.label,
        health_tone=control.presentation.tone,
        run_section=control.run_section,
        archived=entry.episode.archived,
        can_archive=entry.episode.can_archive,
        authorized_by=entry.episode.authorized_by,
        started_by=entry.episode.started_by,
        auto_research_parent_episode_id=entry.episode.auto_research_parent_episode_id,
        checkout=entry.episode.checkout,
    )


def _space_auto_research_run(
    snapshot: AutoResearchSpaceRunProjectionSnapshot,
    *,
    metadata: EpisodeLoopMetadata,
    project_name: str,
    project_reachable: bool | None,
    archive_state: EpisodeArchiveState,
) -> SpaceRunIndexEntryResponse:
    episode = snapshot.episode
    health, run_section, last_activity_at = space_auto_research_episode_projection(snapshot)
    health_label, health_tone = run_display(episode_run_state(health, episode.ending))
    return SpaceRunIndexEntryResponse(
        episode_id=episode.episode_id,
        project_id=episode.project_id,
        project_name=project_name,
        project_reachable=project_reachable,
        mode="auto_research",
        title="Auto-research",
        graph_target=episode.graph_target,
        parent_episode_id=None,
        experiment_id=None,
        started_at=episode.created_at,
        last_activity_at=last_activity_at,
        health_label=health_label,
        health_tone=health_tone,
        run_section=run_section,
        archived=archive_state.archived,
        can_archive=archive_state.can_archive,
        authorized_by=episode.authorized_by,
        started_by=metadata.started_by,
        auto_research_parent_episode_id=metadata.auto_research_parent_episode_id,
        checkout=metadata.checkout,
    )


def _space_archived_run(
    episode: EpisodeRecord,
    *,
    metadata: EpisodeLoopMetadata,
    project_name: str,
    project_reachable: bool | None,
    title: str | None,
    parent_episode_id: str | None,
) -> SpaceRunIndexEntryResponse:
    return SpaceRunIndexEntryResponse(
        episode_id=episode.episode_id,
        project_id=episode.project_id,
        project_name=project_name,
        project_reachable=project_reachable,
        mode=episode.mode,
        title="Auto-research" if episode.mode == "auto_research" else title or "Experiment history",
        graph_target=episode.graph_target,
        parent_episode_id=parent_episode_id,
        experiment_id=episode.control_node_id,
        started_at=episode.created_at,
        last_activity_at=episode.ended_at or episode.updated_at,
        health_label="Archived",
        health_tone="completed",
        run_section="completed",
        archived=True,
        can_archive=True,
        authorized_by=episode.authorized_by,
        started_by=metadata.started_by,
        auto_research_parent_episode_id=metadata.auto_research_parent_episode_id,
        checkout=metadata.checkout,
    )


def _space_unavailable_run(
    episode: EpisodeRecord,
    *,
    metadata: EpisodeLoopMetadata,
    project_name: str,
    project_reachable: bool | None,
    archive_state: EpisodeArchiveState,
    parent_episode_id: str | None,
) -> SpaceRunIndexEntryResponse:
    """A live loop whose graph could not be read; the Experiment index logs why."""

    assert episode.control_node_id is not None
    return SpaceRunIndexEntryResponse(
        episode_id=episode.episode_id,
        project_id=episode.project_id,
        project_name=project_name,
        project_reachable=project_reachable,
        mode="experiment_loop",
        title=episode.control_node_id,
        graph_target=episode.graph_target,
        parent_episode_id=parent_episode_id,
        experiment_id=episode.control_node_id,
        started_at=episode.created_at,
        last_activity_at=episode.updated_at,
        health_label="Unavailable",
        health_tone="degraded",
        run_section="running",
        archived=archive_state.archived,
        can_archive=archive_state.can_archive,
        authorized_by=episode.authorized_by,
        started_by=metadata.started_by,
        auto_research_parent_episode_id=metadata.auto_research_parent_episode_id,
        checkout=metadata.checkout,
    )


def _space_run_is_visible(entry: SpaceRunIndexEntryResponse, *, as_of: datetime) -> bool:
    if entry.archived or entry.run_section != "completed":
        return True
    completed_at = datetime.fromisoformat(entry.last_activity_at).astimezone(UTC)
    return completed_at >= as_of - SPACE_RUNS_COMPLETED_TTL


@router.get("/api/space/users")
def space_users(
    request: Request,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> list[dict[str, object]]:
    """Who is enrolled in this space, so Invite can offer them by name.

    Names are not unique, so the control resolves to the durable id.
    """

    identity_access.acting_user(request)
    return [
        {"user_id": user.user_id, "display_name": user.display_name}
        for user in store.space_users()
        if user.removal_started_at is None and user.removed_at is None
    ]


# S122. Deliberately *outside* the membership router: you are not a member
# of the project you are being invited to, and Inbox lives inside the
# project shell, which is unreachable before membership.
@router.get("/api/project-invitations")
def project_invitations_for_me(
    request: Request,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> list[dict[str, object]]:
    user = identity_access.acting_user(request)
    names = {item.user_id: item.display_name for item in store.space_users()}
    entries = []
    for invitation in store.pending_project_invitations(user.user_id):
        record = store.project(invitation.project_id)
        if record is None:
            continue
        entries.append(
            {
                "invitation_id": invitation.invitation_id,
                "project_id": invitation.project_id,
                "project_name": record.name,
                "space_name": store.space_name,
                "invited_by": invitation.invited_by,
                "invited_by_name": names.get(invitation.invited_by),
                "created_at": invitation.created_at,
            }
        )
    return entries


@router.post("/api/project-invitations/{invitation_id}/{response}")
def answer_project_invitation(
    invitation_id: str,
    response: Literal["accept", "decline"],
    request: Request,
    *,
    identity_access: IdentityDependency,
    store: StoreDependency,
) -> dict[str, object]:
    user = identity_access.acting_user(request)
    try:
        answered = store.answer_project_invitation(
            invitation_id,
            invited_user_id=user.user_id,
            response="accepted" if response == "accept" else "declined",
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Invitation not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return answered.model_dump(mode="json")


@router.get("/api/providers")
def providers(
    refresh: bool = False,
    *,
    launcher: LauncherDependency,
) -> list[dict[str, object]]:
    """The registry probed on this machine, for surfaces with no project yet.

    Project setup picks agent defaults before any manifest exists, so it has
    no per-machine readiness to read. Remote hosts are reported by preflight.
    """

    return [
        launcher.readiness(
            LoginKey(provider, BACKEND_MACHINE_ID, MACHINE_LOGIN_ID), refresh=refresh
        ).model_dump(mode="json")
        for provider in PROVIDER_IDS
    ]


@router.post("/api/projects")
def register_project(
    body: ProjectRegisterRequest,
    request: Request,
    *,
    catalog: CatalogDependency,
    identity_access: IdentityDependency,
    _personal_entry: PersonalProjectEntryDependency,
) -> dict[str, object]:
    # Deliberately not require_patch_capable_identity: creating a project
    # does not demand a display name, and S01/S112/S116 rely on that.
    try:
        record = catalog.register(
            body.locator,
            seat_member=identity_access.acting_user(request).user_id,
        )
    except ProjectIdentityConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (FileNotFoundError, OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return catalog.card(record.project_id)


@membership_router.put("/api/projects/{project_id}/group", status_code=204)
def set_project_group(
    project_id: str,
    body: ProjectGroupAssignmentRequest,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> Response:
    try:
        store.set_project_group(
            catalog.resolve_project_id(project_id),
            body.group_id,
            user_id=identity_access.acting_user(request).user_id,
        )
    except ProjectGroupError as exc:
        raise project_group_http_error(exc) from exc
    return Response(status_code=204)


@membership_router.get("/api/projects/{project_id}/deletion-preview")
def project_deletion_preview(
    project_id: str,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> dict[str, object]:
    try:
        canonical = catalog.resolve_project_id(project_id)
        _settle_project_compute_jobs(catalog, store, canonical)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc
    except (OSError, RuntimeError, StateUnavailable) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return deletion_preview(store, canonical).model_dump(mode="json")


def _settle_project_compute_jobs(catalog: ProjectCatalog, store: AppStore, project_id: str) -> None:
    """Helper rows settle only when observed; refresh them so finished work is
    neither listed nor stopped, and Delete's stop list matches its preview."""

    if any(job.project_id == project_id for job in store.running_compute_jobs()):
        reconcile_compute_jobs(store, project_id=project_id, data_dir=catalog.data_dir)


@membership_router.delete("/api/projects/{project_id}")
def delete_project(
    project_id: str,
    request: Request,
    response: Response,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    background_tasks: BackgroundTasksDependency,
    experiment_operation_lock: ExperimentOperationLockDependency,
    stop_token: str | None = None,
) -> dict[str, object]:
    selected_protocol = acknowledge_team_shell_protocol(request, response)
    if store.space_kind == "team" and (selected_protocol is None or selected_protocol < 2):
        raise team_shell_protocol_mismatch(
            message="Team project deletion requires team-shell protocol 2 or newer.",
            action="Update and rebuild RCP desktop from current origin/main.",
        )
    try:
        canonical = catalog.resolve_project_id(project_id)
        _settle_project_compute_jobs(catalog, store, canonical)
        with experiment_operation_lock(canonical):
            return catalog.delete(
                canonical,
                stop_work=lambda pid: stop_project_work(store, background_tasks, pid, stop_token),
            ).model_dump(mode="json")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Project not found") from exc
    except (ProjectActiveTaskConflict, ProjectDeletionStopsChanged) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except (OSError, RuntimeError, StateUnavailable) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/api/project-setup/preflight")
def preflight_project(
    body: ProjectSetupRequest,
    *,
    setup: SetupDependency,
    _personal_entry: PersonalProjectEntryDependency,
) -> dict[str, object]:
    try:
        return setup.preflight(body).model_dump(mode="json")
    except (FileNotFoundError, OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/api/project-setup/create")
def create_project(
    body: ProjectSetupRequest,
    request: Request,
    *,
    identity_access: IdentityDependency,
    setup: SetupDependency,
    _personal_entry: PersonalProjectEntryDependency,
) -> dict[str, object]:
    try:
        return setup.create(
            body,
            seat_member=identity_access.acting_user(request).user_id,
        )
    except (FileNotFoundError, OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@membership_router.delete("/api/projects/{project_id}/caches/all")
def clear_all_rebuildable_caches(
    project_id: str,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    project_display_cache: DisplayCacheDependency,
) -> dict[str, object]:
    if store.space_kind != "personal":
        raise HTTPException(
            status_code=409,
            detail="Clearing every project's cache is available only in a personal space.",
        )
    if store.has_any_active_agent_task():
        raise HTTPException(
            status_code=409,
            detail="All project caches cannot be cleared while any agent task is active.",
        )
    current_service = get_project_writer(catalog, project_id)

    project_roots = discover_project_cache_roots(catalog.data_dir)
    for source_root, slice_root in project_roots:
        RebuildableCache(
            source_root,
            REMOTE_SOURCE_CACHE_LIMITS,
            layout="files",
        ).clear()
        RebuildableCache(
            slice_root,
            SESSION_SLICE_CACHE_LIMITS,
            layout="directories",
        ).clear()
        graph_history_cache(source_root.parent / GRAPH_HISTORY_DIRECTORY).clear()
    for record in store.projects():
        service = catalog.loaded_service(record.project_id)
        if service is not None:
            service.invalidate_source_index()

    legacy_source_root, legacy_slice_root = legacy_shared_cache_roots(catalog.data_dir)
    RebuildableCache(
        legacy_source_root,
        REMOTE_SOURCE_CACHE_LIMITS,
        layout="files",
    ).clear()
    RebuildableCache(
        legacy_slice_root,
        SESSION_SLICE_CACHE_LIMITS,
        layout="directories",
    ).clear()
    not_rebuilt: list[str] = []
    for record in store.projects():
        try:
            rebuilt = project_display_cache.rebuild_cached_snapshot(record.project_id)
        except KeyError:
            continue
        if not rebuilt:
            not_rebuilt.append(record.name)
    metrics = current_service.indexer.cache_metrics().model_dump(mode="json")
    metrics["project_pages_not_rebuilt"] = not_rebuilt
    return metrics


@router.get("/api/skills")
def read_space_skills() -> dict[str, object]:
    """The official catalog and the selection a Space offers, which has no project Settings."""

    selection = space_skill_selection()
    return {
        "skill_catalog": official_registry().catalog(),
        "skill_defaults": {
            "workflow_ids": selection.workflow_ids,
            "skill_ids": selection.skill_ids,
        },
    }


@router.get("/api/skills/{kind}/{package_id}")
def read_skill_package(kind: str, package_id: str) -> dict[str, object]:
    """The official package's own text, for the read-only Settings inspector."""

    if kind not in {"skill", "workflow"}:
        raise HTTPException(status_code=404, detail="Package not found")
    registry = official_registry()
    try:
        package = registry.package(cast(SkillKind, kind), package_id)
        body = registry.package_body(cast(SkillKind, kind), package_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {**package.catalog_entry(), "body": body}


def episode_title(catalog: ProjectCatalog, episode: EpisodeRecord) -> str:
    """An episode's Space Runs title, read from the cached main display without a project open.
    A node only a branch holds falls back to its id."""
    if episode.mode == "auto_research":
        return "Auto-research"
    _status, cached = catalog.cached_snapshot_status(episode.project_id)
    main_state = _cached_graph_state(cached)
    node = experiment_node(main_state, episode.control_node_id) if main_state else None
    return node.title if node is not None else episode.control_node_id or "Experiment history"


def experiment_run_presentations(
    store: AppStore,
    catalog: ProjectCatalog,
    project_id: str,
    episodes: Sequence[EpisodeResponse],
) -> dict[str, RunPresentation]:
    """Listed Experiment runs as their Experiment owner shows them, by episode id.

    A node's current run takes the Experiment control's presentation. An older
    run of the node keeps its own and gains the node title. A run whose graph
    cannot be read is left out, so its caller shows the generic episode value.
    """

    grouped: dict[str, list[EpisodeResponse]] = defaultdict(list)
    for episode in episodes:
        if episode.control_node_id is not None:
            grouped[episode.graph_target.key].append(episode)
    shown: dict[str, RunPresentation] = {}
    for group in grouped.values():
        target = group[0].graph_target
        try:
            state = _display_graph_state(catalog, project_id, target)
        except (KeyError, OSError, StateUnavailable, ValueError, HTTPException) as exc:
            logger.warning(
                "Experiment runs on %s in project %s show without their node: %s",
                target.key,
                project_id,
                exc,
            )
            continue
        if state is None:
            continue
        read_models = store.experiment_control_projection_snapshots(
            project_id,
            {episode.control_node_id or "" for episode in group},
            graph_target=target,
        )
        for episode in group:
            node = experiment_node(state, episode.control_node_id)
            if node is None:
                continue
            read_model = read_models.get(node.id)
            control = (
                _experiment_control_response(
                    state,
                    node.id,
                    read_model.runtime,
                    episode,
                    latest_report_episode_id=read_model.latest_report_episode_id,
                )
                if read_model is not None and read_model.runtime.episode_id == episode.episode_id
                else None
            )
            shown[episode.episode_id] = (
                control.presentation
                if control is not None and control.presentation is not None
                else episode.presentation.model_copy(update={"title": node.title})
            )
    return shown


def _display_graph_state(
    catalog: ProjectCatalog, project_id: str, target: GraphTargetRef
) -> GraphState | None:
    """The target's graph for display: main from its cached snapshot, a branch from history."""

    if target.kind == "main":
        _status, cached = catalog.cached_snapshot_status(project_id)
        return _cached_graph_state(cached)
    service = get_project_service(catalog, project_id).for_graph_target(
        target,
        initialize=False,
        refresh_max_age_seconds=REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS,
    )
    history = cast(BranchHistoryManager, service.history)
    return history.current_materialization(
        refresh_max_age_seconds=REMOTE_STATE_DISPLAY_READ_MAX_AGE_SECONDS
    ).state


def _cached_graph_state(snapshot: dict[str, object] | None) -> GraphState | None:
    if snapshot is None:
        return None
    try:
        return GraphState.model_validate(snapshot["graph"])
    except (KeyError, TypeError, ValueError):
        return None


def _cached_project_reachable(snapshot: dict[str, object] | None) -> bool | None:
    if snapshot is None:
        return None
    canonical = snapshot.get("canonical_state")
    if not isinstance(canonical, dict):
        return None
    reachable = canonical.get("reachable")
    return reachable if isinstance(reachable, bool) else None


__all__ = [
    "ExperimentLoopIndexEntryResponse",
    "answer_project_invitation",
    "clear_all_rebuildable_caches",
    "create_project",
    "delete_project",
    "episode_title",
    "experiment_episodes",
    "experiment_run_presentations",
    "membership_router",
    "preflight_project",
    "project_invitations_for_me",
    "projects",
    "providers",
    "read_skill_package",
    "register_project",
    "router",
    "space_run_entries",
    "space_users",
]
