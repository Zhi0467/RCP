"""Artifact instructions rendered from the same types and limits as enforcement."""

from __future__ import annotations

import json
from typing import Literal, get_args, get_origin

from pydantic import BaseModel

from rcp.artifact_preview import PREVIEW_COMMAND
from rcp.artifacts import artifact_view
from rcp.limits import (
    ARTIFACT_INLINE_HEIGHT_PX,
    ARTIFACT_PREVIEW_IDLE_SECONDS,
    CHAT_ARTIFACT_MAX_COUNT,
    CHAT_ARTIFACT_MAX_FILE_BYTES,
    CHAT_ARTIFACT_MAX_TOTAL_BYTES,
    LIVE_ARTIFACT_GRAPH_MAX_BYTES,
    LIVE_ARTIFACT_LOG_TAIL_LINES,
    LIVE_ARTIFACT_MAX_BYTES,
    LIVE_ARTIFACT_MAX_FILES,
    LIVE_ARTIFACT_MAX_NEEDS,
    LIVE_ARTIFACT_MAX_ROWS,
    LIVE_ARTIFACT_MAX_SCANNED_ENTRIES,
    LIVE_ARTIFACT_MAX_TOTAL_BYTES,
    LIVE_ARTIFACT_MESSAGE_MAX_BYTES,
    LIVE_ARTIFACT_REFRESH_SECONDS,
    LIVE_ARTIFACT_SSH_REFRESH_SECONDS,
)
from rcp.live_artifacts import (
    GRAPH_TITLE_MAX_CHARS,
    NEED_SNAPSHOT_MODELS,
    EpisodeNeed,
    FileSnapshot,
    FilesSnapshot,
    JobSnapshot,
    LiveDataMessage,
    LiveEvidence,
    LiveSnapshot,
    LiveTag,
)
from rcp.report_reader import REPORT_MARKER
from rcp.storage.artifact_models import Artifact

SESSION_ARTIFACT_INDEX = "ARTIFACTS.md"


def _allowed(annotation: object) -> str:
    return " or ".join(json.dumps(value) for value in get_args(annotation))


def _fields(model: type[BaseModel], *, indent: str, skip: tuple[str, ...] = ()) -> list[str]:
    lines = []
    for name, field in model.model_fields.items():
        if name in skip:
            continue
        allowed = (
            f" One of {_allowed(field.annotation)}."
            if get_origin(field.annotation) is Literal
            else ""
        )
        lines.append(f"{indent}- `{name}`: {field.description}{allowed}")
    return lines


def _need_shape(need: type[BaseModel]) -> str:
    shape = {
        name: (field.default if name == "kind" else f"<{name}>")
        for name, field in need.model_fields.items()
    }
    return json.dumps(shape)


def live_contract(*, allow_episode: bool = False) -> str:
    example = LiveDataMessage(
        snapshots=[JobSnapshot(key="training", state="running")],
        refresh_seconds=LIVE_ARTIFACT_REFRESH_SECONDS,
    ).model_dump_json()
    lines = [
        "Live HTML pages (optional):",
        "- Use one only for data still changing after your turn, such as a training job, a sweep, or a node gathering Evidence. A finished result is an ordinary page.",
        '- Declare the sources once: <script type="application/json" id="rcp-live">'
        + json.dumps({"version": 1, "needs": [{"kind": "job", "key": "training"}]})
        + "</script>. RCP binds them once per artifact version.",
        *_fields(LiveTag, indent="  "),
        "- RCP's viewer posts the data into the page. Listen for window `message` events whose `event.data.kind` is `rcp-live-data`; never fetch RCP endpoints. Example message: "
        + example,
        *_fields(LiveDataMessage, indent="  "),
        "- Source kinds. Each snapshot also carries `error`: "
        + (LiveSnapshot.model_fields["error"].description or ""),
    ]
    for need, snapshot in NEED_SNAPSHOT_MODELS:
        if need is EpisodeNeed and not allow_episode:
            continue
        lines.append(f"  - {_need_shape(need)}: {need.model_fields['kind'].description}")
        lines.extend(_fields(need, indent="    ", skip=("kind",)))
        lines.append("    Snapshot fields:")
        lines.extend(_fields(snapshot, indent="    ", skip=("kind", "error")))
        if snapshot is FilesSnapshot:
            lines.append("    Each matched file has:")
            lines.extend(_fields(FileSnapshot, indent="      ", skip=("kind",)))
    lines.extend(
        [
            f"- One graph need watches the complete bound graph, never finalizes, and cannot mix with job or episode. It may mix with node/file/files. Titles cap at {GRAPH_TITLE_MAX_CHARS} characters; ids are never cut. Graph snapshots cap at {LIVE_ARTIFACT_GRAPH_MAX_BYTES} serialized UTF-8 bytes and whole messages at {LIVE_ARTIFACT_MESSAGE_MAX_BYTES}; over-cap reads return error codes without partial graph data and keep polling. Retain the last complete display on error. The viewer handles head caching and expands unchanged responses.",
            '- To open native node details from a pinned page in Artifacts, post parent.postMessage({type: "rcp-open-node", version: 1, id: node.id}, "*"). Only ids in the delivered graph are forwarded. No acknowledgement returns; other viewers ignore this action.',
            "  Each Evidence entry has:",
            *_fields(LiveEvidence, indent="  "),
            f"- Limits: at most {LIVE_ARTIFACT_MAX_NEEDS} sources; file reads cap at {LIVE_ARTIFACT_MAX_ROWS} rows and {LIVE_ARTIFACT_MAX_BYTES} bytes; folder sources cap at {LIVE_ARTIFACT_MAX_FILES} files and {LIVE_ARTIFACT_MAX_TOTAL_BYTES} total bytes and list at most {LIVE_ARTIFACT_MAX_SCANNED_ENTRIES} directory entries, so keep the folder narrow; job logs keep the last {LIVE_ARTIFACT_LOG_TAIL_LINES} lines.",
            f"- The open viewer refreshes every {LIVE_ARTIFACT_REFRESH_SECONDS} seconds, or {LIVE_ARTIFACT_SSH_REFRESH_SECONDS} seconds for SSH files. When every watched job or episode ends, RCP saves a complete final snapshot. A page watching only nodes, files, and folders never becomes final.",
            "- An invalid declaration leaves the page static with a notice. Show incomplete data and source errors as unavailable, never as zero. A report is never live.",
            "- Sources are limited to registered project repository paths (the repositories listed in this prompt), this artifact's own ready conversation/episode worktree, and this artifact's graph target. RCP run stages (conversation workspace, turn folders, artifact folders) are not readable; a path alone grants no access. Scripts can still send received data out by navigating their own frame, so do not assume zero network access.",
            "- The live-pages skill has worked examples.",
        ]
    )
    return "\n".join(lines)


# A saved artifact's link and embed target; the Bulletin's `<artifact:ID>` token is
# the same URL. web/src/core/repositoryFileLinks.ts mirrors it.
ARTIFACT_REFERENCE_SCHEME = "artifact:"

# What each reply surface's references resolve against: a project thread's client
# reads its own project, and the Space resolver route reads the member's projects.
ReferenceScope = Literal["project", "space"]
REFERENCE_SCOPES: dict[ReferenceScope, str] = {
    "project": "this project's repositories listed in this prompt and its saved artifacts",
    "space": "the repositories and saved artifacts of the member's projects",
}


def reference_contract(scope: ReferenceScope) -> str:
    """How a reply links or shows an original in place, without copying it."""

    example = f"{ARTIFACT_REFERENCE_SCHEME}ID"
    return (
        "- Reference originals where they live; never copy them into the artifact directory, "
        "which is only for new files. Link a repository file by its absolute path, "
        "`[train.py](/abs/repo/train.py:42)`, or show it in the reply with image syntax, "
        "`![train.py](/abs/repo/train.py)`. Link or show a saved artifact by its id: "
        f"`[Loss curve]({example})` or `![Loss curve]({example})`. These resolve against "
        f"{REFERENCE_SCOPES[scope]}; a reference outside that shows as a plain link."
    )


def workspace_scratch_path(workspace_path: str) -> str:
    """Where a turn keeps logs, test output, and scratch: its workspace, outside every turn folder."""

    return f"{workspace_path}/scratch"


def artifact_contract(
    artifact_path: str,
    *,
    workspace_path: str,
    allow_episode: bool = False,
    references: ReferenceScope = "project",
) -> str:
    media_types = get_args(Artifact.model_fields["media_type"].annotation)
    viewable = ", ".join(
        media_type for media_type in media_types if artifact_view(media_type) not in {"file", "pdf"}
    )
    return f"""Reply and artifact contract:
- The final assistant message is the complete independent Markdown reply the human reads.
- Cite a file with an ordinary Markdown link to its absolute path on its host; add a `:line` suffix only for a repository file. Only an authorized repository file, a saved artifact, or an artifact in a turn folder of this session's workspace resolves in RCP.
{reference_contract(references)}
- Artifacts are optional; an empty directory is normal. RCP discovers direct regular files in `{artifact_path}`, at most {CHAT_ARTIFACT_MAX_COUNT} files, {CHAT_ARTIFACT_MAX_FILE_BYTES} bytes per file and {CHAT_ARTIFACT_MAX_TOTAL_BYTES} bytes total. Do not use nested directories or symlinks.
- Every file left in the artifact directory is shown to the member as a deliverable. Write logs, test output, JSON dumps, and other scratch to `{workspace_scratch_path(workspace_path)}` instead.
- Viewable media types: {viewable}. PDFs open separately; other types are download-only. Artifact cards offer Download and Keep.
- Artifacts from earlier turns of this session stay in their own turn folders under the workspace's `turns` directory; `{workspace_path}/{SESSION_ARTIFACT_INDEX}` lists each with its tracked path. Read it before writing a deliverable that may revise one. Update an ongoing record note or a requested revision at its original path; changing that tracked file in place makes its next version. Repeating its basename in this turn's directory creates a separate artifact, not a new version. Create a new file only for a distinct deliverable or when the human asks for a separate copy.
- To rename an HTML artifact, change the `<title>` in its tracked file in place; its next version shows the new name. Never copy or move the file to rename it. A name a member gave it stays.
- HTML must be self-contained. Ordinary HTTP(S) reference links are allowed; external scripts, images, fonts, fetches, and other resource loads are blocked in the preview.
- An HTML report, summary, or write-up must use the `episode-report` skill's page skeleton, a body that directly holds `{REPORT_MARKER}`; RCP adds the reader layout only to that skeleton.

{inline_contract(artifact_path, references)}

{live_contract(allow_episode=allow_episode)}"""


def inline_contract(artifact_path: str, references: ReferenceScope = "project") -> str:
    """How a reply shows an artifact in place, from the tokens and limits RCP applies.

    A Space reply's artifacts have no Keep, so its readers only expand and comment.
    """

    reader_actions = "expand it, keep it," if references == "project" else "expand it,"

    return "\n".join(
        [
            "Artifacts inside the reply:",
            f"- When a viewable artifact is the content you are delivering or materially revising, embed it where it belongs in the reply with Markdown image syntax and its absolute path: `![Short title]({artifact_path}/name.html)`. For an in-place revision, use the original tracked path. RCP renders it there, running and interactive: HTML runs its scripts, images and SVG draw, Markdown and text render. The reader can play with it in place, {reader_actions} and comment on it to ask for an edit. Write the file first; an embedded file that does not exist shows nothing. An artifact you do not embed is shown as a card below the reply, and an ordinary link opens it in the viewer instead.",
            "- Use an embedded HTML page whenever interaction helps the reader: a figure to hover or filter, a parameter to drag, a diagram to explore, a simulation or a game. Use SVG or an image for a figure that only needs to be looked at. Keep prose in the reply itself, not in the page.",
            "- Embed only what the reader will use. A reply that prose answers needs no artifact; one page per idea is enough, and a reply rarely needs more than two. Draw from the project's real data when it exists, and label anything simulated or illustrative as such.",
            f"- The page shows in a frame {ARTIFACT_INLINE_HEIGHT_PX}px tall at the reply's width; content taller than the frame scrolls inside it. Fit what the reader needs first into that height, and scale a canvas to the frame's width and height.",
            "- RCP shows the page as written, except that it sets the page's `color-scheme` to the reply's light or dark mode. To follow it, draw colors with `light-dark(<light>, <dark>)` or the system colors `Canvas` and `CanvasText`, and leave the page background transparent. A page that paints its own background and text colors looks the same in both modes.",
            "- Inside a reply, handle keys on your own focusable element rather than `window`, start with sound off, set `touch-action: none` on a surface the pointer drags, and support pointer, touch, and keyboard input.",
            f"- To check a page when this turn has a browser, run `{PREVIEW_COMMAND} <this turn's artifact directory> --port 0`; it refuses any other folder. It prints a loopback URL and serves the page as RCP's viewer does: the same opaque sandbox and the same removal of external `src`, `href`, and other loading attributes. The console names each loading attribute RCP removed; check the page also drew what you expect. The preview exits on its own after {ARTIFACT_PREVIEW_IDLE_SECONDS} seconds without a request. Open the printed URL with `goto`, read the console for errors, and stop the server when you are done if your shell allows it; the browser refuses `file:` URLs. Without a browser grant, do not install or launch one: check the script's logic directly, and say in the reply what you could not render.",
        ]
    )
