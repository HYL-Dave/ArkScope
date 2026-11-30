"""App-owned SA composition, never migration, model approval or automatic dispatch."""

import asyncio
from datetime import date, datetime, timezone
import os
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace
from urllib.parse import urlsplit

from src.api.routes.sa_article_review import ReviewApplication, ReviewGrant, authorize_review
from src.sa.article_review_assets import ReviewAssets, resolve_review_root
from src.sa.article_review_budget import ClaudePriceBasis
from src.sa.article_review_store import ReviewStore, _identity


def desktop_grants():
    token = os.environ.get("ARKSCOPE_API_TOKEN")
    origin = os.environ.get("ARKSCOPE_REVIEW_ORIGIN")
    if not token:
        return ()
    # Origins come from the trusted shell, never from an HTTP request. A raw
    # sidecar without a configured shell origin remains read-only.
    valid = origin == "null"
    if origin and not valid:
        parsed = urlsplit(origin)
        valid = (parsed.scheme in {"http", "https"} and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
                 and not parsed.username and not parsed.password and parsed.path == ""
                 and not parsed.query and not parsed.fragment)
    return (ReviewGrant(token=token, actor="desktop", application=valid, can_write=valid,
                        can_spend=valid, origins=(origin,) if valid else ()),)


def product_price_basis(route):
    if route.provenance.adapter != "claude" or route.provenance.model != "claude-fable-5-2":
        return None
    # Reviewed 2026-11-14 catalog snapshot, not a live quotation. Cached input
    # is the minimum category. Subscription USD equivalents are not invoices.
    return ClaudePriceBasis(provider="anthropic", model="claude-fable-5-2",
        source="https://platform.claude.com/docs/en/models/fable-5-2/overview",
        as_of=date(2026, 11, 14), method="reviewed_catalog_minima_20261114",
        input_usd_per_million_tokens_min=0.20, output_usd_per_million_tokens_min=40.0)


def compose_review(grants):
    from src.api.dependencies import _local_state_db_path, get_credential_store, get_oauth_token_store
    from src.model_route_store import ModelRouteStore
    from src.sa_capture_store import resolve_sa_db_path, require_deployed
    from src.sa.article_review_executor import ReviewExecutor
    from src.sa.article_review_image_worker import prepare_article_images_async
    from src.sa.article_review_product_transport import ProductReviewTransport
    from src.sa.article_review_capabilities import CapabilityOwner
    from src.sa.article_review_route import resolve_review_route

    if not grants:
        raise ValueError("review_auth_required")
    path = Path(resolve_sa_db_path())
    if not path.is_absolute():
        raise ValueError("review_db_path_invalid")
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        require_deployed(conn)
        identity = _identity(conn)
    # Default data and evidence follow the selected DB. Copies cannot inherit
    # the daily profile's asset paths by accident.
    base = path.parent / "article-review" / identity.target_instance_id
    assets = ReviewAssets(resolve_review_root(profile_id=identity.profile_id,
        override=os.environ.get("ARKSCOPE_ARTICLE_REVIEW_DIR") or base), identity.profile_id)
    store = ReviewStore(path, assets)
    transport = ProductReviewTransport()
    clock = lambda: datetime.now(timezone.utc)
    lock_dir = os.environ.get("ARKSCOPE_LOCK_DIR")
    if lock_dir and not Path(lock_dir).is_absolute():
        raise ValueError("review_lock_path_invalid")
    executor = ReviewExecutor(store, assets=assets, image_preparer=prepare_article_images_async,
        transport=transport, clock=clock,
        admission_root=Path(lock_dir) / "sa-review-admission-v2" if lock_dir else None)
    owner = None
    def route_loader():
        # No credential resolution or token refresh at composition time.
        return resolve_review_route(route_store=ModelRouteStore(_local_state_db_path()),
            credential_store=get_credential_store(), token_store=get_oauth_token_store(),
            admission_records=owner.records, allow_env=False)
    capability_assets = ReviewAssets(resolve_review_root(profile_id=identity.profile_id,
        override=assets.root.parent / "capabilities" / identity.target_instance_id), identity.profile_id)
    owner = CapabilityOwner(assets=capability_assets, route_loader=route_loader, transport=transport,
        governor_factory=lambda bid, route: executor._governor(bid, route, SimpleNamespace(api_concurrency=1)),
        clock=clock)
    application = ReviewApplication(store=store, binding=identity, executor=executor,
        route_loader=route_loader, clock=clock, grants=grants, price_loader=product_price_basis,
        require_product_route=True)
    return application, owner


def reason_code(exc):
    from src.sa_capture_store import SchemaDeploymentRequired, SchemaInspectionRequired
    if isinstance(exc, (sqlite3.Error, SchemaInspectionRequired, OSError)):
        return "review_store_unavailable"
    if isinstance(exc, SchemaDeploymentRequired):
        return "review_schema_setup_required"
    value = str(exc)
    return value if re.fullmatch(r"(?:review|relationship|sa)_[a-z0-9_]{1,100}", value) else "review_setup_unavailable"


class ReviewRuntime:
    def __init__(self, app, *, grants=None, composer=compose_review):
        self.app = app
        self.grants = desktop_grants() if grants is None else tuple(grants)
        self.composer = composer
        self.state, self.reason = "unavailable", "review_setup_required"
        self.application = self.capabilities = self.task = None
        self.closed = False
        self.lock = asyncio.Lock()

    def authorize(self, request, *, write=False, spend=False):
        return authorize_review(self.grants, request, write=write, spend=spend)

    def status(self):
        capability = None
        if self.capabilities is not None:
            try:
                capability = self.capabilities.current_status()
            except Exception as exc:
                capability = dict(status="unavailable", reason_code=reason_code(exc))
        return dict(state=self.state, reason_code=self.reason,
            capability=capability,
            channels=[dict(adapter=adapter, status="capability_check_available" if adapter in {"claude", "chatgpt"} else "not_available")
                      for adapter in ("claude", "chatgpt", "anthropic_api", "openai_api")])

    def start(self):
        if self.closed:
            raise ValueError("review_runtime_closed")
        if self.application is not None or self.task is not None and not self.task.done():
            return self.status()
        if not self.grants:
            self.state, self.reason = "unavailable", "review_auth_required"
            return self.status()
        self.state, self.reason = "starting", None
        self.task = asyncio.create_task(self._initialize(), name="sa-review-startup")
        return self.status()

    async def _initialize(self):
        application = owner = None
        try:
            application, owner = await asyncio.to_thread(self.composer, self.grants)
            await asyncio.to_thread(application.recover)
            if self.closed:
                await owner.close()
                await application.close()
                return
            self.application, self.capabilities = application, owner
            self.app.state.sa_article_review = application
            self.state, self.reason = "ready", None
        except Exception as exc:
            self.state, self.reason = "unavailable", reason_code(exc)
            if owner is not None:
                await owner.close()
            if application is not None:
                await application.close()

    async def close(self):
        self.closed = True
        if self.task is not None:
            # Do not abandon a composition thread that could publish an owner
            # after shutdown. It never dispatches inference.
            await asyncio.shield(self.task)
        if self.capabilities is not None:
            await self.capabilities.close()
        if self.application is not None:
            await self.application.close()
        self.app.state.sa_article_review = None
