from __future__ import annotations

import re
from typing import Any

from pydantic import TypeAdapter

from rcp.comments.models import CommentAnchor
from rcp.limits import COMMENT_CONTEXT_RENDER_CHARS, COMMENT_NAME_MAX_CHARS


def render_anchor(anchor: CommentAnchor | dict[str, Any]) -> str:
    selection = TypeAdapter(CommentAnchor).validate_python(anchor)
    lines: list[str] = []
    if selection.where:
        lines.append(f"Location: {selection.where}")
    if selection.drawn_version:
        lines.append(f"Drawn version: {selection.drawn_version}")
    if selection.kind == "whole":
        lines.append("Whole target")
    elif selection.kind == "text":
        lines.append(f"Quote: {selection.text}")
        lines.extend(_surrounding_lines(selection.text, selection.surrounding_text))
    elif selection.kind == "element":
        lines.append(f"Element: {selection.path}")
        if selection.label:
            lines.append(f"Label: {selection.label}")
        if selection.text:
            lines.append(f"Quote: {selection.text}")
    elif selection.kind == "pdf":
        lines.append(f"PDF page: {selection.page}")
        if selection.rect is not None:
            rect = selection.rect
            lines.append(
                f"Box: x={rect.x:g}, y={rect.y:g}, width={rect.width:g}, height={rect.height:g}"
            )
        if selection.text:
            lines.append(f"Quote: {selection.text}")
    else:
        rect = selection.rect
        lines.append(
            f"Box: x={rect.x:g}, y={rect.y:g}, width={rect.width:g}, height={rect.height:g}"
        )
        lines.append(f"Viewport: {selection.viewport.width} x {selection.viewport.height}")
        for element in selection.elements or []:
            lines.append(f"Element: {element.path} {element.label}".rstrip())
            if element.region is not None:
                region = element.region
                lines.append(
                    f"Element region: x={region.x:g}, y={region.y:g}, "
                    f"width={region.width:g}, height={region.height:g}"
                )
            if element.text:
                lines.append(f"Quote: {element.text}")
        if selection.labels:
            lines.append(f"Nearby text: {selection.labels}")
    return "\n".join(lines)


def _surrounding_lines(quote: str, surrounding: str | None) -> list[str]:
    """The text near a quote, without repeating the quote it already holds."""
    if not surrounding:
        return []
    words = quote.split()
    matches = list(re.finditer(r"\s+".join(map(re.escape, words)), surrounding)) if words else []
    if len(matches) == 1:
        before = _flat(surrounding[: matches[0].start()])[-COMMENT_CONTEXT_RENDER_CHARS:].strip()
        after = _flat(surrounding[matches[0].end() :])[:COMMENT_CONTEXT_RENDER_CHARS].strip()
        return [
            *([f"Before: {before}"] if before else []),
            *([f"After: {after}"] if after else []),
        ]
    return [f"Context: {_flat(surrounding)}"]


def _flat(text: str) -> str:
    return " ".join(text.split())


def anchor_quote(anchor: CommentAnchor) -> str:
    """What a comment was drawn on, in one line: its text, element names, or nothing."""
    if anchor.kind == "whole":
        quote = ""
    elif anchor.kind == "text" or anchor.kind == "pdf":
        quote = anchor.text
    elif anchor.kind == "element":
        quote = anchor.label or anchor.text
    elif anchor.elements is None:
        quote = anchor.labels
    else:
        quote = ", ".join(element.label or element.text for element in anchor.elements)
    return _flat(quote)


def render_thread(thread: dict[str, Any], *, until: str | None = None) -> str:
    anchor = TypeAdapter(CommentAnchor).validate_python(thread["anchor"])
    if thread.get("drawn_version"):
        anchor = anchor.model_copy(update={"drawn_version": thread["drawn_version"]})
    return f"{render_anchor(anchor)}\n{render_posts(thread, until=until)}"


def render_posts(thread: dict[str, Any], *, until: str | None = None) -> str:
    """The thread's conversation alone, for a prompt that anchors it elsewhere."""
    lines: list[str] = []
    for post in thread["posts"]:
        if until is not None and post["created_at"] > until:
            continue
        author = post["author"]["display_name"][:COMMENT_NAME_MAX_CHARS]
        lines.append(f"{author}: {post_text(post)}")
    return "\n".join(lines)


def post_text(post: dict[str, Any]) -> str:
    """A post's words, with each member mention as that member's name."""
    mentions = {
        item["id"]: item["display_name"][:COMMENT_NAME_MAX_CHARS]
        for item in post.get("mentions", [])
    }
    return re.sub(
        r"<@member:([^<>\s]+)>",
        lambda match: f"@{mentions[match[1]]}" if match[1] in mentions else match[0],
        post["text"],
    )


def thread_budget_chars(thread: dict[str, Any]) -> int:
    widest = "n" * COMMENT_NAME_MAX_CHARS
    posts = [
        {
            **post,
            "author": {**post["author"], "display_name": widest},
            "mentions": [{**item, "display_name": widest} for item in post.get("mentions", [])],
        }
        for post in thread["posts"]
    ]
    return len(render_thread({**thread, "posts": posts}))
