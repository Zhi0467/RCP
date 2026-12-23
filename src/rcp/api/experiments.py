from __future__ import annotations

import uuid
from collections.abc import Callable, Collection
from dataclasses import dataclass
from functools import partial
from typing import Annotated, TypeVar, cast

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import UUID4

from rcp.api.dependencies import (
    get_background_tasks,
    get_catalog,
    get_experiment_operation_lock,
    get_graph_service,
    get_identity_access,
    get_project_writer,
    get_store,
    require_project_membership,
    require_project_write_admission,
)
from rcp.api.episode_branches import ensure_episode_graph_target
from rcp.api.episodes import _episode_for_http, child_experiment_on_owned_branch
from rcp.api.graph_changes import require_graph_edit_admission
from rcp.api.identity import IdentityAccess
from rcp.background import BackgroundAgentTasks
from rcp.control import ExperimentControlState, blocker_override_offer, governing_links
from rcp.core.models import CLOSED_EXPERIMENT_STATUSES, AuthorizedHuman, Experiment
from rcp.core.transition_models import GraphTargetRef
from rcp.history.branches import canonical_branch_id
from rcp.keyed_locks import KeyedLocks
from rcp.limits import JSON_SAFE_INTEGER_MAX
from rcp.loop_status import LoopOverlap, other_branch_loops
from rcp.projects import ProjectCatalog
from rcp.runs.agent_threads import task_owner
from rcp.runs.auto_research_admission import require_auto_research_child_profile_pick
from rcp.runs.experiment_admission import (
    CONTINUATION_BLOCKED,
    ExperimentNotReady,
    PlanChanged,
    WorkExperimentResume,
    WorkExperimentStart,
    continuation_control,
    experiment_control,
    experiment_operational_state,
    start_experiment_continuation,
    start_fresh_experiment,
)
from rcp.runs.membership_fence import fence_episodes_for_departed_member
from rcp.runs.work_episode_controls import ExperimentContinuationCheck
from rcp.runs.work_experiment_commands import continuation_turns, ended_experiment_refusal
from rcp.service import ProjectService, RunRequest
from rcp.storage import (
    AgentTaskAdmissionConflict,
    AgentTaskRecord,
    AppStore,
    EpisodeNotRunning,
    EpisodeRecord,
)
from rcp.storage.branch_names import BranchNameInvalid, BranchNameTaken, normalize_branch_name
from rcp.storage.client_requests import ClientRequestConflict
from rcp.transport import StateUnavailable

router = APIRouter(dependencies=[Depends(require_project_membership)])

CatalogDependency = Annotated[ProjectCatalog, Depends(get_catalog)]
StoreDependency = Annotated[AppStore, Depends(get_store)]
IdentityAccessDependency = Annotated[IdentityAccess, Depends(get_identity_access)]
BackgroundTasksDependency = Annotated[BackgroundAgentTasks, Depends(get_background_tasks)]
ExperimentOperationLockDependency = Annotated[
    KeyedLocks,
    Depends(get_experiment_operation_lock),
]


class ExperimentStartResponse(AgentTaskRecord):
    """The admitted task plus informational overlap on other graph targets."""

    live_elsewhere: LoopOverlap


def _start_response(store: AppStore, task: AgentTaskRecord, node_id: str) -> dict[str, object]:
    return ExperimentStartResponse(
        **task.model_dump(),
        live_elsewhere=other_branch_loops(
            store,
            task.project_id,
            graph_target=task.graph_target,
            node_id=node_id,
        ),
    ).model_dump(mode="json")


@router.post(
    "/api/projects/{project_id}/experiments/{node_id:path}/run",
    status_code=202,
    response_model=ExperimentStartResponse,
    dependencies=[Depends(require_project_write_admission)],
)
def run_experiment(
    project_id: str,
    node_id: str,
    body: dict[str, object],
    request: Request,
    branch_id: str | None = None,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityAccessDependency,
    background_tasks: BackgroundTasksDependency,
    idempotency_key: Annotated[UUID4 | None, Header()] = None,
) -> dict[str, object]:
    if body.get("references"):
        raise HTTPException(status_code=422, detail="Experiment runs do not accept references.")
    authorized_by = identity_access.require_patch_capable_identity(request)
    if idempotency_key is not None:
        project_id = catalog.resolve_project_id(project_id)
    try:
        with store.client_request_admission(
            project_id,
            authorized_by.user_id,
            str(idempotency_key) if idempotency_key is not None else None,
            "experiments/run",
            result_kind="operation",
        ) as existing:
            if existing is not None:
                record = store.agent_task(existing.operation_id or "")
                assert record is not None
                return _start_response(store, record, str(record.request.get("node_id", node_id)))
            project_id = catalog.resolve_project_id(project_id)
            service = get_graph_service(catalog, project_id, branch_id, write=True)
            target = service.history.graph_target
            require_graph_edit_admission(store, project_id, target)
            try:
                state = service.history.state()
                node = state.nodes.get(node_id)
                if not isinstance(node, Experiment):
                    raise HTTPException(status_code=404, detail="Experiment not found")
                client_request = dict(body)
                client_request.pop("resolved_compute_context", None)
                client_request.pop("isolation_owner_episode_id", None)
                client_request.pop("started_from_operation_id", None)
                # Reauthorizing the next episode is an operational human act, not research
                # truth, so an explicit ceiling arrives with the Run instead of requiring a
                # staged node edit and a Sync. The node value remains the default.
                requested_ceiling = client_request.pop("invocation_ceiling", None)
                if requested_ceiling is not None and (
                    not isinstance(requested_ceiling, int)
                    or isinstance(requested_ceiling, bool)
                    or requested_ceiling < 1
                    or requested_ceiling > JSON_SAFE_INTEGER_MAX
                ):
                    raise ValueError("The authorized invocation limit must be a positive integer.")
                episode_ceiling = (
                    node.invocation_ceiling if requested_ceiling is None else requested_ceiling
                )
                supplied = RunRequest.model_validate(client_request)
                if supplied.branch_name is not None and (
                    not supplied.graph_isolation or target.kind != "main"
                ):
                    raise BranchNameInvalid("A branch name requires a new isolated graph branch.")
                supplied.branch_name = normalize_branch_name(supplied.branch_name)
                if not supplied.chat_id:
                    raise ValueError("Run requires a chat_id")
                uuid.UUID(supplied.chat_id)
                record = start_fresh_experiment(
                    background_tasks,
                    service,
                    project_id,
                    supplied,
                    node=node,
                    state=state,
                    invocation_ceiling=episode_ceiling,
                    authorized_by=authorized_by,
                    ensure_graph_target=partial(ensure_episode_graph_target, catalog=catalog),
                    episode_id=str(uuid.uuid4()),
                )
            except ExperimentNotReady as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except AgentTaskAdmissionConflict as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except BranchNameInvalid as exc:
                raise HTTPException(
                    status_code=422, detail={"code": "branch_name_invalid", "message": str(exc)}
                ) from exc
            except BranchNameTaken as exc:
                raise HTTPException(
                    status_code=409, detail={"code": "branch_name_taken", "message": str(exc)}
                ) from exc
            except ClientRequestConflict:
                raise
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            return _start_response(store, record, node_id)
    except ClientRequestConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def start_work_experiment(
    catalog: ProjectCatalog,
    tasks: BackgroundAgentTasks,
    operation_lock: KeyedLocks,
    start: WorkExperimentStart,
) -> AgentTaskRecord:
    """Start the Experiment a Work chat's plan card names, as the tapping member's Run would.

    The raising turn's graph target and run scope stand in for the Run button's
    page, under the same project admission fence. The member may shorten the
    episode but never exceed the node's limit. A repeated Start names the same
    episode and returns its first task.
    """

    store = tasks.store
    source = store.agent_task(start.source_operation_id)
    if source is None:
        raise ValueError("The Work turn that raised this plan card no longer exists.")
    project_id = source.project_id
    target = source.graph_target
    try:
        service = task_owner(store, source, catalog=catalog)
        if not isinstance(service, ProjectService):
            raise ValueError("Space threads must hand off Experiment starts")
    except HTTPException as exc:
        raise ValueError(str(exc.detail)) from exc
    authorizer = start.authorized_by
    # An uncached pick probes its provider CLI, so it is checked outside the lock.
    reasoning = require_auto_research_child_profile_pick(
        service,
        provider=start.provider,
        model=start.model,
        reasoning=start.reasoning,
        member_id=authorizer.user_id,
    )
    with operation_lock(project_id):
        existing = store.episode(start.episode_id)
        if existing is not None:
            root = store.agent_task(existing.root_operation_id or "")
            assert root is not None
            return root
        store.require_project_accepts_new_work(project_id)
        if not store.is_project_member(project_id, authorizer.user_id):
            raise ValueError("The member who pressed Start is no longer a project member.")
        try:
            require_graph_edit_admission(store, project_id, target)
        except HTTPException as exc:
            raise ValueError(str(exc.detail)) from exc
        state = service.history.state()
        node = state.nodes.get(start.node_id)
        if not isinstance(node, Experiment):
            raise ValueError(f"Node {start.node_id!r} is not an Experiment on this graph.")
        if node.updated_rev != start.node_rev or start.governing != governing_links(
            state, start.node_id
        ):
            raise PlanChanged(start.node_id)
        source_request = RunRequest.model_validate(source.request)
        supplied = RunRequest(
            chat_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"rcp:work-experiment:{start.episode_id}")),
            message=start.goal,
            provider=start.provider,
            model=start.model,
            reasoning=reasoning,
            fast=False,
            run_truth_scope=source_request.run_truth_scope,
            started_from_operation_id=start.source_operation_id,
        )
        record = start_fresh_experiment(
            tasks,
            service,
            project_id,
            supplied,
            node=node,
            state=state,
            invocation_ceiling=start.invocation_limit or node.invocation_ceiling,
            authorized_by=authorizer,
            ensure_graph_target=partial(ensure_episode_graph_target, catalog=catalog),
            episode_id=start.episode_id,
        )
    # Leaving deletes membership and then fences the member's episodes; checking
    # again after admission fences one that a concurrent leave's sweep missed.
    if not store.is_project_member(project_id, authorizer.user_id):
        fence_episodes_for_departed_member(store, tasks, project_id, authorizer.user_id)
    return record


def resume_work_experiment(
    catalog: ProjectCatalog,
    tasks: BackgroundAgentTasks,
    operation_lock: KeyedLocks,
    resume: WorkExperimentResume,
) -> EpisodeRecord:
    """Continue an ended Experiment for the Work turn's human.

    The same continuation as the human's Resume or Add N turns button, authorized
    by the member whose Work turn asked for it.
    """

    store = tasks.store
    source = _work_resume_source(store, resume.source_operation_id)
    with operation_lock(source.project_id):
        existing = store.episode_continuation(resume.episode_id)
        if existing is not None and existing.continuation_request_id == resume.request_id:
            return existing
        episode = _admit_work_resume(catalog, store, source, resume.episode_id, resume.turns)
        try:
            return continue_experiment_episode(
                source.project_id,
                episode,
                invocation_ceiling=continuation_turns(episode, resume.turns),
                note=resume.note,
                request_id=resume.request_id,
                authorized_by=_authorizer(source),
                catalog=catalog,
                store=store,
                background_tasks=tasks,
                override_blocker_ids=resume.override_blocker_ids,
            )
        except HTTPException as exc:
            detail: object = exc.detail
            if isinstance(detail, dict):
                detail = cast("dict[str, object]", detail).get("message")
            raise ValueError(str(detail)) from exc


def check_work_experiment_resume(
    catalog: ProjectCatalog,
    store: AppStore,
    operation_lock: KeyedLocks,
    source_operation_id: str,
    episode_id: str,
    *,
    turns: int | None,
    override_blockers: bool,
) -> ExperimentContinuationCheck:
    """Raise now what continuing ``episode_id`` once this Work turn succeeds would raise.

    The turn's own Patch has not landed yet, so a gate it changes is judged as it stands,
    except a closed status: only this Patch can reopen the node, so it is reported
    instead and settlement judges it. A graph or session refusal is the continue route's
    own HTTP refusal. The returned Blockers are those ``override_blockers`` covers,
    which settlement grants and may not exceed.
    """

    source = _work_resume_source(store, source_operation_id)
    with operation_lock(source.project_id):
        episode = _admit_work_resume(catalog, store, source, episode_id, turns)
        prepared, granted = with_blocker_override(
            lambda blocker_ids: _prepare_experiment_continuation(
                source.project_id,
                episode,
                invocation_ceiling=continuation_turns(episode, turns),
                catalog=catalog,
                store=store,
                override_blocker_ids=blocker_ids,
                allow_closed=True,
            ),
            override=override_blockers,
        )
        return ExperimentContinuationCheck(
            overridden_blocker_ids=granted, closed_status=prepared.closed_status
        )


_T = TypeVar("_T")


def with_blocker_override(
    attempt: Callable[[tuple[str, ...]], _T], *, override: bool
) -> tuple[_T, tuple[str, ...]]:
    """Run ``attempt`` granting no Blocker, then, when ``override`` and only open Blockers
    refused it, once more granting exactly those Blockers. Returns the result and the grant.
    """

    try:
        return attempt(()), ()
    except HTTPException as exc:
        detail: object = exc.detail
        if not (override and isinstance(detail, dict)):
            raise
        refusal = cast("dict[str, object]", detail)
        blocker_ids = refusal.get("blocker_ids")
        if refusal.get("code") != CONTINUATION_BLOCKED or not isinstance(blocker_ids, list):
            raise
        granted = tuple(str(item) for item in blocker_ids)
        return attempt(granted), granted


def _work_resume_source(store: AppStore, source_operation_id: str) -> AgentTaskRecord:
    source = store.agent_task(source_operation_id)
    if source is None or source.authorized_by is None:
        raise ValueError("The Work turn that asked for this has no human authorizer.")
    return source


def _authorizer(source: AgentTaskRecord) -> AuthorizedHuman:
    assert source.authorized_by is not None
    return source.authorized_by


def _admit_work_resume(
    catalog: ProjectCatalog,
    store: AppStore,
    source: AgentTaskRecord,
    episode_id: str,
    turns: int | None,
) -> EpisodeRecord:
    """The Work turn's member may continue this ended episode; the caller holds the lock."""

    project_id = source.project_id
    episode = store.episode(episode_id)
    refusal = ended_experiment_refusal(project_id, episode, store, turns)
    if refusal is not None:
        raise ValueError(refusal)
    assert episode is not None
    store.require_project_accepts_new_work(project_id)
    if not store.is_project_member(project_id, _authorizer(source).user_id):
        raise ValueError("The human who sent this Work turn is no longer a project member.")
    try:
        get_project_writer(catalog, project_id).history.require_writable()
    except HTTPException as exc:
        raise ValueError(str(exc.detail)) from exc
    return episode


def stop_bound_experiment_episode(
    project_id: str,
    episode: EpisodeRecord,
    *,
    store: AppStore,
    catalog: ProjectCatalog,
    initiated_by: str | None = None,
) -> ExperimentControlState:
    """Stop one exact current loop against the graph target it actually controls."""

    node_id = episode.control_node_id
    if episode.mode != "experiment_loop" or node_id is None:
        raise HTTPException(status_code=409, detail="This is not an Experiment-loop episode.")
    if episode.graph_target.kind == "branch":
        route = store.auto_research_child_experiment(episode.episode_id)
        if route is not None and not child_experiment_on_owned_branch(store, episode):
            raise HTTPException(
                status_code=409,
                detail="The branch Experiment lost its Auto-research parent binding.",
            )
    runtime = store.experiment_loop_runtime(
        project_id,
        node_id,
        graph_target=episode.graph_target,
    )
    if runtime.episode_id != episode.episode_id:
        raise HTTPException(
            status_code=409,
            detail="Only the current exact Experiment episode can be stopped.",
        )
    try:
        store.request_experiment_loop_stop(
            project_id,
            node_id,
            episode_id=episode.episode_id,
            graph_target=episode.graph_target,
            initiated_by=initiated_by,
        )
    except EpisodeNotRunning as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    try:
        main_service = get_project_writer(catalog, project_id)
        target_service = (
            main_service
            if episode.graph_target.kind == "main"
            else main_service.for_graph_target(
                episode.graph_target,
                expected_episode_id=store.branch_owner(
                    project_id, episode.graph_target.branch_id or ""
                ),
                initialize=False,
            )
        )
        materialization = target_service.history.current_materialization()
        state = materialization.state
        head = target_service.history.head_ref(materialization)
        if head.target != episode.graph_target:
            raise ValueError("The Experiment episode no longer resolves to its exact graph target.")
        if not isinstance(state.nodes.get(node_id), Experiment):
            raise ValueError("Experiment not found")
        _, control = experiment_control(
            store,
            project_id,
            state,
            node_id,
            graph_target=episode.graph_target,
        )
        return control
    except (HTTPException, KeyError, OSError, StateUnavailable, ValueError):
        # Stop is already durable. A display failure cannot undo its acceptance;
        # return its operational receipt with graph readiness explicitly unknown.
        runtime = store.experiment_loop_runtime(
            project_id, node_id, graph_target=episode.graph_target
        )
        return ExperimentControlState(
            ready=False,
            reasons=["Stop accepted; graph readiness is unavailable."],
            episode_id=runtime.episode_id,
            invocations_used=runtime.invocations_used,
            invocation_ceiling=episode.invocation_ceiling,
            invocations_remaining=max(0, episode.invocation_ceiling - runtime.invocations_used),
            paused=runtime.paused,
            active=runtime.active,
            operational=experiment_operational_state(runtime),
        )


def _continuation_message(node_id: str, note: str | None, open_blockers: list[str]) -> str:
    message = (
        f"Continue the bounded Experiment-loop for {node_id} in this same session "
        "with the additional turns the human authorized."
    )
    if open_blockers:
        message += (
            f" First fix what the open Blockers on {node_id} describe: "
            f"{', '.join(open_blockers)}. Record the fix as Evidence that `addresses` each one, "
            "and tell the human to resolve it."
        )
    if note is None:
        return message
    return (
        f"{message} Before acting, re-read the loop control, {node_id} and its neighbors: "
        f"the human sent this note with the turns.\n\n{note}"
    )


def continue_experiment_episode(
    project_id: str,
    source: EpisodeRecord,
    *,
    invocation_ceiling: int,
    request_id: str,
    authorized_by: AuthorizedHuman,
    catalog: ProjectCatalog,
    store: AppStore,
    background_tasks: BackgroundAgentTasks,
    note: str | None = None,
    override_blocker_ids: Collection[str] = (),
) -> EpisodeRecord:
    """Add turns to an ended Experiment episode by resuming its bound session.

    The continuation is a new episode with its own ceiling, invocation 1 of
    which resumes the source's native session inside the source's stage.
    ``override_blocker_ids`` are the open Blockers ``authorized_by`` explicitly chose to
    run past; any other open Blocker still refuses.
    The caller holds the Experiment operation lock.
    """

    existing = store.episode_continuation(source.episode_id)
    if existing is not None:
        if existing.continuation_request_id != request_id:
            raise HTTPException(status_code=409, detail="This episode has already been continued.")
        return existing
    prepared = _prepare_experiment_continuation(
        project_id,
        source,
        invocation_ceiling=invocation_ceiling,
        catalog=catalog,
        store=store,
        note=note,
        override_blocker_ids=override_blocker_ids,
    )
    try:
        start_experiment_continuation(
            background_tasks,
            project_id,
            prepared.request,
            source=source,
            authorized_by=authorized_by,
            stage_machine_id=prepared.stage_machine_id,
            stage_root=prepared.stage_root,
            continuation_request_id=request_id,
        )
    except AgentTaskAdmissionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    continuation = store.episode(prepared.request.control_episode_id or "")
    if continuation is None:
        raise HTTPException(status_code=409, detail="The continuation was not recorded.")
    return continuation


@dataclass(frozen=True)
class _PreparedContinuation:
    request: RunRequest
    stage_machine_id: str | None
    stage_root: str
    overridden_blocker_ids: list[str]
    closed_status: str | None


def _prepare_experiment_continuation(
    project_id: str,
    source: EpisodeRecord,
    *,
    invocation_ceiling: int,
    catalog: ProjectCatalog,
    store: AppStore,
    note: str | None = None,
    override_blocker_ids: Collection[str] = (),
    allow_closed: bool = False,
) -> _PreparedContinuation:
    """Admit a member's continuation of an ended Experiment episode, or raise why not.

    A refusal only open Blockers cause carries the code ``CONTINUATION_BLOCKED`` and
    their ids, so the member can choose to override them.

    ``allow_closed`` judges a closed node as if reopened and reports its status.

    It reuses the Run path: the source's last turn request, re-pinned to the
    current graph revision and Decision bundle. The session's chat keeps its
    watchers.
    """

    node_id = source.control_node_id
    if source.mode != "experiment_loop" or node_id is None:
        raise HTTPException(status_code=409, detail="This is not an Experiment-loop episode.")
    experiment = store.experiment_resumable_binding(source.episode_id)
    if (
        experiment is None
        or experiment.native_session_id is None
        or experiment.stage_root is None
        or experiment.chat_id is None
        or experiment.last_turn_operation_id is None
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                "This episode never committed a native session to continue. "
                "Start a new episode instead."
            ),
        )
    last_turn = store.agent_task(experiment.last_turn_operation_id)
    if last_turn is None:
        raise HTTPException(status_code=409, detail="The episode lost its last turn record.")
    main_service = get_project_writer(catalog, project_id)
    target_service = (
        main_service
        if source.graph_target.kind == "main"
        else main_service.for_graph_target(
            source.graph_target,
            expected_episode_id=store.branch_owner(project_id, source.graph_target.branch_id or ""),
        )
    )
    state = target_service.history.state()
    node = state.nodes.get(node_id)
    if not isinstance(node, Experiment):
        raise HTTPException(status_code=404, detail="Experiment not found")
    closed_status = node.status if node.status in CLOSED_EXPERIMENT_STATUSES else None
    if allow_closed and closed_status is not None:
        node = node.model_copy(update={"status": "designing"})
        state = state.model_copy(update={"nodes": {**state.nodes, node_id: node}})
    control = continuation_control(
        store,
        project_id,
        state,
        node_id,
        graph_target=source.graph_target,
        source_episode_id=source.episode_id,
    )
    pinned = RunRequest.model_validate(last_turn.request)
    # The saved stage is frozen on one card; a turn on another card cannot reach it.
    if (pinned.run_on or target_service.manifest.base_machine) != experiment.stage_machine_id:
        raise HTTPException(
            status_code=409,
            detail=(
                "The saved stage is not on the machine this project's agents run on now, so the "
                "session cannot be resumed. Start a new episode instead."
            ),
        )
    offer = blocker_override_offer(control, stage_reachable=True)
    overriding = bool(offer) and set(offer) <= set(override_blocker_ids)
    open_blockers = offer if overriding else []
    if not (control.ready or overriding):
        if offer:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": CONTINUATION_BLOCKED,
                    "message": " ".join(control.reasons),
                    "blocker_ids": offer,
                },
            )
        raise HTTPException(status_code=409, detail=" ".join(control.reasons))
    episode_id = str(uuid.uuid4())
    request = pinned.model_copy(
        update={
            "message": _continuation_message(node_id, note, open_blockers),
            "control_overridden_blocker_ids": open_blockers,
            "browser_requested": source.browser_requested,
            "session_id": experiment.native_session_id,
            "chat_id": experiment.chat_id,
            "trigger": "experiment_run",
            "charge_turn": True,
            # The member pressing Add N turns starts this episode, not the source's chat.
            "started_from_operation_id": None,
            "control_revision": state.revision,
            "control_episode_id": episode_id,
            "control_invocation": 1,
            "control_invocation_ceiling": invocation_ceiling,
            "control_decision_bundle": control.governing_decisions,
            "control_completion_criteria": list(node.completion_criteria),
            "watcher_ids": [],
            "check_in_watcher_ids": [],
            "invoked_workflow_ids": [],
            "invoked_skill_ids": [],
            "invoked_provider_skill_names": [],
            "resolved_provider_skills": [],
        }
    )
    return _PreparedContinuation(
        request=request,
        stage_machine_id=experiment.stage_machine_id,
        stage_root=experiment.stage_root,
        overridden_blocker_ids=open_blockers,
        closed_status=closed_status,
    )


@router.post("/api/projects/{project_id}/experiments/{node_id:path}/stop")
def stop_experiment_loop(
    project_id: str,
    node_id: str,
    request: Request,
    episode_id: str | None = Query(default=None),
    branch_id: str | None = None,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityAccessDependency,
    experiment_operation_lock: ExperimentOperationLockDependency,
) -> dict[str, object]:
    """Finish the current turn, then disable automatic continuation.

    The stop is durable before this returns, so no unclaimed watcher can win a
    wake afterwards. Once the turn settles, the agent's watchers are cancelled.
    It never cancels the live task, kills external work, or changes what the
    Experiment means, and calling it again changes nothing.
    """

    actor = identity_access.require_patch_capable_identity(request)
    project_id = catalog.resolve_project_id(project_id)
    if branch_id is not None:
        try:
            canonical_branch_id(branch_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Episode graph not found") from exc
    target = GraphTargetRef(kind="branch", branch_id=branch_id) if branch_id else GraphTargetRef()
    with experiment_operation_lock(project_id):
        if episode_id is None:
            runtime = store.experiment_loop_runtime(
                project_id,
                node_id,
                graph_target=target,
            )
            episode = store.episode(runtime.episode_id) if runtime.episode_id is not None else None
            if episode is None or episode.project_id != project_id:
                raise HTTPException(status_code=404, detail="Experiment episode not found")
            if episode.graph_target != target:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "This Experiment runs on an episode graph branch; select its exact "
                        "episode before stopping the loop."
                    ),
                )
        else:
            episode = _episode_for_http(store, catalog, project_id, episode_id)
            if episode.control_node_id != node_id:
                raise HTTPException(status_code=404, detail="Experiment episode not found")
            if branch_id is not None and episode.graph_target != target:
                raise HTTPException(status_code=404, detail="Experiment episode not found")
        control = stop_bound_experiment_episode(
            project_id,
            episode,
            store=store,
            catalog=catalog,
            initiated_by=f"human:{actor.user_id}",
        )
    return control.model_dump(mode="json")


__all__ = [
    "router",
    "run_experiment",
    "stop_bound_experiment_episode",
    "stop_experiment_loop",
]
