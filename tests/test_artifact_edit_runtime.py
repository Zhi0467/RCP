from __future__ import annotations

import hashlib
import threading
import uuid
from pathlib import Path

import pytest

from rcp.agents import AgentEvent, AgentProcessControl
from rcp.agents.prompts import _invoked_package_section
from rcp.background import AgentTaskExecution
from rcp.machine_cards import BACKEND_MACHINE_ID
from rcp.runs.session_master import record_session_master
from rcp.runs.tasks.artifact_edit import stream_artifact_edit_run
from rcp.service import RunRequest
from rcp.skill_registry import official_registry
from rcp.storage import AgentTaskRecord, AppStore
from rcp.transport import StateUnavailable
from tests.helpers import signed_in_client

from .helpers import create_named_app, fabricated_authorizer
from .test_unified_artifacts import _publish_artifact, _stored_artifact


def _skill_invocation(path):
    package = official_registry().package("skill", "graph-audit")
    return _invoked_package_section(
        [
            {
                "id": package.id,
                "kind": package.kind,
                "label": package.label,
                "version": package.version,
                "path": str(path),
            }
        ]
    )


def _setup(manifest, tmp_path):
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    source = _stored_artifact(app, "origin", "chart.html", b"<p>original</p>")
    base = _publish_artifact(store, source.artifact_id, b"<p>base</p>")
    stage = tmp_path / "data" / "run-stage" / "stage"
    workspace = stage / "workspace"
    workspace.mkdir(parents=True)
    origin_request = RunRequest(
        provider="codex",
        reasoning="medium",
        model="",
        run_on=BACKEND_MACHINE_ID,
        chat_scope="project",
        chat_id="chat-edit",
        message="Create chart",
        mode="discuss",
        session_id="native-session",
    )
    now = store.now()
    store.create_agent_task(
        AgentTaskRecord(
            operation_id="origin",
            project_id=app.state.default_project_id,
            kind="project_chat",
            status="succeeded",
            request=origin_request.model_dump(mode="json"),
            native_session_id="native-session",
            stage_root=str(stage),
            created_at=now,
            updated_at=now,
            status_message="Done",
        )
    )
    store.record_chat_stage_layout("origin", stage_root=str(stage), workspace_root=str(workspace))
    request = origin_request.model_copy(update={"message": "Update the chart"})
    request = RunRequest.model_validate(
        {
            **request.model_dump(mode="json"),
            "artifact_context": {"operation_id": "origin", "artifact_id": source.artifact_id},
            "artifact_edit": {
                "artifact_id": source.artifact_id,
                "base_version": base.version_id,
                "source_name": source.name,
                "media_type": source.media_type,
                "operation_id": "edit",
                "staged_scope_id": "edit",
                "origin_operation_id": "origin",
                "launch_kind": "revoking",
                "stage_root": str(stage),
            },
        }
    )
    tasks = app.state.background_tasks
    tasks.admit_provider_task = lambda *_args, **_kwargs: None
    tasks._spawn_record = lambda record, *_args, **_kwargs: record
    record = tasks.start(
        app.state.default_project_id,
        "artifact_edit",
        request,
        authorized_by=fabricated_authorizer("Editor"),
    )
    assert record.kind == "artifact_edit" and record.native_session_id == request.session_id
    assert record.stage_root == str(stage)
    assert record.request["artifact_edit"] == request.artifact_edit.model_dump(mode="json")
    store.mark_agent_task_running(record.operation_id)
    execution = AgentTaskExecution(
        operation_id="edit",
        store=store,
        control=AgentProcessControl(),
        stage_root=str(stage),
    )
    return app, request, execution, source, workspace


def _edit_request(request, **changes):
    return request.model_copy(
        update={
            "artifact_edit": request.artifact_edit.model_copy(update=changes),
        }
    )


def _edit_execution(execution, request, operation_id, **changes):
    record = execution.store.agent_task(execution.operation_id).model_copy(
        update={
            "operation_id": operation_id,
            "request": request.model_dump(mode="json"),
            **changes,
        }
    )
    execution.store.create_artifact_edit_task(record)
    return AgentTaskExecution(
        operation_id=operation_id,
        store=execution.store,
        control=AgentProcessControl(),
        stage_root=record.stage_root,
    )


def _stage(app, request, execution, workspace):
    from rcp.runs.chat import _prepare_local_artifact_directory, stage_artifact_context
    from rcp.runs.session_artifacts import run_edits, sync_session_artifacts

    directory = _prepare_local_artifact_directory(workspace, execution.operation_id, reuse=False)
    staged = stage_artifact_context(
        app.state.service,
        request,
        execution,
        local_stage=workspace.parent,
        remote_stage=None,
        edit_paths=sync_session_artifacts(
            execution, run_edits(execution, request), directory, None
        ),
    )
    return directory, staged


def _finalize(app, request, execution, directory):
    from rcp.runs.session_artifacts import publish_session_artifacts, run_edits

    return publish_session_artifacts(
        execution,
        run_edits(execution, request),
        directory,
        None,
        artifacts=[],
        service=app.state.service,
    )


class _EditLauncher:
    def __init__(
        self,
        *,
        before_edit=None,
        fail=False,
        session="native-session",
        late_event=None,
        scope="edit",
    ):
        self.before_edit = before_edit
        self.fail = fail
        self.session = session
        self.late_event = late_event
        self.scope = scope
        self.calls = []
        self.prompts = []
        self.before = []

    async def stream(self, provider, prompt, **kwargs):
        self.calls.append((provider, kwargs))
        self.prompts.append(prompt)
        turns = Path(kwargs["cwd"]) / "turns"
        target = turns / "origin" / "artifacts" / "chart.html"
        self.before.append(target.read_bytes())
        if self.before_edit:
            self.before_edit()
        target.write_bytes(b"<p>edited</p>")
        (turns / self.scope / "artifacts" / "extra.txt").write_text("additional artifact")
        yield AgentEvent(event="session", session_id=self.session)
        if self.fail == "no_result":
            return
        if self.fail:
            yield AgentEvent(event="error", text="Provider failed")
            return
        yield AgentEvent(event="answer", text="Updated the chart.")
        if self.late_event:
            yield AgentEvent(event=self.late_event, text="Interrupted after answer")
        yield AgentEvent(event="done")


async def _run(app, request, execution, launcher, tmp_path):
    return [
        AgentEvent.model_validate_json(frame.removeprefix("data: ").strip())
        async for frame in stream_artifact_edit_run(
            app.state.service,
            launcher,
            request,
            tmp_path / "data",
            execution,
        )
    ]


@pytest.mark.parametrize("undo", [False, True])
@pytest.mark.asyncio
async def test_revoking_edit_uses_recorded_workspace_and_publishes_cas(
    manifest,
    tmp_path,
    undo,
):
    app, request, execution, source, workspace = _setup(manifest, tmp_path)
    store = execution.store
    (workspace / "patch.json").write_text("stale patch")
    launcher = _EditLauncher(
        before_edit=(lambda: store.undo_artifact(source.artifact_id)) if undo else None
    )
    events = await _run(app, request, execution, launcher, tmp_path)
    assert not any(event.event == "error" for event in events)
    assert events[-1].event == "done"
    assert launcher.before == [b"<p>base</p>"]
    kwargs = launcher.calls[0][1]
    assert kwargs["cwd"] == workspace
    assert kwargs["capability"] == "discuss"
    assert kwargs["write_dirs"] == []
    assert kwargs["write_scope"] is None
    assert workspace.parent / "inputs" in kwargs["read_dirs"]
    assert list((workspace.parent / "inputs").glob("rcp-skills-*/skill/*/SKILL.md"))
    assert not (workspace / "patch.json").exists()
    assert store.agent_task_contract("edit", "session_master") is None
    artifacts = [event.artifact for event in events if event.event == "artifact"]
    assert len(artifacts) == 2
    edited = next(artifact for artifact in artifacts if artifact.name != "extra.txt")
    assert (edited.artifact_id == source.artifact_id) is not undo
    assert store.read_artifact_bytes(source.artifact_id) == (
        b"<p>original</p>" if undo else b"<p>edited</p>"
    )
    assert store.read_artifact_bytes(edited.artifact_id) == b"<p>edited</p>"
    from rcp.api.tasks import _read_agent_artifact_bytes

    store.complete_agent_task(
        "edit",
        applied_revision=None,
        result={"artifacts": [artifact.model_dump(mode="json") for artifact in artifacts]},
    )
    for artifact in artifacts:
        _, data = _read_agent_artifact_bytes(
            store, app.state.default_project_id, "edit", artifact.artifact_id, "download"
        )
        assert data == store.read_artifact_bytes(artifact.artifact_id)


@pytest.mark.asyncio
async def test_revoking_edit_refreshes_skills_without_rewriting_frozen_request(
    manifest, tmp_path, monkeypatch
):
    from rcp.runs.tasks.artifact_edit import finalize_recorded_artifact_edit_result
    from rcp.skill_registry import SkillDefaults

    from .test_api import _persist_skill_defaults
    from .test_work_agent_io import _recorded_pass

    app, request, execution, _source, workspace = _setup(manifest, tmp_path)
    _persist_skill_defaults(app.state.service, SkillDefaults(skill_ids=["graph-audit"]))
    request = request.model_copy(
        update={"invoked_skill_ids": ["graph-audit", "graph-audit"], "skill_ids": []}
    )
    frozen = request.model_dump_json()
    launcher = _EditLauncher()
    events = await _run(app, request, execution, launcher, tmp_path)
    assert events[-1].event == "done"
    assert request.model_dump_json() == frozen
    assert execution.store.agent_task_contract("edit", "artifact_edit_finalization") == frozen
    packages = list((workspace.parent / "inputs").glob("rcp-skills-*/skill/*/SKILL.md"))
    assert [path.parent.name for path in packages] == ["graph-audit"]
    assert str(packages[0].parent) in launcher.prompts[0]
    assert launcher.prompts[0].count(_skill_invocation(packages[0].parent)) == 1
    launches = [
        item
        for item in execution.store.agent_task_receipts("edit")
        if item.category == "agent_launch"
    ]
    assert launches[0].payload["invoked_skill_ids"] == ["graph-audit"]
    assert launches[0].payload["resolved_skill_packages"][0]["id"] == "graph-audit"
    monkeypatch.setattr(
        app.state.service,
        "resolve_skill_selection",
        lambda *_args, **_kwargs: pytest.fail("settlement resolved today's skills"),
    )
    settled = [
        AgentEvent.model_validate_json(frame.removeprefix("data: ").strip())
        async for frame in finalize_recorded_artifact_edit_result(
            app.state.service,
            launcher,
            request,
            tmp_path / "data",
            execution,
            _recorded_pass("", "Updated the chart.", thread_id=request.session_id),
        )
    ]
    assert settled[-1].event == "done"
    assert len(launcher.calls) == 1


@pytest.mark.asyncio
async def test_revoking_edit_refuses_a_retained_disabled_invocation(manifest, tmp_path):
    from rcp.skill_registry import SkillDefaults

    from .test_api import _persist_skill_defaults

    app, request, execution, _source, _workspace = _setup(manifest, tmp_path)
    _persist_skill_defaults(app.state.service, SkillDefaults(skill_ids=[]))
    request = request.model_copy(update={"invoked_skill_ids": ["graph-audit"]})
    launcher = _EditLauncher()
    with pytest.raises(ValueError, match="not enabled"):
        await _run(app, request, execution, launcher, tmp_path)
    assert launcher.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("continuation", ["retry", "resume", "handoff"])
async def test_discuss_replacement_master_keeps_official_invocation_on_the_turn(
    manifest, tmp_path, continuation
):
    import rcp.runs.tasks.discuss as discuss
    from rcp.runs.chat import _chat_stage_name

    from .helpers import append_fixture_patch, seed_patch
    from .test_api import ScriptedLauncher, _chat_task_execution

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    append_fixture_patch(app.state.service, seed_patch())
    request = RunRequest(
        provider="codex",
        run_on=BACKEND_MACHINE_ID,
        reasoning="medium",
        chat_scope="project",
        chat_id="skill-recovery-chat",
        mode="discuss",
        message="Use graph-audit for this answer.",
        session_id="native-session" if continuation != "handoff" else None,
        invoked_skill_ids=["graph-audit"],
    )
    legacy = _chat_task_execution(app, request, "discuss-legacy")
    store = legacy.store
    store.checkpoint_agent_task(legacy.operation_id, native_session_id="native-session")
    store.complete_agent_task(legacy.operation_id, applied_revision=None, result={})
    record_session_master(store, legacy.operation_id, "Legacy instructions", "legacy-policy")
    parent = store.agent_task(legacy.operation_id)
    store.create_agent_task(
        parent.model_copy(
            update={
                "operation_id": "discuss-recovery",
                "parent_operation_id": parent.operation_id,
                "attempt": 2,
                "status": "running",
                "native_session_id": None,
            }
        )
    )
    for operation_id, attempt, resumed in (
        (legacy.operation_id, 1, False),
        ("discuss-recovery", 2, continuation == "resume"),
    ):
        store.record_agent_task_receipt(
            operation_id,
            "operation_created",
            {
                "kind": "project_chat",
                "attempt": attempt,
                "has_parent": attempt > 1,
                "resumed": resumed,
            },
        )
    execution = AgentTaskExecution(
        operation_id="discuss-recovery",
        store=store,
        control=AgentProcessControl(),
        continuation=continuation,
    )
    if continuation == "resume":
        retained = (
            tmp_path
            / "data"
            / "run-stage"
            / _chat_stage_name(app.state.service, request, execution)
            / "workspace"
            / "turns"
            / legacy.operation_id
            / "artifacts"
        )
        retained.mkdir(parents=True)
    launcher = ScriptedLauncher([{}], message="Reviewed.")
    if request.session_id:
        launcher.native_session_id = request.session_id
    frames = [
        frame
        async for frame in discuss.stream_discuss_run(
            app.state.service, launcher, request, tmp_path / "data", execution
        )
    ]
    assert not [frame for frame in frames if '"event":"error"' in frame]
    master = execution.store.agent_task_contract(execution.operation_id, "session_master")
    assert master is not None
    package_path = next(
        (Path(execution.stage_root) / "inputs").glob("rcp-skills-*/skill/graph-audit")
    )
    invocation = _skill_invocation(package_path)
    assert invocation not in master
    assert invocation in launcher.prompts[0]
    store.checkpoint_agent_task(
        execution.operation_id, native_session_id=launcher.native_session_id
    )
    execution.store.complete_agent_task(execution.operation_id, applied_revision=None, result={})
    following = request.model_copy(
        update={
            "session_id": launcher.native_session_id,
            "message": "Explain the result.",
            "invoked_skill_ids": [],
        }
    )
    later = _chat_task_execution(app, following, "discuss-following")
    later_launcher = ScriptedLauncher([{}], message="Explained.")
    later_launcher.native_session_id = launcher.native_session_id
    frames = [
        frame
        async for frame in discuss.stream_discuss_run(
            app.state.service, later_launcher, following, tmp_path / "data", later
        )
    ]
    assert not [frame for frame in frames if '"event":"error"' in frame]
    assert invocation not in later_launcher.prompts[0]


@pytest.mark.parametrize("failure", ["error", "session", "no_result"])
@pytest.mark.asyncio
async def test_failed_edit_keeps_the_tracked_file_and_retry_continues_it(
    manifest, tmp_path, failure
):
    """The pre-upgrade binding's staged scope does not hide the retry's own outputs."""
    app, request, execution, source, workspace = _setup(manifest, tmp_path)
    failed = _EditLauncher(
        fail=failure if failure != "session" else False,
        session="wrong-session" if failure == "session" else "native-session",
    )
    events = await _run(app, request, execution, failed, tmp_path)
    assert any(event.event == "error" for event in events)
    assert not any(event.event == "done" for event in events)
    assert execution.store.read_artifact_bytes(source.artifact_id) == b"<p>base</p>"
    assert (
        workspace / "turns" / "origin" / "artifacts" / source.name
    ).read_bytes() == b"<p>edited</p>"
    store = execution.store
    store.fail_agent_task(execution.operation_id, "Provider failed")
    record = app.state.background_tasks.retry(execution.operation_id)
    assert record.operation_id != execution.operation_id
    assert record.parent_operation_id == execution.operation_id
    assert record.stage_root == execution.stage_root
    assert record.request["artifact_edit"] == request.artifact_edit.model_dump(mode="json")
    execution = AgentTaskExecution(
        operation_id=record.operation_id,
        store=store,
        control=AgentProcessControl(),
        stage_root=record.stage_root,
        continuation="retry",
    )
    retry = _EditLauncher(scope=record.operation_id)
    events = await _run(app, request, execution, retry, tmp_path)
    assert retry.before == [b"<p>edited</p>"]
    assert events[-1].event == "done"
    assert execution.store.read_artifact_bytes(source.artifact_id) == b"<p>edited</p>"
    from rcp.api.tasks import _read_agent_artifact_bytes

    artifacts = [event.artifact for event in events if event.event == "artifact"]
    store.complete_agent_task(
        record.operation_id,
        applied_revision=None,
        result={"artifacts": [artifact.model_dump(mode="json") for artifact in artifacts]},
    )
    extra = next(artifact for artifact in artifacts if artifact.name == "extra.txt")
    _, data = _read_agent_artifact_bytes(
        store, app.state.default_project_id, record.operation_id, extra.artifact_id, "download"
    )
    assert data == b"additional artifact"


def test_a_retry_is_admitted_and_staged_after_its_base_was_pruned(manifest, tmp_path):
    app, request, execution, source, workspace = _setup(manifest, tmp_path)
    store = execution.store
    _publish_artifact(store, source.artifact_id, b"<p>newer</p>", "newer")
    with store.connection() as connection:
        connection.execute(
            "DELETE FROM artifact_versions WHERE artifact_id = ? AND version_id = ?",
            (source.artifact_id, request.artifact_edit.base_version),
        )
    store.fail_agent_task("edit", "Provider failed")
    record = app.state.background_tasks.retry("edit")
    retry = AgentTaskExecution(
        operation_id=record.operation_id,
        store=store,
        control=AgentProcessControl(),
        stage_root=record.stage_root,
        continuation="retry",
    )
    _directory, staged = _stage(app, request, retry, workspace)
    assert _tracked_file(staged).read_bytes() == b"<p>newer</p>"


def test_comment_route_refuses_busy_session_but_undo_remains_available(
    manifest, tmp_path, monkeypatch
):
    app, _request, execution, source, _workspace = _setup(manifest, tmp_path)
    monkeypatch.setattr(
        AppStore,
        "child_human_turn_refusal",
        lambda *_args: {"code": "auto_research_child_read_only", "detail": "read only"},
    )
    record_session_master(
        execution.store,
        "origin",
        "Operational master",
    )
    client = signed_in_client(app)
    path = f"/api/projects/{app.state.default_project_id}/artifacts/{source.artifact_id}"
    created = client.post(
        f"/api/projects/{app.state.default_project_id}/comment-threads",
        json={
            "target": {"kind": "artifact", "id": source.artifact_id},
            "anchor": {"kind": "whole"},
            "text": "Change this chart",
        },
    )
    assert created.status_code == 200, created.text
    refused = client.post(
        path + "/comments",
        json={"thread_ids": [created.json()["thread"]["thread_id"]]},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert refused.status_code == 409
    undone = client.post(path + "/undo", json={})
    assert undone.status_code == 200
    assert execution.store.read_artifact_bytes(source.artifact_id) == b"<p>original</p>"
    assert execution.store.agent_task(execution.operation_id).status == "running"
    original = client.post(path + "/undo", json={})
    assert original.status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("late_event", [None, "error", "paused"])
async def test_ordinary_discuss_edit_preserves_frozen_master(
    manifest, tmp_path, monkeypatch, late_event
):

    import rcp.runs.tasks.discuss as discuss
    from rcp.runs.session_master import session_master_label

    from .helpers import append_fixture_patch, seed_patch

    app, request, execution, source, workspace = _setup(manifest, tmp_path)
    append_fixture_patch(app.state.service, seed_patch())
    store = execution.store
    store.fail_agent_task("edit", "Fixture replaced with Discuss admission")
    frozen = "Frozen child boundary and original chat context."
    digest = record_session_master(store, "origin", frozen)
    request = _edit_request(
        request,
        operation_id="discuss-edit",
        launch_kind="discuss",
        master_operation_id="origin",
        master_sha256=digest,
        master_path=session_master_label("chat-master", frozen),
    )
    execution = _edit_execution(
        execution, request, "discuss-edit", kind="project_chat", status="running"
    )
    masters = []
    render = discuss.PromptFactory.discuss_turn_prompt

    def capture(**kwargs):
        masters.append(kwargs["master"])
        assert kwargs["context_delta"]["skills"]
        assert {"description", "dependencies", "version", "path"} <= kwargs["context_delta"][
            "skills"
        ][0].keys()
        return render(**kwargs)

    monkeypatch.setattr(discuss.PromptFactory, "discuss_turn_prompt", capture)
    launcher = _EditLauncher(late_event=late_event, scope="discuss-edit")
    events = [
        AgentEvent.model_validate_json(frame.removeprefix("data: ").strip())
        async for frame in discuss.stream_discuss_run(
            app.state.service,
            launcher,
            request,
            tmp_path / "data",
            execution,
        )
    ]
    if late_event:
        assert not any(event.event == "done" for event in events)
    else:
        assert not [event.text for event in events if event.event == "error"]
        assert events[-1].event == "done"
    assert launcher.calls[0][1]["capability"] == "discuss"
    assert launcher.calls[0][1]["cwd"] == workspace
    assert masters and not masters[0].bootstrap
    assert hashlib.sha256(Path(masters[0].path).read_bytes()).hexdigest() == digest
    assert (
        hashlib.sha256(store.agent_task_contract("origin", "session_master").encode()).hexdigest()
        == digest
    )
    assert store.agent_task_contract("discuss-edit", "session_master") is None
    assert store.read_artifact_bytes(source.artifact_id) == (
        b"<p>base</p>" if late_event else b"<p>edited</p>"
    )


@pytest.mark.parametrize("fresh", [False, True])
def test_edit_origin_chain_opens_its_owning_workspace(manifest, tmp_path, fresh):
    from rcp.runs.tasks.artifact_edit import _open_stage

    app, request, execution, _source, original_workspace = _setup(manifest, tmp_path)
    store = execution.store
    store.fail_agent_task("edit", "Fixture replaced with origin")
    fresh_root = tmp_path / "fresh-edit" if fresh else original_workspace.parent
    fresh_root.mkdir(exist_ok=True)
    fresh_request = _edit_request(
        request,
        operation_id="fresh-origin",
        fresh_session=fresh,
        stage_root=None if fresh else str(fresh_root),
    )
    _edit_execution(
        execution, fresh_request, "fresh-origin", status="succeeded", stage_root=str(fresh_root)
    )
    current = _edit_request(
        request,
        operation_id="after-fresh",
        origin_operation_id="fresh-origin",
        stage_root=str(fresh_root),
    )
    execution = _edit_execution(
        execution, current, "after-fresh", status="running", stage_root=str(fresh_root)
    )
    _local, _remote, workspace, _machine = _open_stage(
        app.state.service,
        current,
        tmp_path / "data",
        execution,
    )
    assert workspace == (fresh_root if fresh else original_workspace)


@pytest.mark.parametrize("undo", [False, True])
def test_unchanged_edit_does_not_publish_or_fork(manifest, tmp_path, undo):
    app, request, execution, source, _, directory, _ = _staged_edit(manifest, tmp_path)
    store = execution.store
    if undo:
        store.undo_artifact(source.artifact_id)
    before = store.artifact(source.artifact_id)
    versions = store.artifact_versions(source.artifact_id)
    assert _finalize(app, request, execution, directory) == []
    assert store.artifact(source.artifact_id) == before
    assert store.artifact_versions(source.artifact_id) == versions


@pytest.mark.parametrize(
    "damage", ["deleted", "type_changed", "byte_cap", "read_cap", "unverified"]
)
@pytest.mark.asyncio
async def test_finalize_failure_preserves_answer(manifest, tmp_path, monkeypatch, damage):
    app, request, execution, source, workspace = _setup(manifest, tmp_path)

    class DamagedEdit(_EditLauncher):
        async def stream(self, *args, **kwargs):
            async for event in super().stream(*args, **kwargs):
                if event.event == "done":
                    target = workspace / "turns" / "origin" / "artifacts" / "chart.html"
                    if damage == "deleted":
                        target.unlink()
                    elif damage == "read_cap":
                        monkeypatch.setattr(
                            "rcp.runs.session_artifacts.CHAT_ARTIFACT_MAX_FILE_BYTES", 1
                        )
                    elif damage == "unverified":
                        target.unlink()
                        target.symlink_to(workspace / "absent")
                    elif damage == "byte_cap":
                        monkeypatch.setattr(
                            "rcp.storage.artifacts.ARTIFACT_MAX_VERSION_BYTES",
                            len(target.read_bytes()),
                        )
                    else:
                        target.write_bytes(b"\x00\xff\x00")
                yield event

    events = await _run(app, request, execution, DamagedEdit(), tmp_path)
    assert any(event.event == "answer" for event in events)
    assert events[-1].event == "done"
    [receipt] = execution.store.agent_task_artifact_edit_outcomes(["edit"])["edit"]
    assert (
        receipt.payload["reason"]
        == {
            "deleted": "missing",
            "type_changed": "type_changed",
            "byte_cap": "too_large",
            "read_cap": "too_large",
            "unverified": "unverified",
        }[damage]
    )
    assert execution.store.read_artifact_bytes(source.artifact_id) == b"<p>base</p>"
    assert not execution.store.agent_task_has_receipt("edit", "artifact_edit_published")
    if damage == "byte_cap":
        assert (workspace / "turns/origin/artifacts/chart.html").read_bytes() == b"<p>edited</p>"


def test_additional_edit_artifact_retains_episode_provenance(manifest, tmp_path):
    import json

    from rcp.runs.chat import _discover_chat_artifacts

    app, request, execution, source, workspace = _setup(manifest, tmp_path)
    record = execution.store.agent_task("edit")
    saved = record.request
    saved["artifact_edit"]["episode_id"] = "origin-episode"
    with execution.store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json = ? WHERE operation_id = ?",
            (json.dumps(saved), "edit"),
        )
    directory = workspace / "turns" / "edit" / "artifacts"
    directory.mkdir(parents=True)
    (directory / "additional.txt").write_text("additional output")
    artifacts = _discover_chat_artifacts(execution, "edit", directory, None)
    assert len(artifacts) == 1
    assert execution.store.artifact(artifacts[0].artifact_id).episode_id == "origin-episode"
    assert execution.store.agent_task("edit").episode_id is None


def _staged_edit(manifest, tmp_path):
    app, request, execution, source, workspace = _setup(manifest, tmp_path)
    directory, staged = _stage(app, request, execution, workspace)
    return app, request, execution, source, workspace, directory, staged


def _tracked_file(staged):
    return Path(staged.pointer["path"])


@pytest.mark.parametrize("failure", [OSError("disk full"), StateUnavailable("offline")])
@pytest.mark.parametrize("phase", ["read", "publish"])
def test_transient_publish_failure_keeps_the_change_for_a_later_turn_end(
    manifest, tmp_path, monkeypatch, failure, phase
):
    import rcp.runs.session_artifacts as module

    app, request, execution, source, _, directory, staged = _staged_edit(manifest, tmp_path)
    _tracked_file(staged).write_bytes(b"<p>edited</p>")
    owner = module if phase == "read" else execution.store
    method = "read_local_regular_file" if phase == "read" else "publish_artifact_version"
    original = getattr(owner, method)

    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(owner, method, fail)
    assert _finalize(app, request, execution, directory) == []
    assert not execution.store.agent_task_artifact_edit_outcomes(["edit"])
    monkeypatch.setattr(owner, method, original)
    _finalize(app, request, execution, directory)
    assert execution.store.read_artifact_bytes(source.artifact_id) == b"<p>edited</p>"


@pytest.mark.parametrize("changed", [False, True])
def test_turn_start_resyncs_only_an_untouched_tracked_file(manifest, tmp_path, changed):
    from rcp.agents.artifact_contract import SESSION_ARTIFACT_INDEX
    from rcp.runs.session_artifacts import run_edits, sync_session_artifacts

    app, request, execution, source, workspace = _setup(manifest, tmp_path)
    store = execution.store
    tracked = workspace / "turns" / "origin" / "artifacts" / source.name
    tracked.parent.mkdir(parents=True)
    tracked.write_bytes(b"<p>agent</p>" if changed else b"<p>original</p>")
    plain = request.model_copy(update={"artifact_context": None, "artifact_edit": None})
    directory = workspace / "turns" / "next" / "artifacts"
    assert sync_session_artifacts(execution, run_edits(execution, plain), directory, None) == {}
    assert tracked.read_bytes() == (b"<p>agent</p>" if changed else b"<p>base</p>")
    assert f"`{tracked}`" in (workspace / SESSION_ARTIFACT_INDEX).read_text()
    store.undo_artifact(source.artifact_id)
    sync_session_artifacts(execution, run_edits(execution, plain), directory, None)
    assert tracked.read_bytes() == (b"<p>agent</p>" if changed else b"<p>original</p>")


@pytest.mark.parametrize("fork", [False, True])
def test_live_resolution_failure_does_not_record_publish_completion(
    manifest, tmp_path, monkeypatch, fork
):
    import rcp.live_artifact_runtime as live

    app, request, execution, source, _, directory, staged = _staged_edit(manifest, tmp_path)
    _tracked_file(staged).write_bytes(b"<p>edited</p>")
    if fork:
        execution.store.undo_artifact(source.artifact_id)
    calls = []

    def resolve(*args):
        calls.append(args[2:])
        if len(calls) == 1:
            raise OSError("interrupted")

    monkeypatch.setattr(live, "resolve_artifact_live_version", resolve)
    assert _finalize(app, request, execution, directory) == []
    assert not execution.store.agent_task_has_receipt("edit", "artifact_edit_published")
    _finalize(app, request, execution, directory)
    assert calls[0] == calls[1]
    assert execution.store.agent_task_has_receipt("edit", "artifact_edit_published")
    published_id, published_version = calls[0]
    versions = execution.store.artifact_versions(published_id)
    _tracked_file(staged).write_bytes(b"<p>changed retry bytes</p>")
    _finalize(app, request, execution, directory)
    assert execution.store.read_artifact_bytes(published_id) == b"<p>edited</p>"
    assert execution.store.artifact(published_id).current_version == published_version
    assert execution.store.artifact_versions(published_id) == versions


def test_in_place_edit_turn_lists_the_published_artifact_on_replay(manifest, tmp_path):
    """Serving is pinned by test_revoking_edit_uses_recorded_workspace_and_publishes_cas."""
    app, request, execution, source, _, directory, staged = _staged_edit(manifest, tmp_path)
    _tracked_file(staged).write_bytes(b"<p>edited</p>")
    artifacts = _finalize(app, request, execution, directory)
    assert [artifact.artifact_id for artifact in artifacts] == [source.artifact_id]
    assert _finalize(app, request, execution, directory) == artifacts


def test_an_edited_episode_report_card_names_the_folder_its_reply_embeds(manifest, tmp_path):
    """An episode report's tracked path is under its episode's folder, which the card must name for
    the reply's embed to resolve, even after a member deletes the report.
    """
    app, request, execution, _, workspace = _setup(manifest, tmp_path)
    store = execution.store
    report = _stored_artifact(
        app,
        "episode-1",
        "episode-report.html",
        b"<p>report</p>",
        supplier="episode_ending",
        episode_id="episode-1",
    )
    request = _edit_request(
        request,
        artifact_id=report.artifact_id,
        base_version=store.artifact(report.artifact_id).current_version,
        source_name=report.name,
    )
    directory, staged = _stage(app, request, execution, workspace)
    embedded = _tracked_file(staged)
    embedded.write_bytes(b"<p>report v2</p>")
    [published] = _finalize(app, request, execution, directory)
    store.complete_agent_task(
        "edit", applied_revision=None, result={"artifacts": [published.model_dump(mode="json")]}
    )
    detail = f"/api/projects/{app.state.default_project_id}/tasks/edit"
    with signed_in_client(app) as client:
        [card] = client.get(detail).json()["result"]["artifacts"]
        assert card["turn_folder"] == embedded.parent.parent.name
        store.delete_artifact(app.state.default_project_id, report.artifact_id)
        [deleted] = client.get(detail).json()["result"]["artifacts"]
        assert (deleted["available"], deleted["turn_folder"]) == (False, card["turn_folder"])


def test_emptying_edit_publishes_and_lists_the_artifact(manifest, tmp_path):
    """Descriptor sizes are positive or unknown, so an emptied artifact must not fail the turn."""
    app, request, execution, source, _, directory, staged = _staged_edit(manifest, tmp_path)
    _tracked_file(staged).write_bytes(b"")
    artifacts = _finalize(app, request, execution, directory)
    assert [artifact.artifact_id for artifact in artifacts] == [source.artifact_id]
    assert execution.store.read_artifact_bytes(source.artifact_id) == b""


@pytest.mark.asyncio
async def test_mismatched_native_session_never_publishes(manifest, tmp_path):
    app, request, execution, source, _workspace = _setup(manifest, tmp_path)
    events = await _run(app, request, execution, _EditLauncher(session="wrong-session"), tmp_path)
    assert any(event.event == "error" for event in events)
    assert not any(event.event == "done" for event in events)
    assert execution.store.read_artifact_bytes(source.artifact_id) == b"<p>base</p>"


def test_revoking_edit_without_provider_result_emits_error(manifest, tmp_path):
    from rcp.runs.shared import _ProviderOutcome
    from rcp.runs.tasks.artifact_edit import _settle

    app, request, execution, source, workspace = _setup(manifest, tmp_path)
    outcome = _ProviderOutcome()
    frames = list(
        _settle(app.state.service, request, execution, workspace, None, workspace, outcome)
    )
    events = [
        AgentEvent.model_validate_json(frame.removeprefix("data: ").strip()) for frame in frames
    ]
    assert [event.event for event in events] == ["error"]
    assert outcome.failed


@pytest.mark.parametrize(
    "outcome,legacy",
    [
        ("published", False),
        ("unchanged", False),
        ("failed", False),
        ("forked", False),
        ("published", True),
        ("failed", True),
        ("forked", True),
    ],
)
def test_edit_outcome_projects_on_task_detail_and_list(manifest, tmp_path, outcome, legacy):
    """The outcome is recorded at settlement because the source artifact may expire before its fork.
    Older failed retries wrote it on the attempt, not the admitted edit.
    """
    app, request, execution, source, _, directory, staged = _staged_edit(manifest, tmp_path)
    store = execution.store
    path = _tracked_file(staged)
    if outcome == "failed":
        path.unlink()
    elif outcome != "unchanged":
        path.write_bytes(b"<p>edited</p>")
    if outcome == "forked":
        store.undo_artifact(source.artifact_id)
    artifacts = _finalize(app, request, execution, directory)
    [receipt] = store.agent_task_artifact_edit_outcomes(["edit"])["edit"]
    assert receipt.payload["status"] == outcome
    cited = {"turn_folder": path.parent.parent.name, "name": path.name}
    assert receipt.payload.get("forked_from") == (cited if outcome == "forked" else None)
    expected = {
        "status": outcome,
        "artifact_id": source.artifact_id,
        "version_id": store.artifact(source.artifact_id).current_version
        if outcome == "published"
        else None,
        "separate_artifact_id": artifacts[0].artifact_id if outcome == "forked" else None,
        "reason": "unverified"
        if legacy and outcome == "failed"
        else "missing"
        if outcome == "failed"
        else None,
    }
    path.write_bytes(b"<p>changed after settlement</p>")
    assert _finalize(app, request, execution, directory) == artifacts
    assert store.agent_task_artifact_edit_outcomes(["edit"])["edit"] == [receipt]
    if legacy:
        payload = dict(receipt.payload)
        payload.pop("status")
        payload.pop("reason", None)
        payload.pop("forked_from", None)
        if outcome == "forked":
            payload["artifact_id"] = payload.pop("separate_artifact_id")
        store.record_agent_task_receipt("edit", receipt.category, payload, tier="summary")
    store.complete_agent_task(
        "edit",
        applied_revision=None,
        result={"artifacts": [artifact.model_dump(mode="json") for artifact in artifacts]},
    )
    _edit_execution(execution, request, "retry", status="succeeded", result={"artifacts": []})
    if legacy and outcome == "failed":
        with store.connection() as connection:
            connection.execute(
                "DELETE FROM graph_run_receipts WHERE operation_id = ? AND category = ?",
                ("edit", receipt.category),
            )
        store.record_agent_task_receipt("retry", receipt.category, payload, tier="summary")
    with signed_in_client(app) as client:
        base = f"/api/projects/{app.state.default_project_id}/tasks"
        records = client.get(base).json()
        for operation_id in ("retry",) if legacy and outcome == "failed" else ("edit", "retry"):
            detail = client.get(f"{base}/{operation_id}")
            assert detail.status_code == 200
            assert detail.json()["result"]["artifact_edit_outcomes"] == [expected]
            listed = next(record for record in records if record["operation_id"] == operation_id)
            assert listed["result"]["artifact_edit_outcomes"] == [expected]
        cards = next(record for record in records if record["operation_id"] == "edit")
        assert [card.get("forked_from") for card in cards["result"].get("artifacts", [])] == [
            cited if outcome == "forked" else None for _ in artifacts
        ]


def test_a_new_comment_restores_its_base_over_a_dirty_file(manifest, tmp_path):
    app, request, execution, _source, workspace = _setup(manifest, tmp_path)
    tracked = workspace / "turns" / "origin" / "artifacts" / "chart.html"
    tracked.parent.mkdir(parents=True)
    tracked.write_bytes(b"<p>left by a failed turn</p>")
    _stage(app, request, execution, workspace)
    assert tracked.read_bytes() == b"<p>base</p>"


@pytest.mark.parametrize("failure", ["digest", "bytes"])
def test_an_unrelated_tracked_file_never_refuses_a_comment_turn(
    manifest, tmp_path, monkeypatch, failure
):
    import rcp.runs.session_artifacts as session_artifacts

    app, request, execution, source, workspace = _setup(manifest, tmp_path)
    store = execution.store
    other = _stored_artifact(app, "origin", "notes.html", b"<p>notes</p>")
    folder = workspace / "turns" / "origin" / "artifacts"
    folder.mkdir(parents=True)
    (folder / other.name).write_bytes(b"<p>notes</p>")
    if failure == "digest":
        digests = session_artifacts._digests

        def batch_fails(root, remote, tracked):
            if len(tracked) > 1:
                raise OSError("unreachable")
            return digests(root, remote, tracked)

        monkeypatch.setattr(session_artifacts, "_digests", batch_fails)
    else:
        read = store.read_artifact_bytes

        def unreadable(artifact_id, *args, **kwargs):
            if artifact_id == other.artifact_id:
                raise OSError("unreadable")
            return read(artifact_id, *args, **kwargs)

        monkeypatch.setattr(store, "read_artifact_bytes", unreadable)
    comment = request.model_copy(
        update={
            "artifact_edit": None,
            "artifact_context": request.artifact_context.model_copy(
                update={"base_version": request.artifact_edit.base_version}
            ),
        }
    )
    _stage(app, comment, execution, workspace)
    assert (folder / source.name).read_bytes() == b"<p>base</p>"
    assert any(event.level == "warning" for event in store.agent_task_events("edit"))


def test_a_change_from_an_unretained_version_forks_into_its_own_tracked_file(manifest, tmp_path):
    app, request, execution, source, _, directory, staged = _staged_edit(manifest, tmp_path)
    store = execution.store
    store.record_artifact_sync(source.artifact_id, "0" * 64)
    _tracked_file(staged).write_bytes(b"<p>edited</p>")
    (directory / source.name).write_bytes(b"<p>own</p>")
    forks = [
        item for item in _finalize(app, request, execution, directory) if item.name != source.name
    ]
    [fork] = forks
    assert fork.artifact_id != source.artifact_id
    assert (directory / source.name).read_bytes() == b"<p>own</p>"
    assert store.read_artifact_bytes(source.artifact_id) == b"<p>base</p>"
    assert (directory / fork.name).read_bytes() == b"<p>edited</p>"
    assert (
        store.artifact(fork.artifact_id).synced_sha256
        == hashlib.sha256(b"<p>edited</p>").hexdigest()
    )


@pytest.mark.parametrize("name", ["my chart.html", "图表.html"])
def test_a_spaced_or_unicode_name_is_tracked(manifest, tmp_path, name):
    app, request, execution, _source, workspace = _setup(manifest, tmp_path)
    other = _stored_artifact(app, "origin", name, b"<p>v1</p>")
    tracked = workspace / "turns" / "origin" / "artifacts" / name
    tracked.parent.mkdir(parents=True)
    tracked.write_bytes(b"<p>v2</p>")
    plain = request.model_copy(update={"artifact_context": None, "artifact_edit": None})
    directory = workspace / "turns" / "next" / "artifacts"
    directory.mkdir(parents=True)
    assert [item.artifact_id for item in _finalize(app, plain, execution, directory)] == [
        other.artifact_id
    ]
    assert execution.store.read_artifact_bytes(other.artifact_id) == b"<p>v2</p>"


def test_a_delete_during_settlement_is_never_read_as_a_conflict_fork(
    manifest, tmp_path, monkeypatch
):
    import rcp.runs.session_artifacts as module

    app, request, execution, source, workspace = _setup(manifest, tmp_path)
    store = execution.store
    other = _stored_artifact(app, "origin", "notes.html", b"<p>v1</p>")
    tracked = workspace / "turns" / "origin" / "artifacts" / other.name
    tracked.parent.mkdir(parents=True)
    tracked.write_bytes(b"<p>v2</p>")
    base_version = module._base_version
    deletion = threading.Thread(
        target=store.delete_artifact, args=(app.state.default_project_id, other.artifact_id)
    )

    versions = store.artifact_versions

    def versions_after_a_delete(artifact_id):
        """Settlement's lock keeps Delete waiting."""
        deletion.start()
        deletion.join(timeout=0.2)
        return versions(artifact_id)

    def base_with_a_delete_between_its_reads(*args):
        with monkeypatch.context() as patch:
            patch.setattr(store, "artifact_versions", versions_after_a_delete)
            return base_version(*args)

    monkeypatch.setattr(module, "_base_version", base_with_a_delete_between_its_reads)
    plain = request.model_copy(update={"artifact_context": None, "artifact_edit": None})
    directory = workspace / "turns" / "next" / "artifacts"
    directory.mkdir(parents=True)
    _finalize(app, plain, execution, directory)
    deletion.join()
    remaining = store.artifacts(app.state.default_project_id)
    assert [artifact.artifact_id for artifact in remaining] == [source.artifact_id]


def test_a_rejected_oversized_file_is_restored_at_the_next_turn_start(
    manifest, tmp_path, monkeypatch
):
    from rcp.runs.session_artifacts import run_edits, sync_session_artifacts

    app, request, execution, _source, workspace, directory, staged = _staged_edit(
        manifest, tmp_path
    )
    _tracked_file(staged).write_bytes(b"<p>far too large</p>")
    monkeypatch.setattr("rcp.runs.session_artifacts.CHAT_ARTIFACT_MAX_FILE_BYTES", 4)
    _finalize(app, request, execution, directory)
    [receipt] = execution.store.agent_task_artifact_edit_outcomes(["edit"])["edit"]
    assert receipt.payload["reason"] == "too_large"
    plain = request.model_copy(update={"artifact_context": None, "artifact_edit": None})
    sync_session_artifacts(
        execution, run_edits(execution, plain), workspace / "turns" / "next" / "artifacts", None
    )
    assert _tracked_file(staged).read_bytes() == b"<p>base</p>"


def test_a_turn_end_stopped_after_publishing_replays_as_published(manifest, tmp_path, monkeypatch):
    import rcp.runs.session_artifacts as module

    app, request, execution, source, _, directory, staged = _staged_edit(manifest, tmp_path)
    _tracked_file(staged).write_bytes(b"<p>edited</p>")
    record = module._record

    def stop(*_args, **_kwargs):
        raise OSError("stopped before the receipt")

    monkeypatch.setattr(module, "_record", stop)
    assert _finalize(app, request, execution, directory) == []
    monkeypatch.setattr(module, "_record", record)
    assert [item.artifact_id for item in _finalize(app, request, execution, directory)] == [
        source.artifact_id
    ]
    [receipt] = execution.store.agent_task_artifact_edit_outcomes(["edit"])["edit"]
    assert receipt.payload["status"] == "published"


def test_a_fresh_session_edit_writes_its_artifact_for_one_turn(manifest, tmp_path):
    """Nothing later tracks the fresh stage's file."""
    app, request, execution, source, _workspace = _setup(manifest, tmp_path)
    store = execution.store
    store.fail_agent_task("edit", "Fixture replaced with a fresh-session edit")
    stage = tmp_path / "data" / "run-stage" / "fresh"
    workspace = stage / "workspace"
    workspace.mkdir(parents=True)
    fresh = _edit_request(request, operation_id="fresh-edit", fresh_session=True, stage_root=None)
    execution = _edit_execution(
        execution, fresh, "fresh-edit", status="running", stage_root=str(stage)
    )
    directory, staged = _stage(app, fresh, execution, workspace)
    tracked = _tracked_file(staged)
    assert tracked == workspace / "turns" / "origin" / "artifacts" / "chart.html"
    assert tracked.read_bytes() == b"<p>base</p>"
    tracked.write_bytes(b"<p>edited</p>")
    _finalize(app, fresh, execution, directory)
    assert store.read_artifact_bytes(source.artifact_id) == b"<p>edited</p>"
    assert store.artifact(source.artifact_id).synced_sha256 is None
    tracked.write_bytes(b"<p>later</p>")
    plain = fresh.model_copy(update={"artifact_context": None, "artifact_edit": None})
    assert _finalize(app, plain, execution, workspace / "turns" / "later" / "artifacts") == []


@pytest.mark.parametrize("phase", ["publish", "receipt"])
def test_a_failed_fresh_session_turn_end_settles_by_what_was_published(
    manifest, tmp_path, monkeypatch, phase
):
    """No later turn end tracks this file, so the comment cannot stay unsettled."""
    import rcp.runs.session_artifacts as module

    app, request, execution, _source, _workspace = _setup(manifest, tmp_path)
    store = execution.store
    store.fail_agent_task("edit", "Fixture replaced with a fresh-session edit")
    stage = tmp_path / "data" / "run-stage" / "fresh"
    workspace = stage / "workspace"
    workspace.mkdir(parents=True)
    fresh = _edit_request(request, operation_id="fresh-edit", fresh_session=True, stage_root=None)
    execution = _edit_execution(
        execution, fresh, "fresh-edit", status="running", stage_root=str(stage)
    )
    directory, staged = _stage(app, fresh, execution, workspace)
    _tracked_file(staged).write_bytes(b"<p>edited</p>")
    owner, method = (
        (store, "publish_artifact_version") if phase == "publish" else (module, "_record")
    )
    original = getattr(owner, method)

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(owner, method, fail)
    if phase == "publish":
        _finalize(app, fresh, execution, directory)
        [receipt] = store.agent_task_artifact_edit_outcomes(["fresh-edit"])["fresh-edit"]
        assert receipt.payload["status"] == "failed"
        return
    _finalize(app, fresh, execution, directory)
    assert not store.agent_task_artifact_edit_outcomes(["fresh-edit"])
    monkeypatch.setattr(owner, method, original)
    _finalize(app, fresh, execution, directory)
    [receipt] = store.agent_task_artifact_edit_outcomes(["fresh-edit"])["fresh-edit"]
    assert receipt.payload["status"] == "published"


def test_a_fresh_comment_whose_file_changes_while_restored_is_refused(
    manifest, tmp_path, monkeypatch
):
    """The compare-and-swap loses because the file changed after its digest was read."""
    app, request, execution, _source, workspace = _setup(manifest, tmp_path)
    monkeypatch.setattr("rcp.runs.session_artifacts._write", lambda *_args: False)
    with pytest.raises(ValueError):
        _stage(app, request, execution, workspace)


def test_an_untouched_fresh_session_retry_after_the_artifact_moved_is_unchanged(manifest, tmp_path):
    app, request, execution, source, _workspace = _setup(manifest, tmp_path)
    store = execution.store
    store.fail_agent_task("edit", "Fixture replaced with a fresh-session retry")
    workspace = tmp_path / "data" / "run-stage" / "fresh" / "workspace"
    workspace.mkdir(parents=True)
    fresh = _edit_request(request, operation_id="fresh-edit", fresh_session=True, stage_root=None)
    retry = _edit_execution(
        execution, fresh, "fresh-retry", status="running", stage_root=str(workspace.parent)
    )
    store.undo_artifact(source.artifact_id)
    directory, staged = _stage(app, fresh, retry, workspace)
    assert _tracked_file(staged).read_bytes() == b"<p>original</p>"
    _finalize(app, fresh, retry, directory)
    [receipt] = store.agent_task_artifact_edit_outcomes(["fresh-retry"])["fresh-retry"]
    assert receipt.payload["status"] == "unchanged"
    project_id = store.artifact(source.artifact_id).project_id
    assert [item.artifact_id for item in store.artifacts(project_id)] == [source.artifact_id]


def test_an_unreadable_tracked_file_records_an_unverified_failure(manifest, tmp_path):
    app, request, execution, _source, _, directory, staged = _staged_edit(manifest, tmp_path)
    tracked = _tracked_file(staged)
    tracked.write_bytes(b"<p>edited</p>")
    tracked.chmod(0)
    try:
        _finalize(app, request, execution, directory)
    finally:
        tracked.chmod(0o600)
    [receipt] = execution.store.agent_task_artifact_edit_outcomes(["edit"])["edit"]
    assert receipt.payload["reason"] == "unverified"


def test_an_ordinary_turn_publishes_its_in_place_episode_report_revision(manifest, tmp_path):
    app, request, execution, _, workspace = _setup(manifest, tmp_path)
    report = _stored_artifact(
        app,
        "origin",
        "episode-report.html",
        b"<p>report</p>",
        supplier="episode_ending",
        episode_id="episode-1",
    )
    tracked = workspace / "turns" / "origin" / "artifacts" / report.name
    tracked.parent.mkdir(parents=True)
    tracked.write_bytes(b"<p>report v2</p>")
    plain = request.model_copy(update={"artifact_context": None, "artifact_edit": None})
    published = _finalize(app, plain, execution, workspace / "turns" / "next" / "artifacts")
    assert report.artifact_id in [artifact.artifact_id for artifact in published]
    assert execution.store.read_artifact_bytes(report.artifact_id) == b"<p>report v2</p>"
