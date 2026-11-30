from fastapi import FastAPI, routing


def iter_app_routes(app: FastAPI):
    """Enumerate effective routes, including prefixes on lazily included routers."""
    contexts = getattr(routing, "iter_route_contexts", None)
    if contexts is not None:
        return contexts(app.routes)
    return iter(app.routes)
