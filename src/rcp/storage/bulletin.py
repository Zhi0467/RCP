"""Target-local operational hearsay with atomic posting receipts."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
import uuid
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from rcp.core.graph_targets import graph_target_json
from rcp.core.transition_models import GraphTargetRef
from rcp.limits import (
    BULLETIN_DELTA_MAX_POSTS,
    BULLETIN_KEY_MAX_CHARS,
    BULLETIN_PAGE_SIZE,
    BULLETIN_POSTS_PER_TARGET_MAX,
    BULLETIN_REFS_MAX_COUNT,
    BULLETIN_REPLY_MAX_CHARS,
    BULLETIN_TEXT_MAX_CHARS,
    BULLETIN_UNREAD_MAX_COUNT,
)
from rcp.storage.agent_threads import agent_thread_attribution
from rcp.storage.artifacts import readable_artifact_in
from rcp.storage.chat_names import chat_title, chat_titles
from rcp.storage.membership import live_project_member
from rcp.storage.mixin_base import StoreMixinBase
from rcp.storage.provisioning import ProjectProvisioningStoreMixin
from rcp.storage.resource_versions import install_bulletin_resource_versions
from rcp.storage.wake_inputs import queue_wake_input, wake_caused_sql
from rcp.storage.watchers import _OPEN

if TYPE_CHECKING:
    from rcp.storage import AppStore
    from rcp.storage.artifact_models import Artifact


class BulletinError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def migrate_graph_bulletin(connection: sqlite3.Connection) -> None:
    if "bulletin_enabled" not in {
        row[1] for row in connection.execute("PRAGMA table_info(episodes)")
    }:
        connection.execute(
            "ALTER TABLE episodes ADD COLUMN bulletin_enabled INTEGER NOT NULL DEFAULT 1"
        )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS bulletin_posts (sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "post_id TEXT NOT NULL UNIQUE, project_id TEXT NOT NULL, target_key TEXT NOT NULL, "
        "author_kind TEXT NOT NULL CHECK(author_kind IN ('agent','member')), "
        "operation_id TEXT, actor_label TEXT, user_id TEXT, display_name TEXT, "
        "text TEXT NOT NULL, refs_json TEXT NOT NULL, reply_to TEXT, created_at TEXT NOT NULL, "
        "author_actor_id TEXT, mentions_json TEXT NOT NULL DEFAULT '[]', edited_at TEXT, deleted_at TEXT)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS bulletin_target ON bulletin_posts(project_id,target_key,sequence DESC)"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS bulletin_command_receipts (project_id TEXT NOT NULL, "
        "target_key TEXT NOT NULL, author_key TEXT NOT NULL, key TEXT NOT NULL, "
        "args_digest TEXT NOT NULL, result_json TEXT NOT NULL, "
        "PRIMARY KEY(project_id,target_key,author_key,key))"
    )

    connection.execute(
        "CREATE TABLE IF NOT EXISTS bulletin_reads (project_id TEXT NOT NULL, target_key TEXT NOT NULL, user_id TEXT NOT NULL, last_sequence INTEGER NOT NULL, PRIMARY KEY(project_id,target_key,user_id))"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS bulletin_mention_observations (project_id TEXT NOT NULL, target_key TEXT NOT NULL, post_id TEXT NOT NULL, user_id TEXT NOT NULL, created_at TEXT NOT NULL, observed_at TEXT, PRIMARY KEY(post_id,user_id))"
    )
    migrate_bulletin_deltas(connection)
    install_bulletin_resource_versions(connection)


def migrate_bulletin_deltas(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS bulletin_actor_reads (project_id TEXT NOT NULL, "
        "target_key TEXT NOT NULL, actor_id TEXT NOT NULL, through_seq INTEGER NOT NULL, "
        "PRIMARY KEY(project_id,target_key,actor_id))"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS bulletin_deltas (operation_id TEXT NOT NULL, "
        "project_id TEXT NOT NULL, actor_id TEXT NOT NULL, target_key TEXT NOT NULL, "
        "from_seq INTEGER NOT NULL, through_seq INTEGER NOT NULL, post_ids_json TEXT NOT NULL, "
        "PRIMARY KEY(operation_id,project_id,actor_id,target_key))"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS bulletin_mention_wakes (project_id TEXT NOT NULL, "
        "post_id TEXT NOT NULL, actor_id TEXT NOT NULL, operation_id TEXT, notice_id TEXT, "
        "created_at TEXT NOT NULL, PRIMARY KEY(post_id,actor_id))"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS bulletin_mention_wakes_actor "
        "ON bulletin_mention_wakes(project_id,actor_id,created_at)"
    )
    connection.execute(
        "INSERT OR IGNORE INTO bulletin_mention_wakes"
        "(project_id,post_id,actor_id,operation_id,notice_id,created_at) "
        "SELECT p.project_id,p.post_id,json_extract(m.value,'$.id'),NULL,NULL,p.created_at "
        "FROM bulletin_posts AS p, json_each(p.mentions_json) AS m "
        "WHERE json_extract(m.value,'$.kind')='agent'"
    )
    if "mention_operations_json" not in {
        row[1] for row in connection.execute("PRAGMA table_info(bulletin_posts)")
    }:
        connection.execute(
            "ALTER TABLE bulletin_posts ADD COLUMN mention_operations_json TEXT NOT NULL DEFAULT '{}'"
        )


def _linked_artifact_ids(text: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r"<artifact:([^<>\s]+)>", text)))[:BULLETIN_REFS_MAX_COUNT]


def _artifact_links(
    connection: sqlite3.Connection, row: sqlite3.Row, now: str
) -> list[dict[str, str]]:
    """Resolves the post's `<artifact:ID>` tokens against this project's readable artifacts.

    Links are read from the text, so an edit needs no bookkeeping and a token naming
    no readable artifact of this project stays prose.
    """
    links = []
    for artifact_id in _linked_artifact_ids(row["text"]):
        artifact = readable_artifact_in(connection, row["project_id"], artifact_id, now=now)
        if artifact is not None:
            links.append(artifact.model_dump(include={"artifact_id", "source_name", "media_type"}))
    return links


def _record(
    connection: sqlite3.Connection, row: sqlite3.Row, now: str, titles: dict[str, str]
) -> dict[str, Any]:
    author = {"kind": row["author_kind"]}
    for key in ("operation_id", "actor_label", "user_id", "display_name"):
        if row[key] is not None:
            author[key] = row[key]
    if row["author_actor_id"] is not None:
        author["actor_id"] = row["author_actor_id"]
        prefix, _, chat_id = row["author_actor_id"].partition(":")
        if author["kind"] == "agent" and prefix in {"chat", "episode", "worker"}:
            title = titles.get(chat_id)
            if title is not None:
                author["actor_label"] = title
    return {
        "post_id": row["post_id"],
        "author": author,
        "via_agent": agent_thread_attribution(connection, row["operation_id"]),
        "text": row["text"],
        "refs": json.loads(row["refs_json"]),
        "artifacts": _artifact_links(connection, row, now),
        "reply_to": row["reply_to"],
        "created_at": row["created_at"],
        "mentions": json.loads(row["mentions_json"]),
        "edited_at": row["edited_at"],
        "deleted_at": row["deleted_at"],
        "reply_count": row["reply_count"] if "reply_count" in row.keys() else 0,  # noqa: SIM118 - sqlite rows iterate values
    }


def _records(
    connection: sqlite3.Connection, rows: list[sqlite3.Row], now: str
) -> list[dict[str, Any]]:
    if not rows:
        return []
    chat_ids = [
        row["author_actor_id"].partition(":")[2]
        for row in rows
        if row["author_kind"] == "agent"
        and row["author_actor_id"]
        and row["author_actor_id"].partition(":")[0] in {"chat", "episode", "worker"}
    ]
    titles = chat_titles(connection, rows[0]["project_id"], chat_ids)
    return [_record(connection, row, now, titles) for row in rows]


_REPLY_COUNT = "(SELECT count(*) FROM bulletin_posts r WHERE r.project_id=p.project_id AND r.target_key=p.target_key AND r.reply_to=p.post_id AND r.deleted_at IS NULL)"
_VISIBLE = f"(p.deleted_at IS NULL OR (p.reply_to IS NULL AND {_REPLY_COUNT}>0))"


def _members(connection: sqlite3.Connection, project_id: str) -> list[dict[str, str]]:
    return [
        dict(row)
        for row in connection.execute(
            "SELECT u.user_id, COALESCE(u.display_name,u.user_id) AS display_name FROM project_members m "
            "JOIN space_users u ON u.user_id=m.user_id JOIN projects p ON p.project_id=m.project_id "
            "WHERE m.project_id=? AND u.removal_started_at IS NULL AND p.retired_at IS NULL ORDER BY display_name,u.user_id",
            (project_id,),
        )
    ]


def migrate_bulletin_actor_ids(connection: sqlite3.Connection) -> None:
    """Experiment agents were `episode:<chain root>`; their conversation now names them.

    Rewrites stored authors, recorded mentions, and mention tokens so pre-upgrade
    posts stay editable by their agent and mentions still reach it.
    """
    from rcp.bulletin import bulletin_actor_id

    renames: dict[tuple[str, str], str] = {}
    for row in connection.execute(
        "SELECT r.* FROM graph_runs AS r JOIN episodes AS e "
        "ON e.episode_id = r.episode_id AND e.project_id = r.project_id "
        "WHERE e.mode = 'experiment_loop'"
    ).fetchall():
        new = bulletin_actor_id(connection, row)
        if new is None or not new.startswith("chat:"):
            continue
        root, seen = row["episode_id"], set()
        while root not in seen:
            seen.add(root)
            parent = connection.execute(
                "SELECT continues_episode_id FROM episodes WHERE episode_id = ? AND project_id = ?",
                (root, row["project_id"]),
            ).fetchone()
            if parent is None or not parent["continues_episode_id"]:
                break
            root = parent["continues_episode_id"]
        renames[(row["project_id"], f"episode:{root}")] = new
    for (project_id, old), new in renames.items():
        connection.execute(
            "UPDATE bulletin_posts SET author_actor_id = ? "
            "WHERE project_id = ? AND author_actor_id = ?",
            (new, project_id, old),
        )
        connection.execute(
            "UPDATE bulletin_posts SET text = replace(text, ?, ?), "
            "mentions_json = replace(mentions_json, ?, ?) "
            "WHERE project_id = ? AND instr(mentions_json, ?) > 0",
            (
                f"<@agent:{old}>",
                f"<@agent:{new}>",
                json.dumps(old),
                json.dumps(new),
                project_id,
                json.dumps(old),
            ),
        )


def parse_member_mentions(
    connection: sqlite3.Connection, project_id: str, text: str
) -> list[dict[str, str]]:
    if "<@agent:" in text:
        raise ValueError("agent mentions are not accepted")
    members = {member["user_id"] for member in _members(connection, project_id)}
    return [
        {"kind": "member", "id": identity}
        for identity in dict.fromkeys(re.findall(r"<@member:([^<>\s]+)>", text))
        if identity in members
    ]


def _parse(
    connection: sqlite3.Connection, project_id: str, text: str
) -> tuple[list[str], list[dict[str, str]]]:
    from rcp.bulletin import bulletin_actor_id

    refs = list(
        dict.fromkeys(
            token.rstrip(".,;:)") for token in re.findall(r"#([A-Za-z0-9][A-Za-z0-9_./-]*)", text)
        )
    )[:BULLETIN_REFS_MAX_COUNT]
    members = {member["user_id"] for member in _members(connection, project_id)}
    mentions = [
        {"kind": kind, "id": identity}
        for kind, identity in dict.fromkeys(re.findall(r"<@(member|agent):([^<>\s]+)>", text))
        if kind == "agent" or identity in members
    ]
    if "<@agent:" not in text:
        return refs, mentions
    # The mention list offers the project's agents in every channel, so any of them counts;
    # the agent reads the mention wherever it works and answers in this channel's thread.
    agents = {
        bulletin_actor_id(connection, row)
        for row in connection.execute(
            "SELECT * FROM graph_runs WHERE project_id=? AND visible=1", (project_id,)
        )
    }
    return refs, [m for m in mentions if m["kind"] == "member" or m["id"] in agents]


def _list(
    connection: sqlite3.Connection,
    project_id: str,
    target_key: str,
    cursor: str | None,
    *,
    now: str,
) -> dict[str, Any]:
    try:
        before = int(cursor) if cursor is not None else 9223372036854775807
    except (TypeError, ValueError) as exc:
        raise BulletinError("bulletin_cursor_invalid") from exc
    if before < 0 or before > 9223372036854775807:
        raise BulletinError("bulletin_cursor_invalid")
    # A page is whole threads: top-level posts, each with all of its visible replies.
    rows = connection.execute(
        f"SELECT p.*, {_REPLY_COUNT} AS reply_count FROM bulletin_posts p WHERE project_id=? AND target_key=? AND p.reply_to IS NULL AND sequence<? AND {_VISIBLE} ORDER BY sequence DESC LIMIT ?",
        (project_id, target_key, before, BULLETIN_PAGE_SIZE + 1),
    ).fetchall()
    roots = [row["post_id"] for row in rows[:BULLETIN_PAGE_SIZE]]
    replies = (
        connection.execute(
            f"SELECT p.*, 0 AS reply_count FROM bulletin_posts p WHERE project_id=? AND target_key=? AND deleted_at IS NULL AND reply_to IN ({','.join('?' for _ in roots)})",
            (project_id, target_key, *roots),
        ).fetchall()
        if roots
        else []
    )
    total = connection.execute(
        f"SELECT count(*) FROM bulletin_posts p WHERE project_id=? AND target_key=? AND {_VISIBLE}",
        (project_id, target_key),
    ).fetchone()[0]
    posts = _records(
        connection,
        sorted(
            [*rows[:BULLETIN_PAGE_SIZE], *replies], key=lambda row: row["sequence"], reverse=True
        ),
        now,
    )
    parents = {post["post_id"]: post for post in posts if not post["reply_to"]}
    for post in posts:
        if post["reply_to"]:
            parent = parents[post["reply_to"]]
            post["reply_parent"] = {key: parent[key] for key in ("post_id", "author", "text")}
    # The channel's latest post anywhere, a reply in an older thread included.
    newest = connection.execute(
        "SELECT post_id FROM bulletin_posts WHERE project_id=? AND target_key=? "
        "ORDER BY sequence DESC LIMIT 1",
        (project_id, target_key),
    ).fetchone()
    return {
        "posts": posts,
        "newest_post_id": newest["post_id"] if newest else None,
        "total": total,
        "next_cursor": str(rows[BULLETIN_PAGE_SIZE - 1]["sequence"])
        if len(rows) > BULLETIN_PAGE_SIZE
        else None,
    }


def _retain_recent_threads(
    connection: sqlite3.Connection, project_id: str, target_key: str
) -> None:
    """Keep whole threads, most recently active first, within the per-target post cap.

    The thread that just received a post is the most recently active, so an accepted
    post is never evicted; only its own oldest replies go if it alone exceeds the cap.
    """
    threads = connection.execute(
        "SELECT COALESCE(reply_to, post_id) AS root, MAX(sequence) AS last, count(*) AS size "
        "FROM bulletin_posts WHERE project_id=? AND target_key=? GROUP BY root ORDER BY last DESC",
        (project_id, target_key),
    ).fetchall()
    kept = 0
    for index, thread in enumerate(threads):
        if index and kept + thread["size"] > BULLETIN_POSTS_PER_TARGET_MAX:
            evicted = [row["root"] for row in threads[index:]]
            connection.execute(
                "DELETE FROM bulletin_posts WHERE project_id=? AND target_key=? "
                f"AND COALESCE(reply_to, post_id) IN ({','.join('?' for _ in evicted)})",
                (project_id, target_key, *evicted),
            )
            return
        kept += thread["size"]
    if threads and threads[0]["size"] > BULLETIN_POSTS_PER_TARGET_MAX:
        connection.execute(
            "DELETE FROM bulletin_posts WHERE project_id=? AND target_key=? AND reply_to=? "
            "AND sequence NOT IN (SELECT sequence FROM bulletin_posts WHERE project_id=? "
            "AND target_key=? AND reply_to=? ORDER BY sequence DESC LIMIT ?)",
            (
                project_id,
                target_key,
                threads[0]["root"],
                project_id,
                target_key,
                threads[0]["root"],
                BULLETIN_POSTS_PER_TARGET_MAX - 1,
            ),
        )


def _post(
    connection: sqlite3.Connection,
    project_id: str,
    target_key: str,
    *,
    now: str,
    author: dict[str, str],
    key: str | None,
    text: str | None,
    reply_to: str | None,
    action: str = "post",
    post_id: str | None = None,
) -> dict[str, Any]:
    if not isinstance(key, str) or not key.strip() or len(key) > BULLETIN_KEY_MAX_CHARS:
        raise BulletinError("bulletin_key_invalid")
    if reply_to is not None and (
        not isinstance(reply_to, str)
        or not reply_to.strip()
        or len(reply_to) > BULLETIN_REPLY_MAX_CHARS
    ):
        raise BulletinError("bulletin_reply_invalid")
    digest = hashlib.sha256(
        json.dumps(
            {"action": action, "post_id": post_id, "text": text, "reply_to": reply_to},
            sort_keys=True,
        ).encode()
    ).hexdigest()
    author_key = author["kind"] + ":" + (author.get("operation_id") or author.get("user_id", ""))
    receipt = connection.execute(
        "SELECT args_digest,result_json FROM bulletin_command_receipts WHERE project_id=? AND target_key=? AND author_key=? AND key=?",
        (project_id, target_key, author_key, key),
    ).fetchone()
    if receipt:
        if receipt["args_digest"] != digest:
            raise BulletinError("bulletin_key_conflict")
        return json.loads(receipt["result_json"])
    # Replay survives Stop; fresh posts share the same transaction as its fence.
    if author["kind"] == "agent":
        blocked = connection.execute(
            """
            SELECT 1 FROM graph_runs AS task
            LEFT JOIN auto_research_child_work_attempts AS attempt
                ON attempt.operation_id = task.operation_id
            LEFT JOIN auto_research_child_work AS work ON work.worker_id = attempt.worker_id
            LEFT JOIN auto_research_child_experiments AS child
                ON child.child_episode_id = task.episode_id
            LEFT JOIN episodes AS episode ON episode.episode_id IN (
                task.episode_id, work.episode_id, child.auto_research_episode_id
            )
            WHERE task.operation_id = ? AND (
                episode.stop_requested_at IS NOT NULL OR episode.ending IS NOT NULL
                OR (episode.mode = 'auto_research' AND episode.status != 'running')
                OR work.stop_requested_at IS NOT NULL
                OR (work.worker_id IS NOT NULL AND work.current_operation_id != task.operation_id)
                OR (child.child_episode_id IS NOT NULL AND child.state != 'running')
            ) LIMIT 1
            """,
            (author["operation_id"],),
        ).fetchone()
        if blocked:
            raise BulletinError("bulletin_post_forbidden")
    error = None
    if action != "delete" and (
        not isinstance(text, str) or not text.strip() or len(text) > BULLETIN_TEXT_MAX_CHARS
    ):
        error = "bulletin_text_invalid"
    elif reply_to is not None:
        parent = connection.execute(
            "SELECT reply_to,deleted_at FROM bulletin_posts WHERE project_id=? AND target_key=? AND post_id=?",
            (project_id, target_key, reply_to),
        ).fetchone()
        if parent is None or parent["reply_to"] is not None or parent["deleted_at"] is not None:
            error = "bulletin_reply_invalid"
    existing = None
    if action != "post":
        existing = connection.execute(
            "SELECT * FROM bulletin_posts WHERE project_id=? AND target_key=? AND post_id=?",
            (project_id, target_key, post_id),
        ).fetchone()
        if existing is None:
            error = "bulletin_post_not_found"
        elif existing["author_kind"] != author["kind"] or (
            existing["user_id"] != author["user_id"]
            if author["kind"] == "member"
            else not author.get("actor_id") or existing["author_actor_id"] != author["actor_id"]
        ):
            error = "bulletin_not_author"
        elif existing["deleted_at"] is not None:
            error = "bulletin_post_deleted"
    if error:
        outcome = {"error": error}
    else:
        refs, mentions = (
            ([], []) if action == "delete" else _parse(connection, project_id, text or "")
        )
        if action == "edit":
            assert existing is not None
            kept = {mention["id"] for mention in json.loads(existing["mentions_json"])}
            writers = {
                identity: operation
                for identity, operation in json.loads(existing["mention_operations_json"]).items()
                if identity in {mention["id"] for mention in mentions}
            }
            if author.get("operation_id"):
                writers.update(
                    (mention["id"], author["operation_id"])
                    for mention in mentions
                    if mention["kind"] == "agent" and mention["id"] not in kept
                )
            connection.execute(
                "UPDATE bulletin_posts SET text=?,refs_json=?,mentions_json=?,"
                "mention_operations_json=?,edited_at=? WHERE post_id=?",
                (text, json.dumps(refs), json.dumps(mentions), json.dumps(writers), now, post_id),
            )
        elif action == "delete":
            connection.execute(
                "UPDATE bulletin_posts SET text='',refs_json='[]',mentions_json='[]',deleted_at=? WHERE post_id=?",
                (now, post_id),
            )
        else:
            post_id = uuid.uuid4().hex
            connection.execute(
                "INSERT INTO bulletin_posts(post_id,project_id,target_key,author_kind,operation_id,actor_label,user_id,display_name,text,refs_json,reply_to,created_at,author_actor_id,mentions_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    post_id,
                    project_id,
                    target_key,
                    author["kind"],
                    author.get("operation_id"),
                    author.get("actor_label"),
                    author.get("user_id"),
                    author.get("display_name"),
                    text,
                    json.dumps(refs),
                    reply_to,
                    now,
                    author.get("actor_id"),
                    json.dumps(mentions),
                ),
            )
        for mention in mentions:
            if mention["kind"] == "member" and mention["id"] != author.get("user_id"):
                connection.execute(
                    "INSERT OR IGNORE INTO bulletin_mention_observations(project_id,target_key,post_id,user_id,created_at) VALUES(?,?,?,?,?)",
                    (project_id, target_key, post_id, mention["id"], now),
                )
        if post_id is not None and any(mention["kind"] == "agent" for mention in mentions):
            queue_wake_input(connection, project_id, "bulletin_mention", post_id)
        outcome = {
            "post": _records(
                connection,
                connection.execute(
                    f"SELECT p.*, {_REPLY_COUNT} AS reply_count FROM bulletin_posts p WHERE post_id=?",
                    (post_id,),
                ).fetchall(),
                now,
            )[0]
        }
        _retain_recent_threads(connection, project_id, target_key)
        connection.execute(
            "DELETE FROM bulletin_mention_observations WHERE project_id=? AND target_key=? "
            "AND observed_at IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM bulletin_posts p WHERE p.post_id=bulletin_mention_observations.post_id)",
            (project_id, target_key),
        )
    connection.execute(
        "INSERT INTO bulletin_command_receipts VALUES (?,?,?,?,?,?)",
        (project_id, target_key, author_key, key, digest, json.dumps(outcome)),
    )
    return outcome


def _result(outcome: dict[str, Any]) -> dict[str, Any]:
    if "error" in outcome:
        raise BulletinError(outcome["error"])
    return outcome


def bulletin_enabled_for_task(connection: sqlite3.Connection, operation_id: str) -> bool:
    row = connection.execute(
        "SELECT owner.bulletin_enabled FROM graph_runs AS task "
        "JOIN episodes AS episode ON episode.episode_id=task.episode_id "
        "LEFT JOIN auto_research_child_experiments AS child ON child.child_episode_id=episode.episode_id "
        "JOIN episodes AS owner ON owner.episode_id=COALESCE(child.auto_research_episode_id, episode.isolation_owner_episode_id, episode.episode_id) "
        "WHERE task.operation_id=?",
        (operation_id,),
    ).fetchone()
    return row is None or bool(row["bulletin_enabled"])


def _advance_actor_read(
    connection: sqlite3.Connection,
    project_id: str,
    target_key: str,
    actor_id: str,
    through_seq: int,
) -> None:
    connection.execute(
        "INSERT INTO bulletin_actor_reads VALUES(?,?,?,?) "
        "ON CONFLICT(project_id,target_key,actor_id) DO UPDATE SET "
        "through_seq=MAX(through_seq,excluded.through_seq)",
        (project_id, target_key, actor_id, through_seq),
    )


def bulletin_delta_operation(connection: sqlite3.Connection, operation_id: str) -> str:
    row = connection.execute(
        "SELECT payload_json FROM graph_run_receipts WHERE operation_id=? "
        "AND category='operation_admitted' ORDER BY receipt_id LIMIT 1",
        (operation_id,),
    ).fetchone()
    return json.loads(row[0]).get("bulletin_operation_id", operation_id) if row else operation_id


def bulletin_wake_posts(
    connection: sqlite3.Connection,
    project_id: str,
    actor_id: str,
    post_ids: Sequence[str] | None = None,
) -> list[str]:
    """Open mentions of an actor that may still wake it, newest first and bounded.

    A post wakes each mentioned actor at most once, never when a wake-caused turn
    wrote the mention (the post, or the edit that added it), and never after the
    actor replied in its thread.
    """
    only = "" if post_ids is None else f"AND p.post_id IN ({','.join('?' for _ in post_ids)}) "
    return [
        row[0]
        for row in connection.execute(
            "SELECT p.post_id FROM bulletin_posts AS p "
            "LEFT JOIN graph_runs AS author ON author.operation_id="
            "COALESCE(json_extract(p.mention_operations_json,?),p.operation_id) "
            "WHERE p.project_id=? AND p.deleted_at IS NULL AND p.author_actor_id IS NOT ? "
            + only
            + "AND EXISTS(SELECT 1 FROM json_each(p.mentions_json) AS m "
            "WHERE json_extract(m.value,'$.kind')='agent' AND json_extract(m.value,'$.id')=?) "
            "AND NOT EXISTS(SELECT 1 FROM bulletin_mention_wakes AS w "
            "WHERE w.post_id=p.post_id AND w.actor_id=?) "
            f"AND NOT (author.operation_id IS NOT NULL AND {wake_caused_sql('author')}) "
            "AND NOT EXISTS(SELECT 1 FROM bulletin_posts AS r WHERE r.project_id=p.project_id "
            "AND r.target_key=p.target_key AND r.author_actor_id=? AND r.deleted_at IS NULL "
            "AND r.sequence>p.sequence AND COALESCE(r.reply_to,r.post_id)=COALESCE(p.reply_to,p.post_id)) "
            "ORDER BY p.sequence DESC LIMIT ?",
            (
                f'$."{actor_id}"',
                project_id,
                actor_id,
                *(post_ids or ()),
                actor_id,
                actor_id,
                actor_id,
                BULLETIN_DELTA_MAX_POSTS,
            ),
        )
    ]


class BulletinStoreMixin(StoreMixinBase):
    def stage_bulletin_delta(
        self,
        project_id: str,
        target_key: str,
        actor_id: str,
        operation_id: str,
        context: dict[str, Any],
        render: Callable[[dict[str, Any]], str],
    ) -> tuple[dict[str, Any], str]:
        """Persist the selected range before publication; only a running recipient consumes it."""
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            root = bulletin_delta_operation(connection, operation_id)
            saved = connection.execute(
                "SELECT * FROM bulletin_deltas WHERE project_id=? AND target_key=? AND actor_id=? "
                "AND operation_id=?",
                (project_id, target_key, actor_id, root),
            ).fetchone()
            if saved is not None:
                post_ids = json.loads(saved["post_ids_json"])
                rows = connection.execute(
                    "SELECT * FROM bulletin_posts WHERE project_id=? AND target_key=? "
                    f"AND post_id IN ({','.join('?' for _ in post_ids)}) AND deleted_at IS NULL ORDER BY sequence",
                    (project_id, target_key, *post_ids),
                ).fetchall()
                from_seq = saved["from_seq"]
            else:
                cursor = connection.execute(
                    "SELECT through_seq FROM bulletin_actor_reads "
                    "WHERE project_id=? AND target_key=? AND actor_id=?",
                    (project_id, target_key, actor_id),
                ).fetchone()
                from_seq = cursor[0] if cursor else 0
                if cursor is None:
                    page = connection.execute(
                        "SELECT sequence FROM bulletin_posts WHERE project_id=? AND target_key=? "
                        "AND deleted_at IS NULL AND author_actor_id IS NOT ? "
                        "ORDER BY sequence DESC LIMIT 1 OFFSET ?",
                        (project_id, target_key, actor_id, BULLETIN_PAGE_SIZE),
                    ).fetchone()
                    from_seq = page[0] if page else 0
                rows = connection.execute(
                    "SELECT * FROM bulletin_posts WHERE project_id=? AND target_key=? "
                    "AND sequence>? AND deleted_at IS NULL AND author_actor_id IS NOT ? "
                    "ORDER BY sequence LIMIT ?",
                    (project_id, target_key, from_seq, actor_id, BULLETIN_DELTA_MAX_POSTS),
                ).fetchall()
            total = connection.execute(
                "SELECT count(*) FROM bulletin_posts WHERE project_id=? AND target_key=? "
                "AND sequence>? AND deleted_at IS NULL AND author_actor_id IS NOT ?",
                (project_id, target_key, from_seq, actor_id),
            ).fetchone()[0]
            snapshot = {**context, "posts": _records(connection, rows, self.now()), "total": total}
            content = render(snapshot)
            shown = snapshot["shown"]
            through_seq = rows[shown - 1]["sequence"] if shown else from_seq
            snapshot["posts"] = snapshot["posts"][:shown]
            if saved is None:
                connection.execute(
                    "INSERT INTO bulletin_deltas "
                    "(operation_id,project_id,actor_id,target_key,from_seq,through_seq,post_ids_json) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (
                        root,
                        project_id,
                        actor_id,
                        target_key,
                        from_seq,
                        through_seq,
                        json.dumps([post["post_id"] for post in snapshot["posts"]]),
                    ),
                )
            _advance_actor_read(connection, project_id, target_key, actor_id, from_seq)
            snapshot["through_seq"] = through_seq
            return snapshot, content

    def consume_running_bulletin_delta(
        self, project_id: str, target_key: str, actor_id: str, operation_id: str, through_seq: int
    ) -> None:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            root = bulletin_delta_operation(connection, operation_id)
            row = connection.execute(
                "SELECT delta.through_seq FROM bulletin_deltas AS delta JOIN graph_runs AS task "
                "ON task.operation_id=? AND task.project_id=delta.project_id "
                "WHERE delta.operation_id=? AND delta.project_id=? AND delta.target_key=? "
                "AND delta.actor_id=? AND task.status='running'",
                (operation_id, root, project_id, target_key, actor_id),
            ).fetchone()
            if row is not None:
                _advance_actor_read(
                    connection, project_id, target_key, actor_id, min(through_seq, row[0])
                )

    def bulletin_wake_actors(self, project_id: str, post_id: str) -> list[str]:
        """The Work chats and Auto-research orchestrators a post mentions."""
        with self.connection() as connection:
            row = connection.execute(
                "SELECT mentions_json FROM bulletin_posts WHERE project_id=? AND post_id=?",
                (project_id, post_id),
            ).fetchone()
            if row is None:
                return []
            actors = []
            for mention in json.loads(row[0]):
                identity = str(mention.get("id", ""))
                if mention.get("kind") != "agent":
                    continue
                if identity.startswith("chat:") or (
                    identity.startswith("episode:")
                    and connection.execute(
                        "SELECT 1 FROM episodes WHERE episode_id=? AND project_id=? "
                        "AND mode='auto_research' AND continues_episode_id IS NULL",
                        (identity.removeprefix("episode:"), project_id),
                    ).fetchone()
                ):
                    actors.append(identity)
            return actors

    def unwoken_bulletin_mentions(self, after: tuple[int, int]) -> list[tuple[int, int, str, str]]:
        """One page of agent mentions no wake has handled yet, by post and mention order."""
        from rcp.limits import CHAT_MAIL_RECONCILE_LIMIT

        with self.connection() as connection:
            return [
                (row[0], row[1], row[2], row[3])
                for row in connection.execute(
                    "SELECT p.sequence,m.key,p.project_id,json_extract(m.value,'$.id') "
                    "FROM bulletin_posts AS p, json_each(p.mentions_json) AS m "
                    "WHERE (p.sequence,m.key)>(?,?) AND p.deleted_at IS NULL "
                    "AND json_extract(m.value,'$.kind')='agent' "
                    "AND NOT EXISTS(SELECT 1 FROM bulletin_mention_wakes AS w "
                    "WHERE w.post_id=p.post_id AND w.actor_id=json_extract(m.value,'$.id')) "
                    "ORDER BY p.sequence,m.key LIMIT ?",
                    (*after, CHAT_MAIL_RECONCILE_LIMIT),
                )
            ]

    def bulletin_wake_cooldown_left(self, project_id: str, actor_id: str) -> float:
        """Seconds until this actor's next mention wake may start."""
        from rcp.limits import BULLETIN_WAKE_MIN_SECONDS

        with self.connection() as connection:
            last = connection.execute(
                "SELECT MAX(created_at) FROM bulletin_mention_wakes "
                "WHERE project_id=? AND actor_id=?",
                (project_id, actor_id),
            ).fetchone()[0]
        if last is None:
            return 0.0
        elapsed = (
            datetime.fromisoformat(self.now()) - datetime.fromisoformat(last)
        ).total_seconds()
        return max(0.0, BULLETIN_WAKE_MIN_SECONDS - elapsed)

    def bulletin_wake_candidates(self, project_id: str, actor_id: str) -> list[str]:
        with self.connection() as connection:
            return bulletin_wake_posts(connection, project_id, actor_id)

    def record_bulletin_mention_notice(self, project_id: str, actor_id: str) -> str | None:
        """Hand an orchestrator's open mentions to its lifecycle inbox once.

        Returns the live Auto-research episode to wake, or None when nothing is owed.
        """
        from rcp.limits import BULLETIN_WAKE_MIN_SECONDS
        from rcp.storage.models import AutoResearchLifecycleNoticeRecord

        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            live = connection.execute(
                """WITH RECURSIVE chain(episode_id) AS (
                    SELECT ? UNION
                    SELECT episode.episode_id FROM episodes AS episode
                    JOIN chain ON episode.continues_episode_id=chain.episode_id
                ) SELECT episode.episode_id FROM chain
                JOIN episodes AS episode ON episode.episode_id=chain.episode_id
                WHERE episode.project_id=? AND episode.mode='auto_research'
                  AND episode.status='running' AND episode.stop_requested_at IS NULL
                  AND episode.ending IS NULL AND episode.bulletin_enabled=1 LIMIT 1""",
                (actor_id.removeprefix("episode:"), project_id),
            ).fetchone()
            if live is None:
                return None
            now = self.now()
            last = connection.execute(
                "SELECT MAX(created_at) FROM bulletin_mention_wakes "
                "WHERE project_id=? AND actor_id=?",
                (project_id, actor_id),
            ).fetchone()[0]
            if (
                last is not None
                and (datetime.fromisoformat(now) - datetime.fromisoformat(last)).total_seconds()
                < BULLETIN_WAKE_MIN_SECONDS
            ):
                raise BulletinError("bulletin_wake_cooldown")
            posts = bulletin_wake_posts(connection, project_id, actor_id)
            if not posts:
                return None
            notice = AutoResearchLifecycleNoticeRecord(
                notice_id=str(
                    uuid.uuid5(uuid.NAMESPACE_URL, f"bulletin-mention:{actor_id}:{posts[0]}")
                ),
                episode_id=live[0],
                source_kind="bulletin_mention",
                source_id=posts[0],
                source_event="mentioned",
                payload={"post_ids": posts},
                created_at=now,
            )
            cast("AppStore", self)._insert_auto_research_lifecycle_notice(connection, notice)
            connection.executemany(
                "INSERT INTO bulletin_mention_wakes"
                "(project_id,post_id,actor_id,operation_id,notice_id,created_at) "
                "VALUES(?,?,?,NULL,?,?)",
                [(project_id, post_id, actor_id, notice.notice_id, now) for post_id in posts],
            )
            return live[0]

    def bulletin_members(self, project_id: str) -> list[dict[str, str]]:
        with self.connection() as connection:
            return _members(connection, project_id)

    def open_bulletin_mentions(self, project_id: str, actor_id: str) -> list[dict[str, Any]]:
        """Mentions of the agent awaiting its reply: its own later post in the thread answers one.

        A member may mention an agent from any channel, so every channel counts; each mention
        names its channel, where the agent's reply lands. An edit can add a mention, so only a
        reply after the post's last edit counts. A deleted thread root refuses replies, so
        mentions under it are not open.
        """
        with self.connection() as connection:
            rows = connection.execute(
                f"SELECT p.*, {_REPLY_COUNT} AS reply_count FROM bulletin_posts p WHERE project_id=? AND deleted_at IS NULL "
                "AND p.author_actor_id IS NOT ? "
                "AND NOT EXISTS(SELECT 1 FROM bulletin_posts t WHERE t.post_id=p.reply_to AND t.deleted_at IS NOT NULL) "
                "AND EXISTS(SELECT 1 FROM json_each(p.mentions_json) m WHERE json_extract(m.value,'$.kind')='agent' AND json_extract(m.value,'$.id')=?) "
                "AND NOT EXISTS(SELECT 1 FROM bulletin_posts r WHERE r.project_id=p.project_id AND r.target_key=p.target_key AND r.author_actor_id=? "
                "AND r.deleted_at IS NULL AND r.sequence>p.sequence AND (p.edited_at IS NULL OR r.created_at>p.edited_at) "
                "AND COALESCE(r.reply_to,r.post_id)=COALESCE(p.reply_to,p.post_id)) "
                "ORDER BY sequence DESC",
                (project_id, actor_id, actor_id, actor_id),
            ).fetchall()
            return [
                {**post, "target_key": row["target_key"]}
                for row, post in zip(rows, _records(connection, rows, self.now()), strict=True)
            ]

    def mark_bulletin_read(
        self, project_id: str, target_key: str, user_id: str, sequence_post_id: str
    ) -> None:
        with self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if not live_project_member(connection, project_id, user_id):
                raise BulletinError("bulletin_forbidden")
            row = connection.execute(
                "SELECT sequence FROM bulletin_posts WHERE project_id=? AND target_key=? AND post_id=?",
                (project_id, target_key, sequence_post_id),
            ).fetchone()
            if row is None:
                raise BulletinError("bulletin_post_not_found")
            connection.execute(
                "INSERT INTO bulletin_reads VALUES(?,?,?,?) ON CONFLICT(project_id,target_key,user_id) DO UPDATE SET last_sequence=MAX(last_sequence,excluded.last_sequence)",
                (project_id, target_key, user_id, row["sequence"]),
            )

    def bulletin_channels(self, project_id: str, user_id: str) -> list[dict[str, Any]]:
        with self.connection() as connection:
            branches = connection.execute(
                "SELECT branch_id,name FROM graph_branches WHERE project_id=? AND archived=0",
                (project_id,),
            ).fetchall()
            channels = [{"target_key": "main", "branch_id": None, "name": "main"}] + [
                {
                    "target_key": "branch:" + row["branch_id"],
                    "branch_id": row["branch_id"],
                    "name": row["name"] or row["branch_id"][:8],
                }
                for row in branches
            ]
            for channel in channels:
                row = connection.execute(
                    "SELECT MAX(created_at) AS last_post_at, MIN(?,SUM(CASE WHEN sequence>COALESCE((SELECT last_sequence FROM bulletin_reads WHERE project_id=? AND target_key=? AND user_id=?),0) AND NOT(author_kind='member' AND user_id=?) THEN 1 ELSE 0 END)) AS unread FROM bulletin_posts WHERE project_id=? AND target_key=? AND deleted_at IS NULL",
                    (
                        BULLETIN_UNREAD_MAX_COUNT,
                        project_id,
                        channel["target_key"],
                        user_id,
                        user_id,
                        project_id,
                        channel["target_key"],
                    ),
                ).fetchone()
                channel.update(last_post_at=row["last_post_at"], unread=row["unread"] or 0)
            branches = sorted(channels[1:], key=lambda channel: channel["name"])
            branches.sort(key=lambda channel: channel["last_post_at"] or "", reverse=True)
            return channels[:1] + branches

    def bulletin_waiting_chat_ids(self, project_id: str, target: GraphTargetRef) -> set[str]:
        """Human Work chats remain alive while their target has an undelivered observer."""
        with self.connection() as connection:
            rows = connection.execute(
                "SELECT DISTINCT w.agent_id FROM watchers AS w "
                "JOIN graph_runs AS origin ON origin.operation_id = w.origin_turn_id "
                "WHERE w.project_id=? AND origin.graph_target_json=? "
                "AND origin.episode_id IS NULL "
                "AND json_extract(origin.request_json, '$.chat_id') = w.agent_id "
                "AND NOT EXISTS (SELECT 1 FROM auto_research_child_work AS child "
                "WHERE child.worker_id = w.agent_id) "
                f"AND {_OPEN}",
                (project_id, graph_target_json(target)),
            ).fetchall()
        return {str(row["agent_id"]) for row in rows}

    def bulletin_enabled_for_task(self, operation_id: str) -> bool:
        with self.connection() as connection:
            return bulletin_enabled_for_task(connection, operation_id)

    def bulletin_last_post_times(self, project_id: str, target_key: str) -> dict[str, str]:
        with self.connection() as connection:
            return {
                row["operation_id"]: row["created_at"]
                for row in connection.execute(
                    "SELECT operation_id,MAX(created_at) AS created_at FROM bulletin_posts WHERE project_id=? AND target_key=? AND author_kind='agent' GROUP BY operation_id",
                    (project_id, target_key),
                )
            }

    def list_bulletin(
        self, project_id: str, target_key: str, *, cursor: str | None = None
    ) -> dict[str, Any]:
        with self.connection() as connection:
            return _list(connection, project_id, target_key, cursor, now=self.now())

    def mutate_bulletin_post(
        self,
        project_id: str,
        target_key: str,
        *,
        user_id: str,
        key: str,
        action: str = "post",
        text: str | None = None,
        reply_to: str | None = None,
        post_id: str | None = None,
    ) -> dict[str, Any]:
        """Post, edit, or delete as a member; a new post snapshots its author's name."""

        if action not in {"post", "edit", "delete"}:
            raise BulletinError("bulletin_command_invalid")
        with self._artifacts_held(text) as kept, self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if not live_project_member(connection, project_id, user_id):
                raise BulletinError("bulletin_forbidden")
            ProjectProvisioningStoreMixin._require_project_accepts_new_work(connection, project_id)
            author = {"kind": "member", "user_id": user_id}
            if action == "post":
                user = connection.execute(
                    "SELECT display_name FROM space_users WHERE user_id=?", (user_id,)
                ).fetchone()
                author["display_name"] = user["display_name"] or user_id
            now = self.now()
            outcome = _post(
                connection,
                project_id,
                target_key,
                now=now,
                author=author,
                key=key,
                text=text,
                reply_to=reply_to,
                action=action,
                post_id=post_id,
            )
            kept += self._keep_linked_artifacts(connection, project_id, outcome, now)
        return _result(outcome)["post"]

    def create_turn_artifact(self, artifact: Artifact, *, data: bytes) -> Artifact:
        """Create a turn's artifact, kept when a live post already links it.

        `bulletin --link` lets a post link a turn's file before the turn publishes it.
        A post holds its linked artifacts' locks across its transaction, so under the
        same lock a link either is seen here or keeps the created artifact itself.
        """
        store = cast("AppStore", self)
        token = f"<artifact:{artifact.artifact_id}>"
        with store.artifact_lock(artifact.artifact_id):
            with self.connection() as connection:
                rows = connection.execute(
                    "SELECT text FROM bulletin_posts WHERE project_id=? AND deleted_at IS NULL "
                    "AND instr(text, ?) > 0",
                    (artifact.project_id, token),
                ).fetchall()
            if any(artifact.artifact_id in _linked_artifact_ids(row["text"]) for row in rows):
                artifact = artifact.model_copy(update={"kept_at": self.now(), "expires_at": None})
            return store.create_artifact(artifact, data=data)

    @contextlib.contextmanager
    def _artifacts_held(self, text: str | None) -> Iterator[list[Artifact]]:
        """Hold every artifact the text may link across the post's transaction.

        Expiry and Delete take the same locks, so neither lands between the link and
        its Keep. Artifacts the post kept show as saved on their turns once it commits.
        """
        store = cast("AppStore", self)
        kept: list[Artifact] = []
        with contextlib.ExitStack() as locks:
            for artifact_id in sorted(_linked_artifact_ids(text or "")):
                locks.enter_context(store.artifact_lock(artifact_id))
            yield kept
            for artifact in kept:
                if artifact.origin_operation_id:
                    with contextlib.suppress(KeyError):
                        store.mark_agent_artifact_kept(
                            artifact.origin_operation_id,
                            artifact.artifact_id,
                            kept_at=artifact.kept_at or "",
                        )

    def _keep_linked_artifacts(
        self,
        connection: sqlite3.Connection,
        project_id: str,
        outcome: dict[str, Any],
        now: str,
    ) -> list[Artifact]:
        """A link saves its artifact in the post's own transaction, so a published
        link never outlives its artifact. Saving is not a review: a linked
        consolidation report stays open in the Inbox until a human settles it."""
        store = cast("AppStore", self)
        kept = []
        for link in outcome.get("post", {}).get("artifacts", []):
            artifact = readable_artifact_in(connection, project_id, link["artifact_id"], now=now)
            if artifact is not None and not artifact.kept_at:
                kept.append(store._retain_artifact(connection, artifact))
        return kept

    def execute_bulletin_command(
        self,
        project_id: str,
        operation_id: str,
        subcommand: str,
        *,
        key: str | None = None,
        text: str | None = None,
        reply_to: str | None = None,
        cursor: str | None = None,
        post_id: str | None = None,
        channel: str | None = None,
    ) -> dict[str, Any]:
        if channel is not None and (subcommand not in {"read", "post"} or reply_to is not None):
            raise BulletinError("bulletin_channel_invalid")
        if subcommand not in {"read", "artifact", "link", "post", "edit", "delete"}:
            raise BulletinError("bulletin_command_invalid")
        with self._artifacts_held(text) as kept, self.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            task = connection.execute(
                "SELECT * FROM graph_runs WHERE operation_id=?",
                (operation_id,),
            ).fetchone()
            if task is None:
                raise BulletinError("bulletin_forbidden")
            binding = task
            target_json = task["graph_target_json"]
            if task["kind"] == "space_chat":
                binding = connection.execute(
                    "SELECT * FROM space_turn_project_bindings WHERE operation_id=? AND project_id=?",
                    (operation_id, project_id),
                ).fetchone()
                if not live_project_member(connection, project_id, task["authorized_user_id"]) or (
                    binding is None and subcommand not in {"read", "artifact"}
                ):
                    raise BulletinError("bulletin_forbidden")
                target_json = (
                    binding["graph_target_json"] if binding else GraphTargetRef().model_dump_json()
                )
            elif task["project_id"] != project_id:
                raise BulletinError("bulletin_forbidden")
            if not bulletin_enabled_for_task(connection, operation_id):
                raise BulletinError("bulletin_disabled")
            target_key = GraphTargetRef.model_validate_json(target_json).key
            if channel is not None:
                if channel == "main":
                    target_key = "main"
                else:
                    branches = connection.execute(
                        "SELECT branch_id FROM graph_branches WHERE project_id=? AND branch_id=?",
                        (project_id, channel.removeprefix("branch:")),
                    ).fetchall()
                    if not branches:
                        branches = connection.execute(
                            "SELECT branch_id FROM graph_branches WHERE project_id=? AND name=?",
                            (project_id, channel),
                        ).fetchall()
                    if len(branches) != 1:
                        raise BulletinError("bulletin_channel_invalid")
                    target_key = f"branch:{branches[0]['branch_id']}"
            if subcommand == "read":
                return _list(connection, project_id, target_key, cursor, now=self.now())
            if binding is None:
                return {}
            # Replies, edits, and deletes land in the named post's channel.
            named = reply_to if subcommand == "post" else post_id
            named_channel = (
                named
                and connection.execute(
                    "SELECT target_key FROM bulletin_posts WHERE project_id=? AND post_id=?",
                    (project_id, named),
                ).fetchone()
            )
            if named_channel:
                target_key = named_channel["target_key"]
            authority = json.loads(binding["dispatch_authority_json"] or "{}")
            if authority.get("task_contract") not in {
                "work_auto",
                "orchestrate",
            } or not live_project_member(connection, project_id, task["authorized_user_id"]):
                raise BulletinError("bulletin_forbidden")
            if subcommand in {"artifact", "link"}:
                return {}
            ProjectProvisioningStoreMixin._require_project_accepts_new_work(connection, project_id)
            from rcp.bulletin import bulletin_actor_id

            actor_id = bulletin_actor_id(connection, task)
            if actor_id is None:
                raise BulletinError("bulletin_forbidden")
            now = self.now()
            outcome = _post(
                connection,
                project_id,
                target_key,
                now=now,
                author={
                    "actor_id": actor_id,
                    "kind": "agent",
                    "operation_id": operation_id,
                    "actor_label": _agent_label(connection, task, actor_id),
                },
                key=key,
                text=text,
                reply_to=reply_to,
                action=subcommand,
                post_id=post_id,
            )
            kept += self._keep_linked_artifacts(connection, project_id, outcome, now)
        return _result(outcome)


def _agent_label(connection: sqlite3.Connection, task: sqlite3.Row, actor_id: str) -> str:
    """The author name a member reads once the agent leaves the roster.

    A conversation's stored name comes first, so an archived agent's posts keep it;
    otherwise the agent's part, then its seat node.
    """

    request = json.loads(task["request_json"] or "{}")
    # Actor ids already identify worker chats and orchestrator chain roots.
    prefix, _, chat_id = actor_id.partition(":")
    named = (
        chat_title(connection, task["project_id"], chat_id)
        if prefix in {"chat", "episode", "worker"}
        else None
    )
    if named is not None:
        return named
    part = (
        "Worker"
        if request.get("role") == "worker"
        else "Orchestrator"
        if task["kind"] == "auto_research"
        else "Experiment"
        if request.get("patch_kind") == "experiment_loop"
        else "Agent"
    )
    seat = request.get("node_id") or request.get("control_node_id")
    return f"{part} · {seat}" if seat else part
