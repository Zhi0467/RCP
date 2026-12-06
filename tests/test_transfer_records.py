from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

import pytest

from rcp.artifacts import descriptor_for
from rcp.compute_jobs.models import ComputeJobRecord
from rcp.core.graph_targets import graph_target_json
from rcp.core.transition_models import GraphTargetRef
from rcp.providers import ProviderUsage
from rcp.runs.auto_research import AutoResearchRunRequest
from rcp.runs.tasks.episode_report import EpisodeReportRunRequest
from rcp.service import RunRequest
from rcp.storage import AgentTaskRecord, AppStore
from rcp.storage.branch_names import backfill_graph_branches
from rcp.storage.models import WatcherCheckRecord, WatcherRecord
from rcp.transfer import (
    TransferArchiveActor,
    TransferArchiveAttribution,
)
from rcp.transfer.records import TRANSFER_RECORD_SCHEMA_VERSION

from .helpers import authorized_human, create_named_app

SOURCE_MACHINE_ID = "source-gpu"


def _store(
    manifest, tmp_path: Path
) -> tuple[AppStore, str, tuple[TransferArchiveAttribution, ...]]:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    store = app.state.background_tasks.store
    actor = authorized_human(store)
    attribution = TransferArchiveAttribution(
        archive_actor_id=str(uuid.uuid4()),
        source_actor=TransferArchiveActor.capture(actor),
    )
    return store, app.state.default_project_id, (attribution,)


def _finished_task(
    store: AppStore,
    project_id: str,
    *,
    actor,
    operation_id: str | None = None,
) -> AgentTaskRecord:
    now = store.now()
    operation_id = operation_id or str(uuid.uuid4())
    kept = descriptor_for(
        operation_id, "kept.html", media_type="text/html", size_bytes=18
    ).model_copy(update={"kept_filename": "kept.html", "kept_at": now})
    temporary = descriptor_for(operation_id, "temporary.html", media_type="text/html")
    request = dict(
        message="Review the current introduction.",
        provider="codex",
        model="gpt-5.6-sol",
        reasoning="high",
        run_on=SOURCE_MACHINE_ID,
        session_id="native-paper-session",
    )
    task = AgentTaskRecord(
        operation_id=operation_id,
        project_id=project_id,
        kind="paper_coach",
        status="succeeded",
        request=request,
        created_at=now,
        updated_at=now,
        started_at=now,
        finished_at=now,
        status_message="Finished",
        result={
            "messages": ["Historical Paper-coach answer."],
            "artifacts": [kept.model_dump(mode="json"), temporary.model_dump(mode="json")],
            "graph_update": {
                "status": "rejected",
                "repairable": True,
                "validation_messages": ["Keep this inert."],
            },
        },
        native_session_id="native-paper-session",
        stage_machine_id=SOURCE_MACHINE_ID,
        stage_root="/source/stage",
        authorized_by=actor,
    )
    return store.create_agent_task(task)


def test_finished_project_export_is_inert_complete_and_repeatable(manifest, tmp_path: Path) -> None:
    store, project_id, attributions = _store(manifest, tmp_path)
    actor = authorized_human(store)
    task = _finished_task(store, project_id, actor=actor)
    store.record_agent_task_event(task.operation_id, "Provider finished.")
    store.record_agent_task_receipt(
        task.operation_id,
        "native_agent_checkpoint",
        {
            "provider": "codex",
            "run_on": SOURCE_MACHINE_ID,
            "native_session_id": "native-paper-session",
            "nested": {"stage_root": "/source/stage", "kept": True},
        },
        tier="diagnostic",
    )
    contract = "Exact historical prompt contract."
    store.record_agent_task_contract(
        task.operation_id,
        "prompt",
        contract,
        hashlib.sha256(contract.encode()).hexdigest(),
    )
    store.record_agent_task_patch_output(task.operation_id, '{"operations":[]}')
    store.record_agent_usage(
        task.operation_id,
        ProviderUsage(
            provider_profile="ordinary",
            provider_event_type="turn.completed",
            dedupe_key="usage-1",
            processed_input_tokens=12,
            generated_tokens=3,
            provider_fields={"session_id": "native-paper-session", "safe": "retained"},
        ),
    )
    with store.connection() as connection:
        connection.execute(
            """
            INSERT INTO paper_drafts (
                project_id, content, base_hash, updated_at, cursor_state, ancestor_content
            ) VALUES (?, 'Current draft', 'base-hash', ?, 'cursor', 'Ancestor draft')
            """,
            (project_id, store.now()),
        )
        connection.execute(
            """
            INSERT INTO writing_sessions (
                native_session_id, provider, runtime_id, machine_id,
                project_id, title, model, reasoning, created_at, last_resumed_at,
                introduction_hash_examined, graph_revision_examined,
                research_md_hash_examined
            ) VALUES ('excluded-paper-session', 'codex', '', 'source-gpu', ?, 'Paper',
                      '', 'high', ?, ?, '', 0, '')
            """,
            (project_id, store.now(), store.now()),
        )
        connection.execute(
            "UPDATE graph_runs SET authorized_display_name = 'Earlier display name' "
            "WHERE operation_id = ?",
            (task.operation_id,),
        )

    source_job = ComputeJobRecord(
        job_id="source-compute-job",
        project_id=project_id,
        origin_operation_id=task.operation_id,
        machine_id=SOURCE_MACHINE_ID,
        backend_id="slurm",
        backend_handle="source-scheduler-handle",
        job_root="/source/jobs/job",
        cwd="/source/project",
        argv=["true"],
        log_path="/source/jobs/job/log",
        exit_path="/source/jobs/job/exit",
        created_at=store.now(),
    )
    store.create_compute_job(source_job)
    first = store.export_project_transfer_records(project_id, attributions=attributions)
    second = store.export_project_transfer_records(project_id, attributions=attributions)

    assert first.model_dump_json() == second.model_dump_json()
    assert first.schema_version == TRANSFER_RECORD_SCHEMA_VERSION
    assert len(first.tasks) == 1
    exported = first.tasks[0]
    assert exported.history_only is True
    assert exported.request.shape == "paper_coach"
    assert "run_on" not in type(exported.request).model_fields
    assert "session_id" not in type(exported.request).model_fields
    assert exported.assistant.answer is None
    assert exported.assistant.legacy_unlabelled_lines == ("Historical Paper-coach answer.",)
    graph_update = exported.graph_updates[0].value()
    assert isinstance(graph_update, dict)
    assert graph_update["status"] == "rejected"
    assert graph_update["validation_messages"] == ["Keep this inert."]
    assert "repairable" not in graph_update
    checkpoint = next(
        receipt for receipt in exported.receipts if receipt.category == "native_agent_checkpoint"
    )
    assert checkpoint.payload.value() == {
        "nested": {"kept": True},
        "provider": "codex",
    }
    assert exported.usage[0].provider_fields.value() == {"safe": "retained"}
    assert {item.source_name for item in exported.artifacts} == {
        "kept.html",
        "temporary.html",
    }
    temporary = next(item for item in exported.artifacts if item.source_name == "temporary.html")
    assert temporary.content_sha256 is None
    assert temporary.kept_filename is None
    assert exported.output is not None
    assert exported.output.patch.value() == {"operations": []}
    assert exported.contracts[0].content == contract
    assert first.paper_draft is not None
    assert first.paper_draft.ancestor_content == "Ancestor draft"

    serialized = first.model_dump_json()
    assert "native-paper-session" not in serialized
    assert "excluded-paper-session" not in serialized
    assert "source-compute-job" not in serialized
    assert "source-scheduler-handle" not in serialized
    assert store.compute_job(source_job.job_id) == source_job
    assert "/source/stage" not in serialized
    assert "source-gpu" not in serialized
    with store.connection() as connection:
        source = connection.execute(
            "SELECT history_only, native_session_id, stage_root FROM graph_runs "
            "WHERE operation_id = ?",
            (task.operation_id,),
        ).fetchone()
    assert source is not None
    assert source["history_only"] == 0
    assert source["native_session_id"] == "native-paper-session"
    assert source["stage_root"] == "/source/stage"


def test_export_refuses_unfinished_task_without_changing_it(manifest, tmp_path: Path) -> None:
    store, project_id, attributions = _store(manifest, tmp_path)
    actor = authorized_human(store)
    now = store.now()
    task = store.create_agent_task(
        AgentTaskRecord(
            operation_id=str(uuid.uuid4()),
            project_id=project_id,
            kind="paper_coach",
            status="queued",
            request=dict(
                message="Wait",
                provider="codex",
                run_on=SOURCE_MACHINE_ID,
            ),
            created_at=now,
            updated_at=now,
            status_message="Queued",
            authorized_by=actor,
        )
    )

    with pytest.raises(ValueError, match="agent task to be settled"):
        store.export_project_transfer_records(project_id, attributions=attributions)
    assert store.agent_task(task.operation_id).status == "queued"  # type: ignore[union-attr]


def test_export_refuses_completed_watcher_with_pending_delivery(manifest, tmp_path: Path) -> None:
    store, project_id, attributions = _store(manifest, tmp_path)
    actor = authorized_human(store)
    task = _finished_task(store, project_id, actor=actor)
    watcher_id = str(uuid.uuid4())
    now = store.now()
    store.arm_watchers(
        [
            WatcherRecord(
                watcher_id=watcher_id,
                agent_id="chat-1",
                project_id=project_id,
                purpose="Sweep",
                origin_turn_id=task.operation_id,
                created_at=now,
                checks=[
                    WatcherCheckRecord(
                        check_id=check_id,
                        watcher_id=watcher_id,
                        machine_id="source-gpu",
                        definition="external",
                        check_command="true",
                        log_path="/source/log",
                        cwd="/source/cwd",
                        created_at=now,
                        completed_at=now,
                    )
                    for check_id in ("first", "second")
                ],
            )
        ]
    )

    with pytest.raises(ValueError, match="watcher to be settled"):
        store.export_project_transfer_records(project_id, attributions=attributions)

    with store.connection() as connection:
        store.close_watcher_delivery([watcher_id], reason="Closed.", connection=connection)
    bundle = store.export_project_transfer_records(project_id, attributions=attributions)
    assert [item.watcher_id for item in bundle.watchers] == ["first", "second"]
    assert {item.status for item in bundle.watchers} == {"completed"}
    assert {item.group_id for item in bundle.watchers} == {watcher_id}
    assert bundle.watchers[0].chat_id == "chat-1"
    assert "check_command" not in type(bundle.watchers[0]).model_fields

    target = AppStore(tmp_path / "imported.sqlite3")
    project = store.project(project_id)
    assert project is not None
    target.upsert_project(project)
    with target.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        target._insert_transfer_tasks(
            connection, bundle, {item.archive_actor_id: item for item in attributions}
        )
        target._insert_transfer_watchers(connection, bundle)
    imported = target.watcher(watcher_id)
    assert imported is not None and not imported.open and imported.cancelled_at is None
    assert [check.check_id for check in imported.checks] == ["first", "second"]
    assert target.ready_watchers() == [] and target.due_external_checks() == []


@pytest.mark.parametrize("seat", ["project", "nested_fork"])
def test_finished_auto_research_corpus_exports_all_terminal_record_groups(
    manifest,
    tmp_path: Path,
    seat: str,
) -> None:
    store, project_id, attributions = _store(manifest, tmp_path)
    actor = authorized_human(store)
    episode_id = str(uuid.uuid4())
    child_episode_id = str(uuid.uuid4())
    operation_id = str(uuid.uuid4())
    worker_id = operation_id
    now = store.now()
    graph_target = json.dumps({"kind": "branch", "branch_id": episode_id}, separators=(",", ":"))
    base_head = json.dumps(
        {
            "target": {"kind": "main", "branch_id": None},
            "revision": 0,
            "transition_id": None,
        },
        separators=(",", ":"),
    )
    nested = seat == "nested_fork"
    child_target = (
        graph_target.replace(episode_id, child_episode_id) if nested else '{"kind":"main"}'
    )
    child_base = (
        json.dumps({**json.loads(base_head), "target": json.loads(graph_target)})
        if nested
        else None
    )
    request = AutoResearchRunRequest(
        episode_id=episode_id,
        role="orchestrator",
        provider="codex",
        model="gpt-5.6-sol",
        reasoning="high",
        run_on=SOURCE_MACHINE_ID,
        session_id="native-auto-session",
    ).model_dump(mode="json")
    instruction = "Investigate the blocker."
    command_content = '{"operations":[]}'
    finish_result = json.dumps(
        {"ending": "completed", "episode_id": episode_id, "status": "completed"},
        sort_keys=True,
        separators=(",", ":"),
    )
    apply_result = json.dumps(
        {
            "delivery_operation_id": operation_id,
            "notification_operation_id": operation_id,
            "status": "applied",
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    parent_receipt = '{"ending":"completed"}'
    child_receipt = '{"ending":"stopped"}'
    with store.connection() as connection:
        connection.execute(
            """
            INSERT INTO graph_runs (
                operation_id, project_id, episode_id, kind, status, request_json,
                created_at, updated_at, started_at, finished_at, status_message,
                runtime_id, native_session_id, stage_machine_id, stage_root,
                graph_target_json, authorized_space_id, authorized_user_id,
                authorized_display_name
            ) VALUES (?, ?, ?, 'auto_research', 'succeeded', ?, ?, ?, ?, ?, 'Finished',
                      'codex.exec-json.v1', 'native-auto-session', 'source-gpu', '/source/stage',
                      ?, ?, ?, ?)
            """,
            (
                operation_id,
                project_id,
                episode_id,
                json.dumps(request, separators=(",", ":")),
                now,
                now,
                now,
                now,
                graph_target,
                actor.space_id,
                actor.user_id,
                actor.display_name,
            ),
        )
        connection.execute(
            """
            INSERT INTO episodes (
                episode_id, project_id, mode, graph_target_json, graph_base_head_json,
                root_operation_id, status, invocation_ceiling, invocations_used,
                authorized_space_id, authorized_user_id, authorized_display_name,
                ending, wrapup_state, report_attempts_used, created_at, updated_at, ended_at
            ) VALUES (?, ?, 'auto_research', ?, ?, ?, 'completed', 2, 1, ?, ?, ?,
                      'completed', 'legacy_unavailable', 0, ?, ?, ?)
            """,
            (
                episode_id,
                project_id,
                graph_target,
                base_head,
                operation_id,
                actor.space_id,
                actor.user_id,
                actor.display_name,
                now,
                now,
                now,
            ),
        )
        connection.execute(
            """
            INSERT INTO episodes (
                episode_id, project_id, mode, control_node_id, graph_target_json, graph_base_head_json,
                status, invocation_ceiling, invocations_used, ending, wrapup_state,
                report_attempts_used, created_at, updated_at, ended_at
            ) VALUES (?, ?, 'experiment_loop', 'node-1', ?, ?, 'stopped', 1, 0,
                      'stopped', 'skipped', 0, ?, ?, ?)
            """,
            (child_episode_id, project_id, child_target, child_base, now, now, now),
        )
        connection.execute(
            """
            INSERT INTO experiment_episode_state (
                episode_id, machine_id, last_watcher_ids_json,
                context_baseline_json, created_at, updated_at
            ) VALUES (?, '', '[]', '{}', ?, ?)
            """,
            (child_episode_id, now, now),
        )
        for wrapup_episode_id, ending, state, receipt_text in (
            (episode_id, "completed", "legacy_unavailable", parent_receipt),
            (child_episode_id, "stopped", "skipped", child_receipt),
        ):
            connection.execute(
                """
                INSERT INTO episode_wrapups (
                    episode_id, ending, partial, receipt_json, receipt_sha256,
                    state, created_at, updated_at, finished_at
                ) VALUES (?, ?, 0, ?, ?, ?, ?, ?, ?)
                """,
                (
                    wrapup_episode_id,
                    ending,
                    receipt_text,
                    hashlib.sha256(receipt_text.encode()).hexdigest(),
                    state,
                    now,
                    now,
                    now,
                ),
            )
        connection.execute(
            "INSERT INTO episode_invocations VALUES (?, ?, 1, ?)",
            (episode_id, operation_id, now),
        )
        connection.execute(
            "INSERT INTO auto_research_episodes VALUES (?, 'Start here.', ?, ?)",
            (episode_id, now, now),
        )
        connection.execute(
            """
            INSERT INTO auto_research_invocations (
                episode_id, operation_id, allocation_operation_id, role,
                actor_operation_id, control_node_id, created_at
            ) VALUES (?, ?, ?, 'orchestrator', ?, NULL, ?)
            """,
            (episode_id, operation_id, operation_id, operation_id, now),
        )
        connection.execute(
            """
            INSERT INTO auto_research_messages (
                message_id, episode_id, sender_role, sender_task_id,
                recipient_task_id, body, created_at, delivered_at, delivery_operation_id
            ) VALUES (?, ?, 'orchestrator', ?, ?, 'Done.', ?, ?, ?)
            """,
            (str(uuid.uuid4()), episode_id, operation_id, operation_id, now, now, operation_id),
        )
        connection.execute(
            """
            INSERT INTO auto_research_recoveries (
                recovery_id, episode_id, operation_id, failure_kind, retry_mode,
                attempts, max_attempts, status, diagnostic, admitted_operation_id,
                created_at, updated_at
            ) VALUES (?, ?, ?, 'provider', 'exact', 1, 2, 'admitted',
                      'Recovered.', ?, ?, ?)
            """,
            (str(uuid.uuid4()), episode_id, operation_id, operation_id, now, now),
        )
        connection.execute(
            """
            INSERT INTO auto_research_child_work (
                worker_id, episode_id, project_id, control_node_id,
                root_operation_id, current_operation_id, admitted_by_operation_id,
                instruction, instruction_sha256, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                worker_id,
                episode_id,
                project_id,
                None if seat == "project" else "node-1",
                operation_id,
                operation_id,
                operation_id,
                instruction,
                hashlib.sha256(instruction.encode()).hexdigest(),
                now,
                now,
            ),
        )
        connection.execute(
            "INSERT INTO auto_research_child_work_attempts VALUES (?, ?, ?, ?)",
            (operation_id, worker_id, operation_id, now),
        )
        connection.execute(
            """
            INSERT INTO auto_research_child_experiments (
                child_episode_id, auto_research_episode_id, project_id,
                control_node_id, state, request_json, goal_sha256,
                parent_operation_id, terminal_diagnostic, created_at, updated_at
            ) VALUES (?, ?, ?, 'node-1', 'terminal', ?, ?, ?, 'Complete.', ?, ?)
            """,
            (
                child_episode_id,
                episode_id,
                project_id,
                json.dumps({"goal": "Test", "invocation_limit": 1}, separators=(",", ":")),
                hashlib.sha256(b"Test").hexdigest(),
                operation_id,
                now,
                now,
            ),
        )
        connection.execute(
            "INSERT INTO auto_research_experiment_invocations VALUES (?, ?, ?, ?)",
            (operation_id, episode_id, child_episode_id, now),
        )
        for kind, child_id in (("work", worker_id), ("experiment", child_episode_id)):
            connection.execute(
                """
                INSERT INTO auto_research_child_admissions (
                    admission_id, episode_id, project_id, child_kind, child_id,
                    state, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'reflected', ?, ?)
                """,
                (str(uuid.uuid4()), episode_id, project_id, kind, child_id, now, now),
            )
        connection.execute(
            """
            INSERT INTO auto_research_lifecycle_notices (
                notice_id, episode_id, source_kind, source_id, source_event,
                source_attempt, state, payload_json, created_at, delivered_at,
                delivery_operation_id, acknowledged_at, acknowledged_by
            ) VALUES (?, ?, 'worker', ?, 'finished', 1, 'acknowledged', '{}',
                      ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                episode_id,
                worker_id,
                now,
                now,
                operation_id,
                now,
                operation_id,
            ),
        )
        connection.execute(
            """
            INSERT INTO auto_research_inbox_receipts (
                effect_id, episode_id, mode, result_json, acknowledged_by, created_at
            ) VALUES (?, ?, 'clear', '{"count":0,"notice_ids":[]}', ?, ?)
            """,
            (str(uuid.uuid4()), episode_id, operation_id, now),
        )
        connection.execute(
            """
            INSERT INTO auto_research_finish_receipts (
                effect_id, episode_id, actor_operation_id, disposition,
                blocker_count, result_json, result_sha256, created_at
            ) VALUES (?, ?, ?, 'completed', 0, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                episode_id,
                operation_id,
                finish_result,
                hashlib.sha256(finish_result.encode()).hexdigest(),
                now,
            ),
        )
        connection.execute(
            """
            INSERT INTO auto_research_apply_results (
                apply_id, episode_id, operation_id, patch_sha256, result_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (str(uuid.uuid4()), episode_id, operation_id, "a" * 64, apply_result, now),
        )
        connection.execute(
            """
            INSERT INTO auto_research_command_files (
                command_id, episode_id, operation_id, kind, filename,
                sha256, content, created_at
            ) VALUES (?, ?, ?, 'apply', 'patch.json', ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                episode_id,
                operation_id,
                hashlib.sha256(command_content.encode()).hexdigest(),
                command_content,
                now,
            ),
        )

    cancelled_id = str(uuid.uuid4())
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO auto_research_child_experiments "
            "(child_episode_id, auto_research_episode_id, project_id, control_node_id, "
            "state, replaces_episode_id, request_json, parent_operation_id, "
            "terminal_diagnostic, created_at, updated_at) "
            "VALUES (?, ?, ?, 'node-1', 'cancelled', ?, '{}', ?, 'Legacy intent cancelled', ?, ?)",
            (cancelled_id, episode_id, project_id, child_episode_id, operation_id, now, now),
        )
    with store.connection() as connection:
        backfill_graph_branches(connection)
        if seat == "nested_fork":
            connection.execute("UPDATE graph_branches SET owner_episode_id = ?", (episode_id,))
    bundle = store.export_project_transfer_records(project_id, attributions=attributions)
    auto = next(item for item in bundle.episodes if item.episode_id == episode_id)
    assert auto.auto_research is not None
    history = auto.auto_research
    assert len(history.invocations) == 1
    assert len(history.messages) == 1
    assert history.recoveries[0].status == "admitted"
    assert len(history.child_work) == 1
    assert len(history.child_experiments) == 2
    assert len(history.child_admissions) == 2
    assert len(history.lifecycle_notices) == 1
    assert len(history.inbox_receipts) == 1
    assert len(history.finish_receipts) == 1
    assert len(history.apply_results) == 1
    assert history.apply_results[0].result.value() == {"status": "applied"}
    assert len(history.commands) == 1
    assert "native-auto-session" not in bundle.model_dump_json()

    invalid = bundle.model_dump(mode="json")
    invalid_parent = next(item for item in invalid["episodes"] if item["episode_id"] == episode_id)
    invalid_route = next(
        item
        for item in invalid_parent["auto_research"]["child_experiments"]
        if item["child_episode_id"] == cancelled_id
    )
    invalid_route["replaces_episode_id"] = None
    with pytest.raises(ValueError):
        type(bundle).model_validate(invalid)

    old_archive = bundle.model_dump(mode="json")
    for old_episode in old_archive["episodes"]:
        if old_episode["experiment"] is not None:
            old_episode["experiment"].pop("messages", None)
        if old_episode["auto_research"] is not None:
            for old_message in old_episode["auto_research"]["messages"]:
                for field in ("recipient_kind", "recipient_chat_id", "item_kind", "source_ref"):
                    old_message.pop(field, None)
    bundle = type(bundle).model_validate_json(json.dumps(old_archive))

    target = AppStore(tmp_path / "imported.sqlite3")
    project = store.project(project_id)
    assert project is not None
    target.upsert_project(project)
    attribution_map = {item.archive_actor_id: item for item in attributions}
    with target.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        target._insert_transfer_tasks(connection, bundle, attribution_map)
        target._insert_transfer_watchers(connection, bundle)
        target._insert_transfer_episodes(connection, bundle, attribution_map)
    assert target.episode(cancelled_id) is None
    exported_again = target.export_project_transfer_records(project_id, attributions=attributions)
    imported_auto = next(item for item in exported_again.episodes if item.episode_id == episode_id)
    assert imported_auto.auto_research is not None
    assert exported_again.episodes == bundle.episodes
    assert imported_auto.auto_research.child_experiments == history.child_experiments
    assert imported_auto.auto_research.lifecycle_notices == history.lifecycle_notices
    for row in bundle.episodes:
        with target.connection() as connection:
            stored_target = connection.execute(
                "SELECT graph_target_json FROM episodes WHERE episode_id = ?", (row.episode_id,)
            ).fetchone()[0]
        assert stored_target == graph_target_json(
            GraphTargetRef.model_validate(row.graph_target.model_dump())
        )

    store.record_agent_usage(
        operation_id,
        ProviderUsage(
            provider_profile="ordinary",
            provider_event_type="turn.completed",
            dedupe_key="auto-usage",
            processed_input_tokens=4,
            generated_tokens=2,
        ),
    )
    other_project_id = str(uuid.uuid4())
    ownership_rows = (
        ("agent_usage", "usage_id", store.agent_usage(project_id)[0].usage_id),
        ("auto_research_child_work", "worker_id", worker_id),
        ("auto_research_child_experiments", "child_episode_id", child_episode_id),
        ("auto_research_child_admissions", "child_id", worker_id),
    )
    for table, identity_column, identity in ownership_rows:
        with store.connection() as connection:
            connection.execute(
                f"UPDATE {table} SET project_id = ? WHERE {identity_column} = ?",
                (other_project_id, identity),
            )
        with pytest.raises(ValueError, match="conflicting projects"):
            store.export_project_transfer_records(project_id, attributions=attributions)
        with store.connection() as connection:
            connection.execute(
                f"UPDATE {table} SET project_id = ? WHERE {identity_column} = ?",
                (project_id, identity),
            )

    with store.connection() as connection:
        connection.execute(
            "UPDATE auto_research_recoveries SET status = 'pending', "
            "admitted_operation_id = NULL WHERE episode_id = ?",
            (episode_id,),
        )
    with pytest.raises(ValueError, match="Auto-research recovery to be settled"):
        store.export_project_transfer_records(project_id, attributions=attributions)


def test_finished_experiment_exports_sanitized_state_wrapup_and_report(
    manifest,
    tmp_path: Path,
) -> None:
    store, project_id, attributions = _store(manifest, tmp_path)
    episode_id = str(uuid.uuid4())
    turn_id = str(uuid.uuid4())
    free_turn_id = str(uuid.uuid4())
    report_task_id = str(uuid.uuid4())
    attempt_id = str(uuid.uuid4())
    report_id = str(uuid.uuid4())
    now = store.now()
    turn_request = RunRequest(
        provider="codex",
        model="gpt-5.6-sol",
        reasoning="high",
        run_on=SOURCE_MACHINE_ID,
        chat_scope="node",
        node_id="node-1",
        chat_id="chat-1",
        session_id="native-experiment-session",
        mode="work",
        patch_kind="experiment_loop",
        control_node_id="node-1",
        control_episode_id=episode_id,
        control_invocation=1,
        control_invocation_ceiling=1,
    ).model_dump(mode="json")
    free_turn_request = {
        **turn_request,
        "trigger": "watcher",
        "control_invocation": 2,
        "charge_turn": False,
        "chat_wake": {"kind": "episode_mail", "item_ids": [], "chains": []},
    }
    report_request = EpisodeReportRunRequest(
        episode_id=episode_id,
        provider="codex",
        model="gpt-5.6-sol",
        reasoning="high",
        run_on=SOURCE_MACHINE_ID,
        session_id="native-experiment-session",
    ).model_dump(mode="json")
    receipt = json.dumps(
        {
            "accepted_handoff": {
                "delivery_operation_id": report_task_id,
                "watcher_ids": [str(uuid.uuid4())],
            },
            "ending": "completed",
            "native_session_id": "native-experiment-session",
            "output_path": "/source/stage/report.html",
            "summary": "Complete.",
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    report_html = "<h1>Completed</h1>"
    archived_by = TransferArchiveActor(
        space_id=store.space_id,
        user_id=str(uuid.uuid4()),
        display_name="Former teammate",
    )
    with store.connection() as connection:
        for operation_id, kind, request, visible in (
            (turn_id, "node_chat", turn_request, 1),
            (free_turn_id, "node_chat", free_turn_request, 1),
            (report_task_id, "episode_report", report_request, 0),
        ):
            connection.execute(
                """
                INSERT INTO graph_runs (
                    operation_id, project_id, episode_id, kind, status, request_json,
                    created_at, updated_at, started_at, finished_at, status_message,
                    runtime_id, native_session_id, stage_machine_id, stage_root,
                    graph_target_json, visible
                ) VALUES (?, ?, ?, ?, 'succeeded', ?, ?, ?, ?, ?, 'Finished',
                          'codex.exec-json.v1', 'native-experiment-session', 'source-gpu',
                          '/source/stage', '{"kind":"main","branch_id":null}', ?)
                """,
                (
                    operation_id,
                    project_id,
                    episode_id,
                    kind,
                    json.dumps(request, separators=(",", ":")),
                    now,
                    now,
                    now,
                    now,
                    visible,
                ),
            )
        connection.execute(
            """
            INSERT INTO episodes (
                episode_id, project_id, mode, control_node_id, graph_target_json,
                root_operation_id, status, invocation_ceiling, invocations_used,
                ending, wrapup_state, report_attempts_used, created_at, updated_at, ended_at
            ) VALUES (?, ?, 'experiment_loop', 'node-1',
                      '{"kind":"main","branch_id":null}', ?, 'completed', 1, 1,
                      'completed', 'ready', 1, ?, ?, ?)
            """,
            (episode_id, project_id, turn_id, now, now, now),
        )
        connection.executemany(
            "INSERT INTO episode_invocations VALUES (?, ?, ?, ?)",
            [(episode_id, turn_id, 1, now), (episode_id, free_turn_id, 2, now)],
        )
        connection.execute(
            """
            INSERT INTO experiment_episode_state (
                episode_id, provider, machine_id,
                native_session_id, stage_machine_id, stage_root, chat_id,
                last_turn_operation_id, last_turn_invocation, last_graph_result,
                last_watcher_ids_json, context_baseline_json, session_diagnostic,
                created_at, updated_at
            ) VALUES (?, 'codex', 'source-gpu',
                      'native-experiment-session', 'source-gpu', '/source/stage',
                      'chat-1', ?, 1, 'accepted', '[]',
                      '{"session_id":"native-experiment-session"}', 'Historical only.', ?, ?)
            """,
            (episode_id, turn_id, now, now),
        )
        connection.execute(
            """
            INSERT INTO episode_report_attempts (
                attempt_id, episode_id, attempt_number, allocation_operation_id,
                status, created_at, updated_at, finished_at
            ) VALUES (?, ?, 1, ?, 'succeeded', ?, ?, ?)
            """,
            (attempt_id, episode_id, report_task_id, now, now, now),
        )
        connection.execute(
            """
            INSERT INTO episode_wrapups (
                episode_id, ending, partial, concluding_operation_id,
                allocation_operation_id, provider, machine_id,
                native_session_id, stage_machine_id, stage_root, output_name, output_path,
                receipt_json, receipt_sha256, state, created_at, updated_at, finished_at
            ) VALUES (?, 'completed', 0, ?, ?, 'codex', 'source-gpu',
                      'native-experiment-session', 'source-gpu', '/source/stage',
                      'report.html', '/source/stage/report.html', ?, ?, 'ready', ?, ?, ?)
            """,
            (
                episode_id,
                turn_id,
                report_task_id,
                receipt,
                hashlib.sha256(receipt.encode()).hexdigest(),
                now,
                now,
                now,
            ),
        )
        connection.execute(
            """
            INSERT INTO episode_reports (
                report_id, episode_id, attempt_id, allocation_operation_id,
                ending, sha256, artifact_id, artifact_version_id, created_at
            ) VALUES (?, ?, ?, ?, 'completed', ?, ?, ?, ?)
            """,
            (
                report_id,
                episode_id,
                attempt_id,
                report_task_id,
                hashlib.sha256(report_html.encode()).hexdigest(),
                report_id,
                hashlib.sha256(report_html.encode()).hexdigest(),
                now,
            ),
        )

    unarchived = store.export_project_transfer_records(project_id, attributions=attributions)
    assert all(episode.archive is None for episode in unarchived.episodes)
    with store.connection() as connection:
        connection.execute(
            """
            INSERT INTO episode_archives (
                episode_id, archived_space_id, archived_user_id, archived_display_name, archived_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                episode_id,
                archived_by.space_id,
                archived_by.user_id,
                archived_by.display_name,
                now,
            ),
        )
    bundle = store.export_project_transfer_records(project_id, attributions=attributions)
    episode = next(item for item in bundle.episodes if item.episode_id == episode_id)
    assert episode.archive is not None
    assert episode.archive.archived_by == archived_by
    assert episode.archive.archived_at == now
    assert episode.experiment is not None
    assert episode.experiment.provider == "codex"
    assert episode.experiment.chat_id == "chat-1"
    assert episode.wrapup is not None
    assert episode.wrapup.receipt.value() == {
        "ending": "completed",
        "summary": "Complete.",
    }
    assert episode.report is not None
    assert episode.report.artifact_id == report_id
    assert [item.invocation_number for item in episode.invocations] == [1, 2]
    free_turn = next(item for item in bundle.tasks if item.operation_id == free_turn_id)
    assert free_turn.request.charge_turn is False
    report_task = next(item for item in bundle.tasks if item.operation_id == report_task_id)
    assert report_task.visible is False
    assert report_task.request.shape == "episode_report"
    serialized = bundle.model_dump_json()
    assert "native-experiment-session" not in serialized
    assert "/source/stage" not in serialized
    assert "source.example" not in serialized

    corruptions = (
        (
            "UPDATE episode_reports SET ending = 'failed' WHERE episode_id = ?",
            "UPDATE episode_reports SET ending = 'completed' WHERE episode_id = ?",
        ),
        (
            "UPDATE episode_report_attempts SET status = 'failed' WHERE episode_id = ?",
            "UPDATE episode_report_attempts SET status = 'succeeded' WHERE episode_id = ?",
        ),
        (
            "UPDATE episode_wrapups SET allocation_operation_id = "
            f"'{turn_id}' WHERE episode_id = ?",
            "UPDATE episode_wrapups SET allocation_operation_id = "
            f"'{report_task_id}' WHERE episode_id = ?",
        ),
        (
            "UPDATE episodes SET wrapup_state = 'failed' WHERE episode_id = ?",
            "UPDATE episodes SET wrapup_state = 'ready' WHERE episode_id = ?",
        ),
    )
    for corrupt, restore in corruptions:
        with store.connection() as connection:
            connection.execute(corrupt, (episode_id,))
        with pytest.raises(ValueError, match="report|wrap-up"):
            store.export_project_transfer_records(project_id, attributions=attributions)
        with store.connection() as connection:
            connection.execute(restore, (episode_id,))

    with store.connection() as connection:
        connection.execute(
            "DELETE FROM experiment_episode_state WHERE episode_id = ?",
            (episode_id,),
        )
    with pytest.raises(ValueError, match="Experiment episode state is missing"):
        store.export_project_transfer_records(project_id, attributions=attributions)


def test_artifact_edit_exports_and_imports_as_inert_provenance(manifest, tmp_path):
    """Admission is intentionally not exercised by transfer, so the historical request
    is inserted directly.
    """
    store, project_id, attributions = _store(manifest, tmp_path)
    now = store.now()
    edit = {
        "artifact_id": "artifact",
        "base_version": "base",
        "operation_id": "edit",
        "origin_operation_id": "origin",
        "reply_episode_id": "episode",
        "episode_id": "episode",
        "stage_root": "/old/stage",
        "stage_machine_id": "old-machine",
        "master_path": "/old/master",
    }
    store.create_agent_task(
        AgentTaskRecord(
            operation_id="edit",
            project_id=project_id,
            kind="artifact_edit",
            status="succeeded",
            request={"message": "Revise this"},
            created_at=now,
            updated_at=now,
            finished_at=now,
            status_message="Finished",
        )
    )
    with store.connection() as connection:
        connection.execute(
            "UPDATE graph_runs SET request_json = ? WHERE operation_id = 'edit'",
            (json.dumps({"artifact_edit": edit, "session_id": "old-session"}),),
        )
    records = store.export_project_transfer_records(project_id, attributions=attributions)
    exported = records.tasks[0]
    assert exported.kind == "artifact_edit"
    target = AppStore(tmp_path / "target.sqlite3")
    with target.connection() as connection:
        target._insert_transfer_tasks(connection, records, {})
    imported = target.agent_task("edit")
    assert imported.history_only
    assert imported.native_session_id is None and imported.stage_root is None
    assert imported.request["artifact_edit"] == {
        key: value
        for key, value in edit.items()
        if key not in {"stage_root", "stage_machine_id", "master_path"}
    }
    assert "session_id" not in imported.request


def test_fork_records_transfer_parent_names_and_archive_state(manifest, tmp_path: Path) -> None:
    from rcp.core.transition_models import GraphHeadRef
    from rcp.transfer.records import TransferRecordBundle

    store, project_id, attributions = _store(manifest, tmp_path)
    parent_id, fork_id = str(uuid.uuid4()), str(uuid.uuid4())
    for branch_id, parent_head, name in (
        (parent_id, GraphHeadRef(revision=0), "parent"),
        (
            fork_id,
            GraphHeadRef(
                target=GraphTargetRef(kind="branch", branch_id=parent_id),
                revision=7,
                transition_id="a" * 64,
            ),
            "fork",
        ),
    ):
        store.create_graph_branch(
            project_id=project_id,
            branch_id=branch_id,
            owner_episode_id=None,
            parent_head=parent_head,
            created_by=f"human:{branch_id}",
            name=name,
        )
    store.rename_branch(project_id, fork_id, "renamed")
    with store.connection() as connection:
        connection.execute("UPDATE graph_branches SET archived=1 WHERE branch_id=?", (fork_id,))
    records = store.export_project_transfer_records(project_id, attributions=attributions)
    records.validate_canonical_branches({})
    fork = next(branch for branch in records.branches if branch.branch_id == fork_id)
    assert fork.parent_head.target.branch_id == parent_id
    assert fork.parent_head.transition_id == "a" * 64
    assert fork.reserved_names == ("fork", "renamed")
    assert fork.archived
    invalid = records.model_dump(mode="python")
    invalid["branches"] = (fork,)
    with pytest.raises(ValueError):
        TransferRecordBundle.model_validate(invalid)
    with store.connection() as connection:
        for table in ("graph_branches", "branch_names", "branch_name_reservations"):
            connection.execute(f"DELETE FROM {table} WHERE project_id=?", (project_id,))
        store._insert_transfer_episodes(connection, records, {})
    assert store.export_project_transfer_records(project_id, attributions=attributions) == records


def test_paper_records_carry_a_migrated_old_writer_folder_identity_and_history(
    manifest, tmp_path: Path
) -> None:
    from rcp.paper.folder import LocalPaperFolder, read_paper_folder
    from rcp.paper.folder_io import paper_root
    from rcp.paper.migration import migrate_paper
    from rcp.server_ops import backup_paper
    from rcp.transfer.records import TransferRecordBundle
    from rcp.transport import LocalStateWorkspace
    from tests.paper_legacy_seed import legacy_tree, seed_legacy_paper

    source, project_id, attributions = _store(manifest, tmp_path)
    target = AppStore(tmp_path / "target.sqlite3")
    seed_legacy_paper(source, project_id, None)
    folder = LocalPaperFolder(paper_root(tmp_path / "source-data", project_id))
    state = tmp_path / "empty-state"
    state.mkdir()
    workspace = LocalStateWorkspace(state, str(state))
    assert migrate_paper(source, project_id, folder, lambda: workspace)
    files = read_paper_folder(folder)
    exported = source.export_project_transfer_records(
        project_id, attributions=attributions, paper_files=files
    )
    restored = TransferRecordBundle.model_validate_json(exported.model_dump_json())
    assert restored.schema_version == TRANSFER_RECORD_SCHEMA_VERSION
    assert restored.paper is not None and restored.paper == exported.paper
    assert set(restored.paper.tables) <= {
        "paper_files",
        "paper_versions",
        "paper_blobs",
        "paper_version_texts",
    }
    assert backup_paper.section_files(restored.paper) == legacy_tree()
    assert {file.path: file.file_id for file in restored.paper.files} == {
        "chapter.tex": "chapter",
        "figures/plot.png": "figure",
        "sections/intro.md": "intro",
    }
    with target.connection() as connection:
        target._insert_transfer_paper(connection, restored)
        assert backup_paper.capture_paper_section(connection, project_id, files) == exported.paper
        names = connection.execute(
            "SELECT name FROM paper_versions WHERE project_id=?", (project_id,)
        ).fetchall()
        assert [tuple(row) for row in names] == [("Legacy canonical",)]


@pytest.mark.parametrize("recipient_kind", ["chat", "episode"])
def test_experiment_mail_transfer_roundtrip_stays_inert(manifest, tmp_path, recipient_kind):
    from rcp.storage import AutoResearchMessageRecord, EpisodeRecord

    store, project_id, attributions = _store(manifest, tmp_path)
    actor = authorized_human(store)
    now = store.now()
    episode_id = str(uuid.uuid4())
    store.create_episode(
        EpisodeRecord(
            episode_id=episode_id,
            project_id=project_id,
            mode="experiment_loop",
            control_node_id="node-1",
            status="queued",
            invocation_ceiling=1,
            authorized_by=actor,
            created_at=now,
            updated_at=now,
        )
    )
    with store.connection() as connection:
        connection.execute(
            "INSERT INTO experiment_episode_state (episode_id,created_at,updated_at) VALUES (?,?,?)",
            (episode_id, now, now),
        )
    store.end_episode_without_report(episode_id, ending="failed")
    message = AutoResearchMessageRecord(
        message_id=str(uuid.uuid4()),
        episode_id=episode_id,
        sender_role="human",
        authorized_by=actor,
        recipient_kind=recipient_kind,
        recipient_chat_id="parent-chat" if recipient_kind == "chat" else None,
        item_kind="message",
        source_ref="source",
        body="Retained history",
        created_at=now,
        delivered_at=now,
    )
    with store.connection() as connection:
        store._insert_auto_research_message(connection, message)
    bundle = store.export_project_transfer_records(project_id, attributions=attributions)
    target = AppStore(tmp_path / "mail-import.sqlite3")
    target.upsert_project(store.project(project_id))
    with target.connection() as connection:
        target._insert_transfer_episodes(
            connection, bundle, {item.archive_actor_id: item for item in attributions}
        )
    imported = target.auto_research_message(message.message_id)
    assert imported is not None
    assert imported.recipient_kind == recipient_kind
    assert imported.recipient_chat_id == message.recipient_chat_id
    assert imported.source_ref == "source"
    assert (
        target.pending_episode_mail(recipient_kind, message.recipient_chat_id or episode_id) == []
    )
    assert (
        target.export_project_transfer_records(project_id, attributions=attributions).episodes
        == bundle.episodes
    )


@pytest.mark.parametrize("charge_turn", [False, True, None])
def test_experiment_turn_charge_survives_transfer_history(charge_turn) -> None:
    from rcp.transfer.records import TransferRunRequestHistory, capture_task_request_history

    request = RunRequest(
        provider="codex",
        mode="work",
        patch_kind="experiment_loop",
        trigger="watcher",
        control_node_id="node-1",
        control_episode_id=str(uuid.uuid4()),
        control_invocation=3,
        control_invocation_ceiling=2,
    ).model_dump(mode="json")
    if charge_turn is None:
        request.pop("charge_turn", None)
    else:
        request["charge_turn"] = charge_turn

    history = capture_task_request_history("node_chat", request)
    restored = TransferRunRequestHistory.model_validate_json(history.model_dump_json())

    assert restored.charge_turn is (charge_turn is not False)
    assert restored.control_invocation == 3
