import re
from pathlib import Path

from fastapi.testclient import TestClient

import app.api as api

STATIC = Path(api.__file__).parent / "static"


def page_client(monkeypatch):
    monkeypatch.setenv("PLAN_MODELS_FILE", "does/not/exist.yaml")
    return TestClient(api.create_app())


def test_home_serves_the_page_without_config(monkeypatch):
    resp = page_client(monkeypatch).get("/")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "<title>Compliance Planner</title>" in resp.text


def test_page_has_form_and_result_areas(monkeypatch):
    html = page_client(monkeypatch).get("/").text
    for name in ("plan-form", "scenario", "max-cost", "submit", "examples", "error", "plan-list",
                 "not-allowed-list", "questions-list", "usage", "models-body", "models-count", "copy",
                 "loading", "empty", "status"):
        assert f'id="{name}"' in html


def test_static_files_are_served(monkeypatch):
    client = page_client(monkeypatch)
    css = client.get("/static/style.css")
    js = client.get("/static/app.js")
    assert css.status_code == 200 and "text/css" in css.headers["content-type"]
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    assert "/v1/plan" in js.text


def test_favicon_is_linked_and_served(monkeypatch):
    client = page_client(monkeypatch)
    assert 'rel="icon"' in client.get("/").text
    icon = client.get("/static/favicon.svg")
    assert icon.status_code == 200
    assert "svg" in icon.headers["content-type"]


def test_model_calls_are_collapsible():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    start = html.index("<details")
    assert start < html.index('id="models-body"') < html.index("</details>")


def test_page_and_style_have_no_comments():
    assert "<!--" not in (STATIC / "index.html").read_text(encoding="utf-8")
    assert "/*" not in (STATIC / "style.css").read_text(encoding="utf-8")


def test_missing_static_file_is_404(monkeypatch):
    assert page_client(monkeypatch).get("/static/nope.js").status_code == 404


def test_every_id_used_in_script_exists_in_page():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    used = set(re.findall(r'byId\("([\w-]+)"\)', script))
    used |= {f"{name}-count" for name in re.findall(r'fillList\("([\w-]+)"', script)}
    assert used
    for name in used:
        assert f'id="{name}"' in html, name


def test_script_never_renders_html():
    script = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "innerHTML" not in script
    assert "insertAdjacentHTML" not in script
    assert "document.write" not in script


def test_page_needs_no_outside_files():
    for name in ("index.html", "style.css", "app.js"):
        text = (STATIC / name).read_text(encoding="utf-8")
        assert "http://" not in text and "https://" not in text, name


def test_home_is_not_in_the_api_schema(monkeypatch):
    paths = page_client(monkeypatch).get("/openapi.json").json()["paths"]
    assert "/" not in paths
    assert "/v1/plan" in paths
