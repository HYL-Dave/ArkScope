from fastapi import APIRouter, FastAPI, routing
from fastapi.testclient import TestClient


def test_effective_route_inventory_preserves_nested_prefix_methods_and_handler():
    from tests.api_helpers import iter_app_routes

    def handler():
        return {"status": "ready"}

    child = APIRouter()
    child.add_api_route("/status", handler, methods=["GET", "POST"])
    parent = APIRouter()
    parent.include_router(child, prefix="/collector")
    app = FastAPI()
    app.include_router(parent, prefix="/api")

    routes = [route for route in iter_app_routes(app) if route.path == "/api/collector/status"]
    assert len(routes) == 1
    assert routes[0].methods == {"GET", "POST"}
    assert routes[0].endpoint is handler
    with TestClient(app) as client:
        for method in ("get", "post"):
            response = getattr(client, method)("/api/collector/status")
            assert response.status_code == 200
            assert response.json() == {"status": "ready"}


def test_flat_route_inventory_preserves_routes_without_context_api(monkeypatch):
    from tests.api_helpers import iter_app_routes

    def handler():
        return {"status": "ready"}

    app = FastAPI()
    app.add_api_route("/status", handler, methods=["GET"])
    monkeypatch.delattr(routing, "iter_route_contexts", raising=False)

    routes = list(iter_app_routes(app))
    assert routes == app.routes
    matched = [route for route in routes if route.path == "/status"]
    assert len(matched) == 1
    assert matched[0].methods == {"GET"}
    assert matched[0].endpoint is handler
