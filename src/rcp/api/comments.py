from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request

from rcp.agents.agent_owner import comment_write_admission, require_comment_writable
from rcp.api.dependencies import (
    get_identity_access,
    get_store,
    require_project_membership,
)
from rcp.comments.models import CommentPostBody, CreateCommentThread
from rcp.history import ReplayHalted
from rcp.storage import AppStore
from rcp.storage.chat_names import chat_title
from rcp.storage.comments import (
    CommentError,
    CommentTargetRoute,
    code_target_parts,
    comment_target_not_found,
)

router = APIRouter(dependencies=[Depends(require_project_membership)])
StoreDependency = Annotated[AppStore, Depends(get_store)]
ProjectDependency = Annotated[str, Depends(require_project_membership)]


def _route(
    store: AppStore, request: Request, project: str, kind: str, target: str
) -> CommentTargetRoute:
    user_id = get_identity_access(request).acting_user(request).user_id
    route = store.comment_target_route(user_id, kind, target, project_id=project)
    if route is None:
        raise comment_target_not_found()
    return route


def _sender(store: AppStore, request: Request, project: str) -> str | None:
    try:
        user = get_identity_access(request).require_patch_capable_identity(request)
        require_comment_writable(project, request)
    except (HTTPException, ValueError, ReplayHalted):
        return None
    return user.user_id


def _response(
    store: AppStore, thread: dict[str, Any], route: CommentTargetRoute, sender: str | None
) -> dict[str, Any]:
    can_send = (
        sender is not None
        and thread["state"] == "open"
        and not store.held_by_queued_send(thread)
        and (
            thread["target_kind"] == "paper"
            or (route.chat_id is not None and route.chat_owner in {None, sender})
        )
    )
    return {**thread, "chat_id": route.chat_id, "can_send": can_send}


def _respond(
    store: AppStore, request: Request, project: str, thread: dict[str, Any]
) -> dict[str, object]:
    route = _route(store, request, project, thread["target_kind"], thread["target_id"])
    return {"thread": _response(store, thread, route, _sender(store, request, project))}


@contextmanager
def _write(request: Request, project: str) -> Iterator[str]:
    try:
        with comment_write_admission(project, request):
            yield get_identity_access(request).acting_user(request).user_id
    except CommentError:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/api/projects/{project_id}/comment-threads")
def list_threads(
    request: Request,
    *,
    project: ProjectDependency,
    store: StoreDependency,
    target_kind: Literal["artifact", "paper", "reply", "code"],
    target_id: str | None = None,
    chat_id: str | None = None,
) -> dict[str, object]:
    """One target's threads, or with `chat_id` every reply thread in that chat."""
    sender = _sender(store, request, project)
    if chat_id is not None and target_id is None and target_kind == "reply":
        user_id = get_identity_access(request).acting_user(request).user_id
        listed = store.list_chat_reply_threads(project, chat_id, user_id)
        if listed is None:
            raise comment_target_not_found()
        return {"threads": [_response(store, thread, route, sender) for thread, route in listed]}
    if target_id is None or chat_id is not None:
        raise CommentError("comment_list_needs_one_target", "Name one commented item.")
    route = _route(store, request, project, target_kind, target_id)
    return {
        "threads": [
            _response(store, thread, route, sender)
            for thread in store.list_comment_threads(project, target_kind, target_id)
        ]
    }


@router.get("/api/projects/{project_id}/comment-threads/{thread_id}")
def get_thread(
    thread_id: str,
    request: Request,
    *,
    project: ProjectDependency,
    store: StoreDependency,
) -> dict[str, object]:
    thread = store.get_comment_thread(project, thread_id)
    return _respond(store, request, project, thread)


@router.post("/api/projects/{project_id}/comment-threads")
def create_thread(
    body: CreateCommentThread,
    request: Request,
    *,
    project: ProjectDependency,
    store: StoreDependency,
) -> dict[str, object]:
    with _write(request, project) as user_id:
        thread = store.create_comment_thread(
            project,
            target_kind=body.target.kind,
            target_id=body.target.id,
            anchor=body.anchor.model_dump(mode="json"),
            drawn_version=body.drawn_version,
            text=body.text,
            user_id=user_id,
        )
    return _respond(store, request, project, thread)


@router.post("/api/projects/{project_id}/comment-threads/{thread_id}/posts")
def reply(
    thread_id: str,
    body: CommentPostBody,
    request: Request,
    *,
    project: ProjectDependency,
    store: StoreDependency,
) -> dict[str, object]:
    with _write(request, project) as user_id:
        thread = store.add_comment_post(project, thread_id, user_id=user_id, text=body.text)
    return _respond(store, request, project, thread)


@router.post("/api/projects/{project_id}/comment-threads/{thread_id}/resolve")
def resolve(
    thread_id: str,
    request: Request,
    *,
    project: ProjectDependency,
    store: StoreDependency,
) -> dict[str, object]:
    with _write(request, project) as user_id:
        thread = store.resolve_comment_thread(project, thread_id, user_id=user_id)
    return _respond(store, request, project, thread)


@router.post("/api/projects/{project_id}/comment-threads/{thread_id}/reopen")
def reopen(
    thread_id: str,
    request: Request,
    *,
    project: ProjectDependency,
    store: StoreDependency,
) -> dict[str, object]:
    with _write(request, project) as user_id:
        thread = store.reopen_comment_thread(project, thread_id, user_id=user_id)
    return _respond(store, request, project, thread)


@router.get("/api/projects/{project_id}/comment-mentions")
def mentions(
    request: Request,
    *,
    project: ProjectDependency,
    store: StoreDependency,
) -> dict[str, object]:
    user_id = get_identity_access(request).acting_user(request).user_id
    rows = store.open_comment_mentions(project, user_id)
    with store.connection() as connection:
        for row in rows:
            thread = row["thread"]
            if row["target_kind"] == "artifact":
                artifact = store.artifact(row["target_id"])
                row["target_name"] = artifact.source_name if artifact else None
            elif row["target_kind"] == "paper":
                file = connection.execute(
                    "SELECT path FROM paper_files WHERE project_id=? AND file_id=?",
                    (project, row["target_id"]),
                ).fetchone()
                row["target_name"] = file["path"] if file else None
            elif row["target_kind"] == "code":
                row["target_name"] = code_target_parts(row["target_id"])[2]
            else:
                row["target_name"] = chat_title(connection, project, thread["chat_id"] or "")
            row["members"] = [
                {"user_id": member["id"], "display_name": member["display_name"]}
                for member in {
                    member["id"]: member for post in thread["posts"] for member in post["mentions"]
                }.values()
            ]
    return {"mentions": rows}
