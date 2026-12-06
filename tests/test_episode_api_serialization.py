from __future__ import annotations

import hashlib
import uuid

import pytest

from rcp.api.episodes import (
    ContinueEpisodeBody,
    EpisodeMessageBody,
    StartEpisodeBody,
    _episode_task_metadata,
    episode_for_project,
    serialize_episode,
    serialize_episodes,
    space_auto_research_episode_projection,
)
from rcp.core.authority import AgentDispatchAuthority, AgentDispatchScope
from rcp.core.models import AuthorizedHuman, GraphBranchSummary
from rcp.core.transition_models import GraphHeadRef, GraphTargetRef
from rcp.machine_cards import BACKEND_MACHINE_ID, LoginKey
from rcp.storage import (
    AgentTaskRecord,
    AppStore,
    AutoResearchStateRecord,
    EpisodeRecord,
    EpisodeWrapupRecord,
    ProjectRecord,
)
from rcp.storage.episodes import compact_episode_receipt
from rcp.storage.models import MACHINE_LOGIN_ID

from .episode_report_helpers import stored_report


def _project(store: AppStore, project_id: str = "project") -> None:
    store.upsert_project(
        ProjectRecord(
            project_id=project_id,
            locator=f"/tmp/{project_id}/research.yaml",
            name=project_id,
            state_machine_id=BACKEND_MACHINE_ID,
            state_path=f"/tmp/{project_id}/.research",
            added_at=store.now(),
        )
    )


def _authorizer(store: AppStore) -> AuthorizedHuman:
    owner = store.local_owner
    assert owner is not None
    if owner.display_name is None:
        owner = store.rename_space_user(owner.user_id, "Researcher")
    return AuthorizedHuman(
        space_id=store.space_id,
        user_id=owner.user_id,
        display_name=owner.display_name,
    )


def _auto_episode(
    store: AppStore,
    episode_id: str,
    *,
    root_status: str = "succeeded",
    ending: str | None = None,
) -> tuple[EpisodeRecord, AgentTaskRecord]:
    """A continuation resumes the root's session, so the fixture binds one."""
    episode_id = str(
        uuid.UUID(bytes=hashlib.sha256(episode_id.encode("utf-8")).digest()[:16], version=4)
    )
    now = store.now()
    graph_target = GraphTargetRef(kind="branch", branch_id=episode_id)
    episode = EpisodeRecord(
        episode_id=episode_id,
        project_id="project",
        mode="auto_research",
        graph_target=graph_target,
        graph_base_head=GraphHeadRef(revision=0),
        status="queued",
        invocation_ceiling=3,
        authorized_by=_authorizer(store),
        created_at=now,
        updated_at=now,
    )
    root = AgentTaskRecord(
        operation_id=f"{episode_id}-root",
        project_id="project",
        episode_id=episode_id,
        graph_target=graph_target,
        kind="auto_research",
        status="queued",
        request={
            "episode_id": episode_id,
            "role": "orchestrator",
            "actor_operation_id": f"{episode_id}-root",
            "run_truth_scope": ["repo"],
        },
        created_at=now,
        updated_at=now,
        status_message="queued",
        authorized_by=episode.authorized_by,
        dispatch_authority=AgentDispatchAuthority(
            profile="orchestrator",
            task_contract="orchestrate",
            scope=AgentDispatchScope(
                run_truth_scope=["repo"],
                episode_id=episode_id,
                patch_kind="work",
            ),
        ),
    )
    stored_episode, stored_root = store.create_auto_research_episode_with_root_task(
        episode,
        AutoResearchStateRecord(
            episode_id=episode_id,
            starting_instruction="Trace the strongest evidence.",
            created_at=now,
            updated_at=now,
        ),
        root,
    )
    store.checkpoint_agent_task(
        stored_root.operation_id,
        native_session_id=f"{episode_id}-session",
        stage_machine_id="backend",
        stage_root=f"/tmp/{episode_id}-stage",
    )
    if root_status == "succeeded":
        store.complete_agent_task(stored_root.operation_id, applied_revision=None, result={})
    elif root_status == "failed":
        store.fail_agent_task(stored_root.operation_id, "provider failed")
    elif root_status != "queued":
        raise ValueError(f"unsupported fixture root status: {root_status}")
    stored_root = store.agent_task(stored_root.operation_id)
    assert stored_root is not None
    if ending is not None:
        stored_episode = store.fence_episode_ending(episode_id, ending)
    return stored_episode, stored_root


def _branch_summary(episode: EpisodeRecord) -> GraphBranchSummary:
    assert episode.graph_base_head is not None
    return GraphBranchSummary(
        branch_id=episode.episode_id,
        episode_id=episode.episode_id,
        current_episode_id=episode.episode_id,
        base_head=episode.graph_base_head,
        head=GraphHeadRef(
            target=episode.graph_target,
            revision=episode.graph_base_head.revision,
            transition_id=episode.graph_base_head.transition_id,
        ),
        merge_eligible=False,
        merge_state="unmerged",
    )


def _begin_report(
    store: AppStore,
    episode: EpisodeRecord,
    root: AgentTaskRecord,
    *,
    ending: str,
    provider: str = "codex",
) -> tuple[str, str]:
    now = store.now()
    allocation_operation_id = f"{episode.episode_id}-report"
    receipt_json, receipt_sha256 = compact_episode_receipt(
        {
            "ending": ending,
            "episode_id": episode.episode_id,
            "source_operation_id": root.operation_id,
        }
    )
    wrapup = EpisodeWrapupRecord(
        episode_id=episode.episode_id,
        ending=ending,
        partial=ending != "completed",
        concluding_operation_id=root.operation_id,
        allocation_operation_id=allocation_operation_id,
        provider=provider,
        machine_id="backend",
        native_session_id="native-session",
        stage_machine_id="backend",
        stage_root="/tmp/episode-stage",
        skill_id="episode-report",
        skill_version="1",
        output_name="episode-report.html",
        output_path="/tmp/episode-stage/episode-report.html",
        receipt_json=receipt_json,
        receipt_sha256=receipt_sha256,
        state="pending",
        created_at=now,
        updated_at=now,
    )
    hidden_task = AgentTaskRecord(
        operation_id=allocation_operation_id,
        project_id=episode.project_id,
        episode_id=episode.episode_id,
        graph_target=episode.graph_target,
        kind="episode_report",
        status="queued",
        request={"provider": provider, "run_on": "backend"},
        created_at=now,
        updated_at=now,
        status_message="Wrapping up visualization and report",
        parent_operation_id=root.operation_id,
        native_session_id="native-session",
        stage_machine_id="backend",
        stage_root="/tmp/episode-stage",
        visible=False,
    )
    store.begin_episode_wrapup(episode.episode_id, wrapup, hidden_task)
    attempt = store.allocate_episode_report_attempt(episode.episode_id)
    return allocation_operation_id, attempt.attempt_id


def test_episode_turn_carries_a_setting_its_provider_ignored(tmp_path) -> None:
    """An episode turn is a provider call, so Runs must say when one was degraded.

    The note is read from the same exit receipt the operational task list reads,
    so both surfaces answer from one durable original.
    """

    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(store, "degraded")
    note = "Claude ignored the requested reasoning effort 'ultra' and ran at its own default."
    store.record_agent_task_receipt(
        root.operation_id,
        "provider_exit",
        {"return_code": 0, "degradation": note},
    )

    response = serialize_episode(
        store,
        "project",
        store.episode(episode.episode_id) or episode,
        branch_summary=_branch_summary,
    )

    assert [task.degradation for task in response.tasks] == [note]


def test_an_undegraded_episode_turn_claims_nothing(tmp_path) -> None:
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(store, "clean")
    store.record_agent_task_receipt(root.operation_id, "provider_exit", {"return_code": 0})

    response = serialize_episode(
        store,
        "project",
        store.episode(episode.episode_id) or episode,
        branch_summary=_branch_summary,
    )

    assert [task.degradation for task in response.tasks] == [None]


def test_auto_episode_projection_includes_mode_state_and_exact_recovery(tmp_path) -> None:
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(store, "auto", root_status="failed")
    store.schedule_auto_research_task_recovery(
        root.operation_id,
        failure_kind="transport",
        retry_mode="exact",
        diagnostic="The exact host is temporarily unreachable.",
    )

    response = serialize_episode(
        store,
        "project",
        store.episode(episode.episode_id) or episode,
        branch_summary=_branch_summary,
    )

    assert response.starting_instruction == "Trace the strongest evidence."
    assert response.graph_target == episode.graph_target
    assert response.graph_base_head == episode.graph_base_head
    assert response.graph_branch is not None
    assert response.graph_branch.branch_id == episode.episode_id
    assert response.tasks[0].graph_target == episode.graph_target
    assert response.tasks[0].role == "orchestrator"
    assert response.tasks[0].depth == 0
    assert response.current_operation_id == root.operation_id
    assert response.current_orchestrator_task_id == root.operation_id
    assert response.current_control_task_id == root.operation_id
    assert response.recovery is not None
    assert response.recovery.model_dump() == {
        "purpose": "task",
        "status": "pending",
        "retry_mode": "exact",
        "failure_kind": "transport",
        "operation_id": root.operation_id,
        "attempts": 0,
        "max_attempts": 3,
        "next_attempt_at": response.recovery.next_attempt_at,
    }
    assert response.budget.invocations_used == 1
    assert response.can_stop


@pytest.mark.parametrize(
    ("task_role", "task_status", "expected_control", "can_resume"),
    [
        ("orchestrator", "paused", "resume", True),
        ("orchestrator", "failed", "retry", False),
        ("orchestrator", "interrupted", "retry", True),
        ("worker", "paused", "resume", True),
    ],
)
def test_stopping_projection_preserves_exact_recovery_control(
    tmp_path,
    task_role: str,
    task_status: str,
    expected_control: str,
    can_resume: bool,
) -> None:
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(
        store,
        f"stopping-{task_role}-{task_status}",
        root_status="queued" if task_role == "orchestrator" else "succeeded",
    )
    recovery_task = root
    if task_role == "worker":
        operation_id = f"{episode.episode_id}-worker"
        recovery_task = store.create_auto_research_agent_task(
            AgentTaskRecord(
                operation_id=operation_id,
                project_id=episode.project_id,
                episode_id=episode.episode_id,
                graph_target=episode.graph_target,
                kind="auto_research",
                status="queued",
                request={
                    "episode_id": episode.episode_id,
                    "role": "worker",
                    "actor_operation_id": operation_id,
                    "run_truth_scope": ["repo"],
                    "control_node_id": "exp/worker",
                },
                created_at=store.now(),
                updated_at=store.now(),
                status_message="queued",
                parent_operation_id=root.operation_id,
                authorized_by=episode.authorized_by,
                dispatch_authority=AgentDispatchAuthority(
                    profile="ordinary",
                    task_contract="work_auto",
                    scope=AgentDispatchScope(
                        run_truth_scope=["repo"],
                        episode_id=episode.episode_id,
                        patch_kind="work",
                    ),
                ),
            ),
            role="worker",
        )
    now = store.now()
    with store.connection() as connection:
        connection.execute(
            """
            UPDATE graph_runs
            SET status = ?, native_session_id = 'native-session',
                phase = ?, updated_at = ?, last_activity_at = ?
            WHERE operation_id = ?
            """,
            (task_status, task_status, now, now, recovery_task.operation_id),
        )
    if task_role == "orchestrator" and task_status != "paused":
        store.schedule_auto_research_task_recovery(
            recovery_task.operation_id,
            failure_kind="provider",
            retry_mode="blocked",
            diagnostic="The provider failed the same way twice.",
        )
    stopping = store.request_episode_stop(episode.episode_id)

    full = serialize_episode(store, "project", stopping, branch_summary=_branch_summary)
    snapshots = store.auto_research_space_run_projection_snapshots({"project"}, completed_since=now)
    compact = next(item for item in snapshots if item.episode.episode_id == episode.episode_id)
    compact_task = next(
        task for task in compact.tasks if task.operation_id == recovery_task.operation_id
    )
    compact_health, compact_section, _last_activity_at = space_auto_research_episode_projection(
        compact
    )

    full_task = next(task for task in full.tasks if task.operation_id == recovery_task.operation_id)
    assert not full_task.can_pause
    assert full_task.can_resume is can_resume
    assert full_task.can_retry
    assert compact_task.can_resume is can_resume
    assert compact_task.can_retry
    assert full.current_control_task_id == recovery_task.operation_id
    assert full.task_control == expected_control
    assert (full.health, full.recommendation, full.run_section) == (
        "needs_action",
        expected_control,
        "actionable",
    )
    assert (compact_health, compact_section) == (full.health, full.run_section)


def test_stopping_projection_masks_pause_while_the_authorized_turn_is_active(tmp_path) -> None:
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(store, "stopping-active", root_status="queued")
    assert root.can_pause

    stopping = store.request_episode_stop(episode.episode_id)
    response = serialize_episode(store, "project", stopping, branch_summary=_branch_summary)

    assert response.current_control_task_id == root.operation_id
    assert response.tasks[0].can_pause is False
    assert response.task_control is None
    assert (response.health, response.recommendation) == ("stopping", "wait")


def test_experiment_wake_role_comes_from_its_durable_continuation_cause(tmp_path) -> None:
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    now = store.now()
    episode_id = str(uuid.uuid4())
    request = {
        "provider": "codex",
        "run_on": "backend",
        "run_truth_scope": ["repo"],
        "chat_id": str(uuid.uuid4()),
        "chat_scope": "node",
        "node_id": "exp/wake-role",
        "mode": "work",
        "trigger": "experiment_run",
        "patch_kind": "experiment_loop",
        "control_node_id": "exp/wake-role",
        "control_revision": 1,
        "control_episode_id": episode_id,
        "control_invocation": 1,
        "control_invocation_ceiling": 2,
        "control_decision_bundle": [],
        "control_completion_criteria": ["The wake is attributed."],
        "watcher_ids": [],
    }
    root = AgentTaskRecord(
        operation_id="experiment-root",
        project_id="project",
        episode_id=episode_id,
        kind="node_chat",
        status="queued",
        request=request,
        created_at=now,
        updated_at=now,
        status_message="queued",
        authorized_by=_authorizer(store),
    )
    store.create_experiment_episode_with_invocation(root)
    store.fail_agent_task(root.operation_id, "waiting for the watcher")
    wake = root.model_copy(
        update={
            "operation_id": "experiment-wake",
            "parent_operation_id": root.operation_id,
            "attempt": 2,
            "request": {**request, "trigger": "watcher"},
        }
    )
    store.create_experiment_recovery_task(wake, continuation_cause="watcher_wake")
    episode = store.episode(episode_id)
    assert episode is not None

    metadata = _episode_task_metadata(store, episode, store.episode_tasks(episode_id))

    assert metadata[root.operation_id][0] == "orchestrator"
    assert metadata[wake.operation_id][0] == "wake"


def test_episode_route_bodies_are_strict_and_normalize_only_text() -> None:
    assert (
        StartEpisodeBody.model_validate(
            {
                "mode": "auto_research",
                "invocation_ceiling": 1,
                "starting_instruction": "  Investigate this.  ",
            }
        ).starting_instruction
        == "Investigate this."
    )
    assert (
        StartEpisodeBody.model_validate(
            {
                "mode": "auto_research",
                "invocation_ceiling": 1,
                "starting_instruction": "   ",
            }
        ).starting_instruction
        is None
    )
    assert EpisodeMessageBody.model_validate({"body": "  Status?  "}).body == "Status?"
    continue_body = ContinueEpisodeBody.model_validate(
        {"invocation_ceiling": 1, "request_id": "8b6d1c4e-2f5a-4b8e-9c3d-1a2b3c4d5e6f"}
    )
    assert continue_body.invocation_ceiling == 1

    with pytest.raises(ValueError):
        StartEpisodeBody.model_validate(
            {"mode": "auto_research", "invocation_ceiling": 1, "campaign_id": "legacy"}
        )
    with pytest.raises(ValueError):
        ContinueEpisodeBody.model_validate({"invocation_ceiling": 2})
    with pytest.raises(ValueError):
        ContinueEpisodeBody.model_validate({"invocation_ceiling": 2, "request_id": "not-a-uuid"})
    with pytest.raises(ValueError):
        ContinueEpisodeBody.model_validate(
            {"invocation_ceiling": "2", "request_id": "8b6d1c4e-2f5a-4b8e-9c3d-1a2b3c4d5e6f"}
        )
    with pytest.raises(ValueError):
        EpisodeMessageBody.model_validate({"body": " \n "})


def test_ready_report_is_singular_and_hidden_report_work_is_not_public(tmp_path) -> None:
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(store, "ready")
    allocation_id, attempt_id = _begin_report(store, episode, root, ending="exhausted")
    html = "<html><body><figure>Result</figure></body></html>"
    report = stored_report(
        store,
        report_id="report",
        episode_id=episode.episode_id,
        attempt_id=attempt_id,
        allocation_operation_id=allocation_id,
        ending="exhausted",
        sha256=hashlib.sha256(html.encode("utf-8")).hexdigest(),
        html=html,
        created_at=store.now(),
    )
    store.finish_episode_report_ready(attempt_id, report)

    stored = store.episode(episode.episode_id)
    assert stored is not None
    response = serialize_episode(store, "project", stored, branch_summary=_branch_summary)
    payload = response.model_dump(mode="json")

    assert response.report is not None
    assert response.report.model_dump() == {
        "report_id": "report",
        "ending": "exhausted",
        "created_at": report.created_at,
    }
    assert [task.operation_id for task in response.tasks] == [root.operation_id]
    assert response.budget.invocations_used == 1
    assert response.can_continue
    assert response.run_section == "actionable"
    assert "report_attempts_used" not in payload
    assert payload["stop_settled_at"] is None
    assert "reports" not in payload
    assert "html" not in payload["report"]
    assert "visible" not in payload["tasks"][0]
    assert "dispatch_authority" not in payload["tasks"][0]
    assert all(task["kind"] != "episode_report" for task in payload["tasks"])


def test_failed_report_is_terminal_without_a_report_recovery_surface(tmp_path) -> None:
    """A failed episode is ended and its root bound a session, so it can be continued; the missing
    report never blocks that.
    """
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(store, "failed-report", root_status="failed")
    _, attempt_id = _begin_report(store, episode, root, ending="failed")
    store.finish_episode_report_error(attempt_id, "The report output was invalid.")

    stored = store.episode(episode.episode_id)
    assert stored is not None
    response = serialize_episode(store, "project", stored, branch_summary=_branch_summary)

    assert response.status == "failed"
    assert response.wrapup_state == "failed"
    assert response.wrapup_error == "The report output was invalid."
    assert response.report is None
    assert [task.operation_id for task in response.tasks] == [root.operation_id]
    assert response.tasks[0].can_retry is False
    assert response.tasks[0].can_resume is False
    assert not response.can_stop
    assert response.can_continue
    assert response.run_section == "actionable"
    assert not {"report_retry", "report_resume"} & type(response).model_fields.keys()


def test_can_continue_is_withheld_only_while_its_branch_merges(tmp_path) -> None:
    """The offer mirrors admission: an active merge refuses it, a sibling branch does not.

    Live Auto-research on another branch runs beside this one.
    """

    from .test_branch_target_storage import _merge_task

    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    ended, root = _auto_episode(store, "ended", root_status="failed")
    _, attempt_id = _begin_report(store, ended, root, ending="failed")
    store.finish_episode_report_error(attempt_id, "The report output was invalid.")

    def can_continue() -> bool:
        stored = store.episode(ended.episode_id)
        assert stored is not None
        return serialize_episode(
            store, "project", stored, branch_summary=_branch_summary
        ).can_continue

    assert can_continue()
    _auto_episode(store, "live", root_status="queued")
    assert can_continue()
    store.create_branch_merge_task(_merge_task(store, ended, "merge"))
    assert not can_continue()


def test_a_queued_branch_merge_is_not_one_of_the_episode_turns(tmp_path) -> None:
    """Merging on branch facts can queue a merge under a running episode; it stays active."""

    from .test_branch_target_storage import _merge_task

    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(store, "quiet", root_status="succeeded")
    merge = store.create_branch_merge_task(_merge_task(store, episode, "merge"))
    stored = store.episode(episode.episode_id)
    assert stored is not None
    response = serialize_episode(store, "project", stored, branch_summary=_branch_summary)

    assert response.status == "running"
    assert response.health == "active"
    assert [task.operation_id for task in response.tasks] == [root.operation_id]
    assert merge.operation_id not in {task.operation_id for task in response.tasks}


def test_project_ownership_and_mode_filtered_lists_fail_closed(tmp_path) -> None:
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    auto, _ = _auto_episode(store, "stopped")
    store.request_episode_stop(auto.episode_id)
    stopped = store.mark_episode_stop_skipped(auto.episode_id)

    now = store.now()
    experiment_id = "11111111-1111-4111-8111-111111111111"
    experiment = EpisodeRecord(
        episode_id=experiment_id,
        project_id="project",
        mode="experiment_loop",
        control_node_id="exp/one",
        status="queued",
        invocation_ceiling=2,
        authorized_by=_authorizer(store),
        created_at=now,
        updated_at=now,
    )
    experiment_task = AgentTaskRecord(
        operation_id="experiment-root",
        project_id="project",
        episode_id=experiment_id,
        kind="node_chat",
        status="queued",
        request={
            "chat_scope": "node",
            "chat_id": "experiment-chat",
            "node_id": "exp/one",
            "mode": "work",
            "trigger": "experiment_run",
            "run_truth_scope": ["repo"],
            "patch_kind": "experiment_loop",
            "control_node_id": "exp/one",
            "control_revision": 0,
            "control_episode_id": experiment_id,
            "control_invocation": 1,
            "control_invocation_ceiling": 2,
            "control_decision_bundle": [],
            "control_completion_criteria": [],
        },
        created_at=now,
        updated_at=now,
        status_message="Queued",
        authorized_by=experiment.authorized_by,
        dispatch_authority=AgentDispatchAuthority(
            profile="ordinary",
            task_contract="work_auto",
            scope=AgentDispatchScope(
                run_truth_scope=["repo"],
                chat_scope="node",
                chat_id="experiment-chat",
                node_id="exp/one",
                patch_kind="experiment_loop",
                control_node_id="exp/one",
                control_episode_id=experiment_id,
            ),
        ),
    )
    store.create_episode_with_invocation(experiment, experiment_task)

    auto_responses = serialize_episodes(
        store,
        "project",
        mode="auto_research",
        branch_summaries=lambda episodes: {
            episode.episode_id: _branch_summary(episode) for episode in episodes
        },
    )
    experiment_responses = serialize_episodes(store, "project", mode="experiment_loop")

    assert [item.episode_id for item in auto_responses] == [stopped.episode_id]
    assert auto_responses[0].report is None
    assert auto_responses[0].wrapup_error is None
    assert [item.episode_id for item in experiment_responses] == [experiment_id]
    assert experiment_responses[0].starting_instruction is None
    assert experiment_responses[0].recovery is None
    with pytest.raises(KeyError, match=stopped.episode_id):
        episode_for_project(store, "another-project", stopped.episode_id)
    with pytest.raises(KeyError, match=stopped.episode_id):
        serialize_episode(
            store,
            "another-project",
            stopped,
            branch_summary=_branch_summary,
        )


@pytest.mark.parametrize("mode", ["auto_research", "experiment_loop"])
@pytest.mark.parametrize(
    ("episode_fields", "task_fields", "recovering", "expected"),
    [
        pytest.param(
            {"ending": "stopped", "status": "stopped", "wrapup_state": "running"},
            {},
            False,
            ("stopped", "none", None, None),
            id="stopped-wins",
        ),
        *[
            pytest.param(
                {"wrapup_state": state, "report_login_blocked": True},
                {},
                False,
                ("wrapping_up", "wait", None, "sign_in"),
                id=f"report-{state}-signed-out",
            )
            for state in ["pending", "running"]
        ],
        pytest.param(
            {"wrapup_state": "pending"},
            {},
            False,
            ("wrapping_up", "wait", None, None),
            id="report-pending",
        ),
        pytest.param(
            {"wrapup_state": "running"},
            {},
            False,
            ("wrapping_up", "wait", None, None),
            id="report-running",
        ),
        pytest.param(
            {"wrapup_state": "pending", "report_stalled": True},
            {},
            False,
            ("needs_action", "review", None, "report_stalled"),
            id="report-stalled",
        ),
        pytest.param(
            {"wrapup_state": "pending", "report_stalled": True},
            {"status": "failed"},
            True,
            ("wrapping_up", "wait", None, None),
            id="report-stalled-behind-scheduled-recovery",
        ),
        pytest.param(
            {"status": "wrapping_up", "ending": "exhausted"},
            {},
            False,
            ("wrapping_up", "wait", None, None),
            id="production-before-admission",
        ),
        pytest.param(
            {"status": "wrapping_up", "ending": "exhausted", "wrapup_state": "failed"},
            {},
            False,
            ("wrapping_up", "wait", None, None),
            id="wrapping-status-any-report-state",
        ),
        *[
            pytest.param(
                {
                    "status": status,
                    "ending": ending,
                    "wrapup_state": wrapup,
                    "wrapup_error": "Report admission failed." if wrapup == "failed" else None,
                },
                {},
                False,
                (health, recommendation, None, blocked),
                id=f"{ending}-{wrapup}",
            )
            for ending, status, health, fallback, blocked in [
                ("completed", "completed", "completed", "none", None),
                ("failed", "failed", "failed", "review", None),
                ("exhausted", "needs_action", "needs_action", "reauthorize", "reauthorize"),
                ("human_pause", "needs_action", "needs_action", "reauthorize", "reauthorize"),
            ]
            for wrapup in ["ready", "failed", "skipped", "legacy_unavailable", "not_started"]
            for recommendation in [
                "open_report"
                if wrapup == "ready" and ending in {"completed", "failed"}
                else fallback
            ]
        ],
        pytest.param(
            {"status": "stopping", "stop_requested_at": "2026-08-24T00:00:00Z"},
            {"status": "running"},
            True,
            ("stopping", "wait", None, None),
            id="stop-finishing-before-recovery",
        ),
        pytest.param(
            {},
            {"status": "failed", "failure_kind": "provider_auth"},
            True,
            ("recovering", "wait", None, None),
            id="recovery-pending",
        ),
        pytest.param(
            {},
            {"status": "failed", "failure_kind": "provider_auth"},
            False,
            ("needs_action", "retry", "retry", "sign_in"),
            id="provider-auth",
        ),
        pytest.param(
            {},
            {"status": "paused", "native_session_id": "session"},
            False,
            ("needs_action", "resume", "resume", None),
            id="paused",
        ),
        pytest.param(
            {},
            {"status": "interrupted"},
            False,
            ("needs_action", "retry", "retry", None),
            id="interrupted",
        ),
        pytest.param(
            {},
            {"status": "failed"},
            False,
            ("needs_action", "retry", "retry", None),
            id="failed-control",
        ),
        pytest.param(
            {},
            {"status": "failed", "history_only": True},
            False,
            ("needs_action", "review", None, None),
            id="failed-without-recovery",
        ),
        pytest.param(
            {}, {"status": "queued"}, False, ("starting", "wait", None, None), id="queued-turn"
        ),
        pytest.param(
            {}, {"status": "pausing"}, False, ("active", "wait", None, None), id="pausing-turn"
        ),
        pytest.param(
            {},
            {"status": "running"},
            False,
            ("active", "continue", "pause", None),
            id="running-turn",
        ),
        pytest.param(
            {}, {}, False, ("active", "continue", None, None), id="waiting-without-live-turn"
        ),
    ],
)
def test_the_projection_decides_lifecycle_state_so_no_surface_has_to(
    mode,
    episode_fields,
    task_fields,
    recovering,
    expected,
) -> None:
    """A ready wrap-up keeps its report unless a member deleted it."""
    from types import SimpleNamespace

    from rcp.episode_health import _episode_projection

    record = EpisodeRecord.model_validate(
        {
            "episode_id": str(uuid.uuid4()),
            "project_id": "project",
            "mode": mode,
            "control_node_id": "exp/one" if mode == "experiment_loop" else None,
            "status": "running",
            "invocation_ceiling": 4,
            "invocations_used": 1,
            "created_at": "2026-08-24T00:00:00Z",
            "updated_at": "2026-08-24T00:00:00Z",
        }
    )
    record = record.model_copy(update=episode_fields)
    tasks = (
        [
            SimpleNamespace(
                operation_id="control",
                failure_kind=task_fields.get("failure_kind"),
                status=task_fields["status"],
                can_pause=task_fields["status"] == "running",
                can_resume=task_fields["status"] == "paused",
                can_retry=not task_fields.get("history_only", False),
            )
        ]
        if task_fields
        else []
    )
    result = _episode_projection(
        record,
        tasks,
        control_task_id="control",
        recovery=SimpleNamespace(status="pending") if recovering else None,
        report_login_blocked=episode_fields.get("report_login_blocked", False),
        has_report=episode_fields.get("wrapup_state") == "ready",
        report_stalled=episode_fields.get("report_stalled", False),
    )
    assert result == expected
    if record.ending is not None:
        assert result[0] != "active"
    if record.wrapup_state == "failed":
        assert record.wrapup_error == episode_fields.get("wrapup_error")


def test_a_stopped_episode_arrives_with_nothing_left_to_suppress(tmp_path) -> None:
    """Withholding beats guarding: what a stopped episode must not show is absent."""

    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    auto, _ = _auto_episode(store, "stopped-diagnostic")
    store.request_episode_stop(auto.episode_id)
    store.mark_episode_stop_skipped(auto.episode_id)
    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET ending_diagnostic = ? WHERE episode_id = ?",
            ("must not reach the client", auto.episode_id),
        )

    stored = store.episode(auto.episode_id)
    assert stored is not None and stored.ending == "stopped"
    assert stored.ending_diagnostic == "must not reach the client"

    response = serialize_episode(store, "project", stored, branch_summary=_branch_summary)
    assert response.run_section == "completed"

    assert response.ending_diagnostic is None
    assert response.wrapup_error is None
    assert response.report is None
    assert response.can_message is True
    assert response.message_requires_continuation is True
    assert (response.health, response.recommendation) == ("stopped", "none")


def test_auth_failure_reaches_both_full_and_compact_episode_tasks(tmp_path) -> None:
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(store, "auth", root_status="failed")
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET failure_kind = 'provider_auth' WHERE operation_id = ?",
            (root.operation_id,),
        )
    store.schedule_auto_research_task_recovery(
        root.operation_id,
        failure_kind="provider_auth",
        retry_mode="blocked",
        diagnostic="Sign in again.",
    )
    response = serialize_episode(store, "project", episode, branch_summary=_branch_summary)
    assert response.tasks[0].failure_kind == "provider_auth"
    assert response.blocked_reason == "sign_in"
    snapshots = store.auto_research_space_run_projection_snapshots(
        {"project"}, completed_since=episode.created_at
    )
    assert snapshots[0].tasks[0].failure_kind == "provider_auth"
    assert space_auto_research_episode_projection(snapshots[0])[:2] == (
        "needs_action",
        "actionable",
    )


def test_an_unsettled_orchestrator_failure_waits_in_full_and_compact_projections(
    tmp_path,
) -> None:
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(store, "settling", root_status="failed")

    def projections():
        full = serialize_episode(store, "project", episode, branch_summary=_branch_summary)
        [compact] = store.auto_research_space_run_projection_snapshots(
            {"project"}, completed_since=episode.created_at
        )
        return (full.health, full.task_control), space_auto_research_episode_projection(compact)[0]

    assert projections() == (("recovering", None), "recovering")
    store.record_agent_task_receipt(
        root.operation_id,
        "auto_research_task_settled_callback_failed",
        {"exception_type": "RuntimeError"},
        tier="diagnostic",
    )
    assert projections() == (("needs_action", "retry"), "needs_action")


@pytest.mark.parametrize("wrapup_state", ["not_started", "failed"])
def test_exhausted_serialization_carries_reauthorization_and_report_error(
    tmp_path, wrapup_state
) -> None:
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, _root = _auto_episode(store, "exhausted")
    ended = episode.model_copy(
        update={
            "status": "needs_action",
            "ending": "exhausted",
            "wrapup_state": wrapup_state,
            "wrapup_error": "Report admission failed." if wrapup_state == "failed" else None,
        }
    )
    response = serialize_episode(store, "project", ended, branch_summary=_branch_summary)
    assert (response.health, response.recommendation, response.blocked_reason) == (
        "needs_action",
        "reauthorize",
        "reauthorize",
    )
    assert response.wrapup_error == ended.wrapup_error


def test_report_account_login_state_blocks_the_serialized_wrapup(tmp_path) -> None:
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(store, "signed-out-report")
    _begin_report(store, episode, root, ending="completed")
    store.mark_provider_login_failed(
        LoginKey("codex", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID),
        generation=0,
        detail="Sign in again.",
        source="report",
    )
    response = serialize_episode(
        store, "project", store.episode(episode.episode_id), branch_summary=_branch_summary
    )
    assert (response.health, response.recommendation, response.blocked_reason) == (
        "wrapping_up",
        "wait",
        "sign_in",
    )


def test_a_wrapup_with_no_live_task_past_the_settle_bound_needs_action(
    tmp_path, monkeypatch
) -> None:
    from datetime import datetime, timedelta

    from rcp.episode_health import load_episode_health
    from rcp.limits import EPISODE_REPORT_STALL_SECONDS

    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(store, "stalled-report")
    report_id, _attempt = _begin_report(store, episode, root, ending="completed")
    later = datetime.fromisoformat(store.now()) + timedelta(
        seconds=EPISODE_REPORT_STALL_SECONDS + 1
    )

    def health() -> tuple[str, str, str | None, str | None]:
        stored = store.episode(episode.episode_id)
        assert stored is not None
        return load_episode_health(store, [stored])[episode.episode_id]

    monkeypatch.setattr(store, "now", lambda: later.isoformat())
    assert health() == ("wrapping_up", "wait", None, None)

    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET status = 'interrupted' WHERE operation_id = ?", (report_id,)
        )
    assert health() == ("needs_action", "review", None, "report_stalled")

    monkeypatch.undo()
    assert health() == ("wrapping_up", "wait", None, None)


def test_report_account_without_its_managed_token_blocks_the_serialized_wrapup(tmp_path) -> None:
    """The durable row still says signed in, but the token the launch needs is gone."""
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(store, "tokenless-report")
    _begin_report(store, episode, root, ending="completed", provider="claude")
    store.mark_provider_login_verified(
        LoginKey("claude", BACKEND_MACHINE_ID, MACHINE_LOGIN_ID),
        member_id="member",
        detail="Verified.",
    )
    response = serialize_episode(
        store, "project", store.episode(episode.episode_id), branch_summary=_branch_summary
    )
    assert (response.health, response.recommendation, response.blocked_reason) == (
        "wrapping_up",
        "wait",
        "sign_in",
    )


def _login_accounts(store, manifest) -> dict[tuple[str, str], str]:
    from rcp.agents import AgentLauncher
    from rcp.agents.provider_accounts import ProviderAccounts
    from rcp.service import ProjectService

    launcher = AgentLauncher(accounts=ProviderAccounts.for_store(store))
    states = ProjectService.provider_logins_for(manifest, launcher, "project")
    return {(state["provider"], state["machine_id"]): state["state"] for state in states}


def test_provider_logins_cover_only_profile_machines(manifest, tmp_path) -> None:
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    gpu = store.create_space_machine(name="GPU", host="gpu.example", os_account="")
    manifest.machines.append(gpu.machine_id)
    manifest.agent.project_chat = manifest.agent_profile("project_chat").model_copy(
        update={"provider": "claude"}
    )
    for provider, machine_id in (("codex", gpu.machine_id), ("claude", BACKEND_MACHINE_ID)):
        store.mark_provider_login_failed(
            LoginKey(provider, machine_id, MACHINE_LOGIN_ID),
            generation=0,
            detail="Sign in",
            source="turn",
        )
    accounts = _login_accounts(store, manifest)
    assert ("codex", gpu.machine_id) not in accounts
    assert accounts[("claude", BACKEND_MACHINE_ID)] == "signed_out"


def test_provider_logins_keep_an_account_holding_queued_work(manifest, tmp_path) -> None:
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    gpu = store.create_space_machine(name="GPU", host="gpu.example", os_account="")
    manifest.machines.append(gpu.machine_id)
    store.mark_provider_login_failed(
        LoginKey("claude", gpu.machine_id, MACHINE_LOGIN_ID),
        generation=0,
        detail="Sign in",
        source="turn",
    )
    store.create_agent_task(
        AgentTaskRecord(
            operation_id=str(uuid.uuid4()),
            project_id="project",
            kind="project_chat",
            status="queued",
            request={"provider": "claude", "run_on": gpu.machine_id, "message": "go"},
            created_at=store.now(),
            updated_at=store.now(),
            status_message="",
            authorized_by=_authorizer(store),
        )
    )
    assert _login_accounts(store, manifest)[("claude", gpu.machine_id)] == "signed_out"


def test_graph_archive_hides_default_list_but_keeps_explicit_reads(tmp_path) -> None:
    """A live episode stays listed on an archived branch; only an ended one is hidden."""
    from rcp.core.models import EpisodeIsolation, EpisodeMergeAttempt

    store = AppStore(tmp_path / "app.sqlite")
    _project(store)
    episode, _root = _auto_episode(store, "archived-branch")
    store.create_episode_isolation(
        "project",
        EpisodeIsolation(owner_episode_id=episode.episode_id, graph_branch_id=episode.episode_id),
    )
    store.set_episode_isolation_status(
        "project", episode.episode_id, expected_status="creating", status="ready"
    )
    attempt = EpisodeMergeAttempt(attempt_id="archive", authorized_by=_authorizer(store))
    store.reserve_episode_merge("project", episode.episode_id, attempt)
    store.finish_episode_merge(
        "project",
        episode.episode_id,
        expected_attempt_id="archive",
        attempt=attempt.model_copy(update={"phase": "done"}),
        graph_archived=True,
    )

    def summaries(items):
        return {item.episode_id: _branch_summary(item) for item in items}

    listed = serialize_episodes(store, "project", branch_summaries=summaries)
    assert [item.episode_id for item in listed] == [episode.episode_id]
    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET status = 'stopped', ending = 'stopped', "
            "wrapup_state = 'skipped' WHERE episode_id = ?",
            (episode.episode_id,),
        )
    episode = store.episode(episode.episode_id)
    assert episode is not None
    assert serialize_episodes(store, "project", branch_summaries=summaries) == []
    shown = serialize_episodes(
        store, "project", branch_summaries=summaries, include_archived_branches=True
    )
    assert [item.episode_id for item in shown] == [episode.episode_id]
    assert (
        serialize_episode(store, "project", episode, branch_summary=_branch_summary).episode_id
        == episode.episode_id
    )


def test_orchestrator_artifact_edit_keeps_reply_thread_without_episode_membership(tmp_path):
    store = AppStore(tmp_path / "rcp.sqlite3")
    _project(store)
    episode, root = _auto_episode(store, "edit-thread")
    before = serialize_episode(store, "project", episode, branch_summary=_branch_summary)
    edit = root.model_copy(
        update={
            "operation_id": "artifact-edit",
            "episode_id": None,
            "kind": "artifact_edit",
            "dispatch_authority": None,
            "request": {
                "message": "Update the figure",
                "artifact_edit": {
                    "episode_id": episode.episode_id,
                    "reply_episode_id": episode.episode_id,
                    "origin_operation_id": root.operation_id,
                    "operation_id": "artifact-edit",
                },
            },
            "created_at": store.now(),
        }
    )
    store.create_artifact_edit_task(edit)
    after = serialize_episode(store, "project", episode, branch_summary=_branch_summary)
    assert after.current_control_task_id == before.current_control_task_id
    assert after.health == before.health
    assert after.budget == before.budget
    assert [task.operation_id for task in after.tasks].count(edit.operation_id) == 1
    assert after.tasks[-1].kind == "artifact_edit"
    assert after.tasks[-1].role == "orchestrator"
    assert [task.operation_id for task in store.episode_tasks(episode.episode_id)] == [
        root.operation_id
    ]
    message = store.auto_research_messages(episode.episode_id)[-1]
    assert message.body == "Update the figure"
    assert message.delivery_operation_id == edit.operation_id
    assert message.recipient_task_id == root.operation_id
