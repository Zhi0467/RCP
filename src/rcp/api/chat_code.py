"""Repository files as code: a chat lists, searches, reads, and saves them; the project
alone only reads its shared checkouts."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import PurePosixPath
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from rcp.api.dependencies import (
    get_catalog,
    get_identity_access,
    get_project_service,
    get_project_writer,
    get_store,
    require_project_membership,
    require_project_write_admission,
)
from rcp.artifact_renderer import ArtifactRendererUnavailable
from rcp.artifact_theme import artifact_color_mode, artifact_theme
from rcp.artifact_views import InlineAppearance, artifact_content, inline_viewer_document
from rcp.artifacts import ARTIFACT_MEDIA_TYPES, artifact_view, classify_artifact_bytes
from rcp.chat_code import (
    CodeCheckout,
    CodeConflict,
    chat_checkouts,
    list_files,
    read_bytes,
    read_file,
    save_file,
    search_files,
    shared_checkouts,
)
from rcp.config import Manifest
from rcp.limits import CODE_FILE_MAX_BYTES, CODE_QUERY_MAX_CHARS
from rcp.projects import ProjectCatalog
from rcp.repository_files import CodeRefused
from rcp.storage import AppStore
from rcp.transport import StateUnavailable


def _chat_in_path(chat_id: str) -> str:
    """Declares the chat for every chat route's schema; `read_checkouts` serves both prefixes."""
    return chat_id


router = APIRouter(
    prefix="/api/projects/{project_id}/chats/{chat_id}/code",
    dependencies=[Depends(require_project_membership), Depends(_chat_in_path)],
)
project_router = APIRouter(
    prefix="/api/projects/{project_id}/repositories/code",
    dependencies=[Depends(require_project_membership)],
)

ProjectDependency = Annotated[str, Depends(require_project_membership)]
CatalogDependency = Annotated[ProjectCatalog, Depends(get_catalog)]
StoreDependency = Annotated[AppStore, Depends(get_store)]


class CodeRepository(BaseModel):
    alias: str
    root: str
    worktree: bool


class CodeRepositories(BaseModel):
    repositories: list[CodeRepository]


class CodeTree(BaseModel):
    branch: str | None
    files: list[str]
    truncated: bool


class CodeMatch(BaseModel):
    path: str
    line: int
    text: str


class CodeMatches(BaseModel):
    matches: list[CodeMatch]
    truncated: bool


class CodeContents(BaseModel):
    """`sha` is null for a missing file; `text` is null when `known_sha` still holds."""

    sha: str | None
    text: str | None


class SaveCode(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    path: str = Field(min_length=1, max_length=1024)
    text: str = Field(max_length=CODE_FILE_MAX_BYTES)
    expect_sha: str | None


class CodeSaved(BaseModel):
    sha: str


def _checkouts(
    request: Request, store: AppStore, manifest: Manifest, project: str, chat_id: str
) -> list[CodeCheckout]:
    owner = store.private_chat_owner(chat_id)
    if owner not in {None, get_identity_access(request).acting_user(request).user_id}:
        raise HTTPException(status_code=404, detail="Chat not found")
    return chat_checkouts(store, manifest, project, chat_id)


def _checkout(checkouts: list[CodeCheckout], alias: str) -> CodeCheckout:
    for checkout in checkouts:
        if checkout.alias == alias:
            return checkout
    raise HTTPException(status_code=404, detail="Repository not found")


def read_checkouts(
    request: Request,
    *,
    project: ProjectDependency,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> list[CodeCheckout]:
    """The path's chat decides the folders; without one they are the shared checkouts."""
    manifest = get_project_service(catalog, project).manifest
    chat_id = request.path_params.get("chat_id")
    if chat_id is None:
        return shared_checkouts(manifest)
    return _checkouts(request, store, manifest, project, chat_id)


CheckoutsDependency = Annotated[list[CodeCheckout], Depends(read_checkouts)]
CodePathQuery = Annotated[str, Query(min_length=1, max_length=1024)]


@contextmanager
def _refusals() -> Iterator[None]:
    try:
        yield
    except CodeRefused as error:
        raise HTTPException(
            status_code=422, detail={"code": error.code, "message": str(error)}
        ) from error
    except StateUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@router.get("")
@project_router.get("")
def code_repositories(checkouts: CheckoutsDependency) -> CodeRepositories:
    return CodeRepositories(
        repositories=[
            CodeRepository(alias=item.alias, root=item.root, worktree=item.worktree)
            for item in checkouts
        ]
    )


@router.get("/{alias}/files")
@project_router.get("/{alias}/files")
def code_files(alias: str, *, checkouts: CheckoutsDependency, store: StoreDependency) -> CodeTree:
    with _refusals():
        return CodeTree.model_validate(list_files(store, _checkout(checkouts, alias)))


@router.get("/{alias}/search")
@project_router.get("/{alias}/search")
def code_search(
    alias: str,
    query: Annotated[str, Query(min_length=1, max_length=CODE_QUERY_MAX_CHARS)],
    *,
    checkouts: CheckoutsDependency,
    store: StoreDependency,
) -> CodeMatches:
    with _refusals():
        return CodeMatches.model_validate(search_files(store, _checkout(checkouts, alias), query))


@router.get("/{alias}/file")
@project_router.get("/{alias}/file")
def code_file(
    alias: str,
    path: CodePathQuery,
    known_sha: str | None = None,
    *,
    checkouts: CheckoutsDependency,
    store: StoreDependency,
) -> CodeContents:
    with _refusals():
        found = read_file(store, _checkout(checkouts, alias), path, known_sha)
    return CodeContents(sha=found.sha, text=found.text)


def _document(request: Request, body: str | bytes, media_type: str, csp: str, **headers: str):
    return Response(
        b"" if request.method == "HEAD" else body,
        media_type=media_type,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": csp,
            **headers,
        },
    )


@router.get("/{alias}/view")
@project_router.get("/{alias}/view")
def code_view(
    alias: str,
    path: CodePathQuery,
    request: Request,
    *,
    checkouts: CheckoutsDependency,
) -> Response:
    """The artifact viewer's inline shell around a file; invariant 10e holds one frame in."""
    _checkout(checkouts, alias)
    name = PurePosixPath(path).name
    media_type = ARTIFACT_MEDIA_TYPES.get(PurePosixPath(name).suffix.casefold())
    kind = artifact_view(media_type) if media_type else "file"
    if kind not in {"html", "markdown", "image", "video"}:
        raise HTTPException(status_code=404, detail="This file has no viewer.")
    document, csp = inline_viewer_document(
        name,
        kind,
        content_url=f"{request.url.path.removesuffix('/view')}/content?{urlencode({'path': path})}",
        live=None,
        selectable=False,
        vector=media_type == "image/svg+xml",
    )
    return _document(request, document, "text/html", csp)


@router.get("/{alias}/content")
@router.head("/{alias}/content")
@project_router.get("/{alias}/content")
@project_router.head("/{alias}/content")
def code_content(
    alias: str,
    path: CodePathQuery,
    request: Request,
    theme: str | None = None,
    color_mode: str | None = None,
    *,
    checkouts: CheckoutsDependency,
    store: StoreDependency,
) -> Response:
    """A file rendered through the artifact boundary; its ETag names the file's bytes."""
    with _refusals():
        data = read_bytes(store, _checkout(checkouts, alias), path)
    if data is None:
        raise HTTPException(status_code=404, detail="This file doesn't exist.")
    name = PurePosixPath(path).name
    try:
        document, media_type, csp = artifact_content(
            name,
            classify_artifact_bytes(name, data),
            data,
            inline=InlineAppearance(artifact_theme(theme), artifact_color_mode(color_mode)),
        )
    except ArtifactRendererUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail="This file can't be shown.") from error
    return _document(
        request, document, media_type, csp, ETag=f'"{hashlib.sha256(data).hexdigest()}"'
    )


@router.put("/{alias}/file", dependencies=[Depends(require_project_write_admission)])
def save_code_file(
    chat_id: str,
    alias: str,
    body: SaveCode,
    request: Request,
    *,
    project: ProjectDependency,
    catalog: CatalogDependency,
    store: StoreDependency,
) -> CodeSaved:
    get_identity_access(request).require_patch_capable_identity(request)
    manifest = get_project_writer(catalog, project).manifest
    checkout = _checkout(_checkouts(request, store, manifest, project, chat_id), alias)
    try:
        with _refusals():
            return CodeSaved(sha=save_file(store, checkout, body.path, body.text, body.expect_sha))
    except CodeConflict as error:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "code_file_changed",
                "message": str(error),
                "sha": error.current.sha,
                "text": error.current.text,
            },
        ) from error
