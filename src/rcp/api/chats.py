from __future__ import annotations

import heapq
import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime
from functools import partial
from typing import Annotated, Any, Literal

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from pydantic import UUID4, AwareDatetime, BaseModel, ConfigDict

from rcp.agents.agent_owner import resolve_agent
from rcp.api.dependencies import (
    get_attachment_store,
    get_catalog,
    get_graph_service,
    get_identity_access,
    get_project_service,
    get_store,
    project_write_admission,
    require_project_membership,
    require_project_write_admission,
    require_registered_project,
)
from rcp.api.episodes import serialize_episode
from rcp.api.identity import IdentityAccess
from rcp.api.index import with_experiment_presentations
from rcp.attachments import ChatAttachmentStore, ChatAttachmentUpload
from rcp.comments.render import anchor_quote
from rcp.conversation_worktrees import (
    ConversationWorktreeResponse,
    conversation_worktree_locks,
    project_conversation_worktree,
    remove_conversation_worktree,
)
from rcp.core.transition_models import GraphTargetRef
from rcp.digest import deep_link
from rcp.history import ReplayHalted
from rcp.limits import CHAT_PAGE_DEFAULT_LIMIT, CHAT_PAGE_MAX_LIMIT, TRANSCRIPT_PAGE_TURNS_MAX
from rcp.projects import ProjectCatalog
from rcp.runs.agent_threads import chat_states
from rcp.runs.approval_cards import card_targets, chats_with_pending_proposals
from rcp.runs.browser_lifecycle import close_chat_browser_owners
from rcp.runs.chat_admission import require_chat_graph_target
from rcp.runs.shared import turn_first_attempt
from rcp.service import (
    ArtifactContextRequest,
    ChatAgentSetup,
    ChatArtifactComments,
    ChatArtifactQuote,
    ChatEpisodeNotice,
    ChatMessage,
    ChatOriginView,
    ChatSentComments,
    ChatSummary,
    ChatSummaryPage,
    ChatTranscript,
    RunRequest,
)
from rcp.storage import AgentTaskAdmissionConflict, AgentTaskRecord, AppStore
from rcp.storage.chat_forks import ChatForkRefused
from rcp.storage.chat_names import ChatNameError
from rcp.storage.models import EpisodeRecord
from rcp.transport.state import StateUnavailable

router = APIRouter(dependencies=[Depends(require_project_membership)])
agent_router = APIRouter()

CatalogDependency = Annotated[ProjectCatalog, Depends(get_catalog)]
AttachmentStoreDependency = Annotated[ChatAttachmentStore, Depends(get_attachment_store)]
StoreDependency = Annotated[AppStore, Depends(get_store)]
IdentityDependency = Annotated[IdentityAccess, Depends(get_identity_access)]


class BranchChatBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation_id: str
    request_id: UUID4


@router.post(
    "/api/projects/{project_id}/chats/{chat_id}/branch",
    dependencies=[Depends(require_project_write_admission)],
    response_model=ChatTranscript,
)
def branch_chat(
    project_id: str,
    chat_id: str,
    body: BranchChatBody,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> ChatTranscript:
    return _branch_chat(project_id, chat_id, body, catalog=catalog, store=store)


def _branch_chat(
    project_id: str,
    chat_id: str,
    body: BranchChatBody,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> ChatTranscript:
    project_id = catalog.resolve_project_id(project_id)
    chat_id = _canonical_chat_id(chat_id)
    source = store.agent_task(body.operation_id)
    if (
        source is None
        or source.project_id != project_id
        or source.request.get("chat_id") != chat_id
    ):
        raise _branch_refusal(ChatForkRefused("chat_turn_not_branchable"))
    target_service = get_graph_service(
        catalog, project_id, source.graph_target.branch_id, initialize=False, write=True
    )
    target_node_ids = set(target_service.history.current_materialization().state.nodes)
    try:
        with conversation_worktree_locks(f"{store.path}:{project_id}:{chat_id}"):
            fork = store.create_chat_fork(
                project_id,
                chat_id,
                body.operation_id,
                str(body.request_id),
                target_node_ids=target_node_ids,
            )
    except ChatForkRefused as exc:
        raise _branch_refusal(exc) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return chat(
        project_id,
        fork.chat_id,
        catalog=catalog,
        store=store,
        branch_id=fork.graph_target.branch_id,
    )


def _branch_refusal(exc: ChatForkRefused) -> HTTPException:
    return HTTPException(
        status_code=409 if exc.code == "chat_branch_request_reused" else 422,
        detail={
            "code": exc.code,
            "message": "This turn's agent session is unavailable for branching.",
        },
    )


class ChatArchiveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    archived: bool


class ChatBrowserPreference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    browser_requested: bool


class ChatPinBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pinned: bool


class ChatTitleBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str


class ChatDisplay(BaseModel):
    archived: list[str]
    titles: dict[str, str]
    # The acting user's pins, newest first.
    pinned: list[str]


class ChatReadBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # The finish time of the newest turn the reader saw, as the server reported it.
    read_through: AwareDatetime


class ChatReads(BaseModel):
    """The acting user's read markers; a chat without one is read through `baseline`."""

    baseline: str
    reads: dict[str, str]
    latest_finished: dict[str, str]
    # Loaded turns of these chats never count as unread either.
    archived: list[str]


def _visible_chat_display(store: AppStore, project_id: str, user_id: str) -> ChatDisplay:
    display = store.chat_display(project_id, user_id)
    hidden = store.private_chat_ids_except(user_id)
    return ChatDisplay(
        archived=[chat_id for chat_id in display["archived"] if chat_id not in hidden],
        titles={
            chat_id: title for chat_id, title in display["titles"].items() if chat_id not in hidden
        },
        pinned=[chat_id for chat_id in display["pinned"] if chat_id not in hidden],
    )


def _visible_chat_reads(
    store: AppStore, project_id: str, user_id: str, graph_target: GraphTargetRef | None
) -> ChatReads:
    reads = store.chat_reads(project_id, user_id, graph_target)
    hidden = store.private_chat_ids_except(user_id)
    return ChatReads(
        baseline=reads["baseline"],
        reads={key: value for key, value in reads["reads"].items() if key not in hidden},
        latest_finished={
            key: value for key, value in reads["latest_finished"].items() if key not in hidden
        },
        archived=[key for key in reads["archived"] if key not in hidden],
    )


def _canonical_chat_id(chat_id: str) -> str:
    try:
        canonical = str(uuid.UUID(chat_id))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="chat_id must be a UUID") from exc
    if canonical != chat_id:
        raise HTTPException(status_code=422, detail="chat_id must be a canonical UUID")
    return canonical


@router.get("/api/projects/{project_id}/chat-display", response_model=ChatDisplay)
def chat_display(
    project_id: str,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> ChatDisplay:
    """Archive and names are the project's; pins are the acting user's."""
    project_id = catalog.resolve_project_id(project_id)
    user = identity_access.acting_user(request)
    return _visible_chat_display(store, project_id, user.user_id)


@router.get(
    "/api/projects/{project_id}/chats/{chat_id}/browser",
    response_model=ChatBrowserPreference,
)
def chat_browser(
    project_id: str,
    chat_id: str,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> ChatBrowserPreference:
    chat_id = _canonical_chat_id(chat_id)
    project_id = catalog.resolve_project_id(project_id)
    return ChatBrowserPreference(
        browser_requested=store.chat_browser_requested(project_id, chat_id)
    )


@router.put(
    "/api/projects/{project_id}/chats/{chat_id}/browser",
    dependencies=[Depends(require_project_write_admission)],
    response_model=ChatBrowserPreference,
)
def set_chat_browser(
    project_id: str,
    chat_id: str,
    body: ChatBrowserPreference,
    background_tasks: BackgroundTasks,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> ChatBrowserPreference:
    """Takes effect at the next turn; turning it off deletes the chat's browser profile."""
    chat_id = _canonical_chat_id(chat_id)
    project_id = catalog.resolve_project_id(project_id)
    store.set_chat_browser_requested(project_id, chat_id, browser_requested=body.browser_requested)
    if not body.browser_requested:
        # Cleanup reaches the execution host, so it runs after the response. An
        # active turn keeps its browser; its owner is closed when the turn ends.
        background_tasks.add_task(_delete_browser_if_still_off, store, project_id, chat_id)
    return body


def _delete_browser_if_still_off(store: AppStore, project_id: str, chat_id: str) -> None:
    close_chat_browser_owners(
        store, project_id, chat_id, delete_profile=True, unless_browser_on=True
    )


@router.post(
    "/api/projects/{project_id}/chats/{chat_id}/archive",
    dependencies=[Depends(require_project_write_admission)],
    response_model=ChatDisplay,
)
def archive_chat(
    project_id: str,
    chat_id: str,
    body: ChatArchiveBody,
    request: Request,
    background_tasks: BackgroundTasks,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> ChatDisplay:
    return _archive_chat(
        project_id,
        chat_id,
        body,
        request,
        background_tasks,
        catalog=catalog,
        store=store,
        identity_access=identity_access,
    )


def _archive_chat(
    project_id: str,
    chat_id: str,
    body: ChatArchiveBody,
    request: Request,
    background_tasks: BackgroundTasks,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> ChatDisplay:
    """Hide or restore one conversation in the agent list; nothing is deleted."""
    chat_id = _canonical_chat_id(chat_id)
    project_id = catalog.resolve_project_id(project_id)
    user = identity_access.acting_user(request)
    try:
        store.set_chat_archived(project_id, chat_id, user.user_id, archived=body.archived)
    except AgentTaskAdmissionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if body.archived:
        background_tasks.add_task(
            close_chat_browser_owners, store, project_id, chat_id, delete_profile=False
        )
    return _visible_chat_display(store, project_id, user.user_id)


@router.post(
    "/api/projects/{project_id}/chats/{chat_id}/pin",
    dependencies=[Depends(require_project_write_admission)],
    response_model=ChatDisplay,
)
def pin_chat(
    project_id: str,
    chat_id: str,
    body: ChatPinBody,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> ChatDisplay:
    """Keep one conversation at the top of the agent list, or let it go back."""
    chat_id = _canonical_chat_id(chat_id)
    project_id = catalog.resolve_project_id(project_id)
    user = identity_access.acting_user(request)
    store.set_chat_pinned(project_id, chat_id, user.user_id, pinned=body.pinned)
    return _visible_chat_display(store, project_id, user.user_id)


@router.post(
    "/api/projects/{project_id}/chats/{chat_id}/title",
    dependencies=[Depends(require_project_write_admission)],
    response_model=ChatDisplay,
)
def rename_chat(
    project_id: str,
    chat_id: str,
    body: ChatTitleBody,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> ChatDisplay:
    """Name a conversation in the agent list; its transcript is unchanged."""
    chat_id = _canonical_chat_id(chat_id)
    project_id = catalog.resolve_project_id(project_id)
    user = identity_access.acting_user(request)
    try:
        store.set_chat_title(project_id, chat_id, user.user_id, body.title)
    except ChatNameError as exc:
        raise HTTPException(status_code=422, detail=exc.code) from exc
    return _visible_chat_display(store, project_id, user.user_id)


@router.get("/api/projects/{project_id}/chat-reads", response_model=ChatReads)
def chat_reads(
    project_id: str,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    branch_id: str | None = None,
    inventory: bool = False,
) -> ChatReads:
    """Latest finishes cover the selected target or the whole project inventory."""
    service = get_graph_service(
        catalog, project_id, None if inventory else branch_id, initialize=False
    )
    project_id = catalog.resolve_project_id(project_id)
    user = identity_access.acting_user(request)
    return _visible_chat_reads(
        store, project_id, user.user_id, None if inventory else service.history.graph_target
    )


# A viewer's own marker, not project work, so it skips the write-admission fence.
@router.post("/api/projects/{project_id}/chats/{chat_id}/read", response_model=ChatReads)
def mark_chat_read(
    project_id: str,
    chat_id: str,
    body: ChatReadBody,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
    branch_id: str | None = None,
    inventory: bool = False,
) -> ChatReads:
    """Record that the acting user has seen this conversation's turns up to a time."""
    chat_id = _canonical_chat_id(chat_id)
    service = get_graph_service(
        catalog, project_id, None if inventory else branch_id, initialize=False, write=True
    )
    project_id = catalog.resolve_project_id(project_id)
    user = identity_access.acting_user(request)
    store.mark_chat_read(project_id, chat_id, user.user_id, body.read_through)
    return _visible_chat_reads(
        store, project_id, user.user_id, None if inventory else service.history.graph_target
    )


@router.post(
    "/api/projects/{project_id}/chats/{chat_id}/attachments",
    response_model=ChatAttachmentUpload,
)
def upload_chat_attachment(
    project_id: str,
    chat_id: str,
    file: Annotated[UploadFile, File()],
    client_id: Annotated[str, Form()],
    attachment_set_id: Annotated[str | None, Form()] = None,
    *,
    catalog: CatalogDependency,
    attachment_store: AttachmentStoreDependency,
) -> ChatAttachmentUpload:
    require_registered_project(catalog, project_id)
    return add_attachment(attachment_store, project_id, chat_id, file, client_id, attachment_set_id)


def add_attachment(
    attachment_store: ChatAttachmentStore,
    scope_id: str,
    chat_id: str,
    file: UploadFile,
    client_id: str,
    attachment_set_id: str | None,
) -> ChatAttachmentUpload:
    """Stage one upload in a chat's pending set; a project's or the Space's."""
    try:
        return attachment_store.add(
            project_id=scope_id,
            chat_id=chat_id,
            client_id=client_id,
            filename=file.filename or "",
            media_type=file.content_type,
            source=file.file,
            attachment_set_id=attachment_set_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    finally:
        file.file.close()


@router.delete(
    "/api/projects/{project_id}/chats/{chat_id}/attachments/{attachment_id}",
)
def remove_chat_attachment(
    project_id: str,
    chat_id: str,
    attachment_id: str,
    client_id: str,
    attachment_set_id: str,
    *,
    catalog: CatalogDependency,
    attachment_store: AttachmentStoreDependency,
) -> dict[str, bool]:
    require_registered_project(catalog, project_id)
    return remove_attachment(
        attachment_store, project_id, chat_id, attachment_id, client_id, attachment_set_id
    )


def remove_attachment(
    attachment_store: ChatAttachmentStore,
    scope_id: str,
    chat_id: str,
    attachment_id: str,
    client_id: str,
    attachment_set_id: str,
) -> dict[str, bool]:
    """Drop one upload from a chat's pending set; a project's or the Space's."""
    try:
        attachment_store.remove(
            project_id=scope_id,
            chat_id=chat_id,
            client_id=client_id,
            attachment_set_id=attachment_set_id,
            attachment_id=attachment_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"removed": True}


@router.get(
    "/api/projects/{project_id}/chats",
    response_model=ChatSummaryPage,
)
def chats(
    project_id: str,
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(
        default=CHAT_PAGE_DEFAULT_LIMIT,
        ge=1,
        le=CHAT_PAGE_MAX_LIMIT,
    ),
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    branch_id: str | None = None,
    inventory: bool = False,
) -> ChatSummaryPage:
    # Only the retained main service owns the project-wide canonical scan cache.
    service = (
        get_project_service(catalog, project_id)
        if inventory
        else get_graph_service(catalog, project_id, branch_id, initialize=False)
    )
    project_id = catalog.resolve_project_id(project_id)
    user = get_identity_access(request).acting_user(request)
    page = service.chat_summaries(
        excluded_chat_ids=store.private_chat_ids_except(user.user_id),
        offset=offset,
        limit=limit,
        inventory=inventory,
        task_summaries=[
            ChatSummary.model_validate(row) for row in store.chat_inventory(project_id)
        ],
    )
    states = chat_states(
        store,
        [
            (project_id, item.chat_id, item.kind)
            for item in page.items
            if item.orchestrator_episode_id != item.chat_id
        ],
        proposing_chats(store, catalog, [project_id]),
        partial(runs_needing_member, store, catalog),
    )
    return page.model_copy(
        update={
            "items": [
                item.model_copy(update={"chat_state": states.get((project_id, item.chat_id))})
                for item in page.items
            ]
        }
    )


def proposing_chats(
    store: AppStore, catalog: ProjectCatalog, project_ids: Iterable[str]
) -> set[tuple[str, str]]:
    """The (project, chat) pairs whose turns raised an unparked pending Proposal, read from
    each project's display snapshot; an unreadable project names none."""
    pairs = set()
    for project_id in sorted(set(project_ids)):
        project = store.project(project_id)
        if project is None:
            continue
        try:
            targets = card_targets(store, catalog.open_display(project_id).history, project_id)
        except (StateUnavailable, ReplayHalted, OSError, KeyError):
            continue
        pairs |= {
            (project_id, chat_id)
            for chat_id in chats_with_pending_proposals(store, project, targets)
        }
    return pairs


def runs_needing_member(
    store: AppStore, catalog: ProjectCatalog, episodes: Sequence[EpisodeRecord]
) -> set[str]:
    """The runs whose published presentation needs the member, as a chat's run cards and
    Runs show them, so a chat's state never names a run neither one does."""
    by_project: dict[str, list[EpisodeRecord]] = {}
    for episode in episodes:
        by_project.setdefault(episode.project_id, []).append(episode)
    return {
        run.episode_id
        for project_id, records in by_project.items()
        for run in with_experiment_presentations(
            store,
            catalog,
            project_id,
            [
                serialize_episode(store, project_id, record, include_graph_branch=False)
                for record in records
            ],
        )
        if run.presentation.needs_you
    }


def _episode_notices(
    store: AppStore, catalog: ProjectCatalog, project_id: str, chat_id: str
) -> list[ChatMessage]:
    """The pauses, endings, and failed turns of the episodes this chat started, each named
    and linked as Runs shows its episode."""
    mail = store.episode_lifecycle_mail(project_id, chat_id)
    if not mail:
        return []
    records = store.episodes_by_ids(sorted({item.episode_id for item in mail}))
    runs = {
        run.episode_id: run
        for run in with_experiment_presentations(
            store,
            catalog,
            project_id,
            [
                serialize_episode(store, project_id, record, include_graph_branch=False)
                for record in records.values()
            ],
        )
    }
    return [
        ChatMessage(
            message_id=item.message_id,
            role="user",
            source="episode",
            text=run.presentation.title,
            timestamp=item.created_at,
            episode=ChatEpisodeNotice(
                episode_id=item.episode_id,
                title=run.presentation.title,
                link=deep_link(project_id, run.graph_target.key, "episode", item.episode_id),
                kind=item.item_kind,
                ending=item.ending,
            ),
        )
        for item in mail
        if (run := runs.get(item.episode_id)) is not None
    ]


def _with_received_mail(
    store: AppStore,
    catalog: ProjectCatalog,
    project_id: str,
    chat_id: str,
    summary: dict[str, Any],
    transcript: ChatTranscript | None,
) -> ChatTranscript | None:
    """Interleave the Experiment mail this chat claimed and its child episodes' notices.

    Mail sits just before the first line of the turn that claimed it, or by delivery
    time when that turn shows no line. A notice sits at the time its episode sent it.
    """
    delivered = sorted(
        store.agent_mail(project_id, chat_id, delivered=True),
        key=lambda item: item.delivered_at or "",
    )
    notices = _episode_notices(store, catalog, project_id, chat_id)
    if not delivered and not notices:
        return transcript
    lines = transcript.messages if transcript is not None else []
    shown_operations = {line.operation_id for line in lines if line.operation_id is not None}
    anchored: dict[str, list[ChatMessage]] = {}
    timed: list[ChatMessage] = []
    for item in delivered:
        message = ChatMessage(
            message_id=item.message_id,
            role="user",
            source="mail",
            sender_name=item.sender_name,
            text=item.body,
            timestamp=item.delivered_at or item.created_at,
        )
        claimed_by = item.delivery_operation_id
        if claimed_by is not None and claimed_by in shown_operations:
            anchored.setdefault(claimed_by, []).append(message)
        else:
            timed.append(message)
    timed = list(
        heapq.merge(timed, notices, key=lambda message: datetime.fromisoformat(message.timestamp))
    )
    messages: list[ChatMessage] = []
    for line in heapq.merge(
        timed, lines, key=lambda message: datetime.fromisoformat(message.timestamp)
    ):
        if line.operation_id is not None:
            messages.extend(anchored.pop(line.operation_id, []))
        messages.append(line)
    update = {"message_count": len(messages), "messages": messages}
    if transcript is None:
        return ChatTranscript.model_validate({**summary, **update})
    return transcript.model_copy(update=update)


@router.get(
    "/api/projects/{project_id}/chats/{chat_id}",
    response_model=ChatTranscript,
)
def chat(
    project_id: str,
    chat_id: str,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    branch_id: str | None = None,
    turns: Annotated[int | None, Query(ge=1, le=TRANSCRIPT_PAGE_TURNS_MAX)] = None,
    before: str | None = None,
    since: str | None = None,
) -> ChatTranscript:
    service = get_graph_service(catalog, project_id, branch_id, initialize=False)
    try:
        transcript = service.chat_transcript(chat_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    project_id = catalog.resolve_project_id(project_id)
    summary = next(iter(store.chat_inventory(project_id, chat_id)), None)
    if (
        summary is not None
        and summary["conversation_kind"] == "auto_research"
        and summary["graph_target"] == service.history.graph_target.model_dump()
    ):
        # The orchestrator's conversation is its chain's tasks and human mail; human turns
        # after the chain ends add a chat file. Each source keeps its own order; the two interleave.
        messages = list(
            heapq.merge(
                [
                    ChatMessage.model_validate(message)
                    for message in store.orchestrator_chat_messages(project_id, chat_id)
                ],
                transcript.messages if transcript is not None else [],
                key=lambda message: datetime.fromisoformat(message.timestamp),
            )
        )
        if messages:
            transcript = ChatTranscript.model_validate(
                {**summary, "message_count": len(messages), "messages": messages}
            )
    if summary is not None and summary["graph_target"] == service.history.graph_target.model_dump():
        transcript = _with_received_mail(store, catalog, project_id, chat_id, summary, transcript)
    if (
        transcript is None
        and summary is not None
        and summary["graph_target"] == service.history.graph_target.model_dump()
    ):
        transcript = ChatTranscript.model_validate({**summary, "messages": []})
    if transcript is None:
        thread = store.agent_thread(chat_id)
        if thread is not None and thread.project_id == project_id:
            transcript = ChatTranscript(
                chat_id=chat_id,
                kind="project_chat",
                node_id=None,
                title=store.chat_name(project_id, chat_id, ""),
                updated_at=thread.created_at,
                message_count=0,
                last_message_preview="",
            )
        else:
            raise HTTPException(status_code=404, detail="Chat not found")
    transcript = transcript.model_copy(
        update={
            "graph_title": "Main"
            if transcript.graph_target.kind == "main"
            else (transcript.graph_target.branch_id or "")[:8],
            # The same setup the chat list shows, so every client sends on one agent.
            "agent_setup": ChatAgentSetup.model_validate(summary["agent_setup"])
            if summary is not None
            and summary.get("agent_setup") is not None
            and summary["graph_target"] == transcript.graph_target.model_dump()
            else transcript.agent_setup,
            **(
                {
                    key: ChatOriginView.model_validate(summary[key])
                    if key == "origin" and summary[key] is not None
                    else summary[key]
                    for key in (
                        "origin",
                        "conversation_kind",
                        "orchestrator_episode_id",
                        "human_turn_refusal",
                    )
                    if key in summary
                }
                if summary is not None
                else {}
            ),
        }
    )
    transcript = transcript_window(transcript, turns, before, since)
    # An old turn can fall outside the bounded task list the chat polls.
    tasks = transcript_tasks(store, transcript.messages)
    for message in transcript.messages:
        if message.operation_id is not None:
            message.browser_status = store.browser_turn_status(message.operation_id).public()
            task = tasks.get(message.operation_id)
            if message.role == "assistant":
                message.agent_status = (
                    task.agent_status.model_copy(update={"messages": []})
                    if task is not None and task.agent_status is not None
                    else None
                )
            elif task is not None and message.steering is None:
                message.artifact_comments = _artifact_comments(store, task.request)
                message.sent_comments = _sent_comments(store, task)
                wake = task.request.get("chat_wake")
                if message.question_id is None and isinstance(wake, dict):
                    message.mailbox_wake = wake.get("kind")
    stamp_shown_at(store, transcript.messages, tasks)
    return transcript


def transcript_window(
    transcript: ChatTranscript,
    turns: int | None,
    before: str | None,
    since: str | None = None,
) -> ChatTranscript:
    """The newest `turns` turns ending just before message `before`.

    A turn is the lines sharing one operation; a line without one is its own turn.
    `since`, an operation or message id, starts the window at its first line
    instead, so a link to an old turn reads it in one page; an id not found
    reads nothing. With no bound the whole transcript is read. A `before` no
    longer shown reads nothing.
    """
    if turns is None and before is None and since is None:
        return transcript
    messages = transcript.messages
    end = (
        next((index for index, line in enumerate(messages) if line.message_id == before), 0)
        if before is not None
        else len(messages)
    )
    if since is not None:
        start = next(
            (
                index
                for index, line in enumerate(messages[:end])
                if since in (line.operation_id, line.message_id)
            ),
            end,
        )
        if start == end:
            return transcript.model_copy(update={"messages": [], "older": end > 0})
        return transcript.model_copy(update={"messages": messages[start:end], "older": start > 0})
    start = end
    seen: set[str] = set()
    while start > 0:
        line = messages[start - 1]
        key = line.operation_id or line.message_id
        if key not in seen and turns is not None and len(seen) == turns:
            break
        seen.add(key)
        start -= 1
    return transcript.model_copy(update={"messages": messages[start:end], "older": start > 0})


def transcript_tasks(store: AppStore, messages: list[ChatMessage]) -> dict[str, AgentTaskRecord]:
    return store.agent_tasks_by_ids(
        message.operation_id for message in messages if message.operation_id is not None
    )


def stamp_shown_at(
    store: AppStore, messages: list[ChatMessage], tasks: dict[str, AgentTaskRecord]
) -> None:
    """Show a member message at its turn's first attempt and a reply at its task's finish.

    A steer, or a message with no task, keeps no time here; the web shows its own timestamp.
    """
    frontier = _missing_parents(tasks.values(), tasks)
    while frontier:
        parents = store.agent_tasks_by_ids(frontier)
        tasks.update(parents)
        frontier = _missing_parents(parents.values(), tasks)
    for message in messages:
        task = tasks.get(message.operation_id) if message.operation_id is not None else None
        if task is None or message.steering is not None:
            continue
        if message.role == "assistant":
            message.shown_at = task.finished_at
        else:
            message.shown_at = turn_first_attempt(store, task, tasks).created_at


def _missing_parents(
    children: Iterable[AgentTaskRecord], tasks: dict[str, AgentTaskRecord]
) -> set[str]:
    return {
        child.parent_operation_id
        for child in children
        if child.parent_operation_id and child.parent_operation_id not in tasks
    }


def _sent_comments(store: AppStore, task: AgentTaskRecord) -> ChatSentComments | None:
    """What the member wrote with this turn's comments. Turns RCP started once stored a copy
    of an earlier message's, which is not theirs to show."""
    raw = task.request.get("sent_comments")
    if (
        raw is None
        or task.request.get("trigger", "human") != "human"
        or task.request.get("chat_wake") is not None
        or store.question_for_followup(task.operation_id) is not None
    ):
        return None
    return ChatSentComments.model_validate(raw)


def _artifact_comments(store: AppStore, request: dict[str, object]) -> ChatArtifactComments | None:
    """What the turn's numbered artifact comments were drawn on, so the bubble can quote it."""
    raw = request.get("artifact_context")
    if raw is None:
        return None
    context = ArtifactContextRequest.model_validate(raw)
    if not context.selections:
        return None
    artifact = store.artifact(context.artifact_id)
    quotes = [
        ChatArtifactQuote(
            kind=selection.kind, quote=anchor_quote(selection), comment=selection.comment
        )
        for selection in context.selections
    ]
    return ChatArtifactComments(
        artifact_id=context.artifact_id,
        name=artifact.source_name if artifact is not None else None,
        quotes=quotes,
    )


__all__ = [
    "archive_chat",
    "chat",
    "chat_display",
    "chat_reads",
    "chats",
    "mark_chat_read",
    "pin_chat",
    "rename_chat",
    "remove_chat_attachment",
    "router",
    "upload_chat_attachment",
]


@router.get("/api/projects/{project_id}/chats/{chat_id}/worktree")
def conversation_worktree_controls(
    project_id: str,
    chat_id: str,
    *,
    catalog: CatalogDependency,
    store: Annotated[AppStore, Depends(get_store)],
    run_on: str | None = None,
    inspect_removal: bool = False,
    run_truth_scope: Annotated[list[str] | None, Query()] = None,
    chat_scope: Literal["node", "project"] = "project",
    node_id: str | None = None,
    branch_id: str | None = None,
) -> ConversationWorktreeResponse:
    service = get_graph_service(catalog, project_id, branch_id, initialize=False)
    try:
        require_chat_graph_target(service, store, project_id, chat_id)
        service.resolve_agent_profile(
            "node_chat" if chat_scope == "node" else "project_chat", run_on=run_on
        )
        return project_conversation_worktree(
            service,
            store,
            project_id,
            RunRequest(
                chat_id=chat_id,
                chat_scope=chat_scope,
                node_id=node_id,
                run_on=service.manifest.base_machine,
                run_truth_scope=[] if run_truth_scope == [""] else run_truth_scope,
            ),
            inspect_removal=inspect_removal,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete(
    "/api/projects/{project_id}/chats/{chat_id}/worktree",
    dependencies=[Depends(require_project_write_admission)],
)
def delete_conversation_worktree(
    project_id: str,
    chat_id: str,
    *,
    catalog: CatalogDependency,
    store: Annotated[AppStore, Depends(get_store)],
    branch_id: str | None = None,
) -> ConversationWorktreeResponse:
    service = get_graph_service(catalog, project_id, branch_id, write=True)
    try:
        with conversation_worktree_locks(f"{store.path}:{project_id}:{chat_id}"):
            require_chat_graph_target(service, store, project_id, chat_id)
            binding = remove_conversation_worktree(service, store, project_id, chat_id)
        return project_conversation_worktree(
            service,
            store,
            project_id,
            RunRequest(
                chat_id=chat_id,
                chat_scope=binding.chat_scope,
                node_id=binding.node_id,
                run_on=binding.machine_id,
                run_truth_scope=[binding.repository_alias],
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@agent_router.post("/api/agent-threads/{thread_id}/branch", response_model=ChatTranscript)
def branch_agent(
    thread_id: str,
    body: BranchChatBody,
    request: Request,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> ChatTranscript:
    owner = resolve_agent(store, thread_id, identity_access.acting_user(request).user_id)
    if owner.project_id is None:
        from rcp.api.agent_threads import read_thread_transcript

        try:
            fork = store.create_chat_fork(
                store.space_id, thread_id, body.operation_id, str(body.request_id)
            )
        except ChatForkRefused as exc:
            raise _branch_refusal(exc) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return read_thread_transcript(
            fork.chat_id, request, store=store, identity_access=identity_access, catalog=catalog
        )
    with project_write_admission(owner.project_id, request):
        return _branch_chat(owner.project_id, thread_id, body, catalog=catalog, store=store)


@agent_router.post("/api/agent-threads/{thread_id}/archive", response_model=ChatDisplay)
def archive_agent(
    thread_id: str,
    body: ChatArchiveBody,
    request: Request,
    background_tasks: BackgroundTasks,
    *,
    catalog: CatalogDependency,
    store: StoreDependency,
    identity_access: IdentityDependency,
) -> ChatDisplay:
    owner = resolve_agent(store, thread_id, identity_access.acting_user(request).user_id)
    if owner.project_id is None:
        try:
            store.set_chat_archived(
                store.space_id,
                thread_id,
                identity_access.acting_user(request).user_id,
                archived=body.archived,
            )
        except AgentTaskAdmissionConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if body.archived:
            background_tasks.add_task(
                close_chat_browser_owners, store, store.space_id, thread_id, delete_profile=False
            )
        return _visible_chat_display(
            store, store.space_id, identity_access.acting_user(request).user_id
        )
    with project_write_admission(owner.project_id, request):
        return _archive_chat(
            owner.project_id,
            thread_id,
            body,
            request,
            background_tasks,
            catalog=catalog,
            store=store,
            identity_access=identity_access,
        )
