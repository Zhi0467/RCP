"""Batched display invalidation: indexed SQLite reads, never a project open."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal, Self, get_args

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, model_validator

from rcp.api.dependencies import (
    SyncCoordinatorDependency,
    _api_services,
    get_catalog,
    get_identity_access,
    get_store,
)
from rcp.api.identity import IdentityAccess
from rcp.limits import TASK_PROGRESS_REFRESH_SECONDS
from rcp.projects import ProjectCatalog
from rcp.storage import AppStore
from rcp.storage.question_models import question_holder_sql

ResourceName = Literal[
    "tasks.status",
    "tasks.progress",
    "usage",
    "watchers",
    "chats",
    "questions",
    "consolidation",
    "digest",
    "lessons",
    "bulletin",
    "comments",
    "episodes",
    "refs",
    "artifacts",
    "settings",
    "terminals",
    "members",
    "paper",
    "graph",
    "chat",
    "task",
    "episode",
]
RESOURCE_NAMES = frozenset(get_args(ResourceName))
_PROCESS_EPOCH = uuid.uuid4().hex
# Change when the projection/token contract changes, independently of DB migrations.
_PROJECTION_VERSION = 2
router = APIRouter()
CatalogDependency = Annotated[ProjectCatalog, Depends(get_catalog)]
IdentityDependency = Annotated[IdentityAccess, Depends(get_identity_access)]
_TIMED = frozenset({"tasks.progress", "task"})
StoreDependency = Annotated[AppStore, Depends(get_store)]


def watermark_epoch(database_epoch: str) -> str:
    """Shared restart, restore, and projection epoch for display caches."""
    return f"{_PROCESS_EPOCH}:{_PROJECTION_VERSION}:{database_epoch}"


def graph_head_token(epoch: str, project_id: str, ref: str, generation: str) -> str:
    """Identity of a published graph target, shared by watermarks and live pages."""
    return hashlib.sha256(json.dumps([epoch, project_id, ref, generation]).encode()).hexdigest()


def live_graph_head(
    store: AppStore, catalog: ProjectCatalog, project_id: str, branch_id: str | None
) -> str:
    with store.connection() as connection:
        epoch = connection.execute("SELECT epoch FROM resource_watermark_epoch").fetchone()[0]
    ref = f"branch:{branch_id}" if branch_id else "main"
    generation = catalog.content_generations(project_id, {f"graph:{ref}"})[f"graph:{ref}"]
    return graph_head_token(watermark_epoch(epoch), project_id, ref, generation)


class ResourceKey(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: ResourceName
    ref: str | None = None
    entity: str | None = None

    @model_validator(mode="after")
    def scoped_key(self) -> Self:
        if self.name == "graph":
            if (
                self.entity is not None
                or not self.ref
                or not (self.ref == "main" or (self.ref.startswith("branch:") and self.ref[7:]))
            ):
                raise ValueError("graph requires main or branch:<id> ref and no entity")
        elif self.name in {"chat", "task", "episode"}:
            if not self.entity or self.ref is not None:
                raise ValueError("entity resource requires an entity and no ref")
        elif self.ref is not None or self.entity is not None:
            raise ValueError("project resource has no ref or entity")
        return self

    def database_entity(self) -> str:
        return self.entity or self.ref or ""

    def content_family(self) -> str | None:
        if self.name == "graph":
            return f"graph:{self.ref}"
        if self.name == "chat":
            return f"chat:{self.entity}"
        if self.name == "terminals":
            return "settings"
        # Episode views summarize their branch head and merge eligibility.
        if self.name in {"episodes", "episode"}:
            return "refs"
        if self.name in {"chats", "settings", "refs"}:
            return self.name
        return None


class OpenProject(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    current_ref: str = "main"
    resources: list[ResourceKey]


class WatermarkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: str
    open: list[OpenProject]
    due: list[str]
    activated: str | None = None
    agent_threads: bool = False
    agent_cards: bool = False

    @model_validator(mode="after")
    def unique_projects(self) -> Self:
        if len({project.project_id for project in self.open}) != len(self.open):
            raise ValueError("open projects must be unique")
        return self


class ResourceVersion(ResourceKey):
    version: str
    valid_until: str | None


class SyncHealth(BaseModel):
    last_completed_at: str | None
    status: Literal["ok", "syncing", "error", "local"]
    error: str | None


class ProjectWatermarks(BaseModel):
    requested_id: str
    project_id: str
    resources: list[ResourceVersion]
    sync: SyncHealth


class AgentThreadsVersion(BaseModel):
    version: str
    reads: str


class AgentCardsVersion(BaseModel):
    version: str


class WatermarkResponse(BaseModel):
    epoch: str
    as_of: str
    projects: list[ProjectWatermarks]
    unavailable: list[str]
    agent_threads: AgentThreadsVersion | None = None
    agent_cards: AgentCardsVersion | None = None


def _card_projects(connection: sqlite3.Connection, user_id: str) -> list[str]:
    """Projects of the member's shown project threads: open, not archived, not retired."""
    return [
        row[0]
        for row in connection.execute(
            "SELECT thread.project_id FROM agent_threads AS thread "
            "JOIN project_members AS member ON member.project_id = thread.project_id "
            "AND member.user_id = thread.user_id "
            "JOIN projects AS project ON project.project_id = thread.project_id "
            "AND project.retired_at IS NULL "
            "LEFT JOIN chat_display AS display ON display.chat_id = thread.thread_id "
            "AND display.project_id = thread.project_id "
            "WHERE thread.user_id = ? AND thread.kind = 'project' "
            "AND thread.closed_at IS NULL AND display.archived_at IS NULL "
            "ORDER BY thread.project_id",
            (user_id,),
        )
    ]


def _agent_cards_counters(connection: sqlite3.Connection, user_id: str) -> list[object]:
    """What the dock and the Running list read, without another member's private work.

    The member's own thread rail, each member project's episode and watcher counters and
    park marks, and the open questions the member can see. The project `questions` counter
    also moves on another member's private-thread question, so the visible open set is read
    instead.
    """
    rail = connection.execute(
        "SELECT generation FROM resource_versions "
        "WHERE scope='' AND resource='agent_threads' AND entity=?",
        (f"member:{user_id}",),
    ).fetchone()
    members = (
        "SELECT member.project_id FROM project_members AS member "
        "JOIN projects AS project ON project.project_id = member.project_id "
        "AND project.retired_at IS NULL WHERE member.user_id = :user"
    )
    generations = connection.execute(
        "SELECT version.scope, version.resource, version.generation FROM resource_versions "
        f"AS version WHERE version.scope IN ({members}) "
        "AND version.resource IN ('episodes', 'watchers') AND version.entity = '' "
        "ORDER BY version.scope, version.resource",
        {"user": user_id},
    ).fetchall()
    questions = connection.execute(
        "SELECT question.project_id, question.question_id, question.withdrawn_readonly, "
        "question.owner_kind, question.owner_id, question.held_at FROM questions AS question "
        f"WHERE question.project_id IN ({members} "
        "UNION SELECT space_id FROM space_identity WHERE singleton = 1) "
        f"AND {question_holder_sql('human', 'question')} AND NOT EXISTS ("
        "SELECT 1 FROM agent_threads AS thread WHERE question.owner_kind = 'chat' "
        "AND thread.thread_id = question.owner_id AND thread.user_id != :user) "
        "ORDER BY question.question_id",
        {"user": user_id},
    ).fetchall()
    return [
        rail[0] if rail else 0,
        [list(row) for row in generations],
        _proposal_parks(connection, user_id),
        [
            [
                project_id,
                question_id,
                withdrawn,
                held_at,
                owner_kind == "chat"
                and AppStore.chat_turn_refusal_in(connection, project_id, owner_id),
            ]
            for project_id, question_id, withdrawn, owner_kind, owner_id, held_at in questions
        ],
    ]


def _proposal_parks(connection: sqlite3.Connection, user_id: str) -> list[list[str]]:
    """The member projects' park marks, which move chat states and cards without a graph write."""
    return [
        list(row)
        for row in connection.execute(
            "SELECT park.project_id, park.target, park.proposal_id FROM proposal_parks AS park "
            "JOIN project_members AS member ON member.project_id = park.project_id "
            "WHERE member.user_id = ? ORDER BY park.project_id, park.target, park.proposal_id",
            (user_id,),
        )
    ]


def _open_branches(connection: sqlite3.Connection, project_ids: list[str]) -> list[list[str]]:
    """Each project's open graph branches, whose Proposals draw cards too."""
    return [
        list(row)
        for row in connection.execute(
            "SELECT project_id, branch_id FROM graph_branches "
            "WHERE archived = 0 AND project_id IN (SELECT value FROM json_each(?)) "
            "ORDER BY project_id, branch_id",
            (json.dumps(sorted(set(project_ids))),),
        )
    ]


def _agent_cards_version(
    catalog: ProjectCatalog,
    epoch: str,
    user_id: str,
    project_ids: list[str],
    branches: list[list[str]],
    counters: list[object],
) -> AgentCardsVersion:
    """Moves with the member's dock and Running counters, and when a shown thread's project
    main graph or one of its open branches commits; the graph part reads only in-memory
    tokens."""
    generations = [
        [project_id, catalog.content_generations(project_id, {"graph:main"})["graph:main"]]
        for project_id in project_ids
    ] + [
        [project_id, branch_id, catalog.content_generations(project_id, {family})[family]]
        for project_id, branch_id in branches
        for family in [f"graph:branch:{branch_id}"]
    ]
    return AgentCardsVersion(
        version=hashlib.sha256(
            json.dumps([epoch, user_id, "agent_cards", generations, counters]).encode()
        ).hexdigest()
    )


@router.post("/api/resource-watermarks")
def resource_watermarks(
    body: WatermarkRequest,
    request: Request,
    *,
    catalog: CatalogDependency,
    identity: IdentityDependency,
    store: StoreDependency,
    coordinator: SyncCoordinatorDependency,
) -> WatermarkResponse:
    member = identity.acting_user(request)
    as_of = datetime.fromisoformat(store.now())
    requested = list(dict.fromkeys([*(item.project_id for item in body.open), *body.due]))
    subscriptions = {item.project_id: item.resources for item in body.open}
    with store.connection() as connection:
        # A single read transaction fences membership, counters, and deadlines.
        connection.execute("BEGIN")
        authorized = connection.execute(
            """
            SELECT requested.value AS requested_id,
                   CASE WHEN member.user_id IS NOT NULL AND user.user_id IS NOT NULL
                        THEN project.project_id END AS project_id,
                   epoch.epoch
            FROM resource_watermark_epoch AS epoch
            LEFT JOIN json_each(?) AS requested ON 1
            LEFT JOIN project_aliases AS alias ON alias.alias_id = requested.value
            LEFT JOIN projects AS project
              ON project.project_id = COALESCE(alias.canonical_project_id, requested.value)
             AND project.retired_at IS NULL
            LEFT JOIN project_members AS member
              ON member.project_id = project.project_id AND member.user_id = ?
            LEFT JOIN space_users AS user ON user.user_id = member.user_id
              AND user.removal_started_at IS NULL AND user.removed_at IS NULL
            """,
            (json.dumps(requested), member.user_id),
        ).fetchall()
        aliases = {
            row["requested_id"]: row["project_id"] for row in authorized if row["project_id"]
        }
        epoch = watermark_epoch(authorized[0]["epoch"])
        agent_threads = None
        if body.agent_threads:
            counter = connection.execute(
                "SELECT generation FROM resource_versions "
                "WHERE scope='' AND resource='agent_threads' AND entity=?",
                (f"member:{member.user_id}",),
            ).fetchone()
            reads = connection.execute(
                "SELECT generation FROM resource_versions "
                "WHERE scope='' AND resource='agent_thread_reads' AND entity=?",
                (f"member:{member.user_id}",),
            ).fetchone()
            agent_threads = AgentThreadsVersion(
                version=hashlib.sha256(
                    json.dumps(
                        [
                            epoch,
                            member.user_id,
                            "agent_threads",
                            counter[0] if counter else 0,
                            _proposal_parks(connection, member.user_id),
                        ]
                    ).encode()
                ).hexdigest(),
                reads=f"{epoch}:{reads[0] if reads else 0}",
            )
        card_projects = _card_projects(connection, member.user_id) if body.agent_cards else None
        card_counters = (
            _agent_cards_counters(connection, member.user_id) if body.agent_cards else []
        )
        card_branches = (
            _open_branches(connection, card_projects) if card_projects is not None else []
        )
        due = list(dict.fromkeys(body.due))
        keys = [
            (requested_id, aliases[requested_id], key)
            for requested_id in due
            if requested_id in aliases
            for key in subscriptions.get(requested_id, [])
        ]
        encoded = json.dumps(
            [
                [index, project_id, key.name, key.database_entity()]
                for index, (_, project_id, key) in enumerate(keys)
            ]
        )
        counters = connection.execute(
            """
            WITH requested AS (
              SELECT value ->> '$[0]' AS id, value ->> '$[1]' AS scope,
                     value ->> '$[2]' AS resource, value ->> '$[3]' AS entity
              FROM json_each(?)
            ), scopes AS (
              SELECT id, scope, resource, entity FROM requested
              UNION SELECT id, '', resource, entity FROM requested
              UNION SELECT id, scope, resource, '' FROM requested
              UNION SELECT id, '', resource, '' FROM requested
              UNION SELECT id, scope, resource, ? FROM requested WHERE resource='chats'
              UNION SELECT id, (SELECT space_id FROM space_identity WHERE singleton=1),
                           'chats', '' FROM requested
                     WHERE resource IN ('bulletin', 'digest', 'tasks.status', 'task')
            )
            SELECT scopes.id, COALESCE(SUM(version.generation), 0) AS generation
            FROM scopes LEFT JOIN resource_versions AS version
              ON version.scope = scopes.scope AND version.resource = scopes.resource
             AND version.entity = scopes.entity
            GROUP BY scopes.id
            """,
            (encoded, f"member:{member.user_id}"),
        ).fetchall()
        deadlines = connection.execute(
            """
            WITH requested AS (
              SELECT value ->> '$[0]' AS id, value ->> '$[1]' AS scope,
                     value ->> '$[2]' AS resource, value ->> '$[3]' AS entity
              FROM json_each(?)
            ), scopes AS (
              SELECT id, scope, resource, entity FROM requested
              UNION SELECT id, '', resource, entity FROM requested
              UNION SELECT id, scope, resource, '' FROM requested
              UNION SELECT id, '', resource, '' FROM requested
            ), boundaries AS (
              SELECT id,
                (SELECT MAX(deadline) FROM resource_deadlines AS d
                 WHERE d.scope = scopes.scope AND d.resource = scopes.resource
                   AND d.entity = scopes.entity AND d.deadline <= ?) AS elapsed,
                (SELECT MIN(deadline) FROM resource_deadlines AS d
                 WHERE d.scope = scopes.scope AND d.resource = scopes.resource
                   AND d.entity = scopes.entity AND d.deadline > ?) AS upcoming
              FROM scopes
            )
            SELECT id, MAX(elapsed) AS elapsed, MIN(upcoming) AS upcoming
            FROM boundaries GROUP BY id
            """,
            (encoded, as_of.timestamp(), as_of.timestamp()),
        ).fetchall()
        # Elapsed time and heuristic progress come from the clock while a task runs.
        timed = sorted({project_id for _, project_id, key in keys if key.name in _TIMED})
        running = (
            {
                row[0]
                for row in connection.execute(
                    "SELECT DISTINCT run.project_id FROM json_each(?) AS project "
                    "JOIN graph_runs AS run ON run.project_id = project.value "
                    "AND run.status IN ('queued', 'running', 'pausing')",
                    (json.dumps(timed),),
                )
            }
            if timed
            else set()
        )
    agent_cards = (
        _agent_cards_version(
            catalog, epoch, member.user_id, card_projects, card_branches, card_counters
        )
        if card_projects is not None
        else None
    )
    generations = {row["id"]: row["generation"] for row in counters}
    boundaries = {row["id"]: (row["elapsed"], row["upcoming"]) for row in deadlines}
    open_ids = {aliases[item.project_id] for item in body.open if item.project_id in aliases}
    activated = aliases.get(body.activated) if body.activated is not None else None
    coordinator.note_demand(body.client_id, open_ids, activated if activated in open_ids else None)
    families: dict[str, set[str]] = {}
    for _, project_id, key in keys:
        if (family := key.content_family()) is not None:
            families.setdefault(project_id, set()).add(family)
    content = {
        project_id: catalog.content_generations(project_id, names)
        for project_id, names in families.items()
    }
    progress_tick = int(as_of.timestamp() // TASK_PROGRESS_REFRESH_SECONDS)
    health = {
        project_id: SyncHealth.model_validate(coordinator.sync_health(project_id))
        for project_id in {aliases[requested_id] for requested_id in due if requested_id in aliases}
    }
    resources: dict[str, list[ResourceVersion]] = {}
    for index, (requested_id, project_id, key) in enumerate(keys):
        elapsed, upcoming = boundaries[index]
        family = key.content_family()
        file_version = content[project_id][family] if family is not None else ""
        if key.name == "graph":
            assert key.ref is not None
            file_version = graph_head_token(epoch, project_id, key.ref, file_version)
        if key.name == "terminals":
            runtime_version = _api_services(request).terminals.resource_generation(project_id)
        elif key.name in _TIMED and project_id in running:
            runtime_version = progress_tick
        else:
            runtime_version = ""
        # The graph snapshot embeds canonical reachability, which moves with
        # sync errors while the published content generation stays put.
        reachable = health[project_id].error is None if key.name == "graph" else None
        token = hashlib.sha256(
            json.dumps(
                [
                    epoch,
                    member.user_id,
                    project_id,
                    key.name,
                    key.ref,
                    key.entity,
                    generations[index],
                    elapsed,
                    file_version,
                    runtime_version,
                    reachable,
                ]
            ).encode()
        ).hexdigest()
        resources.setdefault(requested_id, []).append(
            ResourceVersion(
                **key.model_dump(),
                version=token,
                valid_until=datetime.fromtimestamp(upcoming, UTC).isoformat()
                if upcoming is not None
                else None,
            )
        )
    return WatermarkResponse(
        epoch=epoch,
        agent_threads=agent_threads,
        agent_cards=agent_cards,
        as_of=as_of.isoformat(),
        projects=[
            ProjectWatermarks(
                requested_id=project_id,
                project_id=aliases[project_id],
                resources=resources.get(project_id, []),
                sync=health[aliases[project_id]],
            )
            for project_id in due
            if project_id in aliases
        ],
        unavailable=[project_id for project_id in due if project_id not in aliases],
    )
