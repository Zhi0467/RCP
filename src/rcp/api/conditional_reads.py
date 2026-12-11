"""Strong ETags for display reads the web client refetches on every version move.

The client keeps the last body per path and sends its tag; an unchanged read
answers 304 with no body, so a reload burst costs headers instead of payloads.
The body is still built, so this saves transfer and parsing, not server work.
"""

from __future__ import annotations

import hashlib

from fastapi import Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

_HEADERS = {"Cache-Control": "no-store"}


def _matches(request: Request, tag: str) -> bool:
    header = request.headers.get("if-none-match")
    return header is not None and tag in {item.strip() for item in header.split(",")}


def conditional_json(request: Request, content: object) -> Response:
    """The JSON body with its strong ETag, or 304 when a GET already holds that body."""
    response = JSONResponse(jsonable_encoder(content), headers=_HEADERS)
    tag = f'"{hashlib.sha256(bytes(response.body)).hexdigest()}"'
    if request.method == "GET" and _matches(request, tag):
        return Response(status_code=304, headers={**_HEADERS, "ETag": tag})
    response.headers["ETag"] = tag
    return response
