from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, cast

from pydantic import TypeAdapter

from rcp.comments.models import COMMENT_MEDIA_TYPES, COMMENT_TARGET_ANCHOR_KINDS, CommentAnchor
from rcp.comments.render import render_posts, render_thread, thread_budget_chars
from rcp.core.transition_models import GraphTargetRef
from rcp.limits import COMMENT_POST_MAX_CHARS, COMMENT_THREAD_MAX_CHARS
from rcp.storage.agent_threads import private_artifact_owner
from rcp.storage.artifact_replies import artifact_chat_id, artifact_reply_origin
from rcp.storage.artifacts import readable_artifact_in
from rcp.storage.bulletin import parse_member_mentions
from rcp.storage.chat_names import chat_title
from rcp.storage.membership import live_project_member
from rcp.storage.mixin_base import StoreMixinBase
from rcp.storage.models import AgentTaskAdmissionConflict, AgentTaskRecord, EpisodeRecord
from rcp.storage.resource_versions import install_comment_resource_versions

if TYPE_CHECKING:
    from rcp.storage import AppStore


class CommentError(ValueError):
    def __init__(self, code: str, message: str, status_code: int = 422):
        self.code = code
        self.status_code = status_code
        super().__init__(message)


def comment_target_not_found() -> CommentError:
    return CommentError(
        "comment_target_not_found", "The commented item is gone or not visible to you.", 404
    )


@dataclass(frozen=True)
class CommentTargetRoute:
    project_id: str
    owner: str | None
    chat_id: str | None
    chat_owner: str | None
    graph_target: str
    media_type: str | None = None
    title: str | None = None
    space: bool = False

    def readable_by(self, connection: sqlite3.Connection, user_id: str) -> bool:
        """A Space thread's comments belong to its owner alone; a project's to its members."""
        if self.space:
            return self.chat_owner is not None and self.chat_owner == user_id
        return live_project_member(connection, self.project_id, user_id) and self.owner in {
            None,
            user_id,
        }


def migrate_comments(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS comment_threads (thread_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, "
        "target_kind TEXT NOT NULL CHECK(target_kind IN ('artifact','paper','reply')), "
        "target_id TEXT NOT NULL, graph_target TEXT NOT NULL, drawn_version TEXT, anchor_json TEXT NOT NULL, "
        "state TEXT NOT NULL CHECK(state IN ('open','resolved')), created_by TEXT NOT NULL, "
        "created_at TEXT NOT NULL, closed_by TEXT, closed_at TEXT, sent_operation_id TEXT, send_key TEXT, "
        "sent_through TEXT)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS comment_thread_target "
        "ON comment_threads(project_id,target_kind,target_id,state)"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS comment_posts (post_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, "
        "thread_id TEXT NOT NULL REFERENCES comment_threads(thread_id) ON DELETE CASCADE, "
        "author_id TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL, edited_at TEXT)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS comment_post_thread ON comment_posts(thread_id,created_at)"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS comment_mentions (project_id TEXT NOT NULL, "
        "post_id TEXT NOT NULL REFERENCES comment_posts(post_id) ON DELETE CASCADE, "
        "thread_id TEXT NOT NULL REFERENCES comment_threads(thread_id) ON DELETE CASCADE, "
        "user_id TEXT NOT NULL, created_at TEXT NOT NULL, observed_at TEXT, PRIMARY KEY(post_id,user_id))"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS comment_mention_member ON comment_mentions(project_id,user_id)"
    )
    for (name,) in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND name GLOB 'resource_comment_*'"
    ).fetchall():
        connection.execute(f'DROP TRIGGER "{name}"')
    install_comment_resource_versions(connection)


def migrate_code_comments(connection: sqlite3.Connection) -> None:
    """Admit the `code` target kind; foreign keys are off, so posts keep their threads."""
    created = str(
        connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='comment_threads'"
        ).fetchone()[0]
    )
    columns = created[created.index("(") :].replace(
        "('artifact','paper','reply')", "('artifact','paper','reply','code')"
    )
    connection.execute(f"CREATE TABLE comment_threads_v2 {columns}")
    connection.execute("INSERT INTO comment_threads_v2 SELECT * FROM comment_threads")
    connection.execute("DROP TABLE comment_threads")
    connection.execute("ALTER TABLE comment_threads_v2 RENAME TO comment_threads")
    migrate_comments(connection)


def delete_comments_by_target(
    connection: sqlite3.Connection, project_id: str, kind: str, target_id: str
) -> None:
    connection.execute(
        "DELETE FROM comment_threads WHERE project_id=? AND target_kind=? AND target_id=?",
        (project_id, kind, target_id),
    )


def _chat_owner(connection: sqlite3.Connection, chat_id: str | None) -> str | None:
    row = connection.execute(
        "SELECT user_id FROM agent_threads WHERE thread_id=?", (chat_id,)
    ).fetchone()
    return str(row[0]) if row is not None else None


def _graph_target(task: AgentTaskRecord | None) -> str:
    return task.graph_target.key if task is not None else "main"


@dataclass(frozen=True)
class _ConnectionReader:
    store: AppStore
    connection: sqlite3.Connection

    def agent_task(self, operation_id: str) -> AgentTaskRecord | None:
        return self.store._agent_task_in(self.connection, operation_id)

    def episode(self, episode_id: str) -> EpisodeRecord | None:
        return self.store._episode_in(self.connection, episode_id)

    def episode_tasks(self, episode_id: str) -> list[AgentTaskRecord]:
        return self.store._episode_tasks_in(self.connection, episode_id)


def _artifact_route(
    store: AppStore, connection: sqlite3.Connection, project_id: str, target_id: str
) -> CommentTargetRoute | None:
    artifact = readable_artifact_in(connection, project_id, target_id, now=store.now())
    if artifact is None:
        return None
    reader = _ConnectionReader(store, connection)
    try:
        chat_id = artifact_chat_id(*artifact_reply_origin(reader, artifact))
    except AgentTaskAdmissionConflict:
        chat_id = None
    chat_id = chat_id if isinstance(chat_id, str) and chat_id else None
    return CommentTargetRoute(
        project_id=project_id,
        owner=private_artifact_owner(connection, artifact),
        chat_id=chat_id,
        chat_owner=_chat_owner(connection, chat_id),
        graph_target=_graph_target(reader.agent_task(artifact.origin_operation_id or "")),
        media_type=artifact.media_type,
        title=artifact.display_title or artifact.source_name,
    )


def _reply_route(
    store: AppStore, connection: sqlite3.Connection, project_id: str, target_id: str
) -> CommentTargetRoute | None:
    task = store._agent_task_in(connection, target_id)
    if task is None or task.project_id != project_id or not task.visible:
        return None
    chat_id = task.request.get("chat_id")
    chat_id = chat_id if isinstance(chat_id, str) and chat_id else None
    owner = _chat_owner(connection, chat_id)
    return CommentTargetRoute(
        project_id=project_id,
        owner=owner,
        chat_id=chat_id,
        chat_owner=owner,
        graph_target=_graph_target(task),
        title=chat_title(connection, project_id, chat_id) if chat_id else None,
    )


def _paper_route(
    store: AppStore, connection: sqlite3.Connection, project_id: str, target_id: str
) -> CommentTargetRoute | None:
    row = connection.execute(
        "SELECT path FROM paper_files WHERE project_id=? AND file_id=? AND deleted_at IS NULL",
        (project_id, target_id),
    ).fetchone()
    if row is None:
        return None
    return CommentTargetRoute(
        project_id=project_id,
        owner=None,
        chat_id=None,
        chat_owner=None,
        graph_target="main",
        title=str(row[0]),
    )


def _chat_route(
    store: AppStore, connection: sqlite3.Connection, project_id: str, target_id: str
) -> CommentTargetRoute | None:
    row = connection.execute(
        "SELECT graph_target_json FROM graph_runs WHERE project_id=? AND visible=1 "
        "AND kind IN ('node_chat','project_chat') AND json_extract(request_json,'$.chat_id')=? "
        "ORDER BY created_at DESC, operation_id DESC LIMIT 1",
        (project_id, target_id),
    ).fetchone()
    fork = store._chat_fork_record(connection, project_id, target_id) if row is None else None
    target = (
        GraphTargetRef.model_validate_json(row[0])
        if row is not None
        else fork.graph_target
        if fork is not None
        else store._orchestrator_chat_target(connection, project_id, target_id)
    )
    if target is None:
        return None
    owner = _chat_owner(connection, target_id)
    return CommentTargetRoute(
        project_id=project_id,
        owner=owner,
        chat_id=target_id,
        chat_owner=owner,
        graph_target=target.key,
        title=chat_title(connection, project_id, target_id),
    )


def code_target_parts(target_id: str) -> tuple[str, str, str]:
    """A code target's chat, repository alias, and path inside that repository."""
    chat_id, _, place = target_id.partition(":")
    alias, _, path = place.partition(":")
    return chat_id, alias, path


def _code_route(
    store: AppStore, connection: sqlite3.Connection, project_id: str, target_id: str
) -> CommentTargetRoute | None:
    """The file as its chat reads it; a chat not yet sent to has no row to find."""
    chat_id, alias, path = code_target_parts(target_id)
    if not alias or not path:
        return None
    route = _chat_route(store, connection, project_id, chat_id)
    if route is None:
        thread = connection.execute(
            "SELECT project_id FROM agent_threads WHERE thread_id=?", (chat_id,)
        ).fetchone()
        if not _new_chat_id(chat_id) or (thread is not None and thread[0] != project_id):
            return None
        owner = _chat_owner(connection, chat_id)
        route = CommentTargetRoute(
            project_id=project_id,
            owner=owner,
            chat_id=chat_id,
            chat_owner=owner,
            graph_target="main",
        )
    return replace(route, title=path)


def _new_chat_id(chat_id: str) -> bool:
    try:
        return str(uuid.UUID(chat_id)) == chat_id
    except ValueError:
        return False


_TARGET_ROUTES = {
    "artifact": _artifact_route,
    "reply": _reply_route,
    "paper": _paper_route,
    "chat": _chat_route,
    "code": _code_route,
}


def _target_route(
    store: AppStore, connection: sqlite3.Connection, project_id: str, kind: str, target_id: str
) -> CommentTargetRoute | None:
    resolve = _TARGET_ROUTES.get(kind)
    route = resolve(store, connection, project_id, target_id) if resolve else None
    if route is None or project_id != store.space_id:
        return route
    return replace(route, space=True) if kind in {"artifact", "reply"} else None


def readable_comment_target(
    store: AppStore,
    connection: sqlite3.Connection,
    user_id: str,
    project_id: str,
    kind: str,
    target_id: str,
) -> CommentTargetRoute | None:
    route = _target_route(store, connection, project_id, kind, target_id)
    return route if route is not None and route.readable_by(connection, user_id) else None


def _readable_routes(
    store: AppStore, connection: sqlite3.Connection, user_id: str, project_id: str
) -> Callable[[str, str], CommentTargetRoute | None]:
    routes: dict[tuple[str, str], CommentTargetRoute | None] = {}

    def route(kind: str, target_id: str) -> CommentTargetRoute | None:
        if (kind, target_id) not in routes:
            routes[kind, target_id] = readable_comment_target(
                store, connection, user_id, project_id, kind, target_id
            )
        return routes[kind, target_id]

    return route


def _require_readable(
    store: AppStore, connection: sqlite3.Connection, user_id: str, thread: dict[str, Any]
) -> CommentTargetRoute:
    route = readable_comment_target(
        store,
        connection,
        user_id,
        thread["project_id"],
        thread["target_kind"],
        thread["target_id"],
    )
    if route is None:
        raise comment_target_not_found()
    return route


def _thread(connection: sqlite3.Connection, project_id: str, thread_id: str) -> dict[str, Any]:
    row = connection.execute(
        "SELECT * FROM comment_threads WHERE project_id=? AND thread_id=?", (project_id, thread_id)
    ).fetchone()
    if row is None:
        raise CommentError("comment_thread_not_found", "This thread no longer exists.", 404)
    item = dict(row)
    item["anchor"] = json.loads(item.pop("anchor_json"))
    posts = []
    for row in connection.execute(
        "SELECT p.*, COALESCE(u.display_name,p.author_id) AS display_name "
        "FROM comment_posts p LEFT JOIN space_users u ON u.user_id=p.author_id "
        "WHERE thread_id=? ORDER BY p.created_at,p.rowid",
        (thread_id,),
    ):
        post = dict(row)
        post["author"] = {"user_id": post["author_id"], "display_name": post.pop("display_name")}
        post["mentions"] = [
            dict(m)
            for m in connection.execute(
                "SELECT m.user_id AS id, COALESCE(u.display_name,m.user_id) AS display_name "
                "FROM comment_mentions m LEFT JOIN space_users u ON u.user_id=m.user_id "
                "WHERE post_id=? ORDER BY m.user_id",
                (post["post_id"],),
            )
        ]
        posts.append(post)
    item["posts"] = posts
    return item


def _save_post(
    connection: sqlite3.Connection,
    route: CommentTargetRoute,
    thread: dict[str, Any],
    post_id: str,
    user_id: str,
    text: str,
    now: str,
) -> None:
    if not text.strip() or len(text) > COMMENT_POST_MAX_CHARS:
        raise CommentError(
            "comment_post_invalid",
            f"A comment needs text and at most {COMMENT_POST_MAX_CHARS:,} characters.",
        )
    try:
        mentions = parse_member_mentions(connection, thread["project_id"], text)
    except ValueError as exc:
        raise CommentError(
            "comment_agent_mention_invalid", "Use Send to agent instead of an agent mention."
        ) from exc
    members = {m["id"] for m in mentions}
    if not all(route.readable_by(connection, member) for member in members):
        raise CommentError(
            "comment_mention_unreadable",
            "Someone you mentioned can't see this. Remove the mention to post.",
        )
    connection.execute(
        "INSERT INTO comment_posts VALUES (?,?,?,?,?,?,NULL)",
        (post_id, thread["project_id"], thread["thread_id"], user_id, text, now),
    )
    for member in sorted(members):
        connection.execute(
            "INSERT INTO comment_mentions VALUES (?,?,?,?,?,NULL)",
            (thread["project_id"], post_id, thread["thread_id"], member, now),
        )
    if (
        thread_budget_chars(_thread(connection, thread["project_id"], thread["thread_id"]))
        > COMMENT_THREAD_MAX_CHARS
    ):
        raise CommentError("comment_thread_too_long", "This thread is full. Start a new thread.")


def _reopen(
    connection: sqlite3.Connection, thread_id: str, unsent: tuple[str, str] | None = None
) -> None:
    """Reopen the thread; with `unsent` (key, operation id), only while that send holds it."""
    guard = " AND state='resolved' AND send_key=? AND sent_operation_id=?" if unsent else ""
    connection.execute(
        "UPDATE comment_threads SET state='open',closed_by=NULL,closed_at=NULL,"
        "sent_operation_id=NULL WHERE thread_id=?" + guard,
        (thread_id, *(unsent or ())),
    )


def _queued_send_holds(connection: sqlite3.Connection, thread_id: str, key: str) -> bool:
    """A queued message under `key` that has not started still sends this thread."""
    return (
        connection.execute(
            "SELECT 1 FROM agent_thread_queue AS queued, "
            "json_each(queued.picks_json, '$.comment_thread_ids') AS sent "
            "WHERE queued.idempotency_key=? AND sent.value=? AND queued.operation_id IS NULL "
            "AND queued.removed_at IS NULL AND queued.refusal_reason IS NULL",
            (key, thread_id),
        ).fetchone()
        is not None
    )


def mark_threads_sent_in(
    connection: sqlite3.Connection,
    rendered_through: Mapping[str, str],
    operation_id: str,
    key: str,
    actor: str,
    now: str,
) -> None:
    """Record each open thread's send as `key` and the last post it rendered, so a
    retry of `key` renders that same snapshot. Resolve the thread unless a newer post
    arrived meanwhile; that thread stays open so its reply can still be sent."""
    for thread_id, through in rendered_through.items():
        connection.execute(
            "UPDATE comment_threads SET send_key=?,sent_through=? "
            "WHERE thread_id=? AND state='open'",
            (key, through, thread_id),
        )
        connection.execute(
            "UPDATE comment_threads SET state='resolved',sent_operation_id=?,"
            "closed_by=?,closed_at=? WHERE thread_id=? AND state='open' AND NOT EXISTS "
            "(SELECT 1 FROM comment_posts WHERE thread_id=? AND created_at>?)",
            (operation_id, actor, now, thread_id, thread_id, through),
        )


def claim_threads_sent_in(
    connection: sqlite3.Connection,
    rendered_through: Mapping[str, str],
    operation_id: str,
    key: str,
    actor: str,
    now: str,
) -> None:
    """Mark the threads sent for a turn that starts later, refusing the whole send when
    another send took one of them since it was rendered."""
    for thread_id in rendered_through:
        held = connection.execute(
            "SELECT send_key FROM comment_threads WHERE thread_id=?", (thread_id,)
        ).fetchone()
        if (
            held is not None
            and held[0] not in {None, key}
            and _queued_send_holds(connection, thread_id, held[0])
        ):
            raise CommentError(
                "comment_thread_not_sendable", "Another send already took this thread.", 409
            )
    mark_threads_sent_in(connection, rendered_through, operation_id, key, actor, now)
    for thread_id in rendered_through:
        row = connection.execute(
            "SELECT send_key FROM comment_threads WHERE thread_id=?", (thread_id,)
        ).fetchone()
        if row is None or row[0] != key:
            raise CommentError(
                "comment_thread_not_sendable", "Another send already took this thread.", 409
            )


class CommentStoreMixin(StoreMixinBase):
    def comment_target_route(
        self, user_id: str, kind: str, target_id: str, *, project_id: str
    ) -> CommentTargetRoute | None:
        with self.connection() as connection:
            return readable_comment_target(
                cast("AppStore", self), connection, user_id, project_id, kind, target_id
            )

    def _writable_thread(
        self, connection: sqlite3.Connection, project_id: str, thread_id: str, user_id: str
    ) -> tuple[dict[str, Any], CommentTargetRoute]:
        connection.execute("BEGIN IMMEDIATE")
        item = _thread(connection, project_id, thread_id)
        return item, _require_readable(cast("AppStore", self), connection, user_id, item)

    def create_comment_thread(
        self,
        project_id: str,
        *,
        target_kind: str,
        target_id: str,
        anchor: dict[str, Any],
        text: str,
        user_id: str,
        drawn_version: str | None = None,
    ) -> dict[str, Any]:
        anchor = TypeAdapter(CommentAnchor).validate_python(anchor).model_dump(mode="json")
        anchor["drawn_version"] = None
        thread_id = uuid.uuid4().hex
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            route = _require_readable(
                cast("AppStore", self),
                connection,
                user_id,
                {"project_id": project_id, "target_kind": target_kind, "target_id": target_id},
            )
            if anchor["kind"] not in COMMENT_TARGET_ANCHOR_KINDS[target_kind] or (
                route.media_type is not None
                and route.media_type not in COMMENT_MEDIA_TYPES[anchor["kind"]]
            ):
                raise CommentError(
                    "comment_anchor_unsupported", "This kind of comment does not fit this file."
                )
            now = self.now()
            connection.execute(
                "INSERT INTO comment_threads VALUES (?,?,?,?,?,?,?,'open',?,?,NULL,NULL,NULL,NULL,NULL)",
                (
                    thread_id,
                    project_id,
                    target_kind,
                    target_id,
                    route.graph_target,
                    drawn_version,
                    json.dumps({**anchor, "comment": ""}),
                    user_id,
                    now,
                ),
            )
            item = _thread(connection, project_id, thread_id)
            _save_post(connection, route, item, uuid.uuid4().hex, user_id, text, now)
            return _thread(connection, project_id, thread_id)

    def get_comment_thread(self, project_id: str, thread_id: str) -> dict[str, Any]:
        with self.connection() as connection:
            return _thread(connection, project_id, thread_id)

    def list_comment_threads(
        self, project_id: str, target_kind: str, target_id: str
    ) -> list[dict[str, Any]]:
        with self.connection() as connection:
            return [
                _thread(connection, project_id, row[0])
                for row in connection.execute(
                    "SELECT thread_id FROM comment_threads "
                    "WHERE project_id=? AND target_kind=? AND target_id=? "
                    "ORDER BY created_at,rowid",
                    (project_id, target_kind, target_id),
                )
            ]

    def list_chat_reply_threads(
        self, project_id: str, chat_id: str, user_id: str
    ) -> list[tuple[dict[str, Any], CommentTargetRoute]] | None:
        """Every thread on a reply in `chat_id`, with its route; None when the
        user cannot read the chat."""
        store = cast("AppStore", self)
        with self.connection() as connection:
            owner = _chat_owner(connection, chat_id)
            if project_id == store.space_id:
                if owner != user_id:
                    return None
            elif not live_project_member(connection, project_id, user_id) or owner not in {
                None,
                user_id,
            }:
                return None
            route_of = _readable_routes(store, connection, user_id, project_id)
            listed: list[tuple[dict[str, Any], CommentTargetRoute]] = []
            for row in connection.execute(
                "SELECT thread.thread_id, thread.target_id FROM comment_threads AS thread "
                "JOIN graph_runs AS run ON run.operation_id=thread.target_id "
                "WHERE thread.project_id=? AND thread.target_kind='reply' AND run.project_id=? "
                "AND json_extract(run.request_json, '$.chat_id')=? "
                "ORDER BY thread.created_at,thread.rowid",
                (project_id, project_id, chat_id),
            ).fetchall():
                route = route_of("reply", row[1])
                if route is not None:
                    listed.append((_thread(connection, project_id, row[0]), route))
            return listed

    def add_comment_post(
        self, project_id: str, thread_id: str, *, user_id: str, text: str
    ) -> dict[str, Any]:
        with self.connection() as connection:
            item, route = self._writable_thread(connection, project_id, thread_id, user_id)
            _save_post(connection, route, item, uuid.uuid4().hex, user_id, text, self.now())
            _reopen(connection, thread_id)
            return _thread(connection, project_id, thread_id)

    def resolve_comment_thread(
        self, project_id: str, thread_id: str, *, user_id: str
    ) -> dict[str, Any]:
        with self.connection() as connection:
            self._writable_thread(connection, project_id, thread_id, user_id)
            connection.execute(
                "UPDATE comment_threads SET state='resolved',closed_by=?,closed_at=? "
                "WHERE thread_id=? AND state='open'",
                (user_id, self.now(), thread_id),
            )
            return _thread(connection, project_id, thread_id)

    def reopen_comment_thread(
        self, project_id: str, thread_id: str, *, user_id: str
    ) -> dict[str, Any]:
        with self.connection() as connection:
            self._writable_thread(connection, project_id, thread_id, user_id)
            _reopen(connection, thread_id)
            return _thread(connection, project_id, thread_id)

    def mark_threads_sent(
        self, rendered_through: Mapping[str, str], operation_id: str, key: str, actor: str
    ) -> None:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            mark_threads_sent_in(connection, rendered_through, operation_id, key, actor, self.now())

    def reopen_unsent_threads(self, thread_ids: list[str], operation_id: str, key: str) -> None:
        """Reopen the threads a send resolved under `key` and `operation_id` when that
        turn never started; a thread closed or sent another way stays as it is."""
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for thread_id in thread_ids:
                _reopen(connection, thread_id, (key, operation_id))

    def held_by_queued_send(self, thread: Mapping[str, Any]) -> bool:
        """An unstarted queued message holds the thread, so another send is refused."""
        if not thread.get("send_key"):
            return False
        with self.connection() as connection:
            return _queued_send_holds(connection, thread["thread_id"], thread["send_key"])

    def sendable_threads(
        self, project_id: str, user_id: str, ids: list[str], key: str
    ) -> list[tuple[dict[str, Any], CommentTargetRoute]]:
        store = cast("AppStore", self)
        with self.connection() as connection:
            route_of = _readable_routes(store, connection, user_id, project_id)
            items = []
            for thread_id in dict.fromkeys(ids):
                item = _thread(connection, project_id, thread_id)
                route = route_of(item["target_kind"], item["target_id"])
                if route is None:
                    raise comment_target_not_found()
                if item["state"] != "open" and item["send_key"] != key:
                    raise CommentError(
                        "comment_thread_not_sendable",
                        "This thread is resolved. Reopen it to send.",
                        409,
                    )
                if item["send_key"] not in {None, key} and _queued_send_holds(
                    connection, thread_id, item["send_key"]
                ):
                    raise CommentError(
                        "comment_thread_queued", "A queued send already holds this thread.", 409
                    )
                until = item["sent_through"] if item["send_key"] == key else None
                rendered = {
                    "rendered": render_thread(item, until=until),
                    "rendered_posts": render_posts(item, until=until),
                    "rendered_through": max(
                        post["created_at"]
                        for post in item["posts"]
                        if until is None or post["created_at"] <= until
                    ),
                }
                items.append(({**item, **rendered}, route))
            return items

    def open_comment_mentions(self, project_id: str, user_id: str) -> list[dict[str, Any]]:
        store = cast("AppStore", self)
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT m.*, t.target_kind,t.target_id,t.graph_target FROM comment_mentions m "
                "JOIN comment_threads t ON t.thread_id=m.thread_id "
                "WHERE m.project_id=? AND m.user_id=? AND t.state='open' "
                "ORDER BY m.created_at,m.rowid",
                (project_id, user_id),
            ).fetchall()
            route_of = _readable_routes(store, connection, user_id, project_id)
            mentions = []
            for row in rows:
                route = route_of(row["target_kind"], row["target_id"])
                if route is None:
                    continue
                thread = _thread(connection, project_id, row["thread_id"])
                mentions.append({**dict(row), "thread": {**thread, "chat_id": route.chat_id}})
            return mentions
