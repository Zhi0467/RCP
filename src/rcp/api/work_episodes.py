"""The member's episode controls, run for their Work chat through the human routes' functions."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from fastapi import HTTPException
from pydantic import ValidationError

from rcp.api.episode_routes import (
    EpisodeMessageSent,
    _newest_chain_member,
    _resolved_auto_research_start_request,
    continue_episode_once,
    require_replayed_note,
    send_episode_message_as,
    start_auto_research_episode,
    stop_episode_as,
)
from rcp.api.episodes import (
    ContinueEpisodeBody,
    EpisodeMessageBody,
    StartEpisodeBody,
    serialize_episode,
)
from rcp.api.experiments import check_work_experiment_resume, with_blocker_override
from rcp.api.tasks import pause_task_as, resume_task_as, retry_task_as
from rcp.background import BackgroundAgentTasks
from rcp.core.models import AuthorizedHuman
from rcp.keyed_locks import ExperimentAdmission, KeyedLocks
from rcp.projects import ProjectCatalog
from rcp.runs.agent_threads import task_owner
from rcp.runs.auto_research_admission import require_auto_research_provider_ready
from rcp.runs.episodes.isolation import EPISODE_ISOLATION_REFUSALS
from rcp.runs.membership_fence import fence_episodes_for_departed_member
from rcp.runs.work_episode_controls import (
    TURN_CONTROL_REFUSALS,
    EpisodeRefused,
    ExperimentContinuationCheck,
    WorkAutoResearchStart,
    WorkEpisodeAct,
)
from rcp.service import ProjectService
from rcp.storage import AgentTaskRecord, EpisodeRecord
from rcp.storage.branch_names import BranchNameInvalid, BranchNameTaken


def _refused(exc: HTTPException, code: str) -> EpisodeRefused:
    """The member route's refusal, keeping its own code when it names one."""

    detail = exc.detail
    if isinstance(detail, dict):
        return EpisodeRefused(
            str(detail.get("code") or code), str(detail.get("message") or detail.get("code"))
        )
    return EpisodeRefused(code, str(detail))


def start_work_auto_research(
    catalog: ProjectCatalog,
    tasks: BackgroundAgentTasks,
    operation_lock: KeyedLocks,
    start: WorkAutoResearchStart,
    *,
    authorized_by: AuthorizedHuman,
) -> EpisodeRecord:
    """Start a Work plan card as its tapping member, retaining the raising turn's lineage."""

    store = tasks.store
    source = store.agent_task(start.source_operation_id)
    if source is None:
        raise EpisodeRefused("authorizer_unavailable", "The raising Work turn no longer exists.")
    existing = store.episode(start.episode_id)
    if existing is not None:
        return existing
    authorizer = authorized_by
    if source.graph_target.kind != "main":
        raise EpisodeRefused(
            "auto_research_starts_from_main",
            "Auto-research branches from main; start it from a chat on main.",
        )
    try:
        service = task_owner(store, source, catalog=catalog)
    except HTTPException as exc:
        raise _refused(exc, "auto_research_not_started") from exc
    if not isinstance(service, ProjectService):
        raise EpisodeRefused(
            "auto_research_not_started", "Space threads must hand off Auto-research starts."
        )
    try:
        body = StartEpisodeBody.model_validate(
            {
                "mode": "auto_research",
                "invocation_ceiling": start.invocation_ceiling,
                "starting_instruction": start.goal,
                "code_worktree": start.code_worktree,
                "worktree_repository": start.worktree_repository,
                "branch_name": start.branch_name,
                "provider": start.provider,
                "model": start.model,
                "reasoning": start.reasoning,
                "fast": False,
            }
        )
        resolved = _resolved_auto_research_start_request(
            service, body, store=store, project_id=source.project_id
        ).model_copy(update={"started_from_operation_id": start.source_operation_id})
    except BranchNameInvalid as exc:
        raise EpisodeRefused("branch_name_invalid", str(exc)) from exc
    except ValueError as exc:
        raise EpisodeRefused("auto_research_start_invalid", str(exc)) from exc
    try:
        require_auto_research_provider_ready(service, resolved, member_id=authorizer.user_id)
    except ValueError as exc:
        raise EpisodeRefused(str(exc).split(":", 1)[0], str(exc)) from exc
    with operation_lock(source.project_id):
        existing = store.episode(start.episode_id)
        if existing is not None:
            return existing
        store.require_project_accepts_new_work(source.project_id)
        if not store.is_project_member(source.project_id, authorizer.user_id):
            raise EpisodeRefused("member_departed", "The member who pressed Start has left.")
        try:
            episode = start_auto_research_episode(
                source.project_id,
                resolved,
                authorized_by=authorizer,
                catalog=catalog,
                background_tasks=tasks,
                episode_id=start.episode_id,
            )
        except BranchNameInvalid as exc:
            raise EpisodeRefused("branch_name_invalid", str(exc)) from exc
        except BranchNameTaken as exc:
            raise EpisodeRefused("branch_name_taken", str(exc)) from exc
        except ValueError as exc:
            code = getattr(exc, "code", str(exc))
            if (message := EPISODE_ISOLATION_REFUSALS.get(code)) is None:
                raise
            details = str(exc).removeprefix(code).removeprefix(": ")
            raise EpisodeRefused(code, f"{message} ({details})" if details else message) from exc
    if not store.is_project_member(source.project_id, authorizer.user_id):
        fence_episodes_for_departed_member(store, tasks, source.project_id, authorizer.user_id)
    return episode


@dataclass(frozen=True)
class MemberEpisodeControls:
    """Each control is the human route's function, authorized by the Work turn's member.

    Writes hold the project's write admission, as the routes' dependency does.
    ``tasks`` is late-bound: the engine is built with these controls.
    """

    catalog: ProjectCatalog
    tasks: Callable[[], BackgroundAgentTasks]
    operation_lock: KeyedLocks
    experiment_admission: ExperimentAdmission

    def _source(self, source_operation_id: str) -> tuple[AgentTaskRecord, AuthorizedHuman]:
        source = self.tasks().store.agent_task(source_operation_id)
        if source is None or source.authorized_by is None:
            raise EpisodeRefused(
                "authorizer_unavailable", "The Work turn that sent this has no human authorizer."
            )
        return source, source.authorized_by

    def _episode(self, act: WorkEpisodeAct) -> tuple[EpisodeRecord, AuthorizedHuman]:
        source, authorizer = self._source(act.source_operation_id)
        episode = self.tasks().store.episode(act.episode_id)
        if episode is None or episode.project_id != source.project_id:
            raise EpisodeRefused("episode_not_found", "No such episode in this project.")
        return episode, authorizer

    @contextmanager
    def _admitted(self, project_id: str, authorizer: AuthorizedHuman) -> Iterator[None]:
        store = self.tasks().store
        with self.operation_lock(project_id):
            store.require_project_accepts_new_work(project_id)
            if not store.is_project_member(project_id, authorizer.user_id):
                raise EpisodeRefused(
                    "member_departed",
                    "The human who sent this Work turn is no longer a project member.",
                )
            yield

    def _control_task(self, episode: EpisodeRecord, offered: str) -> AgentTaskRecord:
        """The turn the episode's Runs card offers ``offered`` on, as its button acts."""

        store = self.tasks().store
        current = _newest_chain_member(store, episode)
        projected = serialize_episode(
            store, current.project_id, current, include_graph_branch=False
        )
        task = (
            store.agent_task(projected.current_control_task_id)
            if projected.current_control_task_id is not None
            else None
        )
        if projected.task_control != offered or task is None:
            raise EpisodeRefused(
                TURN_CONTROL_REFUSALS[offered],
                f"This episode's current turn cannot {offered} now.",
            )
        return task

    def stop(self, act: WorkEpisodeAct) -> None:
        episode, _ = self._episode(act)
        try:
            stop_episode_as(
                _newest_chain_member(self.tasks().store, episode),
                initiated_by=f"agent:{act.source_operation_id}",
                catalog=self.catalog,
                background_tasks=self.tasks(),
                operation_lock=self.operation_lock,
            )
        except HTTPException as exc:
            raise _refused(exc, "episode_not_stoppable") from exc

    def pause(self, act: WorkEpisodeAct) -> AgentTaskRecord:
        episode, _ = self._episode(act)
        try:
            return pause_task_as(self._control_task(episode, "pause"), self.tasks())
        except HTTPException as exc:
            raise _refused(exc, TURN_CONTROL_REFUSALS["pause"]) from exc

    def resume_turn(self, act: WorkEpisodeAct) -> AgentTaskRecord:
        episode, authorizer = self._episode(act)
        with self._admitted(episode.project_id, authorizer):
            try:
                return resume_task_as(
                    self._control_task(episode, "resume"),
                    authorizer,
                    catalog=self.catalog,
                    background_tasks=self.tasks(),
                    experiment_admission=self.experiment_admission,
                )
            except HTTPException as exc:
                raise _refused(exc, TURN_CONTROL_REFUSALS["resume"]) from exc

    def retry_turn(self, act: WorkEpisodeAct) -> AgentTaskRecord:
        episode, authorizer = self._episode(act)
        with self._admitted(episode.project_id, authorizer):
            try:
                return retry_task_as(
                    self._control_task(episode, "retry"),
                    authorizer,
                    {},
                    catalog=self.catalog,
                    background_tasks=self.tasks(),
                    experiment_admission=self.experiment_admission,
                )
            except HTTPException as exc:
                raise _refused(exc, TURN_CONTROL_REFUSALS["retry"]) from exc

    def check_turn_control(self, act: WorkEpisodeAct, action: str) -> None:
        episode, _ = self._episode(act)
        self._control_task(episode, action)

    def check_experiment_continuation(
        self, act: WorkEpisodeAct, *, turns: int | None, override_blockers: bool
    ) -> ExperimentContinuationCheck:
        code = TURN_CONTROL_REFUSALS["resume"] if turns is None else "episode_not_continuable"
        try:
            return check_work_experiment_resume(
                self.catalog,
                self.tasks().store,
                self.operation_lock,
                act.source_operation_id,
                act.episode_id,
                turns=turns,
                override_blockers=override_blockers,
            )
        except HTTPException as exc:
            raise _refused(exc, code) from exc
        except ValueError as exc:
            raise EpisodeRefused(code, str(exc)) from exc

    def add_turns(
        self,
        act: WorkEpisodeAct,
        *,
        invocation_ceiling: int,
        request_id: str,
        note: str | None = None,
        override_blockers: bool = False,
    ) -> EpisodeRecord:
        episode, authorizer = self._episode(act)
        store = self.tasks().store
        while (newer := store.episode_continuation(episode.episode_id)) is not None:
            if newer.continuation_request_id == request_id:
                try:
                    require_replayed_note(
                        store,
                        newer,
                        ContinueEpisodeBody(
                            invocation_ceiling=invocation_ceiling, request_id=request_id, note=note
                        ).note,
                    )
                except HTTPException as exc:
                    raise _refused(exc, "episode_not_continuable") from exc
                return newer
            episode = newer
        source = episode
        with self._admitted(episode.project_id, authorizer):
            try:
                (continuation, _), _ = with_blocker_override(
                    lambda blocker_ids: continue_episode_once(
                        source,
                        ContinueEpisodeBody(
                            invocation_ceiling=invocation_ceiling,
                            request_id=request_id,
                            note=note,
                            override_blocker_ids=list(blocker_ids),
                        ),
                        authorized_by=authorizer,
                        catalog=self.catalog,
                        background_tasks=self.tasks(),
                    ),
                    override=override_blockers,
                )
            except HTTPException as exc:
                raise _refused(exc, "episode_not_continuable") from exc
        return continuation

    def answer(
        self, act: WorkEpisodeAct, *, question_id: str, answer: str, choices: list[str]
    ) -> None:
        from rcp.api.questions import AnswerQuestionBody, deliver_question_answer
        from rcp.runs.experiment_questions import reconcile_experiment_question_answers

        episode, authorizer = self._episode(act)
        tasks = self.tasks()
        with self._admitted(episode.project_id, authorizer):
            question = tasks.store.get_question(question_id)
            if question is None or question.origin.owner_id != act.episode_id:
                raise EpisodeRefused("question_not_found", "No such child question.")
            try:
                _, reconcile = deliver_question_answer(
                    question,
                    AnswerQuestionBody(answer=answer, choices=choices),
                    human=authorizer,
                    store=tasks.store,
                    catalog=self.catalog,
                    background_tasks=tasks,
                    parent=True,
                )
            except HTTPException as exc:
                raise _refused(exc, "episode_answer_refused") from exc
        if reconcile:
            reconcile_experiment_question_answers(tasks, project_id=episode.project_id)

    def escalate(
        self, act: WorkEpisodeAct, *, question_id: str, question: str | None, details: str | None
    ) -> None:
        from rcp.storage import QuestionStateConflict

        episode, authorizer = self._episode(act)
        tasks = self.tasks()
        with self._admitted(episode.project_id, authorizer):
            current = tasks.store.get_question(question_id)
            if current is None or current.origin.owner_id != act.episode_id:
                raise EpisodeRefused("question_not_found", "No such child question.")
            try:
                tasks.store.escalate_question(
                    question_id, shown_question=question, shown_details=details
                )
            except QuestionStateConflict as exc:
                raise EpisodeRefused(exc.code, exc.code) from exc

    def message(
        self,
        act: WorkEpisodeAct,
        *,
        body: str,
        invocation_ceiling: int | None,
        request_id: str,
        wake: bool,
    ) -> EpisodeMessageSent:
        episode, authorizer = self._episode(act)
        try:
            message = EpisodeMessageBody(
                body=body, invocation_ceiling=invocation_ceiling, request_id=request_id, wake=wake
            )
        except ValidationError as exc:
            raise EpisodeRefused("episode_message_refused", str(exc)) from exc
        with self._admitted(episode.project_id, authorizer):
            try:
                return send_episode_message_as(
                    episode,
                    message,
                    authorized_by=authorizer,
                    catalog=self.catalog,
                    background_tasks=self.tasks(),
                )
            except HTTPException as exc:
                raise _refused(exc, "episode_message_refused") from exc
