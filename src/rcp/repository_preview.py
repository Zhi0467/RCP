from __future__ import annotations

import base64
import html
import inspect
import json
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from rcp import repository_window
from rcp.artifact_renderer import renderer_assets
from rcp.artifact_views import ARTIFACT_MARKDOWN_CSP
from rcp.artifacts import ARTIFACT_MEDIA_TYPES
from rcp.config import Manifest
from rcp.escaped_lines import escaped_lines
from rcp.limits import (
    REPOSITORY_PREVIEW_MAX_BYTES,
    REPOSITORY_PREVIEW_TIMEOUT_SECONDS,
    REPOSITORY_PREVIEW_WINDOW_LINES,
)
from rcp.machine_cards import host_of
from rcp.repository_window import WindowUnreadable, read_window
from rcp.transport.ssh import ssh_arguments
from rcp.transport.state import StateUnavailable

if TYPE_CHECKING:
    from rcp.storage import AppStore

REPOSITORY_PREVIEW_CSP = (
    "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
)


@dataclass(frozen=True)
class RepositorySource:
    repository_alias: str
    relative_path: str
    text: str
    start_line: int = 1
    complete: bool = True
    total_bytes: int = 0
    image_type: str | None = None
    image: bytes = b""


_IMAGE_TYPES = {
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def load_repository_source(
    manifest: Manifest,
    repository_alias: str,
    relative_path: str,
    *,
    store: AppStore,
    line: int | None = None,
    max_bytes: int = REPOSITORY_PREVIEW_MAX_BYTES,
) -> RepositorySource:
    """Read one bounded repository-relative UTF-8 window without following symlinks."""

    parts = _relative_parts(relative_path)
    repository = manifest.repository_map.get(repository_alias)
    if repository is None:
        raise FileNotFoundError("Repository not found")
    if not repository.machine:
        raise ValueError(f"Assign a machine to repository {repository_alias!r}.")
    host = host_of(store, repository.machine)
    if host:
        window = _read_remote_file(
            host,
            repository.path,
            relative_path,
            line=line,
            max_bytes=max_bytes,
        )
    else:
        window = _read_local_file(repository.path, parts, line=line, max_bytes=max_bytes)
    image_type = _IMAGE_TYPES.get(PurePosixPath(relative_path).suffix.lower())
    if image_type and line is None and window.complete:
        return RepositorySource(
            repository_alias=repository_alias,
            relative_path=relative_path,
            text="",
            total_bytes=window.total_bytes,
            image_type=image_type,
            image=window.data,
        )
    data = window.data if window.complete else _trim_partial_utf8_tail(window.data)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Repository file is not UTF-8 text") from exc
    if any(
        character not in {"\t", "\n", "\r"} and not character.isprintable() for character in text
    ):
        raise ValueError("Repository file contains unsupported control characters")
    return RepositorySource(
        repository_alias=repository_alias,
        relative_path=relative_path,
        text=text,
        start_line=window.start_line,
        complete=window.complete,
        total_bytes=window.total_bytes,
    )


def load_repository_source_for_path(
    manifest: Manifest,
    absolute_path: str,
    *,
    store: AppStore,
    line: int | None = None,
    max_bytes: int = REPOSITORY_PREVIEW_MAX_BYTES,
) -> RepositorySource:
    """Resolve an absolute host path to exactly one configured repository and read it."""

    repository_alias, relative = repository_for_path(manifest, absolute_path)
    return load_repository_source(
        manifest,
        repository_alias,
        relative.as_posix(),
        store=store,
        line=line,
        max_bytes=max_bytes,
    )


def repository_for_path(manifest: Manifest, absolute_path: str) -> tuple[str, PurePosixPath]:
    """The one configured repository holding an absolute host path, and the path inside it."""

    target = _absolute_posix_path(absolute_path, label="Repository file path")
    matches: list[tuple[str, PurePosixPath]] = []
    for repository in manifest.repositories:
        root = _absolute_posix_path(
            repository.path,
            label=f"Repository {repository.alias!r} root",
            allow_trailing_slash=True,
        )
        try:
            relative = target.relative_to(root)
        except ValueError:
            continue
        matches.append((repository.alias, relative))

    if not matches:
        raise ValueError("Path is outside every configured repository")
    if len(matches) > 1:
        aliases = ", ".join(sorted(alias for alias, _relative in matches))
        raise ValueError(f"Path is ambiguous across configured repositories: {aliases}")
    return matches[0]


def repository_source_document(
    source: RepositorySource, *, line: int | None = None
) -> tuple[bytes, str]:
    """Render a file as an HTML document and the policy it must be served under.

    Source and images are script-free. Markdown runs only the artifact renderer,
    under the artifact Markdown policy.
    """

    if source.image_type:
        return _image_document(source), REPOSITORY_PREVIEW_CSP
    lines = source.text.split("\n")
    last_line = source.start_line + len(lines) - 1
    if line is not None and (line < source.start_line or line > last_line):
        raise ValueError("Requested line is outside the repository file")
    title = html.escape(
        f"{source.repository_alias}: {source.relative_path}",
        quote=True,
    )
    window_note = (
        ""
        if source.complete
        else (
            f'<span class="window">lines {source.start_line:,}–{last_line:,} '
            f"of a {source.total_bytes:,}-byte file</span>"
        )
    )
    suffix = PurePosixPath(source.relative_path).suffix.lower()
    if ARTIFACT_MEDIA_TYPES.get(suffix) == "text/markdown":
        cited = None if line is None else line - source.start_line + 1
        return _markdown_document(source.text, title, window_note, cited), ARTIFACT_MARKDOWN_CSP
    source_html = escaped_lines(source.text, source.start_line, line)
    document = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{ color-scheme: light dark; }}
body {{ margin: 0; font: 13px/1.55 ui-monospace, SFMono-Regular, Menlo, monospace; }}
header {{ position: sticky; top: 0; padding: 10px 16px; background: Canvas; border-bottom: 1px solid GrayText; }}
.window {{ display: block; color: GrayText; }}
pre {{ margin: 0; padding: 16px 0; overflow: auto; }}
.line {{ display: block; min-height: 1.55em; padding: 0 16px 0 4.5em; white-space: pre-wrap; overflow-wrap: anywhere; }}
.line::before {{ content: attr(id); display: inline-block; width: 3.5em; margin-left: -4em; color: GrayText; user-select: none; }}
.selected {{ background: Mark; color: MarkText; }}
</style>
</head>
<body>
<header>{title}{window_note}</header>
<pre aria-label="Repository source"><code>{source_html}</code></pre>
</body>
</html>
"""
    return document.encode("utf-8"), REPOSITORY_PREVIEW_CSP


def _markdown_document(text: str, title: str, window_note: str, cited: int | None) -> bytes:
    script, style = renderer_assets()
    markdown = json.dumps(text).replace("<", "\\u003c")
    bootstrap = (
        "(()=>{" + script + "const main=document.getElementById('markdown');"
        f"main.innerHTML=RcpArtifactRenderer.renderMarkdown({markdown},{{sourceLines:true}});"
        f"const cited={json.dumps(cited)};if(cited===null)return;"
        "const blocks=[...main.querySelectorAll('[data-line-start]')]"
        ".filter((block)=>Number(block.dataset.lineStart)<=cited);"
        "const block=blocks.filter((block)=>Number(block.dataset.lineEnd)>=cited).at(-1)"
        "??[...main.children].filter((block)=>blocks.includes(block)).at(-1);"
        "if(!block)return;block.classList.add('selected');"
        "block.scrollIntoView({block:'start'});})();"
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
{style}
:root {{ color-scheme: light dark; }}
body {{ margin: 0; font: 15px/1.6 system-ui, sans-serif; overflow-wrap: anywhere; }}
header {{ position: sticky; top: 0; z-index: 1; padding: 10px 16px; background: Canvas; border-bottom: 1px solid GrayText; font: 13px/1.55 ui-monospace, SFMono-Regular, Menlo, monospace; }}
.window {{ display: block; color: GrayText; }}
main {{ max-width: 860px; padding: 8px 16px 24px; }}
main [data-line-start] {{ scroll-margin-top: 64px; }}
pre {{ padding: 12px; overflow: auto; border: 1px solid GrayText; border-radius: 6px; }}
code {{ font: 13px/1.55 ui-monospace, SFMono-Regular, Menlo, monospace; }}
table {{ border-collapse: collapse; display: block; overflow-x: auto; }}
th, td {{ border: 1px solid GrayText; padding: 4px 8px; text-align: left; vertical-align: top; }}
.katex-display {{ max-width: 100%; overflow: auto; }}
.selected {{ background: color-mix(in srgb, Mark 35%, transparent); box-shadow: -8px 0 0 color-mix(in srgb, Mark 35%, transparent); }}
</style>
</head>
<body>
<header>{title}{window_note}</header>
<main id="markdown"></main>
<script>{bootstrap}</script>
</body>
</html>
""".encode()


@dataclass(frozen=True)
class _SourceWindow:
    data: bytes
    start_line: int
    complete: bool
    total_bytes: int


def _trim_partial_utf8_tail(data: bytes) -> bytes:
    """Drop only a trailing character a byte bound cut in half, never real bad bytes."""

    try:
        data.decode("utf-8")
    except UnicodeDecodeError as error:
        # Only a character the bound cut short. An invalid byte still fails, so an
        # oversized nontext file cannot reach the reader as text.
        if error.reason == "unexpected end of data" and error.end == len(data):
            return data[: error.start]
    return data


def _relative_parts(relative_path: str) -> tuple[str, ...]:
    if not relative_path or PurePosixPath(relative_path).is_absolute():
        raise ValueError("Repository file path must be relative")
    parts = tuple(relative_path.split("/"))
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Repository file path contains an unsafe segment")
    return parts


def _absolute_posix_path(
    value: str,
    *,
    label: str,
    allow_trailing_slash: bool = False,
) -> PurePosixPath:
    if not value or not value.startswith("/"):
        raise ValueError(f"{label} must be an absolute POSIX path")
    segments = value.split("/")[1:]
    if allow_trailing_slash and segments and segments[-1] == "":
        segments.pop()
    if any(segment in {"", ".", ".."} for segment in segments):
        raise ValueError(f"{label} contains an unsafe segment")
    return PurePosixPath(value)


def _read_local_file(
    root: str,
    parts: tuple[str, ...],
    *,
    line: int | None,
    max_bytes: int,
) -> _SourceWindow:
    if not root.startswith("/"):
        raise ValueError("Local repository root must be absolute")
    try:
        data, start_line, complete, total_bytes = read_window(
            root,
            parts,
            line=line,
            max_bytes=max_bytes,
            window=REPOSITORY_PREVIEW_WINDOW_LINES,
        )
    except FileNotFoundError as exc:
        raise FileNotFoundError("Repository file not found") from exc
    except WindowUnreadable as exc:
        raise ValueError("Repository path is not a bounded regular file") from exc
    except NotADirectoryError as exc:
        raise ValueError("Repository path is not a regular file") from exc
    except OSError as exc:
        raise ValueError("Repository file cannot be previewed safely") from exc
    return _SourceWindow(
        data=data,
        start_line=start_line,
        complete=complete,
        total_bytes=total_bytes,
    )


def _read_remote_file(
    host: str,
    root: str,
    relative_path: str,
    *,
    line: int | None,
    max_bytes: int,
) -> _SourceWindow:
    if not re.fullmatch(r"[A-Za-z0-9_.@:-]+", host):
        raise ValueError("SSH host contains unsupported characters")
    if not PurePosixPath(root).is_absolute():
        raise ValueError("Remote repository root must be absolute")
    command = shlex.join(
        [
            "python3",
            "-c",
            inspect.getsource(repository_window),
            root,
            relative_path,
            str(max_bytes),
            str(line or 0),
            str(REPOSITORY_PREVIEW_WINDOW_LINES),
        ]
    )
    try:
        result = subprocess.run(
            ssh_arguments(host, command),
            capture_output=True,
            timeout=REPOSITORY_PREVIEW_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise StateUnavailable("Repository SSH host is unavailable") from exc
    if result.returncode == repository_window.MISSING_EXIT:
        raise FileNotFoundError("Repository file not found")
    if result.returncode == repository_window.UNREADABLE_EXIT:
        raise ValueError("Remote repository file cannot be previewed safely")
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise StateUnavailable(detail or "Repository SSH host is unavailable")
    header, separator, data = result.stdout.partition(b"\n")
    if not separator:
        raise ValueError("Remote repository file cannot be previewed safely")
    try:
        metadata = json.loads(header)
        window = _SourceWindow(
            data=data,
            start_line=int(metadata["start_line"]),
            complete=bool(metadata["complete"]),
            total_bytes=int(metadata["total_bytes"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Remote repository file cannot be previewed safely") from exc
    if len(window.data) > max_bytes:
        raise ValueError("Repository file exceeds the preview size limit")
    return window


def _image_document(source: RepositorySource) -> bytes:
    title = html.escape(f"{source.repository_alias}: {source.relative_path}", quote=True)
    encoded = base64.b64encode(source.image).decode("ascii")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{ color-scheme: light dark; }}
body {{ margin: 0; font: 13px/1.55 ui-monospace, SFMono-Regular, Menlo, monospace; }}
header {{ position: sticky; top: 0; padding: 10px 16px; background: Canvas; border-bottom: 1px solid GrayText; }}
main {{ padding: 16px; }}
img {{ display: block; max-width: 100%; height: auto; margin: 0 auto; background: white; }}
</style>
</head>
<body>
<header>{title}</header>
<main><img src="data:{source.image_type};base64,{encoded}" alt="{title}"></main>
</body>
</html>
""".encode()
