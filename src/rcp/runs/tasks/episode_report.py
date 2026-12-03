from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import AsyncGenerator
from contextlib import aclosing, suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel, ConfigDict, Field

from rcp.agents import AgentEvent, AgentLauncher
from rcp.agents.continuation_prompt import LaunchPhase, classify, compose
from rcp.agents.episode_report_prompt import episode_report_task_contract
from rcp.agents.prompts import PromptFactory, _invoked_package_section, invoked_package_pointers
from rcp.agents.provider_accounts import LoginRefusal, ProviderAccounts, record_provider_failure
from rcp.agents.write_scope import ProjectWriteScope, resolve_project_write_scope
from rcp.artifacts import classify_artifact_bytes, html_document_title
from rcp.limits import CHAT_ARTIFACT_MAX_FILE_BYTES
from rcp.machine_cards import BACKEND_MACHINE_ID, card
from rcp.providers import AgentCapability, ProviderId, profile_for
from rcp.providers.browser_grant import BrowserGrant, browser_prompt_line
from rcp.runs.codex_resume import REFUSAL, RETRY, record_refusal
from rcp.runs.shared import (
    _ProviderOutcome,
    _record_agent_launch_receipt,
    _sse,
    _stage_or_reuse_task_input,
    _stream_agent_events,
    _task_token,
)
from rcp.service import ProjectService, RunRequest
from rcp.skill_registry import SkillSelection, official_registry
from rcp.skills.staging import skill_bundle_label, stage_skill_selection
from rcp.storage import (
    AgentTaskRecord,
    AppStore,
    Artifact,
    EpisodeRecord,
    EpisodeReportAttemptRecord,
    EpisodeReportRecord,
    EpisodeWrapupRecord,
)
from rcp.transport import RemoteRunStage, RunStageMailbox, StateUnavailable

if TYPE_CHECKING:
    from rcp.background import AgentTaskExecution
    from rcp.runs.recorded_turn import RecordedProviderTurn

_REPORT_SKILL_ID = "episode-report"
_REPORT_OUTPUT_DEFAULT = "episode-report.html"


class EpisodeReportRunRequest(BaseModel):
    """The complete, frozen provider binding for one hidden report allocation."""

    model_config = ConfigDict(extra="forbid", strict=True)

    episode_id: str = Field(min_length=1)
    provider: ProviderId
    model: str
    reasoning: str
    fast: bool = False
    run_on: str = Field(min_length=1)
    session_id: str = Field(min_length=1)


@dataclass(frozen=True)
class _CanonicalReportTurn:
    task: AgentTaskRecord
    request: EpisodeReportRunRequest
    episode: EpisodeRecord
    wrapup: EpisodeWrapupRecord


@dataclass(frozen=True)
class _ReportStage:
    local: Path | None
    remote: RemoteRunStage | None
    workspace: Path
    machine_id: str
    execution_host: str
    provider_binary: str | None


async def stream_episode_report_run(
    service: ProjectService,
    launcher: AgentLauncher,
    request: EpisodeReportRunRequest,
    execution: AgentTaskExecution,
    *,
    recorded: bool = False,
    consumed_pass: str | None = None,
) -> AsyncGenerator[str, None]:
    """Run at most three hidden report calls inside one exact episode continuation.

    `recorded` settles a call its host finished while RCP was away; an outage
    then propagates so reconciliation retries rather than ending the wrap-up.
    `consumed_pass` is that call's pass: it stays open, and so recoverable,
    until a retry is about to take its place.

    Operational context is deliberately absent. The native provider session supplies its retained
    context; RCP adds the immutable compact receipt, staged official methods, and an optional
    diagnostic produced by the immediately preceding report attempt. A refused Codex
    transcript adds its history pointer to the one fresh report attempt.
    """

    try:
        turn = _canonical_report_turn(execution, request)
        existing = execution.store.episode_report(turn.episode.episode_id, include_deleted=True)
        if existing is not None:
            if turn.wrapup.state != "ready":
                raise ValueError("The episode report exists outside a ready wrap-up.")
            yield _report_ready_frame(existing)
            yield _sse(AgentEvent(event="done"))
            return
        if turn.wrapup.state == "failed":
            yield _sse(
                AgentEvent(
                    event="error",
                    text=turn.wrapup.diagnostic or "Episode report generation failed.",
                )
            )
            return

        stage = _open_exact_report_stage(service, execution.store, turn)
        output_name, report_output_path = _exact_report_output(turn.wrapup, stage)
        mailbox = RunStageMailbox.for_stage(local_stage=stage.local, remote_stage=stage.remote)
        capability: AgentCapability = "work_auto"
        write_scope = resolve_project_write_scope(
            manifest=service.manifest,
            # The report writes only its stage, never a repository.
            truth_scope=[],
            project_id=turn.task.project_id,
            machine=card(execution.store, turn.request.run_on),
            capability=capability,
            stage_root=(
                str(stage.remote.root)
                if stage.remote is not None and stage.remote.root is not None
                else str(stage.workspace)
            ),
            workspace_root=str(stage.workspace),
            admitted_aliases=[],
            repository_pointers=[],
            remote_stage=stage.remote,
            app_data_dir=None,
            repository_inventory=service.repository_ownership_inventory(
                project_id=turn.task.project_id
            ),
        )
        # What a recorded pass needs to decode this call; the same on every re-entry.
        retained = write_scope.model_dump_json()
        execution.store.record_agent_task_contract(
            execution.operation_id,
            EPISODE_REPORT_FINALIZATION_ROLE,
            retained,
            hashlib.sha256(retained.encode("utf-8")).hexdigest(),
        )
        attempt = execution.store.current_episode_report_attempt(turn.episode.episode_id)
        if attempt is not None and attempt.status == "running":
            recovered = _reconcile_running_attempt(execution, turn, attempt, mailbox, output_name)
            if recovered is not None:
                yield _report_ready_frame(recovered)
                yield _sse(AgentEvent(event="done"))
                return
            episode = execution.store.episode(turn.episode.episode_id)
            assert episode is not None
            if episode.wrapup_state == "failed":
                yield _terminal_report_error(episode)
                return
            attempt = None

        # Finish every mechanical preflight before reserving a new provider-call attempt. A
        # queued attempt may already exist after a crash between its durable reservation and call.
        receipt_path = _stage_and_verify_receipt(turn.wrapup, stage)
        selection, skill_pointers, report_skill_path = _stage_and_verify_report_skills(
            service, turn.wrapup, stage
        )
        previous_report_path = _stage_previous_report(execution.store, turn, stage)
        invoked_pointers = invoked_package_pointers(
            skill_pointers, workflow_ids=[], skill_ids=[_REPORT_SKILL_ID]
        )
        inputs_path = _inputs_path(stage)

        while True:
            if not _fresh_report_attempt_available(execution, turn):
                raise ValueError("The fresh episode report attempt did not produce a report.")
            fresh_session = execution.store.agent_task_has_receipt(execution.operation_id, REFUSAL)
            session_id = None if fresh_session else turn.wrapup.native_session_id
            accounts = ProviderAccounts.for_store(execution.store)
            resolved, _ = accounts.resolve_login(
                request.provider,
                stage.machine_id,
                turn.episode.authorized_by.user_id if turn.episode.authorized_by else None,
            )
            if isinstance(resolved, LoginRefusal):
                reason = resolved.detail
                # The hidden allocation is durable; a credential block spends no
                # new report attempt and leaves its existing wrap-up for recovery.
                execution.store.fail_agent_task(
                    execution.operation_id, reason, failure_kind="provider_auth"
                )
                yield _sse(AgentEvent(event="error", text=reason))
                return
            attempt_number = (
                attempt.attempt_number
                if attempt is not None
                else _next_attempt_number(execution, turn)
            )
            diagnostic = _prior_attempt_diagnostic(execution, turn, attempt_number)
            diagnostic_path = (
                _stage_correction_diagnostic(turn, attempt_number, diagnostic, stage)
                if diagnostic is not None
                else None
            )
            contract = episode_report_task_contract(
                project_name=service.manifest.name,
                ending=cast(str, turn.wrapup.ending),
                partial=turn.wrapup.partial,
                receipt_path=receipt_path,
                receipt_sha256=turn.wrapup.receipt_sha256,
                report_skill_path=report_skill_path,
                report_output_path=report_output_path,
                skill_pointers=skill_pointers,
                correction_diagnostic_path=diagnostic_path,
                previous_report_path=previous_report_path,
            )
            contract_path, prompt = _stage_attempt_contract(
                execution,
                attempt_number,
                stage,
                contract,
                LaunchPhase(session_id=session_id, phase="report"),
                invoked_pointers,
            )

            # A retained output from an older operational turn or failed report attempt must never
            # be accepted as this provider call's deliverable.
            mailbox.remove(output_name)
            if stage.remote is not None:
                # Finish the entire report-only input batch while no attempt is active. Transport
                # or exact-stage loss here is an unlaunchable wrap-up, not a provider call.
                stage.remote.finalize_inputs()

            if attempt is None:
                attempt = execution.store.allocate_episode_report_attempt(turn.episode.episode_id)
                if attempt.attempt_number != attempt_number:
                    raise RuntimeError("Episode report attempt allocation changed under launch.")
            if fresh_session and not execution.store.agent_task_has_receipt(
                execution.operation_id, RETRY
            ):
                execution.store.record_agent_task_receipt(
                    execution.operation_id,
                    RETRY,
                    {"reason": "login_switch", "attempt": 1, "attempt_id": attempt.attempt_id},
                    tier="summary",
                )
            if consumed_pass is not None:
                # Every preflight passed, so the retry takes over from here.
                execution.store.finish_remote_provider_pass(execution.operation_id, consumed_pass)
                consumed_pass = None
            execution.store.mark_episode_report_attempt_running(attempt.attempt_id)
            _record_agent_launch_receipt(
                execution,
                cast(RunRequest, request),
                prompt=prompt,
                contract_path=contract_path,
                remote=bool(stage.execution_host),
                resumed=session_id is not None,
                write_scope=write_scope,
                continuation="episode_report",
                extra={
                    "surface": "episode_report",
                    "role": "report",
                    "episode_id": turn.episode.episode_id,
                    "allocation_operation_id": turn.task.operation_id,
                    "attempt_id": attempt.attempt_id,
                    "attempt_number": attempt.attempt_number,
                    "capability": capability,
                    "graph_authority": "none",
                    "dispatch_authority": "none",
                    "report_output_path": report_output_path,
                    "report_skill_id": _REPORT_SKILL_ID,
                    "report_skill_version": turn.wrapup.skill_version,
                    "workflow_ids": selection.workflow_ids,
                    "skill_ids": selection.skill_ids,
                    "resolved_skill_packages": [
                        item.model_dump(mode="json") for item in selection.resolved_skill_packages
                    ],
                },
            )

            outcome = _ProviderOutcome(session_id=session_id)
            provider_errors: list[str] = []
            try:
                async with aclosing(
                    _stream_agent_events(
                        launcher,
                        cast(RunRequest, request),
                        prompt,
                        service=service,
                        workspace=stage.workspace,
                        session_id=session_id,
                        read_dirs=[inputs_path],
                        write_dirs=[],
                        write_scope=write_scope,
                        execution_host=stage.execution_host,
                        execution=execution,
                        remote_stage=stage.remote,
                        capability=capability,
                        outcome=outcome,
                        binary=stage.provider_binary,
                    )
                ) as stream:
                    async for frame in stream:
                        event = _event_from_frame(frame)
                        if event.event == "error" and event.text.strip():
                            provider_errors.append(" ".join(event.text.split())[:1000])
                        if event.event in {"remote_result_pending", "rate_limit"}:
                            # Pending holds the task; a rate_limit snapshot feeds settlement.
                            yield frame
                        if event.usage is not None or event.status is not None:
                            # Usage is still real accounting, and status still feeds the
                            # live panel, even though intermediate report failures and
                            # progress stay off the user-visible task stream.
                            yield _sse(
                                AgentEvent(event="raw", usage=event.usage, status=event.status)
                            )
            except (OSError, RuntimeError, StateUnavailable, ValueError) as exc:
                outcome.failed = True
                provider_errors.append(" ".join(str(exc).split())[:1000])
            if outcome.remote_result_pending:
                # The attempt stays running; its recorded pass re-enters below.
                return

            auth_frame = _settle_provider_auth_failure(
                execution, request, stage.execution_host, attempt, provider_errors
            )
            if auth_frame is not None:
                yield auth_frame
                return

            if not fresh_session and outcome.session_id != turn.wrapup.native_session_id:
                diagnostic = (
                    "Episode report continuation changed the frozen native provider session."
                )
                execution.store.finish_episode_report_error(attempt.attempt_id, diagnostic)
                yield _sse(AgentEvent(event="error", text=diagnostic))
                return

            if outcome.paused:
                diagnostic = "Episode report provider call was interrupted before completion."
                episode, _failed = execution.store.record_episode_report_attempt_error(
                    attempt.attempt_id,
                    diagnostic,
                )
                if episode.wrapup_state == "failed":
                    yield _terminal_report_error(episode)
                    return
                if execution.control.pause_requested.is_set():
                    yield _sse(
                        AgentEvent(
                            event="paused",
                            text=(
                                "Episode report generation was interrupted and will be "
                                "reconciled automatically."
                            ),
                        )
                    )
                    return
                _record_retryable_error(execution, attempt, diagnostic)
                attempt = None
                continue

            if outcome.failed or not outcome.completed:
                diagnostic = (
                    provider_errors[-1]
                    if provider_errors
                    else f"{request.provider} produced no completed episode report result."
                )
                episode, _failed = execution.store.record_episode_report_attempt_error(
                    attempt.attempt_id,
                    diagnostic,
                )
                if episode.wrapup_state == "failed":
                    yield _terminal_report_error(episode)
                    return
                _record_retryable_error(execution, attempt, diagnostic)
                attempt = None
                continue

            try:
                html = _read_valid_report(mailbox, output_name)
            except (FileNotFoundError, ValueError) as exc:
                diagnostic = _report_validation_diagnostic(exc)
                episode, _failed = execution.store.record_episode_report_attempt_error(
                    attempt.attempt_id,
                    diagnostic,
                )
                if episode.wrapup_state == "failed":
                    yield _terminal_report_error(episode)
                    return
                _record_retryable_error(execution, attempt, diagnostic)
                attempt = None
                continue

            report = _finish_report(execution, turn, attempt, html)
            yield _report_ready_frame(report)
            yield _sse(AgentEvent(event="done"))
            return
    except (KeyError, OSError, StateUnavailable, ValueError) as exc:
        if recorded and isinstance(exc, StateUnavailable):
            raise
        diagnostic = " ".join(str(exc).split()) or "Episode report generation failed."
        _settle_unlaunchable_existing_wrapup(execution, request.episode_id, diagnostic)
        yield _sse(AgentEvent(event="error", text=diagnostic))


EPISODE_REPORT_FINALIZATION_ROLE = "episode_report_finalization"


async def finalize_recorded_episode_report_result(
    service: ProjectService,
    launcher: AgentLauncher,
    request: RunRequest,
    data_dir: Path,
    execution: AgentTaskExecution,
    recorded: RecordedProviderTurn,
) -> AsyncGenerator[str, None]:
    """Settle a report call its host recorded: the report is the HTML file it left.

    Re-entering the run reconciles the running attempt from the stage, exactly as
    after a crash, once the recorded pass is held to the frozen session.
    """

    # Settlement helpers import the task engine, which imports this module.
    from rcp.runs.recorded_settlement import (
        absorb_recorded_events,
        provider_turn_request,
        refuse_recorded_session_mismatch,
    )
    from rcp.runs.recorded_turn import decode_recorded_turn

    del data_dir
    report_request = cast(EpisodeReportRunRequest, request)
    turn = _canonical_report_turn(execution, report_request)
    retained = execution.store.agent_task_contract(
        execution.operation_id, EPISODE_REPORT_FINALIZATION_ROLE
    )
    if retained is None:
        raise ValueError("The episode report finalization context is unavailable.")
    stage = _open_exact_report_stage(service, execution.store, turn)
    verdict = decode_recorded_turn(
        recorded,
        provider_turn_request(
            stage.workspace,
            recorded,
            capability="work_auto",
            write_scope=ProjectWriteScope.model_validate_json(retained),
        ),
    )
    session_id = (
        None
        if execution.store.agent_task_has_receipt(execution.operation_id, RETRY)
        else turn.wrapup.native_session_id
    )
    outcome = _ProviderOutcome(session_id=session_id)
    refused = refuse_recorded_session_mismatch(execution, outcome, verdict, session_id)
    attempt = execution.store.current_episode_report_attempt(turn.episode.episode_id)
    if refused and attempt is not None:
        execution.store.finish_episode_report_error(
            attempt.attempt_id,
            "Episode report continuation changed the frozen native provider session.",
        )
    for frame in refused:
        yield frame
    if refused:
        return
    for frame in absorb_recorded_events(outcome, verdict):
        # As live, only accounting reaches the task; provider errors stay internal.
        if _event_from_frame(frame).event == "raw":
            yield frame
    if not outcome.completed and attempt is not None and attempt.status == "running":
        # As live: a call that failed publishes nothing it left, and its retry,
        # if any remain, runs when the report run re-enters below. A replay of
        # this pass finds its attempt already counted, or a queued retry that
        # is not its own, and only re-enters.
        errors = [
            " ".join(event.text.split())[:1000]
            for event in verdict.events
            if event.event == "error" and event.text.strip()
        ]
        for error in errors:
            record_refusal(
                execution,
                provider=report_request.provider,
                session_id=session_id,
                machine_id=stage.machine_id,
                host=stage.execution_host,
                error=error,
            )
        auth_frame = _settle_provider_auth_failure(
            execution, report_request, stage.execution_host, attempt, errors
        )
        if auth_frame is not None:
            yield auth_frame
            return
        diagnostic = (
            errors[-1]
            if errors
            else f"{request.provider} produced no completed episode report result."
        )
        episode, _failed = execution.store.record_episode_report_attempt_error(
            attempt.attempt_id, diagnostic
        )
        if episode.wrapup_state == "failed":
            yield _terminal_report_error(episode)
            return
        _record_retryable_error(execution, attempt, diagnostic)
    async with aclosing(
        stream_episode_report_run(
            service,
            launcher,
            report_request,
            execution,
            recorded=True,
            consumed_pass=recorded.pid_file,
        )
    ) as stream:
        async for frame in stream:
            yield frame


def _fresh_report_attempt_available(
    execution: AgentTaskExecution,
    turn: _CanonicalReportTurn,
) -> bool:
    """Keep queued and sign-in-blocked calls recoverable within the report budget."""
    retry = next(
        (
            r
            for r in execution.store.agent_task_receipts(execution.operation_id)
            if r.category == RETRY
        ),
        None,
    )
    if retry is None:
        return True
    attempts = execution.store.episode_report_attempts(turn.episode.episode_id)
    first = next(
        (
            index
            for index, attempt in enumerate(attempts)
            if attempt.attempt_id == retry.payload.get("attempt_id")
        ),
        None,
    )
    if first is None:
        return False
    # A queued allocation has not called the provider. Authentication failures
    # retain the ordinary sign-in recovery path; any other failed fresh call
    # consumes the fallback, even when report attempts remain.
    return all(
        attempt.status == "queued"
        or (
            attempt.status == "failed"
            and profile_for(turn.request.provider).credential_failure(attempt.error or "")
        )
        for attempt in attempts[first:]
    )


def _canonical_report_turn(
    execution: AgentTaskExecution,
    supplied: EpisodeReportRunRequest,
) -> _CanonicalReportTurn:
    task = execution.store.agent_task(execution.operation_id)
    if task is None or task.kind != "episode_report" or task.visible:
        raise ValueError("Episode report execution requires its one durable hidden task.")
    durable = EpisodeReportRunRequest.model_validate(task.request)
    if durable != supplied:
        raise ValueError("Episode report launch request differs from its durable hidden task.")
    if task.episode_id != durable.episode_id:
        raise ValueError("The hidden report task changed its episode lineage.")
    if task.dispatch_authority is not None:
        raise ValueError("Episode report generation cannot carry dispatch or graph authority.")

    episode = execution.store.episode(durable.episode_id)
    wrapup = execution.store.episode_wrapup(durable.episode_id)
    if episode is None or wrapup is None:
        raise ValueError("Episode report execution lost its durable episode wrap-up.")
    if episode.project_id != task.project_id or wrapup.episode_id != episode.episode_id:
        raise ValueError("Episode report execution crossed its project or episode boundary.")
    if episode.ending is None or wrapup.ending != episode.ending or episode.ending == "stopped":
        raise ValueError("Episode report execution does not match a reportable semantic ending.")
    if episode.wrapup_state not in {"pending", "running", "ready", "failed"}:
        raise ValueError("Episode report execution is outside its durable wrap-up lifecycle.")
    if wrapup.state != episode.wrapup_state:
        raise ValueError("Episode and wrap-up report states disagree.")
    if wrapup.allocation_operation_id != task.operation_id:
        raise ValueError("Episode report execution changed its hidden allocation.")
    if (
        wrapup.concluding_operation_id is None
        or _concluding_operation_id(execution, task) != wrapup.concluding_operation_id
    ):
        raise ValueError("Episode report execution changed its concluding task lineage.")
    frozen = {
        "provider": wrapup.provider,
        "run_on": wrapup.machine_id,
        "session_id": wrapup.native_session_id,
    }
    changed = [field for field, value in frozen.items() if getattr(durable, field) != value]
    if changed:
        raise ValueError("Episode report execution changed its frozen " + ", ".join(changed) + ".")
    if (
        task.native_session_id != wrapup.native_session_id
        or (task.stage_machine_id or "") != (wrapup.stage_machine_id or "")
        or task.stage_root != wrapup.stage_root
        or (execution.stage_machine_id or "") != (wrapup.stage_machine_id or "")
        or execution.stage_root != wrapup.stage_root
    ):
        raise ValueError("Episode report execution changed its frozen native session or stage.")
    if not wrapup.native_session_id or not wrapup.stage_root:
        raise ValueError("Episode report execution has no complete native session and stage.")
    return _CanonicalReportTurn(task=task, request=durable, episode=episode, wrapup=wrapup)


def _concluding_operation_id(execution: AgentTaskExecution, task: AgentTaskRecord) -> str | None:
    """The visible turn a report task continues, through the report tasks it retries."""

    parent_id = task.parent_operation_id
    seen = {task.operation_id}
    while parent_id is not None and parent_id not in seen:
        parent = execution.store.agent_task(parent_id)
        if (
            parent is None
            or parent.kind != "episode_report"
            or parent.episode_id != task.episode_id
        ):
            return parent_id
        seen.add(parent_id)
        parent_id = parent.parent_operation_id
    return None


def _open_exact_report_stage(
    service: ProjectService,
    store: AppStore,
    turn: _CanonicalReportTurn,
) -> _ReportStage:
    try:
        machine = card(store, turn.request.run_on)
    except KeyError:
        raise ValueError(
            f"Unknown episode report execution machine: {turn.request.run_on}"
        ) from None
    stage_root = cast(str, turn.wrapup.stage_root)
    if machine.host:
        if turn.wrapup.stage_machine_id != machine.machine_id:
            raise ValueError("Episode report remote stage differs from its frozen machine.")
        remote = RemoteRunStage(machine.host).attach(stage_root)
        return _ReportStage(
            local=None,
            remote=remote,
            workspace=Path(str(remote.workspace)),
            machine_id=machine.machine_id,
            execution_host=machine.host,
            provider_binary=service.launcher.provider_binary(
                turn.request.provider, machine.machine_id
            ),
        )

    local = Path(stage_root)
    if (
        turn.wrapup.stage_machine_id or BACKEND_MACHINE_ID
    ) != BACKEND_MACHINE_ID or not local.is_absolute():
        raise ValueError("Episode report local stage differs from its frozen machine.")
    if local.is_symlink() or not local.is_dir():
        raise ValueError("Episode report saved local stage is unavailable or unsafe.")
    return _ReportStage(
        local=local,
        remote=None,
        workspace=local,
        machine_id=machine.machine_id,
        execution_host="",
        provider_binary=service.launcher.provider_binary(turn.request.provider, machine.machine_id),
    )


def _stage_and_verify_receipt(wrapup: EpisodeWrapupRecord, stage: _ReportStage) -> str:
    digest = hashlib.sha256(wrapup.receipt_json.encode("utf-8")).hexdigest()
    if digest != wrapup.receipt_sha256:
        raise ValueError("Episode report receipt differs from its frozen digest.")
    label = f"episode-report-receipt-{wrapup.receipt_sha256[:20]}.json"
    path = _stage_or_reuse_task_input(stage.local, stage.remote, label, wrapup.receipt_json)
    if stage.remote is not None:
        # A new remote immutable input is queued locally until its batch is committed. Commit the
        # receipt before reading it back so verification never mistakes pending local bytes for
        # execution-host state. Later skill/contract inputs form their own finalized batch.
        stage.remote.finalize_inputs()
    staged = (
        stage.remote.read_input_text(label)
        if stage.remote is not None
        else Path(path).read_text(encoding="utf-8")
    )
    if (
        staged != wrapup.receipt_json
        or hashlib.sha256(staged.encode("utf-8")).hexdigest() != wrapup.receipt_sha256
    ):
        raise ValueError("Staged episode report receipt differs from its frozen bytes.")
    return path


def _stage_and_verify_report_skills(
    service: ProjectService, wrapup: EpisodeWrapupRecord, stage: _ReportStage
) -> tuple[SkillSelection, list[dict[str, object]], str]:
    reference = official_registry().package("skill", _REPORT_SKILL_ID).reference()
    if wrapup.skill_id != reference.id or wrapup.skill_version != reference.version:
        raise ValueError("Episode wrap-up does not pin the current official episode-report skill.")
    selection = service.resolve_skill_selection(RunRequest(), required_skill_ids=[_REPORT_SKILL_ID])
    pointers = stage_skill_selection(
        selection,
        local_stage=stage.local,
        remote_stage=stage.remote,
        label=skill_bundle_label(selection),
        reuse_existing=True,
    )
    report_pointer = next(
        (
            item
            for item in pointers
            if item.get("kind") == "skill" and item.get("id") == _REPORT_SKILL_ID
        ),
        None,
    )
    if report_pointer is None or report_pointer.get("version") != reference.version:
        raise ValueError("Episode report staging did not resolve its required official skill.")
    return selection, pointers, str(PurePosixPath(str(report_pointer["path"])) / "SKILL.md")


def _exact_report_output(
    wrapup: EpisodeWrapupRecord,
    stage: _ReportStage,
) -> tuple[str, str]:
    output_name = wrapup.output_name or _REPORT_OUTPUT_DEFAULT
    output_path = wrapup.output_path
    if output_path is None:
        raise ValueError("Episode report wrap-up has no frozen output path.")
    expected = (
        PurePosixPath(str(stage.remote.workspace)) / output_name
        if stage.remote is not None
        else Path(stage.workspace) / output_name
    )
    if stage.remote is not None:
        matches = PurePosixPath(output_path) == expected
    else:
        matches = Path(output_path).absolute() == cast(Path, expected).absolute()
    if not matches:
        raise ValueError("Episode report output path is outside its exact saved workspace.")
    return output_name, output_path


def _inputs_path(stage: _ReportStage) -> Path:
    if stage.remote is not None:
        assert stage.remote.root is not None
        return Path(str(stage.remote.root / "inputs"))
    assert stage.local is not None
    return stage.local / "inputs"


def _prior_attempt_diagnostic(
    execution: AgentTaskExecution,
    turn: _CanonicalReportTurn,
    attempt_number: int,
) -> str | None:
    if attempt_number <= 1:
        return None
    attempts = execution.store.episode_report_attempts(turn.episode.episode_id)
    prior = next(
        (item for item in reversed(attempts) if item.attempt_number < attempt_number),
        None,
    )
    if prior is None or prior.status != "failed" or not prior.error:
        raise ValueError("Episode report retry lost its preceding correction diagnostic.")
    return prior.error


def _next_attempt_number(
    execution: AgentTaskExecution,
    turn: _CanonicalReportTurn,
) -> int:
    attempts = execution.store.episode_report_attempts(turn.episode.episode_id)
    if any(item.status in {"queued", "running", "succeeded"} for item in attempts):
        raise ValueError("Episode report attempt ledger has an unexpected active result.")
    return (attempts[-1].attempt_number if attempts else 0) + 1


def _stage_correction_diagnostic(
    turn: _CanonicalReportTurn,
    attempt_number: int,
    diagnostic: str,
    stage: _ReportStage,
) -> str:
    content = json.dumps(
        {
            "attempt_number": attempt_number - 1,
            "diagnostic": diagnostic,
            "episode_id": turn.episode.episode_id,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return _stage_or_reuse_task_input(
        stage.local,
        stage.remote,
        f"episode-report-diagnostic-{attempt_number}-{digest[:20]}.json",
        content,
    )


def _stage_attempt_contract(
    execution: AgentTaskExecution,
    attempt_number: int,
    stage: _ReportStage,
    contract: str,
    phase: LaunchPhase,
    invoked_skill_pointers: list[dict[str, object]],
) -> tuple[str, str]:
    """Stage the report contract and point to it, with no pointer to the operational master.

    The prompt itself revokes the operational instructions. Both staged copies may already
    exist when a queued attempt is relaunched after a crash, so they are reused rather than
    refused.
    """

    token = _task_token(execution)
    contract_path = _stage_or_reuse_task_input(
        stage.local,
        stage.remote,
        f"task-{token}-episode-report-contract-{attempt_number}.md",
        contract,
    )
    execution.store.record_agent_task_contract(
        execution.operation_id,
        f"episode_report_contract_{attempt_number}",
        contract,
        hashlib.sha256(contract.encode("utf-8")).hexdigest(),
    )
    prompt = compose(
        classify(phase),
        parts=[
            PromptFactory.launch_prompt(contract_path),
            _invoked_package_section(invoked_skill_pointers).strip(),
            browser_prompt_line(BrowserGrant()),
        ],
        master=None,
        delta=None,
    )
    role = f"episode_report_attempt_{attempt_number}"
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    execution.store.record_agent_task_contract(
        execution.operation_id,
        role,
        prompt,
        digest,
    )
    path = _stage_or_reuse_task_input(
        stage.local,
        stage.remote,
        f"task-{token}-episode-report-{attempt_number}.md",
        prompt,
    )
    return path, prompt


def report_rebootstrap_pending(execution: AgentTaskExecution, native_session_id: str) -> bool:
    """Whether this launch must retire episode report instructions from its session.

    The first operational continuation after a report attempt on the same session and
    stage re-opens the operational master, and every later launch does too until one
    such operational task succeeds.
    """

    record = execution.store.agent_task(execution.operation_id)
    if record is None or not record.stage_root:
        raise ValueError("A session continuation has no saved stage to check for a report.")
    return execution.store.episode_report_rebootstrap_pending(
        record.project_id,
        native_session_id,
        stage_machine_id=record.stage_machine_id,
        stage_root=record.stage_root,
    )


def _reconcile_running_attempt(
    execution: AgentTaskExecution,
    turn: _CanonicalReportTurn,
    attempt: EpisodeReportAttemptRecord,
    mailbox: RunStageMailbox,
    output_name: str,
) -> EpisodeReportRecord | None:
    try:
        html = _read_valid_report(mailbox, output_name)
    except (FileNotFoundError, ValueError) as exc:
        diagnostic = (
            "A previously started episode report call was interrupted without a valid retained "
            f"report. {_report_validation_diagnostic(exc)}"
        )
        execution.store.record_episode_report_attempt_error(attempt.attempt_id, diagnostic)
        _record_retryable_error(execution, attempt, diagnostic)
        return None
    return _finish_report(execution, turn, attempt, html)


def _read_valid_report(mailbox: RunStageMailbox, output_name: str) -> str:
    text = mailbox.read_text(output_name, max_bytes=CHAT_ARTIFACT_MAX_FILE_BYTES)
    data = text.encode("utf-8")
    if classify_artifact_bytes(output_name, data) != "text/html":
        raise ValueError("episode report output is not HTML")
    if not text.strip():
        raise ValueError("episode report output is empty")
    return text


def _finish_report(
    execution: AgentTaskExecution,
    turn: _CanonicalReportTurn,
    attempt: EpisodeReportAttemptRecord,
    html: str,
) -> EpisodeReportRecord:
    ending = turn.wrapup.ending
    assert ending is not None
    report_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "rcp-report:" + attempt.attempt_id))
    artifact_id, version_id = _publish_report_artifact(execution, turn, report_id, html)
    report = EpisodeReportRecord(
        report_id=report_id,
        episode_id=turn.episode.episode_id,
        attempt_id=attempt.attempt_id,
        allocation_operation_id=turn.task.operation_id,
        ending=ending,
        sha256=hashlib.sha256(html.encode("utf-8")).hexdigest(),
        artifact_id=artifact_id,
        artifact_version_id=version_id,
        created_at=execution.store.now(),
    )
    _episode, stored = execution.store.finish_episode_report_ready(attempt.attempt_id, report)
    return stored


def _publish_report_artifact(
    execution: AgentTaskExecution,
    turn: _CanonicalReportTurn,
    report_id: str,
    html: str,
) -> tuple[str, str]:
    """Create the chain's report artifact, or publish its next version for a continuation."""

    store = execution.store
    data = html.encode("utf-8")
    previous = store.previous_chain_report(turn.episode.episode_id)
    if previous is not None:
        current = store.artifact(previous.artifact_id)
        if current is None:
            raise ValueError("The chain's report artifact disappeared while publishing.")
        version = store.publish_artifact_version(
            previous.artifact_id,
            base_version=current.current_version,
            operation_id=report_id,
            data=data,
        )
        return previous.artifact_id, version.version_id
    artifact = store.create_artifact(
        Artifact(
            artifact_id=hashlib.sha256(report_id.encode()).hexdigest()[:24],
            project_id=turn.task.project_id,
            supplier="episode_ending",
            live_data_allowed=False,
            supplier_id=turn.episode.episode_id,
            source_name="episode-report.html",
            media_type="text/html",
            created_at=store.now(),
            origin_operation_id=turn.task.operation_id,
            episode_id=turn.episode.episode_id,
            display_title=html_document_title(html),
        ),
        data=data,
    )
    return artifact.artifact_id, artifact.current_version


def _stage_previous_report(
    store: AppStore, turn: _CanonicalReportTurn, stage: _ReportStage
) -> str | None:
    """Stage the chain report a continuation's report supersedes, at its current version."""

    previous = store.previous_chain_report(turn.episode.episode_id)
    if previous is None:
        return None
    html = store.read_artifact_bytes(previous.artifact_id).decode("utf-8")
    digest = hashlib.sha256(html.encode("utf-8")).hexdigest()
    return _stage_or_reuse_task_input(
        stage.local, stage.remote, f"episode-report-previous-{digest[:20]}.html", html
    )


def _settle_provider_auth_failure(
    execution: AgentTaskExecution,
    request: EpisodeReportRunRequest,
    execution_host: str,
    attempt: EpisodeReportAttemptRecord,
    provider_errors: list[str],
) -> str | None:
    """Park a call that failed on sign-in so Verify sign-in can release it."""

    auth_error = next(
        (
            error
            for error in provider_errors
            if profile_for(request.provider).credential_failure(error)
        ),
        None,
    )
    if auth_error is None:
        return None
    # A recorded result recovered after restart has no in-memory generation
    # capture. Park it, but never fence a credential verified since its launch.
    if execution.login_key is not None:
        record_provider_failure(
            execution.store,
            execution.login_key,
            generation=execution.login_generation,
            evidence=auth_error,
            source="report",
        )
    execution.store.record_episode_report_attempt_error(
        attempt.attempt_id, auth_error, provider_auth=True
    )
    return _sse(
        AgentEvent(
            event="error",
            text=(
                f"{profile_for(request.provider).label} must be signed in again. "
                "Sign in on the machine, then use Verify sign-in."
            ),
        )
    )


def _record_retryable_error(
    execution: AgentTaskExecution,
    attempt: EpisodeReportAttemptRecord,
    diagnostic: str,
) -> None:
    execution.store.record_agent_task_event(
        execution.operation_id,
        f"Episode report attempt {attempt.attempt_number} failed: {diagnostic}",
        level="warning",
    )


def _settle_unlaunchable_existing_wrapup(
    execution: AgentTaskExecution,
    supplied_episode_id: str,
    diagnostic: str,
) -> None:
    """Close an allocated but mechanically unusable fence before any provider call."""

    with suppress(KeyError, RuntimeError, ValueError):
        task = execution.store.agent_task(execution.operation_id)
        episode_id = (
            task.episode_id if task is not None and task.episode_id else supplied_episode_id
        )
        execution.store.fail_episode_report_allocation_unlaunchable(episode_id, diagnostic)


def _report_validation_diagnostic(exc: BaseException) -> str:
    if isinstance(exc, FileNotFoundError):
        return "Episode report output is missing."
    detail = " ".join(str(exc).split())
    return f"Episode report output is invalid: {detail}."


def _event_from_frame(frame: str) -> AgentEvent:
    if not frame.startswith("data: "):
        raise ValueError("Episode report provider stream returned a malformed frame.")
    return AgentEvent.model_validate_json(frame.removeprefix("data: ").strip())


def _report_ready_frame(report: EpisodeReportRecord) -> str:
    return _sse(
        AgentEvent(
            event="message",
            text=json.dumps(
                {
                    "episode_report": {
                        "ending": report.ending,
                        "episode_id": report.episode_id,
                        "report_id": report.report_id,
                        "sha256": report.sha256,
                    }
                },
                separators=(",", ":"),
            ),
        )
    )


def _terminal_report_error(episode: EpisodeRecord) -> str:
    diagnostic = episode.wrapup_error or "Episode report generation failed."
    return _sse(
        AgentEvent(
            event="error",
            text=(
                f"Episode report generation failed after {episode.report_attempts_used} "
                f"attempts: {diagnostic}"
            ),
        )
    )
