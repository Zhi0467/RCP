"""Text responses travel gzipped; everything a client reads by bytes or range does not."""

from __future__ import annotations

import gzip
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.testclient import TestClient

from rcp.api.compression import ResponseCompression
from rcp.limits import RESPONSE_COMPRESSION_MIN_BYTES, RESPONSE_COMPRESSION_THREAD_BYTES

LARGE = {"rows": ["the run held"] * RESPONSE_COMPRESSION_THREAD_BYTES}


@pytest.fixture
def client(tmp_path):
    script = tmp_path / "page.js"
    script.write_text("export const value = 1;\n" * 20_000, encoding="utf-8")
    app = FastAPI()
    app.add_middleware(ResponseCompression)

    @app.api_route("/large", methods=["GET", "HEAD"])
    def large() -> Response:
        return JSONResponse(LARGE, headers={"ETag": '"tag"'})

    @app.get("/small")
    def small() -> Response:
        return JSONResponse({"ok": True})

    @app.get("/script")
    def static_script() -> Response:
        return FileResponse(script, media_type="text/javascript")

    @app.get("/archive")
    def archive() -> Response:
        return StreamingResponse(iter([b"a" * 4096]), media_type="application/octet-stream")

    @app.get("/events")
    def events() -> Response:
        return StreamingResponse(iter([b"data: x\n\n" * 1000]), media_type="text/event-stream")

    @app.get("/download")
    def download() -> Response:
        return Response(
            b"<p>x</p>" * 1000,
            media_type="text/html",
            headers={"Content-Disposition": "attachment"},
        )

    with TestClient(app) as test_client:
        yield test_client


def _raw(client: TestClient, path: str, **headers: str) -> tuple[httpx.Response, bytes]:
    with client.stream("GET", path, headers={"Accept-Encoding": "gzip", **headers}) as response:
        return response, b"".join(response.iter_raw())


def test_a_large_read_travels_compressed_with_its_exact_length_and_tag(client):
    response, raw = _raw(client, "/large")
    assert response.headers["content-encoding"] == "gzip"
    assert response.headers["vary"] == "Accept-Encoding"
    assert response.headers["etag"] == '"tag"'
    assert int(response.headers["content-length"]) == len(raw)
    assert json.loads(gzip.decompress(raw)) == LARGE
    assert len(raw) * 10 < len(json.dumps(LARGE))


def test_a_file_sent_in_parts_is_compressed_whole(client):
    response, raw = _raw(client, "/script")
    assert response.headers["content-encoding"] == "gzip"
    assert "content-length" not in response.headers
    assert gzip.decompress(raw) == b"export const value = 1;\n" * 20_000


@pytest.mark.parametrize("path", ["/small", "/archive", "/events", "/download"])
def test_small_and_non_text_responses_pass_through(client, path):
    response, _raw_body = _raw(client, path)
    assert response.status_code == 200
    assert "content-encoding" not in response.headers


def test_a_range_answer_keeps_its_bytes(client):
    response, raw = _raw(client, "/script", Range="bytes=0-9")
    assert response.status_code == 206
    assert "content-encoding" not in response.headers
    assert raw == b"export con"


@pytest.mark.parametrize("accepts", ["identity", "br", "gzip;q=0", "gzip;q=junk"])
def test_a_client_that_does_not_take_gzip_reads_plain_bytes(client, accepts):
    response, raw = _raw(client, "/large", **{"Accept-Encoding": accepts})
    assert "content-encoding" not in response.headers
    assert json.loads(raw) == LARGE


def test_a_head_answer_keeps_the_plain_length(client):
    response = client.head("/large", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in response.headers


def test_the_app_serves_its_api_compressed(manifest, tmp_path):
    from .helpers import create_named_app

    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data", acceptance_agent=True)
    with TestClient(app) as test_client:
        code = app.state.services.store.create_owner_sign_in_code()
        assert test_client.post("/api/owner/redeem", json={"code": code}).status_code == 200
        path = f"/api/projects/{app.state.default_project_id}"
        response, raw = _raw(test_client, path)
        assert response.status_code == 200
        assert response.headers["content-encoding"] == "gzip"
        body = gzip.decompress(raw)
        assert len(body) >= RESPONSE_COMPRESSION_MIN_BYTES
        assert json.loads(body)["id"] == app.state.default_project_id
