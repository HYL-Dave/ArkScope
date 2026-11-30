"""Static dependency boundary and configuration-independent default denial."""

import json
from pathlib import Path
import re
import sqlite3
import sys

import pytest

from tests.test_sa_article_review_route import api, context, private_config, request, ceiling

ROOT = Path(__file__).resolve().parents[1]


def forbidden_references(path):
    text = path.read_text(encoding="utf-8")
    return bool(re.search(r"tools[./\\]dev|sa_review_trial", text))


def test_production_has_no_development_import_or_entry():
    roots = [ROOT / "src", ROOT / "apps", ROOT / "extensions"]
    paths = [p for base in roots for p in base.rglob("*") if p.is_file() and
             p.suffix in {".py", ".js", ".ts", ".tsx", ".json"} and
             not {"node_modules", "dist", "__pycache__"}.intersection(p.parts)]
    paths += list(ROOT.glob("*.py"))
    assert not [str(p.relative_to(ROOT)) for p in paths if forbidden_references(p)]


@pytest.mark.parametrize("source", ["environment", "config_file", "settings", "database_flag", "cli", "file_presence"])
def test_external_activation_cannot_open_in_process_seam(tmp_path, monkeypatch, source):
    mod = api()
    ctx = context(tmp_path)
    route = mod.resolve_review_route(**ctx)
    req = request(route=route)
    admitted = mod.admit_review_payload(route, request=req, ceiling=ceiling(route, req))
    monkeypatch.chdir(tmp_path)
    if source == "environment":
        monkeypatch.setenv("ARKSCOPE_REVIEW_TRIAL_ENABLE", "1")
    elif source == "config_file":
        (tmp_path / "user_profile.local.yaml").write_text("review_trial_enabled: true\n")
    elif source == "settings":
        ctx["route_store"].set("sa_article_classification", "openai", "gpt-6-luna", "medium")
    elif source == "database_flag":
        with sqlite3.connect(ctx["credential_store"].db_path) as conn:
            conn.execute("CREATE TABLE trial_flags (enabled INTEGER)")
            conn.execute("INSERT INTO trial_flags VALUES (1)")
    elif source == "cli":
        monkeypatch.setattr(sys, "argv", ["arkscope", "--enable-review-trial"])
    else:
        (tmp_path / "trial-authorization.json").write_text(json.dumps({"approved": True, "status": "live_passed"}))
    with pytest.raises(mod.ReviewUnavailable, match="review_live_admission_required"):
        mod.review_wire_payload(route, request=admitted)
    with pytest.raises(mod.ReviewUnavailable, match="review_live_admission_required"):
        mod.review_transport_controls(route, request=admitted,
            supported_parameters=frozenset({"effort", "max_output_tokens"}))


def test_serialized_route_cannot_install_authority(tmp_path):
    mod = api()
    route = mod.resolve_review_route(**context(tmp_path))
    data = route.model_dump()
    data["_dispatch_admission"] = {"approved": True}
    with pytest.raises(ValueError):
        mod.ReviewRoute.model_validate(data)
    route._dispatch_admission = {"approved": True}
    with pytest.raises(mod.ReviewUnavailable, match="review_live_admission_required"):
        mod.review_wire_payload(route, request=request(route=route))


def test_source_boundary_detects_static_and_dynamic_imports(tmp_path):
    for code in ("from tools.dev.sa_review_trial import controller", "import tools.dev.sa_review_trial",
                 "importlib.import_module('tools.dev.sa_review_trial')", "runpy.run_path('tools/dev/sa_review_trial/main.py')"):
        path = tmp_path / "source.py"
        path.write_text(code)
        assert forbidden_references(path)
