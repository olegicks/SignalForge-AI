"""Structural checks of the n8n workflow exports, without running n8n.

They catch the mistakes that would only show up at import or run time: dangling connections,
calls to endpoints that don't exist, secrets in the JSON, a wrong schedule or time zone.
"""

import importlib.util
import json
import re
from pathlib import Path

import pytest

from app.main import app

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / "n8n" / "workflows"


def load(name: str) -> dict:
    return json.loads((WORKFLOWS / name).read_text(encoding="utf-8"))


@pytest.fixture(params=["daily-pipeline.json", "error-handler.json"])
def workflow(request: pytest.FixtureRequest) -> dict:
    return load(request.param)


def test_nodes_are_well_formed_and_connections_resolve(workflow: dict) -> None:
    names = [n["name"] for n in workflow["nodes"]]
    assert len(names) == len(set(names)), "node names must be unique"
    for node in workflow["nodes"]:
        assert node["type"].startswith("n8n-nodes-base.")
        assert isinstance(node["typeVersion"], int | float)
        assert len(node["position"]) == 2
    for source, outputs in workflow["connections"].items():
        assert source in names
        for branch in outputs["main"]:
            for target in branch:
                assert target["node"] in names, f"{source} -> missing {target['node']}"


def test_no_secrets_in_the_exports(workflow: dict) -> None:
    text = json.dumps(workflow)
    assert "Bearer " not in text and "sk-" not in text
    for node in workflow["nodes"]:
        if node["type"] == "n8n-nodes-base.httpRequest" and "SIGNALFORGE_API_URL" in json.dumps(
            node
        ):
            # The token lives in an n8n credential, never in the node.
            assert node["parameters"]["authentication"] == "genericCredentialType"
            assert node["credentials"]["httpHeaderAuth"]["name"] == "SignalForge internal API"


def test_internal_endpoints_called_by_n8n_exist() -> None:
    routes = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
    }
    called = set()
    for name in ("daily-pipeline.json", "error-handler.json"):
        for node in load(name)["nodes"]:
            if node["type"] != "n8n-nodes-base.httpRequest":
                continue
            path = node["parameters"]["url"].split("}}", 1)[1]
            # Turn n8n expressions into FastAPI path parameters.
            path = re.sub(r"\{\{[^}]*run_id[^}]*\}\}", "{run_id}", path)
            path = re.sub(r"\{\{[^}]*ticker[^}]*\}\}", "{ticker}", path)
            called.add((node["parameters"]["method"], path))
    assert called, "expected HTTP calls"
    assert called <= routes, f"missing endpoints: {called - routes}"


def test_daily_schedule_rate_limit_and_error_workflow() -> None:
    daily, error = load("daily-pipeline.json"), load("error-handler.json")
    assert daily["settings"]["timezone"] == "Europe/Vienna"
    assert daily["settings"]["errorWorkflow"] == error["id"]
    nodes = {n["name"]: n for n in daily["nodes"]}
    cron = nodes["Weekdays 07:15 (Europe/Vienna)"]["parameters"]["rule"]["interval"][0]
    assert cron["expression"].endswith("* * 1-5")
    assert nodes["Loop over tickers"]["parameters"]["batchSize"] == 1
    assert nodes["Rate limit (2 s)"]["parameters"]["amount"] >= 1
    # The loop: score -> validate -> wait -> back to the loop; "done" goes to evaluation.
    loop = daily["connections"]["Loop over tickers"]["main"]
    assert loop[0][0]["node"] == "Evaluate matured signals"
    assert daily["connections"]["Rate limit (2 s)"]["main"][0][0]["node"] == "Loop over tickers"
    # A failing ticker must not stop the run; a 409 (already ran today) must not be an error.
    assert nodes["Score ticker"]["onError"] == "continueRegularOutput"
    assert nodes["Create run record"]["parameters"]["options"]["response"]["response"]["neverError"]
    error_nodes = {n["type"] for n in error["nodes"]}
    assert {"n8n-nodes-base.errorTrigger", "n8n-nodes-base.telegram"} <= error_nodes
    assert "n8n-nodes-base.emailSend" in error_nodes


def test_exports_match_the_build_script() -> None:
    spec = importlib.util.spec_from_file_location(
        "build_workflows", ROOT / "n8n" / "build_workflows.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for filename, workflow in module.WORKFLOWS.items():
        assert load(filename) == json.loads(json.dumps(workflow)), f"rebuild {filename}"
