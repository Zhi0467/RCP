from __future__ import annotations

import hashlib
import json
import threading
import uuid
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from rcp.agents import AgentEvent, ProviderReadiness
from rcp.artifacts import html_document_title
from rcp.background import AgentTaskExecution
from rcp.core.authority import AgentDispatchAuthority, AgentDispatchScope
from rcp.core.models import GraphBranchMetadata
from rcp.core.transition_models import GraphHeadRef, GraphTargetRef
from rcp.history import HistoryManager
from rcp.runs.auto_research import (
    AutoResearchRunRequest,
    auto_research_exhaustion_signal,
    auto_research_wrapup_spec,
)
from rcp.runs.episodes.wrapup import begin_episode_report_wrapup
from rcp.storage import (
    AgentTaskRecord,
    AppStore,
    Artifact,
    AutoResearchStateRecord,
    EpisodeRecord,
    EpisodeReportRecord,
)
from tests.helpers import signed_in_client

from .helpers import authorized_human, create_named_app, wait_for_task, wait_until


def _sse(event: AgentEvent) -> str:
    return f"data: {event.model_dump_json()}\n\n"


def settling_auto_research_stream(stage: Path):
    async def stream(
        _project_id: str,
        kind: str,
        request: object,
        execution: AgentTaskExecution,
    ) -> AsyncIterator[str]:
        assert kind == "auto_research"
        assert isinstance(request, AutoResearchRunRequest)
        execution.checkpoint_stage("backend", str(stage))
        yield _sse(AgentEvent(event="session", session_id=f"session-{execution.operation_id}"))
        yield _sse(AgentEvent(event="done"))

    return stream


def exact_recovery_stream(stage: Path):
    async def stream(
        _project_id: str,
        kind: str,
        request: object,
        execution: AgentTaskExecution,
    ) -> AsyncIterator[str]:
        assert kind == "auto_research"
        assert isinstance(request, AutoResearchRunRequest)
        assert request.session_id == "recoverable-session"
        execution.checkpoint_stage("backend", str(stage))
        yield _sse(AgentEvent(event="session", session_id=request.session_id))
        yield _sse(AgentEvent(event="done"))

    return stream


def create_recoverable_auto_episode(
    store: AppStore,
    history: HistoryManager,
    project_id: str,
    *,
    episode_id: str,
    status: str,
    stage: Path,
    stage_machine_id: str = "backend",
) -> tuple[EpisodeRecord, AgentTaskRecord]:
    episode_id = str(
        uuid.UUID(bytes=hashlib.sha256(episode_id.encode("utf-8")).digest()[:16], version=4)
    )
    now = store.now()
    operation_id = f"{episode_id}-root"
    authorizer = authorized_human(store)
    graph_base_head = history.head_ref()
    graph_target = GraphTargetRef(kind="branch", branch_id=episode_id)
    history.create_branch(
        GraphBranchMetadata(
            branch_id=episode_id,
            episode_id=episode_id,
            project_id=project_id,
            base_head=graph_base_head,
            head=GraphHeadRef(
                target=graph_target,
                revision=graph_base_head.revision,
                transition_id=graph_base_head.transition_id,
            ),
            authorized_by=authorizer,
        )
    )
    run_request = AutoResearchRunRequest(
        episode_id=episode_id,
        role="orchestrator",
        actor_operation_id=operation_id,
        provider="codex",
        model="test-model",
        reasoning="medium",
        run_on="backend",
        run_truth_scope=["repo-a"],
        instruction="Recover the exact authorized turn.",
    )
    episode = EpisodeRecord(
        episode_id=episode_id,
        project_id=project_id,
        mode="auto_research",
        graph_target=graph_target,
        graph_base_head=graph_base_head,
        status="queued",
        invocation_ceiling=2,
        authorized_by=authorizer,
        created_at=now,
        updated_at=now,
    )
    root = AgentTaskRecord(
        operation_id=operation_id,
        project_id=project_id,
        episode_id=episode_id,
        graph_target=graph_target,
        kind="auto_research",
        status="queued",
        request=run_request.model_dump(mode="json"),
        created_at=now,
        updated_at=now,
        status_message="queued",
        authorized_by=authorizer,
        dispatch_authority=AgentDispatchAuthority(
            profile="orchestrator",
            task_contract="orchestrate",
            scope=AgentDispatchScope(
                run_truth_scope=["repo-a"],
                episode_id=episode_id,
                patch_kind="work",
            ),
        ),
    )
    episode, root = store.create_auto_research_episode_with_root_task(
        episode,
        AutoResearchStateRecord(
            episode_id=episode_id,
            starting_instruction="Recover the exact authorized turn.",
            created_at=now,
            updated_at=now,
        ),
        root,
    )
    store.checkpoint_agent_task(
        root.operation_id,
        native_session_id="recoverable-session",
        stage_machine_id=stage_machine_id,
        stage_root=str(stage),
    )
    if status == "failed":
        store.fail_agent_task(root.operation_id, "recoverable provider failure")
    elif status == "interrupted":
        store.interrupt_active_agent_tasks()
    elif status != "queued":
        raise ValueError(f"unsupported recoverable fixture status: {status}")
    root = store.agent_task(root.operation_id)
    assert root is not None and root.status == status
    return episode, root


def create_terminal_auto_episode(
    store: AppStore,
    history: HistoryManager,
    project_id: str,
    *,
    episode_id: str,
    invocation_ceiling: int = 2,
    starting_instruction: str | None = "Trace the strongest evidence.",
    report_html: str | None = None,
    report_error: str | None = None,
) -> tuple[EpisodeRecord, AgentTaskRecord, EpisodeReportRecord | None]:
    if (report_html is None) == (report_error is None):
        raise ValueError("provide exactly one report result")
    episode_id = str(
        uuid.UUID(bytes=hashlib.sha256(episode_id.encode("utf-8")).digest()[:16], version=4)
    )
    now = store.now()
    operation_id = f"{episode_id}-root"
    authorizer = authorized_human(store)
    graph_base_head = history.head_ref()
    graph_target = GraphTargetRef(kind="branch", branch_id=episode_id)
    history.create_branch(
        GraphBranchMetadata(
            branch_id=episode_id,
            episode_id=episode_id,
            project_id=project_id,
            base_head=graph_base_head,
            head=GraphHeadRef(
                target=graph_target,
                revision=graph_base_head.revision,
                transition_id=graph_base_head.transition_id,
            ),
            authorized_by=authorizer,
        )
    )
    run_request = AutoResearchRunRequest(
        episode_id=episode_id,
        role="orchestrator",
        actor_operation_id=operation_id,
        provider="codex",
        model="test-model",
        reasoning="medium",
        run_on="backend",
        run_truth_scope=["repo-a"],
        instruction=starting_instruction,
    )
    episode = EpisodeRecord(
        episode_id=episode_id,
        project_id=project_id,
        mode="auto_research",
        graph_target=graph_target,
        graph_base_head=graph_base_head,
        status="queued",
        invocation_ceiling=invocation_ceiling,
        authorized_by=authorizer,
        created_at=now,
        updated_at=now,
    )
    root = AgentTaskRecord(
        operation_id=operation_id,
        project_id=project_id,
        episode_id=episode_id,
        graph_target=graph_target,
        kind="auto_research",
        status="queued",
        request=run_request.model_dump(mode="json"),
        created_at=now,
        updated_at=now,
        status_message="queued",
        authorized_by=authorizer,
        dispatch_authority=AgentDispatchAuthority(
            profile="orchestrator",
            task_contract="orchestrate",
            scope=AgentDispatchScope(
                run_truth_scope=["repo-a"],
                episode_id=episode_id,
                patch_kind="work",
            ),
        ),
    )
    episode, root = store.create_auto_research_episode_with_root_task(
        episode,
        AutoResearchStateRecord(
            episode_id=episode_id,
            starting_instruction=starting_instruction,
            created_at=now,
            updated_at=now,
        ),
        root,
    )
    stage_root = f"/tmp/{episode_id}-stage"
    native_session_id = f"{episode_id}-session"
    store.checkpoint_agent_task(
        root.operation_id,
        native_session_id=native_session_id,
        stage_machine_id="backend",
        stage_root=stage_root,
    )
    store.complete_agent_task(root.operation_id, applied_revision=None, result={})
    root = store.agent_task(root.operation_id)
    assert root is not None

    signal = auto_research_exhaustion_signal(store, episode_id)
    admission = begin_episode_report_wrapup(
        store,
        auto_research_wrapup_spec(store, signal),
    )
    assert admission.task is not None
    allocation_operation_id = admission.task.operation_id
    attempt = store.allocate_episode_report_attempt(episode_id)

    report: EpisodeReportRecord | None = None
    if report_html is not None:
        stored = store.create_artifact(
            Artifact(
                artifact_id=hashlib.sha256(f"{episode_id}-report".encode()).hexdigest()[:24],
                project_id=project_id,
                supplier="episode_ending",
                supplier_id=episode_id,
                source_name="episode-report.html",
                media_type="text/html",
                created_at=store.now(),
                episode_id=episode_id,
                display_title=html_document_title(report_html),
                origin_operation_id=allocation_operation_id,
            ),
            data=report_html.encode(),
        )
        report = EpisodeReportRecord(
            report_id=f"{episode_id}-report",
            episode_id=episode_id,
            attempt_id=attempt.attempt_id,
            allocation_operation_id=allocation_operation_id,
            ending="exhausted",
            sha256=hashlib.sha256(report_html.encode("utf-8")).hexdigest(),
            artifact_id=stored.artifact_id,
            artifact_version_id=stored.current_version,
            created_at=store.now(),
        )
        store.finish_episode_report_ready(attempt.attempt_id, report)
    else:
        assert report_error is not None
        store.finish_episode_report_error(attempt.attempt_id, report_error)

    stored_episode = store.episode(episode_id)
    assert stored_episode is not None
    return stored_episode, root, report


def test_the_episode_wire_carries_a_setting_the_turn_provider_ignored(manifest, tmp_path) -> None:
    """Runs reads episode turns from this payload, so the note has to reach it.

    The task endpoints already export the note. An episode turn is the same kind
    of provider call, and it is listed by a different projection, so the wire it
    travels on is asserted here rather than assumed from the other one.
    """

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    tasks = app.state.background_tasks
    store = tasks.store
    stage = tmp_path / "auto-stage"
    stage.mkdir()
    tasks.stream = settling_auto_research_stream(stage)
    note = "Claude ignored the requested reasoning effort 'ultra' and ran at its own default."

    with signed_in_client(app) as client:
        started = client.post(
            f"/api/projects/{project_id}/episodes",
            json={
                "mode": "auto_research",
                "invocation_ceiling": 3,
                "starting_instruction": "Follow the contradictory evidence.",
            },
        )
        assert started.status_code == 202
        operation_id = started.json()["root_operation_id"]
        wait_for_task(store, operation_id, expect="succeeded")

        untroubled = client.get(f"/api/projects/{project_id}/episodes")
        assert untroubled.status_code == 200
        assert [task["degradation"] for task in untroubled.json()[0]["tasks"]] == [None]

        store.record_agent_task_receipt(
            operation_id,
            "provider_exit",
            {"return_code": 0, "degradation": note},
        )
        degraded = client.get(f"/api/projects/{project_id}/episodes")
        assert degraded.status_code == 200
        assert [task["degradation"] for task in degraded.json()[0]["tasks"]] == [note]


def test_episode_list_start_and_stop_use_only_the_canonical_surface(manifest, tmp_path) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    tasks = app.state.background_tasks
    store = tasks.store
    stage = tmp_path / "auto-stage"
    stage.mkdir()
    tasks.stream = settling_auto_research_stream(stage)

    with signed_in_client(app) as client:
        assert client.get(f"/api/projects/{project_id}/episodes").json() == []

        started = client.post(
            f"/api/projects/{project_id}/episodes",
            json={
                "mode": "auto_research",
                "invocation_ceiling": 3,
                "bulletin_enabled": False,
                "starting_instruction": "  Follow the contradictory evidence.  ",
            },
        )
        assert started.status_code == 202
        payload = started.json()
        assert payload["bulletin_enabled"] is False
        episode_id = payload["episode_id"]
        operation_id = payload["root_operation_id"]
        wait_for_task(store, operation_id, expect="succeeded")

        listed = client.get(
            f"/api/projects/{project_id}/episodes",
            params={"mode": "auto_research"},
        )
        assert listed.status_code == 200
        assert len(listed.json()) == 1
        current = listed.json()[0]
        assert current["episode_id"] == episode_id
        assert current["bulletin_enabled"] is False
        branch_id = payload["graph_target"]["branch_id"]
        assert branch_id == episode_id
        assert current["graph_target"] == {"kind": "branch", "branch_id": branch_id}
        assert current["graph_base_head"]["target"] == {"kind": "main", "branch_id": None}
        assert current["graph_branch"]["branch_id"] == branch_id
        assert current["graph_branch"]["episode_id"] == episode_id
        assert current["graph_branch"]["base_head"] == current["graph_base_head"]
        assert current["tasks"][0]["graph_target"] == current["graph_target"]
        assert current["starting_instruction"] == "Follow the contradictory evidence."
        assert current["budget"]["invocations_used"] == 1
        assert [task["kind"] for task in current["tasks"]] == ["auto_research"]
        assert current["report"] is None
        assert "campaign_id" not in current
        assert "reports" not in current

        legacy = client.post(
            f"/api/projects/{project_id}/campaigns",
            json={"invocation_ceiling": 3},
        )
        assert legacy.status_code in {404, 405}
        legacy_body = client.post(
            f"/api/projects/{project_id}/episodes",
            json={
                "mode": "auto_research",
                "invocation_ceiling": 3,
                "campaign_id": "legacy",
            },
        )
        assert legacy_body.status_code == 422

        stopped = client.post(f"/api/projects/{project_id}/episodes/{episode_id}/stop", json={})
        assert stopped.status_code == 200
        assert stopped.json()["status"] == "stopped"
        assert stopped.json()["ending"] == "stopped"
        assert stopped.json()["wrapup_state"] == "skipped"
        assert stopped.json()["wrapup_error"] is None
        assert stopped.json()["report"] is None
        assert stopped.json()["budget"]["invocations_used"] == 1
        assert store.episode(episode_id).stop_initiated_by == f"human:{store.local_owner.user_id}"
        assert all(
            task.kind != "episode_report"
            for task in store.episode_tasks(episode_id, include_hidden=True)
        )


@pytest.mark.parametrize(
    ("status", "action"),
    [("failed", "retry"), ("interrupted", "resume"), ("interrupted", "retry")],
)
def test_stopping_episode_recovery_controls_execute_exact_allocation(
    manifest,
    tmp_path,
    monkeypatch,
    status: str,
    action: str,
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    tasks = app.state.background_tasks
    store = tasks.store
    stage = tmp_path / f"{status}-{action}-stage"
    stage.mkdir()
    tasks.stream = exact_recovery_stream(stage)
    service = app.state.catalog.open(project_id)
    monkeypatch.setattr(
        service.launcher,
        "readiness",
        lambda login, **_kwargs: ProviderReadiness(
            provider=login.provider,
            installed=True,
            authenticated=True,
            path_state="resolved",
        ),
    )

    with signed_in_client(app) as client:
        episode, root = create_recoverable_auto_episode(
            store,
            service.history,
            project_id,
            episode_id=f"{status}-{action}",
            status=status,
            stage=stage,
        )
        stopped = client.post(
            f"/api/projects/{project_id}/episodes/{episode.episode_id}/stop", json={}
        )
        assert stopped.status_code == 200, stopped.text
        projected_root = next(
            task for task in stopped.json()["tasks"] if task["operation_id"] == root.operation_id
        )
        assert projected_root[f"can_{action}"] is True
        assert projected_root["can_pause"] is False

        recovered = client.post(
            f"/api/projects/{project_id}/tasks/{root.operation_id}/{action}", json={}
        )
        assert recovered.status_code == 202, recovered.text
        child_id = recovered.json()["operation_id"]
        child = wait_for_task(store, child_id, expect="succeeded")
        wait_until(
            lambda: (
                current
                if (current := store.episode(episode.episode_id)) is not None
                and current.status == "stopped"
                else None
            ),
            detail="exact Stop-fenced recovery did not settle its episode",
        )

    assert child.parent_operation_id == root.operation_id
    assert child.native_session_id == root.native_session_id == "recoverable-session"
    assert child.stage_root == root.stage_root == str(stage)
    allocation = store.auto_research_invocation(child.operation_id)
    assert allocation is not None
    assert allocation.allocation_operation_id == root.operation_id
    assert store.episode_budget_meter(episode.episode_id).invocations_used == 1
    assert store.episode_report(episode.episode_id) is None


@pytest.mark.parametrize(
    ("status", "action"),
    [("failed", "retry"), ("interrupted", "resume")],
)
def test_stopping_episode_remote_outage_preserves_recovery(
    manifest,
    tmp_path,
    monkeypatch,
    status: str,
    action: str,
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    store = app.state.background_tasks.store
    stage = tmp_path / f"remote-{action}-stage"
    stage.mkdir()
    monkeypatch.setattr(
        "rcp.runs.auto_research_admission.RemoteRunStage.directory_exists",
        lambda _stage, _root: None,
    )

    with signed_in_client(app) as client:
        episode, root = create_recoverable_auto_episode(
            store,
            app.state.catalog.open(project_id).history,
            project_id,
            episode_id=f"remote-{action}",
            status=status,
            stage=stage,
            stage_machine_id=store.create_space_machine(
                name="Worker", host="worker.example", os_account=""
            ).machine_id,
        )
        stopped = client.post(
            f"/api/projects/{project_id}/episodes/{episode.episode_id}/stop", json={}
        )
        assert stopped.status_code == 200, stopped.text

        unavailable = client.post(
            f"/api/projects/{project_id}/tasks/{root.operation_id}/{action}", json={}
        )

    assert unavailable.status_code == 503, unavailable.text
    assert unavailable.json() == {
        "detail": (
            "The saved provider workspace could not be checked because its remote "
            "infrastructure is unavailable."
        )
    }
    current = store.episode(episode.episode_id)
    assert current is not None and current.status == "stopping"
    assert current.stop_settled_at is None
    assert store.auto_research_task_recovery_child(root.operation_id) is None
    preserved = store.agent_task(root.operation_id)
    assert preserved is not None
    assert preserved.can_resume is (action == "resume")
    assert preserved.can_retry is True
    assert "auto_research_recovery_abandoned" not in {
        receipt.category for receipt in store.agent_task_receipts(root.operation_id)
    }


@pytest.mark.parametrize(
    "unusable",
    [
        "missing_stage",
        "missing_remote_stage",
        "clean_session",
    ],
)
def test_stopping_episode_unusable_checkpoint_is_abandoned_and_settled(
    manifest,
    tmp_path,
    monkeypatch,
    unusable: str,
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    store = app.state.background_tasks.store
    stage = tmp_path / f"{unusable}-stage"
    if unusable == "clean_session":
        stage.mkdir()
    if unusable == "missing_remote_stage":
        monkeypatch.setattr(
            "rcp.runs.auto_research_admission.RemoteRunStage.directory_exists",
            lambda _stage, _root: False,
        )

    with signed_in_client(app) as client:
        episode, root = create_recoverable_auto_episode(
            store,
            app.state.catalog.open(project_id).history,
            project_id,
            episode_id=unusable,
            status="failed",
            stage=stage,
            stage_machine_id=(
                store.create_space_machine(
                    name="Worker", host="worker.example", os_account=""
                ).machine_id
                if unusable == "missing_remote_stage"
                else "backend"
            ),
        )
        if unusable == "clean_session":
            store.record_agent_task_receipt(
                root.operation_id,
                "continuation_context_unavailable",
                {"retry_required": True},
            )
        stopped = client.post(
            f"/api/projects/{project_id}/episodes/{episode.episode_id}/stop", json={}
        )
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["status"] == "stopping"

        refused = client.post(
            f"/api/projects/{project_id}/tasks/{root.operation_id}/retry", json={}
        )

    assert refused.status_code == 409, refused.text
    assert "cannot start a fresh provider session" in refused.json()["detail"]
    settled = store.episode(episode.episode_id)
    assert settled is not None
    assert settled.status == "stopped"
    assert settled.ending == "stopped"
    assert settled.stop_settled_at is not None
    assert store.auto_research_task_recovery_child(root.operation_id) is None
    assert "auto_research_recovery_abandoned" in {
        receipt.category for receipt in store.agent_task_receipts(root.operation_id)
    }


def test_stopping_episode_known_failure_precedes_remote_retry_probes(
    manifest,
    tmp_path,
    monkeypatch,
) -> None:
    """Counts retry admission probes, not unrelated asynchronous startup warming."""
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    monkeypatch.setattr(app.state.catalog, "provider_targets", lambda: [])
    project_id = app.state.default_project_id
    assert project_id is not None
    service = app.state.catalog.open(project_id)
    host = "worker.example"
    store = app.state.background_tasks.store
    worker = store.create_space_machine(name="Worker", host=host, os_account="")
    stage = tmp_path / "remote-known-failure-stage"
    stage.mkdir()

    with signed_in_client(app) as client:
        episode, root = create_recoverable_auto_episode(
            store,
            service.history,
            project_id,
            episode_id="known-failure-remote-outage",
            status="failed",
            stage=stage,
            stage_machine_id=worker.machine_id,
        )
        store.record_agent_task_receipt(
            root.operation_id,
            "continuation_context_unavailable",
            {"retry_required": True},
        )
        request = AutoResearchRunRequest.model_validate(root.request)
        assert request.run_on == "backend"
        assert root.stage_machine_id == worker.machine_id
        stage_probes: list[str] = []
        readiness_probes: list[str] = []

        def unreachable_remote_stage(_stage, _root):
            stage_probes.append(host)
            raise OSError("host unreachable")

        def unreachable_readiness(*_args, **_kwargs):
            readiness_probes.append(host)
            raise OSError("host unreachable")

        monkeypatch.setattr(
            "rcp.runs.auto_research_admission.RemoteRunStage.directory_exists",
            unreachable_remote_stage,
        )
        monkeypatch.setattr(service.launcher, "readiness", unreachable_readiness)
        stopped = client.post(
            f"/api/projects/{project_id}/episodes/{episode.episode_id}/stop", json={}
        )
        assert stopped.status_code == 200, stopped.text

        refused = client.post(
            f"/api/projects/{project_id}/tasks/{root.operation_id}/retry", json={}
        )

    assert refused.status_code == 409, refused.text
    assert stage_probes == []
    assert readiness_probes == []
    settled = store.episode(episode.episode_id)
    assert settled is not None and settled.status == "stopped"
    assert settled.stop_settled_at is not None
    assert "auto_research_recovery_abandoned" in {
        receipt.category for receipt in store.agent_task_receipts(root.operation_id)
    }


def test_retry_stop_during_missing_remote_stage_probe_abandons_and_settles(
    manifest,
    tmp_path,
    monkeypatch,
) -> None:
    """The race is in the stage probe; the fictional host's dependency check is not."""
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    store = app.state.background_tasks.store
    stage = tmp_path / "remote-stop-race-stage"
    stage.mkdir()
    probe_started = threading.Event()
    release_probe = threading.Event()

    def missing_remote_stage(_stage, _root):
        probe_started.set()
        assert release_probe.wait(timeout=2)
        return False

    monkeypatch.setattr(
        "rcp.runs.auto_research_admission.RemoteRunStage.directory_exists",
        missing_remote_stage,
    )
    monkeypatch.setattr(app.state.dependency_checker, "launch_refusal", lambda _host: None)

    with signed_in_client(app) as client:
        episode, root = create_recoverable_auto_episode(
            store,
            app.state.catalog.open(project_id).history,
            project_id,
            episode_id="remote-stage-stop-race",
            status="failed",
            stage=stage,
            stage_machine_id=store.create_space_machine(
                name="Worker", host="worker.example", os_account=""
            ).machine_id,
        )
        store.schedule_auto_research_task_recovery(
            root.operation_id,
            failure_kind="provider",
            retry_mode="blocked",
            diagnostic="The provider failed the same way twice.",
        )
        retry_url = f"/api/projects/{project_id}/tasks/{root.operation_id}/retry"
        stop_url = f"/api/projects/{project_id}/episodes/{episode.episode_id}/stop"
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                retry = executor.submit(client.post, retry_url, json={})
                assert probe_started.wait(timeout=2)
                stopped = client.post(stop_url, json={})
                assert stopped.status_code == 200, stopped.text
                assert stopped.json()["status"] == "stopping"
                release_probe.set()
                refused = retry.result(timeout=2)
        finally:
            release_probe.set()

    assert refused.status_code == 409, refused.text
    settled = store.episode(episode.episode_id)
    assert settled is not None and settled.status == "stopped"
    assert settled.stop_settled_at is not None
    assert store.auto_research_task_recovery_child(root.operation_id) is None
    assert "auto_research_recovery_abandoned" in {
        receipt.category for receipt in store.agent_task_receipts(root.operation_id)
    }


def test_clean_retry_stop_during_final_admission_abandons_and_settles(
    manifest,
    tmp_path,
    monkeypatch,
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    tasks = app.state.background_tasks
    store = tasks.store
    service = app.state.catalog.open(project_id)
    stage = tmp_path / "clean-retry-stop-race-stage"
    stage.mkdir()
    admission_started = threading.Event()
    release_admission = threading.Event()
    create_and_spawn = tasks._create_and_spawn

    def blocked_create_and_spawn(*args, **kwargs):
        admission_started.set()
        assert release_admission.wait(timeout=2)
        return create_and_spawn(*args, **kwargs)

    monkeypatch.setattr(tasks, "_create_and_spawn", blocked_create_and_spawn)
    monkeypatch.setattr(
        service.launcher,
        "readiness",
        lambda login, **_kwargs: ProviderReadiness(
            provider=login.provider,
            installed=True,
            authenticated=True,
            path_state="resolved",
        ),
    )

    with signed_in_client(app) as client:
        episode, root = create_recoverable_auto_episode(
            store,
            service.history,
            project_id,
            episode_id="clean-retry-stop-race",
            status="failed",
            stage=stage,
        )
        store.schedule_auto_research_task_recovery(
            root.operation_id,
            failure_kind="provider",
            retry_mode="blocked",
            diagnostic="The provider failed the same way twice.",
        )
        store.record_agent_task_receipt(
            root.operation_id,
            "continuation_context_unavailable",
            {"retry_required": True},
        )
        retry_url = f"/api/projects/{project_id}/tasks/{root.operation_id}/retry"
        stop_url = f"/api/projects/{project_id}/episodes/{episode.episode_id}/stop"
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                retry = executor.submit(client.post, retry_url, json={})
                assert admission_started.wait(timeout=2)
                stopped = client.post(stop_url, json={})
                assert stopped.status_code == 200, stopped.text
                assert stopped.json()["status"] == "stopping"
                release_admission.set()
                refused = retry.result(timeout=2)
        finally:
            release_admission.set()

    assert refused.status_code == 409, refused.text
    settled = store.episode(episode.episode_id)
    assert settled is not None and settled.status == "stopped"
    assert settled.stop_settled_at is not None
    assert store.auto_research_task_recovery_child(root.operation_id) is None
    assert "auto_research_recovery_abandoned" in {
        receipt.category for receipt in store.agent_task_receipts(root.operation_id)
    }


@pytest.mark.parametrize("order", ["stop_then_pause", "pause_then_stop"])
def test_episode_pause_endpoint_obeys_the_atomic_stop_ordering(
    manifest,
    tmp_path,
    order: str,
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    store = app.state.background_tasks.store
    stage = tmp_path / "pause-order-stage"
    stage.mkdir()

    with signed_in_client(app) as client:
        episode, root = create_recoverable_auto_episode(
            store,
            app.state.catalog.open(project_id).history,
            project_id,
            episode_id=order,
            status="queued",
            stage=stage,
        )
        pause_url = f"/api/projects/{project_id}/tasks/{root.operation_id}/pause"
        stop_url = f"/api/projects/{project_id}/episodes/{episode.episode_id}/stop"
        if order == "stop_then_pause":
            stopped = client.post(stop_url, json={})
            paused = client.post(pause_url, json={})
            assert stopped.status_code == 200, stopped.text
            assert paused.status_code == 409, paused.text
            assert "parent episode is stopping or ended" in paused.json()["detail"]
            task = store.agent_task(root.operation_id)
            assert task is not None and task.status == "queued"
        else:
            paused = client.post(pause_url, json={})
            stopped = client.post(stop_url, json={})
            assert paused.status_code == 202, paused.text
            assert paused.json()["status"] == "paused"
            assert stopped.status_code == 200, stopped.text
            assert stopped.json()["status"] == "stopping"


def test_exact_episode_query_reaches_a_parent_beyond_the_interleaved_list_bound(
    manifest, tmp_path
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    store = app.state.background_tasks.store
    as_of = datetime.now(UTC)
    target_id = str(uuid.uuid4())
    rows = [
        (
            target_id,
            project_id,
            "auto_research",
            None,
            "completed",
            (as_of - timedelta(hours=2)).isoformat(),
        )
    ]
    for index in range(60):
        mode = "auto_research" if index % 2 == 0 else "experiment_loop"
        rows.append(
            (
                str(uuid.uuid4()),
                project_id,
                mode,
                f"experiment/{index}" if mode == "experiment_loop" else None,
                "completed",
                (as_of - timedelta(minutes=index)).isoformat(),
            )
        )
    with store.connection() as connection:
        connection.executemany(
            """
            INSERT INTO episodes (
                episode_id, project_id, mode, control_node_id, status,
                invocation_ceiling, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 1, ?, ?)
            """,
            [(*row, row[-1]) for row in rows],
        )

    client = signed_in_client(app)
    bounded = client.get(f"/api/projects/{project_id}/episodes")
    exact = client.get(
        f"/api/projects/{project_id}/episodes",
        params={"mode": "auto_research", "episode_id": target_id},
    )

    assert bounded.status_code == 200, bounded.text
    assert len(bounded.json()) == 50
    assert target_id not in {episode["episode_id"] for episode in bounded.json()}
    assert exact.status_code == 200, exact.text
    assert [episode["episode_id"] for episode in exact.json()] == [target_id]


def test_an_experiment_loop_reads_empty_mail_and_takes_mail_only_while_running(
    manifest, tmp_path
) -> None:
    """Runs reads every episode with its mail, so a loop's empty inbox is not an error."""
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    store = app.state.background_tasks.store
    episode_id = str(uuid.uuid4())
    now = datetime.now(UTC).isoformat()
    with store.connection() as connection:
        connection.execute(
            """
            INSERT INTO episodes (
                episode_id, project_id, mode, control_node_id, status,
                invocation_ceiling, created_at, updated_at
            ) VALUES (?, ?, 'experiment_loop', 'experiment/loop', 'running', 1, ?, ?)
            """,
            (episode_id, project_id, now, now),
        )
    client = signed_in_client(app)
    route = f"/api/projects/{project_id}/episodes/{episode_id}/messages"

    inbox = client.get(route)
    sent = client.post(route, json={"body": "Hello"})

    assert inbox.status_code == 200, inbox.text
    assert inbox.json() == []
    assert sent.status_code == 201, sent.text
    store.end_episode_without_report(episode_id, ending="failed")
    late = client.post(route, json={"body": "Too late"})
    assert late.status_code == 409, late.text
    assert late.json()["detail"]["code"] == "episode_not_running"


def test_episode_mail_is_durable_when_immediate_delivery_fails(
    manifest,
    tmp_path,
    monkeypatch,
) -> None:
    """The transport is down for everyone: the route and the background reconcile sweeps bind the
    helper separately, and patching one name left the sweeps delivering for real.
    """
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    tasks = app.state.background_tasks
    store = tasks.store
    stage = tmp_path / "auto-stage"
    stage.mkdir()
    tasks.stream = settling_auto_research_stream(stage)

    def delivery_is_temporarily_unavailable(*_args, **_kwargs):
        raise RuntimeError("delivery transport is unavailable")

    for binding in (
        "rcp.api.episode_routes.deliver_pending_auto_research_mail",
        "rcp.runs.auto_research_delivery.deliver_pending_auto_research_mail",
    ):
        monkeypatch.setattr(binding, delivery_is_temporarily_unavailable)

    with signed_in_client(app) as client:
        started = client.post(
            f"/api/projects/{project_id}/episodes",
            json={"mode": "auto_research", "invocation_ceiling": 3},
        )
        assert started.status_code == 202
        episode_id = started.json()["episode_id"]
        wait_for_task(store, started.json()["root_operation_id"], expect="succeeded")

        sent = client.post(
            f"/api/projects/{project_id}/episodes/{episode_id}/messages",
            json={"body": "  What remains uncertain?  "},
        )
        assert sent.status_code == 201
        assert sent.json()["episode_id"] == episode_id
        assert sent.json()["body"] == "What remains uncertain?"
        assert sent.json()["delivered_at"] is None
        assert sent.json()["delivery_operation_id"] is None

        inbox = client.get(f"/api/projects/{project_id}/episodes/{episode_id}/messages")
        assert inbox.status_code == 200
        assert inbox.json() == [sent.json()]

        blank = client.post(
            f"/api/projects/{project_id}/episodes/{episode_id}/messages",
            json={"body": " \n "},
        )
        assert blank.status_code == 422


def test_episode_report_preview_is_singular_and_sandboxed(manifest, tmp_path) -> None:
    """Reports use the same comment shell and admission checks as other artifacts."""
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    store = app.state.background_tasks.store
    html = (
        "<article class='report'><h1>Episode report</h1>"
        "<figure><svg aria-label='Evidence map'></svg></figure></article>"
    )
    episode, root, report = create_terminal_auto_episode(
        store,
        app.state.catalog.open(project_id).history,
        project_id,
        episode_id="reported-episode",
        report_html=html,
    )
    assert report is not None

    url = f"/api/projects/{project_id}/episodes/{episode.episode_id}/report/content"
    legacy_preview_url = f"/api/projects/{project_id}/episodes/{episode.episode_id}/report/preview"
    viewer_url = f"/api/projects/{project_id}/episodes/{episode.episode_id}/report/viewer"
    with signed_in_client(app) as client:
        listed = client.get(f"/api/projects/{project_id}/episodes")
        assert listed.status_code == 200
        payload = listed.json()[0]
        assert payload["report"] == {
            "report_id": report.report_id,
            "ending": "exhausted",
            "created_at": report.created_at,
        }
        assert [task["operation_id"] for task in payload["tasks"]] == [root.operation_id]
        assert all(task["kind"] != "episode_report" for task in payload["tasks"])
        assert "reports" not in payload
        assert "report_attempts_used" not in payload

        preview = client.get(url, headers={"accept-encoding": "identity"})
        head = client.head(url)
        legacy_preview = client.get(legacy_preview_url)
        viewer = client.get(viewer_url)

    assert preview.status_code == head.status_code == 200
    assert preview.content
    assert b"nav.reader-toc" in preview.content
    assert head.content == b""
    expected_length = str(len(preview.content))
    assert preview.headers["content-length"] == expected_length
    assert head.headers["content-length"] == expected_length
    for response in (preview, head):
        assert response.headers["content-type"] == "text/html; charset=utf-8"
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert "default-src 'none'" in response.headers["content-security-policy"]
        assert "frame-src 'self'" in response.headers["content-security-policy"]
    assert 'sandbox="allow-scripts"' in preview.text
    assert "allow-top-navigation" not in preview.text
    assert "rcp-result-view-gesture" not in preview.text
    assert "connect-src &amp;#x27;none&amp;#x27;" in preview.text
    assert viewer.status_code == 200
    assert "rcp-artifact-context" not in viewer.text
    assert 'id="comments-root"' in viewer.text
    assert "RcpComments.mountViewer" in viewer.text
    assert "rcp-artifact-selection-enable" in viewer.text
    assert 'id="keep"' not in viewer.text
    assert 'id="save"' not in viewer.text
    assert 'id="state"' not in viewer.text
    assert legacy_preview.status_code == 200
    assert url in legacy_preview.text
    with signed_in_client(app) as client:
        assert client.head(legacy_preview_url).content == b""


def test_report_save_is_retired_without_repository_writes(manifest, tmp_path) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    store = app.state.background_tasks.store
    episode, _, report = create_terminal_auto_episode(
        store,
        app.state.catalog.open(project_id).history,
        project_id,
        episode_id="retired-save",
        report_html="<article class='report'><h1>Retrospective</h1></article>",
    )
    with signed_in_client(app) as client:
        assert (
            client.post(
                f"/api/projects/{project_id}/episodes/{episode.episode_id}/report/save", json={}
            ).status_code
            == 405
        )
        download = client.get(f"/api/projects/{project_id}/artifacts/{report.artifact_id}/download")
    assert download.status_code == 200
    assert download.content.endswith(store.read_artifact_bytes(report.artifact_id))
    assert b"installReportReader" in download.content
    assert not (manifest.path.parent.parent / "artifacts").exists()


def test_episode_list_keeps_every_auto_research_chain_current_member(manifest, tmp_path) -> None:
    """The chain's current member stays listed, even on an archived branch, while its older root
    need not.
    """
    from rcp.api.episodes import listed_episodes

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    store = app.state.background_tasks.store
    as_of = datetime.now(UTC)
    root_id = str(uuid.uuid4())
    branch_id = str(uuid.uuid4())
    branch = json.dumps({"kind": "branch", "branch_id": branch_id})
    base = json.dumps({"target": {"kind": "main"}, "revision": 0})
    current_id = str(uuid.uuid4())
    rows = [
        (root_id, "auto_research", branch, base, None, (as_of - timedelta(hours=3)).isoformat()),
        (
            current_id,
            "auto_research",
            branch,
            base,
            root_id,
            (as_of - timedelta(hours=2)).isoformat(),
        ),
    ]
    rows += [
        (
            str(uuid.uuid4()),
            "auto_research",
            '{"kind": "main"}',
            None,
            None,
            (as_of - timedelta(minutes=i)).isoformat(),
        )
        for i in range(60)
    ]
    with store.connection() as connection:
        connection.executemany(
            """
            INSERT INTO episodes (
                episode_id, project_id, mode, control_node_id, status, graph_target_json,
                graph_base_head_json, continues_episode_id, invocation_ceiling,
                created_at, updated_at
            ) VALUES (?, ?, ?, NULL, 'completed', ?, ?, ?, 1, ?, ?)
            """,
            [(row[0], project_id, *row[1:], row[-1]) for row in rows],
        )
    store.create_graph_branch(
        project_id=project_id,
        branch_id=branch_id,
        owner_episode_id=root_id,
        parent_head=GraphHeadRef(revision=0),
        created_by=f"orchestrator:{root_id}",
    )

    listed = {episode.episode_id for episode in listed_episodes(store, project_id)}
    assert len(listed) == 51
    assert current_id in listed
    assert root_id not in listed

    store.set_branch_archived(project_id, branch_id, archived=True)
    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET status = 'running' WHERE episode_id = ?", (current_id,)
        )
    assert current_id in {episode.episode_id for episode in listed_episodes(store, project_id)}


@pytest.mark.parametrize(
    ("ending", "recommendation"), [("completed", "none"), ("failed", "review")]
)
def test_a_deleted_episode_report_keeps_its_lineage_row(
    manifest, tmp_path, ending, recommendation
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    assert project_id is not None
    store = app.state.background_tasks.store
    episode, _root, report = create_terminal_auto_episode(
        store,
        app.state.catalog.open(project_id).history,
        project_id,
        episode_id="deleted-report-episode",
        report_html="<h1>Report</h1>",
    )
    assert report is not None
    store.keep_artifact(report.artifact_id)
    from rcp.api.history import _history_episode_decoration

    with store.connection() as connection:
        connection.execute(
            "UPDATE episodes SET status = ?, ending = ? WHERE episode_id = ?",
            (ending, ending, episode.episode_id),
        )
    url = f"/api/projects/{project_id}/artifacts/{report.artifact_id}"
    episode_url = f"/api/projects/{project_id}/episodes/{episode.episode_id}"
    with signed_in_client(app) as client:
        assert (
            client.get(f"/api/projects/{project_id}/episodes").json()[0]["recommendation"]
            == "open_report"
        )
        saved = client.get(f"/api/projects/{project_id}/artifacts").json()
        assert next(item for item in saved if item["id"].startswith("report:"))["can_delete"]
        assert client.delete(url).status_code == 204
        assert client.get(f"{url}/state").status_code == 410
        payload = client.get(f"/api/projects/{project_id}/episodes").json()[0]
        assert payload["report"] is None
        assert payload["recommendation"] == recommendation
        decoration = _history_episode_decoration(store, project_id, episode.episode_id)
        assert decoration is not None and decoration.report is None
        artifacts = client.get(f"/api/projects/{project_id}/artifacts").json()
        assert not any(item["id"].startswith("report:") for item in artifacts)
        for route in ("viewer", "content"):
            assert client.get(f"{episode_url}/report/{route}").status_code == 404
    snapshots = store.auto_research_space_run_projection_snapshots(
        {project_id}, completed_since=episode.created_at
    )
    assert not next(s for s in snapshots if s.episode.episode_id == episode.episode_id).has_report
    assert store.episode_report(episode.episode_id) is None
    lineage = store.episode_report(episode.episode_id, include_deleted=True)
    assert lineage is not None and lineage.deleted_at is not None
    assert lineage.model_copy(update={"deleted_at": None}) == report


def test_episode_report_viewer_returns_gone_when_the_artifact_disappears(
    manifest, tmp_path, monkeypatch
):
    """A Delete lands between the report read and the artifact read."""
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    project_id = app.state.default_project_id
    episode, _, _ = create_terminal_auto_episode(
        store,
        app.state.catalog.open(project_id).history,
        project_id,
        episode_id="unavailable-report",
        report_html="<h1>Report</h1>",
    )

    monkeypatch.setattr(store, "artifact", lambda _artifact_id: None)
    url = f"/api/projects/{project_id}/episodes/{episode.episode_id}/report/viewer"
    with signed_in_client(app) as client:
        assert client.get(url).status_code == 410
