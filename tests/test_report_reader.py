from __future__ import annotations

import html

import pytest

from rcp.report_reader import downloadable_report, is_report, layered_report
from tests.helpers import create_named_app, signed_in_client
from tests.test_saved_artifacts_api import create_saved_artifact

REPORT = b"<!doctype html><style>p{color:red}</style><body><article class='report'><p>x</p>"


def test_a_downloaded_report_carries_the_reader_inside_its_head() -> None:
    saved = downloadable_report("<html><HEAD lang='en'><title>T</title></HEAD><body></body></html>")
    head, _, rest = saved.partition("<title>")
    assert head.startswith("<html><HEAD lang='en'><meta charset=\"utf-8\"><style>")
    assert "installReportReader" in head
    assert rest == "T</title></HEAD><body></body></html>"


def test_a_report_without_a_head_keeps_its_doctype_first_when_downloaded() -> None:
    saved = downloadable_report("<!doctype html><html lang='en'><meta charset='utf-8'><p>x</p>")
    assert saved.startswith("<!doctype html><html lang='en'><meta charset=\"utf-8\"><style>")
    assert saved.endswith("</script><meta charset='utf-8'><p>x</p>")


def test_a_reports_own_styles_sit_below_the_reader_layer() -> None:
    layered = layered_report("<head><STYLE media='all'>p { color: red }</STYLE></head>")
    assert layered == "<head><STYLE media='all'>@layer report{p { color: red }}</STYLE></head>"


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        (REPORT, True),
        (b"<body><p>intro<article class=report></article>", True),
        (b"<body><div><article class=report></article></div>", False),
        (b"<body><article class=summary>report</article>", False),
    ],
)
def test_only_an_article_report_directly_in_the_body_is_a_report(document, expected) -> None:
    assert is_report(document) is expected


@pytest.mark.parametrize("data", [REPORT, b"<!doctype html><style>p{color:red}</style><p>x</p>"])
def test_a_chat_turn_artifact_gets_the_reader_only_when_it_is_a_report(
    manifest, tmp_path, data: bytes
) -> None:
    app = create_named_app(str(manifest.path), data_dir=tmp_path / "data")
    project_id = app.state.default_project_id
    task, artifact = create_saved_artifact(app, project_id, data=data)
    base = f"/api/projects/{project_id}/tasks/{task.operation_id}/artifacts/{artifact.artifact_id}"
    with signed_in_client(app) as client:
        for presentation in ("panel", "inline"):
            content = client.get(f"{base}/content", params={"presentation": presentation})
            assert content.status_code == 200, content.text
            assert ("installReportReader" in content.text) is (data == REPORT)
            frame = html.unescape(content.text)
            assert ("<style>@layer report{p{color:red}}</style>" in frame) is (data == REPORT)
            assert ("<style>p{color:red}</style>" in frame) is (data != REPORT)
        download = client.get(f"{base}/download")
    assert download.status_code == 200
    assert (b"installReportReader" in download.content) is (data == REPORT)
    if data != REPORT:
        assert download.content == data
