"""Gzip for text responses, so a slow link carries a fraction of each read.

Only whole text bodies are compressed. Range answers, event streams, archives and media
pass through unchanged, and so does a HEAD answer. Large parts are packed off the event loop.
"""

from __future__ import annotations

import asyncio
import zlib

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from rcp.limits import (
    RESPONSE_COMPRESSION_LEVEL,
    RESPONSE_COMPRESSION_MIN_BYTES,
    RESPONSE_COMPRESSION_THREAD_BYTES,
)

_GZIP_WINDOW = 16 + zlib.MAX_WBITS
_COMPRESSED_TYPES = frozenset(
    {
        "application/javascript",
        "application/json",
        "application/xml",
        "image/svg+xml",
        "text/css",
        "text/csv",
        "text/html",
        "text/javascript",
        "text/markdown",
        "text/plain",
        "text/xml",
    }
)


def _accepts_gzip(value: str) -> bool:
    for item in value.split(","):
        coding, _, parameters = item.partition(";")
        if coding.strip().lower() == "gzip":
            quality = parameters.strip().lower().removeprefix("q=")
            try:
                return not quality or float(quality) > 0
            except ValueError:
                return False
    return False


class ResponseCompression:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] == "HEAD"
            or not _accepts_gzip(Headers(scope=scope).get("accept-encoding", ""))
        ):
            await self.app(scope, receive, send)
            return
        await self.app(scope, receive, _GzipSend(send))


class _GzipSend:
    """Holds the response start until the first body part shows whether to compress it."""

    def __init__(self, send: Send) -> None:
        self._send = send
        self._start: Message | None = None
        self._compressor: zlib._Compress | None = None

    async def __call__(self, message: Message) -> None:
        if message["type"] == "http.response.start":
            if _compressible(message):
                self._start = message
            else:
                await self._send(message)
            return
        if message["type"] != "http.response.body":
            await self._release_start()
            await self._send(message)
            return
        body = message.get("body", b"")
        more = message.get("more_body", False)
        if self._start is not None:
            headers = MutableHeaders(raw=self._start["headers"])
            headers.add_vary_header("Accept-Encoding")
            if more or len(body) >= RESPONSE_COMPRESSION_MIN_BYTES:
                self._compressor = zlib.compressobj(
                    RESPONSE_COMPRESSION_LEVEL, zlib.DEFLATED, _GZIP_WINDOW
                )
                headers["Content-Encoding"] = "gzip"
                if "content-length" in headers:
                    del headers["Content-Length"]
        if self._compressor is None:
            await self._release_start()
            await self._send(message)
            return
        if len(body) >= RESPONSE_COMPRESSION_THREAD_BYTES:
            packed = await asyncio.to_thread(self._pack, body, more)
        else:
            packed = self._pack(body, more)
        if self._start is not None and not more:
            MutableHeaders(raw=self._start["headers"])["Content-Length"] = str(len(packed))
        await self._release_start()
        await self._send({**message, "body": packed})

    def _pack(self, body: bytes, more: bool) -> bytes:
        assert self._compressor is not None
        packed = self._compressor.compress(body)
        return packed if more else packed + self._compressor.flush()

    async def _release_start(self) -> None:
        if self._start is not None:
            start, self._start = self._start, None
            await self._send(start)


def _compressible(start: Message) -> bool:
    headers = Headers(raw=start["headers"])
    media_type = headers.get("content-type", "").partition(";")[0].strip().lower()
    return (
        start["status"] == 200
        and media_type in _COMPRESSED_TYPES
        and "content-encoding" not in headers
        and "content-disposition" not in headers
    )
