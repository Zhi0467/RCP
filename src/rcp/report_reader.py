"""The reader layout RCP gives any HTML report written as ``body > article.report``.

The report stays the agent's stored HTML; the layout is added when it is served,
so every report shows the current layout and one without the skeleton is unchanged.
"""

from __future__ import annotations

import importlib.resources
import re
from html.parser import HTMLParser

from rcp.artifacts import FrameAddon

REPORT_MARKER = "article.report"

_VOID = frozenset(
    [
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "track",
        "wbr",
    ]
)
_DOCUMENT = frozenset({"html", "head", "body"})

_HEAD = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
_STYLE = re.compile(r"(<style\b[^>]*>)(.*?)(</style\s*>)", re.IGNORECASE | re.DOTALL)
_PROLOGUE = re.compile(r"\s*(?:<!doctype[^>]*>\s*)?(?:<html\b[^>]*>)?", re.IGNORECASE)


def _reader_files() -> tuple[str, str]:
    resources = importlib.resources.files("rcp")
    return (
        resources.joinpath("report_reader.css").read_text("utf-8"),
        resources.joinpath("report_reader.js").read_text("utf-8"),
    )


class _ReportMarker(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.open: list[str] = []
        self.found = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _DOCUMENT or self.found:
            return
        if tag == "article" and self.open[-1:] == ["p"]:
            self.open.pop()
        classes = " ".join(value or "" for name, value in attrs if name == "class").split()
        if tag == "article" and not self.open and "report" in classes:
            self.found = True
        if tag not in _VOID:
            self.open.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in self.open:
            del self.open[len(self.open) - 1 - self.open[::-1].index(tag) :]


def is_report(data: bytes) -> bool:
    """Whether the document's body directly holds ``article.report``."""

    text = data.decode("utf-8", errors="replace")
    if "report" not in text:
        return False
    marker = _ReportMarker()
    marker.feed(text)
    return marker.found


def report_view(data: bytes) -> tuple[bytes, FrameAddon | None]:
    """The bytes and reader addon an HTML document renders with; only a report changes."""

    if not is_report(data):
        return data, None
    style, script = _reader_files()
    reader = FrameAddon(frame_style=style, frame_script=script, wrapper_script="")
    return layered_report(data.decode("utf-8")).encode("utf-8"), reader


def html_download(data: bytes) -> bytes:
    """A downloaded HTML document, with the reader inlined only for a report."""

    if is_report(data):
        return downloadable_report(data.decode("utf-8")).encode("utf-8")
    return data


def layered_report(document: str) -> str:
    """Put the report's own style blocks in the ``report`` cascade layer.

    The reader stylesheet orders that layer below its own, so a reset, a page width
    or a locked viewport the agent wrote cannot undo the reading layout.
    """

    return _STYLE.sub(lambda match: f"{match[1]}@layer report{{{match[2]}}}{match[3]}", document)


def downloadable_report(document: str) -> str:
    """The stored report with the reader layout inlined, so a saved copy reads the same.

    The charset leads the inlined reader so a copy opened from disk still decodes as
    UTF-8; a declaration the report wrote later in its head would come too late.
    """

    style, script = _reader_files()
    reader = f'<meta charset="utf-8"><style>{style}</style><script>{script}</script>'
    document = layered_report(document)
    head = _HEAD.search(document)
    prologue = _PROLOGUE.match(document)
    at = head.end() if head else prologue.end() if prologue else 0
    return document[:at] + reader + document[at:]
