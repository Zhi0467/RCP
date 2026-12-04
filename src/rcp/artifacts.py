from __future__ import annotations

import hashlib
import html
import os
import stat
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from rcp.artifact_preview import ARTIFACT_CSP, ArtifactHTMLSanitizer
from rcp.limits import (
    ARTIFACT_DISPLAY_TITLE_MAX_CHARS,
    ARTIFACT_ERROR_INTERVAL_MS,
    ARTIFACT_ERROR_MAX_CHARS,
)
from rcp.regular_file_reader import _open_local_directory
from rcp.regular_file_reader import read_local_regular_file as read_local_regular_file

ArtifactMediaType = Literal[
    "text/html",
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/svg+xml",
    "text/markdown",
    "text/plain",
    "text/csv",
    "application/json",
    "application/pdf",
    "video/mp4",
    "video/quicktime",
    "video/webm",
    "application/octet-stream",
]

ArtifactView = Literal["html", "image", "video", "markdown", "text", "pdf", "file"]

# Supported file types are an artifact contract, not an operational tuning knob.
ARTIFACT_MEDIA_TYPES: dict[str, ArtifactMediaType] = {
    ".html": "text/html",
    ".htm": "text/html",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
}

ARTIFACT_MEDIA_TYPES.update(
    {
        ".md": "text/markdown",
        ".markdown": "text/markdown",
        ".csv": "text/csv",
        ".json": "application/json",
        ".pdf": "application/pdf",
        **dict.fromkeys(
            (
                ".txt",
                ".log",
                ".tsv",
                ".jsonl",
                ".yaml",
                ".yml",
                ".toml",
                ".ipynb",
                ".py",
                ".js",
                ".ts",
                ".jsx",
                ".tsx",
                ".mjs",
                ".cjs",
                ".c",
                ".h",
                ".cpp",
                ".hpp",
                ".cc",
                ".rs",
                ".go",
                ".java",
                ".sh",
                ".bash",
                ".zsh",
                ".r",
                ".jl",
                ".rb",
                ".sql",
                ".css",
                ".scss",
                ".xml",
                ".tex",
                ".lua",
                ".swift",
            ),
            "text/plain",
        ),
    }
)


def artifact_view(media_type: ArtifactMediaType) -> ArtifactView:
    if media_type.startswith("video/"):
        return "video"
    if media_type.startswith("image/"):
        return "image"
    return {
        "text/html": "html",
        "text/markdown": "markdown",
        "text/plain": "text",
        "text/csv": "text",
        "application/json": "text",
        "application/pdf": "pdf",
    }.get(media_type, "file")


class AgentArtifactDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_id: str = Field(pattern=r"^[0-9a-f]{24}$")
    name: str = Field(min_length=1, max_length=255)
    media_type: ArtifactMediaType
    size_bytes: int | None = Field(default=None, ge=1)
    kept_filename: str | None = Field(default=None, min_length=1, max_length=255)
    kept_at: str | None = None

    def is_kept(self) -> bool:
        return self.kept_at is not None or self.kept_filename is not None


def task_artifact_descriptor(
    result: dict[str, object] | None, artifact_id: str
) -> AgentArtifactDescriptor | None:
    """The artifact a task's result lists under `artifact_id`, if any."""
    artifacts = result.get("artifacts") if result else None
    for raw in artifacts if isinstance(artifacts, list) else []:
        try:
            descriptor = AgentArtifactDescriptor.model_validate(raw)
        except (TypeError, ValueError):
            continue
        if descriptor.artifact_id == artifact_id:
            return descriptor
    return None


def kept_binding_is_complete(kept_filename: str | None, kept_at: str | None) -> bool:
    """The one rule every reader applies to a recorded Keep.

    A legacy kept file always carries its kept time. Keep through the artifact
    store records only `kept_at`, because the store owns the bytes.
    """

    return kept_filename is None or kept_at is not None


class _HTMLDocumentTitleParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.excluded_depth = 0
        self.in_title = False
        self.found_title = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"svg", "math", "template"}:
            self.excluded_depth += 1
        elif tag == "title" and not self.excluded_depth and not self.found_title:
            self.in_title = True
            self.found_title = True

    def handle_endtag(self, tag: str) -> None:
        if tag in {"svg", "math", "template"}:
            self.excluded_depth = max(0, self.excluded_depth - 1)
        elif tag == "title":
            self.in_title = False

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.parts.append(data)


def html_document_title(document: str) -> str | None:
    """Read the first HTML title, excluding foreign and inert title elements."""
    parser = _HTMLDocumentTitleParser()
    parser.feed(document)
    parser.close()
    title = " ".join("".join(parser.parts).split())
    if len(title) > ARTIFACT_DISPLAY_TITLE_MAX_CHARS:
        title = title[: ARTIFACT_DISPLAY_TITLE_MAX_CHARS - 1].rstrip() + "…"
    return title or None


def normalized_display_title(title: str | None) -> str | None:
    """One line within the display limit; blank clears the name to its default."""
    title = " ".join((title or "").split())
    if len(title) > ARTIFACT_DISPLAY_TITLE_MAX_CHARS:
        raise ValueError(f"A name has at most {ARTIFACT_DISPLAY_TITLE_MAX_CHARS} characters.")
    return title or None


def artifact_id(scope_id: str, name: str) -> str:
    """Return an opaque, task-scope-bound identifier without exposing a path."""
    return hashlib.sha256(f"{scope_id}\0{name}".encode()).hexdigest()[:24]


def descriptor_for(
    scope_id: str,
    name: str,
    *,
    media_type: ArtifactMediaType,
    size_bytes: int | None = None,
    kept_filename: str | None = None,
    kept_at: str | None = None,
) -> AgentArtifactDescriptor:
    return AgentArtifactDescriptor(
        artifact_id=artifact_id(scope_id, name),
        name=name,
        media_type=media_type,
        size_bytes=size_bytes,
        kept_filename=kept_filename,
        kept_at=kept_at,
    )


def classify_artifact_bytes(name: str, data: bytes) -> ArtifactMediaType:
    """Recognize bounded bytes; unrecognized files remain downloadable."""
    media_type = ARTIFACT_MEDIA_TYPES.get(Path(name).suffix.casefold(), "application/octet-stream")
    if media_type in {"text/html", "text/markdown", "text/plain", "text/csv", "application/json"}:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return "application/octet-stream"
        return media_type if "\x00" not in text else "application/octet-stream"
    if media_type == "image/svg+xml":
        try:
            root = ET.fromstring(data.decode("utf-8"))
        except (UnicodeDecodeError, ET.ParseError):
            return "application/octet-stream"
        return (
            media_type
            if root.tag.rsplit("}", 1)[-1].casefold() == "svg"
            else "application/octet-stream"
        )
    valid = {
        "image/png": data.startswith(b"\x89PNG\r\n\x1a\n"),
        "image/jpeg": data.startswith(b"\xff\xd8\xff"),
        "image/gif": data.startswith((b"GIF87a", b"GIF89a")),
        "image/webp": len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP",
        "application/pdf": data.startswith(b"%PDF-"),
        "video/mp4": data[4:8] == b"ftyp",
        "video/quicktime": data[4:8] == b"ftyp",
        "video/webm": data.startswith(b"\x1aE\xdf\xa3") and b"webm" in data[:64],
    }
    return media_type if valid.get(media_type, False) else "application/octet-stream"


def list_local_regular_files(directory: Path) -> list[tuple[str, int]]:
    """List direct regular children without following any directory symlink."""
    directory_fd = _open_local_directory(directory)
    try:
        values: list[tuple[str, int]] = []
        for name in os.listdir(directory_fd):
            metadata = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            if stat.S_ISREG(metadata.st_mode):
                values.append((name, metadata.st_size))
        return sorted(values)
    finally:
        os.close(directory_fd)


@dataclass(frozen=True)
class FrameAddon:
    frame_script: str
    wrapper_script: str
    # CSS placed before the page's own markup, so the page's rules still win.
    frame_style: str = ""
    wrapper_style: str = ""


# Shared by the private-channel wrapper and both shell presentations.
ARTIFACT_ERROR_VALIDATION_JS = """
const validArtifactError=(value)=>value && typeof value==='object' &&
  Object.keys(value).length===3 && value.kind==='rcp-artifact-error' &&
  typeof value.message==='string' && value.message.length<=MAX_ERROR_CHARS &&
  Number.isSafeInteger(value.count) && value.count>0;
""".replace("MAX_ERROR_CHARS", str(ARTIFACT_ERROR_MAX_CHARS))


def html_preview_document(
    data: bytes, *, frame_addon: FrameAddon | None = None, result_view_gestures: bool = False
) -> tuple[str, str]:
    """Build an RCP-owned wrapper and its CSP for an opaque sandboxed document."""
    source = data.decode("utf-8")
    sanitizer = ArtifactHTMLSanitizer()
    sanitizer.feed(source)
    sanitizer.close()
    bootstrap = (
        "<script>(()=>{\n"
        + """
const channel=new MessageChannel();
const privatePort=channel.port1;
const outwardPort=channel.port2;
const portPost=Function.prototype.call.bind(MessagePort.prototype.postMessage);
const portStart=Function.prototype.call.bind(MessagePort.prototype.start);
const listen=Function.prototype.call.bind(EventTarget.prototype.addEventListener);
const parentPost=window.parent.postMessage.bind(window.parent);
const closest=Function.prototype.call.bind(Element.prototype.closest);
const send=(value)=>portPost(privatePort,value);
const ErrorType=Error, primitiveString=String;
const slice=Function.prototype.call.bind(String.prototype.slice);
const errorMessageGetter=Object.getOwnPropertyDescriptor(ErrorEvent.prototype,'message').get;
const eventMessage=Function.prototype.call.bind(errorMessageGetter);
const eventError=Function.prototype.call.bind(
  Object.getOwnPropertyDescriptor(ErrorEvent.prototype,'error').get);
const reasonGetter=Function.prototype.call.bind(
  Object.getOwnPropertyDescriptor(PromiseRejectionEvent.prototype,'reason').get);
const later=window.setTimeout.bind(window), now=Date.now.bind(Date);
let errorCount=0, errorText='', lastErrorSent=-Infinity, errorTimer=null;
const flushError=()=>{
  errorTimer=null; lastErrorSent=now();
  send({kind:'rcp-artifact-error',message:errorText,count:errorCount});
};
const recordError=(reason)=>{
  let text='Unknown error';
  try {
    if(reason instanceof ErrorType) {
      const message=reason.message;
      if(typeof message==='string') text=message;
    } else if(reason===null || (typeof reason!=='object' && typeof reason!=='function')) {
      text=primitiveString(reason);
    }
  } catch {}
  errorText=slice(text,0,MAX_ERROR_CHARS);
  if(errorCount<9007199254740991) errorCount++;
  if(errorTimer!==null) return;
  const remaining=ERROR_INTERVAL-(now()-lastErrorSent);
  if(remaining<=0) flushError();
  else errorTimer=later(flushError,remaining);
};
listen(window,'error',(event)=>{
  // Resource load events carry no script error message.
  try { recordError(eventError(event) || eventMessage(event)); } catch {}
},true);
listen(window,'unhandledrejection',(event)=>recordError(reasonGetter(event)),true);
listen(window,'click',(event)=>{
  if(!event.isTrusted || !(event.target instanceof Element)) return;
  const jump=closest(event.target,'a[data-rcp-fragment]');
  if(jump){
    event.preventDefault();
    let id=jump.getAttribute('data-rcp-fragment');
    try { id=decodeURIComponent(id); } catch {}
    const target=document.getElementById(id) || document.getElementsByName(id)[0];
    if(target) target.scrollIntoView();
    return;
  }
  const anchor=closest(event.target,'a[data-rcp-href]');
  if(!anchor) return;
  event.preventDefault(); event.stopImmediatePropagation();
  send({kind:'rcp-reference',url:anchor.getAttribute('data-rcp-href')});
},true);
""".replace("MAX_ERROR_CHARS", str(ARTIFACT_ERROR_MAX_CHARS)).replace(
            "ERROR_INTERVAL", str(ARTIFACT_ERROR_INTERVAL_MS)
        )
        + (frame_addon.frame_script if frame_addon else "")
        + """
portStart(privatePort);
parentPost({kind:'rcp-artifact-channel',version:1},'*',[outwardPort]);
document.currentScript?.remove();
})();</script>"""
    )
    frame_style = frame_addon.frame_style if frame_addon else ""
    artifact = (
        (sanitizer.doctype or "")
        + f'<meta http-equiv="Content-Security-Policy" content="{html.escape(ARTIFACT_CSP)}">'
        + bootstrap
        + (f"<style>{frame_style}</style>" if frame_style else "")
        + "".join(sanitizer.parts)
    )
    wrapper_script = (
        """<script>(()=>{
const artifact=()=>document.getElementById('artifact');
const listen=Function.prototype.call.bind(EventTarget.prototype.addEventListener);
const portPost=Function.prototype.call.bind(MessagePort.prototype.postMessage);
const portStart=Function.prototype.call.bind(MessagePort.prototype.start);
const parentPost=window.parent.postMessage.bind(window.parent);
const openWindow=window.open.bind(window);
const URLConstructor=URL;
let artifactPort=null;
const channelListeners=[];
const channelReady=[];
"""
        + ARTIFACT_ERROR_VALIDATION_JS
        + """
const errorChannel=new URLConstructor(window.location.href).searchParams.get('error_channel');
if(window.parent!==window && errorChannel)
  parentPost({kind:'rcp-artifact-error-clear',channel:errorChannel},'*');
channelListeners.push((value)=>{
  if(!validArtifactError(value) || window.parent===window || !errorChannel) return;
  parentPost({...value,channel:errorChannel},'*');
});
"""
        + (frame_addon.wrapper_script if frame_addon else "")
        + """
listen(window,'message',(event)=>{
  const value=event.data;
  const frame=artifact();
  if(artifactPort || !frame || event.source!==frame.contentWindow || !value ||
     value.kind!=='rcp-artifact-channel' || value.version!==1 ||
     Object.keys(value).length!==2 || event.ports.length!==1) return;
  artifactPort=event.ports[0];
  listen(artifactPort,'message',(portEvent)=>{
    const value=portEvent.data;
    if(!value || typeof value!=='object') return;
    for(const listener of channelListeners) listener(value);
    if(value.kind!=='rcp-reference' || typeof value.url!=='string') return;
    try {
      const target=new URLConstructor(value.url);
      if(target.protocol==='http:' || target.protocol==='https:')
        openWindow(target.href,'_blank','noopener,noreferrer');
    } catch {}
  });
  portStart(artifactPort);
  for(const ready of channelReady) ready();
},true);
})();</script>"""
    )
    result_view_script = ""
    if result_view_gestures:
        result_view_script = """<script>(()=>{
const legacyArtifact=document.getElementById('artifact');
const expectedKeys=['description','gesture','type','version'];
const utf8=new TextEncoder();
window.addEventListener('message',(event)=>{
  const value=event.data;
  if(event.source!==legacyArtifact.contentWindow || !value || typeof value!=='object') return;
  const keys=Object.keys(value).sort();
  if(keys.length!==expectedKeys.length ||
     keys.some((key,index)=>key!==expectedKeys[index])) return;
  if(value.type!=='rcp-result-view-gesture' || value.version!==1 ||
     (value.gesture!=='box' && value.gesture!=='underscore') ||
     typeof value.description!=='string' || !value.description.trim() ||
     utf8.encode(value.description).byteLength>2048) return;
  if(window.parent===window) return;
  window.parent.postMessage({
    type:'rcp-result-view-gesture',
    version:1,
    gesture:value.gesture,
    description:value.description
  },'*');
});
})();</script>"""
    document = (
        '<!doctype html><meta charset="utf-8">'
        "<title>Artifact preview</title>"
        "<style>html,body,iframe{border:0;margin:0;width:100%;height:100%;display:block}"
        + (frame_addon.wrapper_style if frame_addon else "")
        + "</style>"
        + wrapper_script
        + f'<iframe id="artifact" sandbox="allow-scripts" srcdoc="{html.escape(artifact, quote=True)}">'
        "</iframe>" + result_view_script
    )
    # The srcdoc artifact inherits this policy too, so it must admit the inline images
    # and fonts the artifact's own policy allows.
    wrapper_csp = (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "img-src data: blob:; font-src data:; frame-src 'self'; base-uri 'none'; form-action 'none'; "
        "object-src 'none'"
    )
    return document, wrapper_csp
