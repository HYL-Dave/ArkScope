"""Synthetic sidecar for the real Electron request-boundary regression."""

import asyncio
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def serve():
    import pytest
    import uvicorn
    from src.api import dependencies
    from src.api.app import create_app
    from src.sa import article_review_image_worker as images
    from src.sa import article_review_product_transport as dispatch
    from src.sa.article_review_route import review_wire_payload, review_transport_controls
    from tests.test_sa_article_review_batches import batch_case
    from tests.test_sa_article_review_capabilities import Peer
    from tests.test_sa_article_review_claude import Tokens
    from tests.test_sa_article_review_executor import FakeTransport
    from tests.test_sa_article_review_route import context, CHANNELS, TASK, private_config

    assert os.environ["SA_ACCEPTANCE_SYNTHETIC"] == "1"
    target = Path(os.environ["SA_ACCEPTANCE_SESSION"])
    from tools.dev.sa_review_acceptance.entry import prepare
    prepare(target)
    with pytest.MonkeyPatch.context() as patch:
        config = private_config.__wrapped__(target / "config", patch)
        next(config)
        case_fixture = batch_case.__wrapped__(target / "data")
        case = next(case_fixture)
        ctx = context(target / "synthetic-route", CHANNELS[3])
        ctx["route_store"].delete(TASK)
        patch.setenv("ARKSCOPE_PROFILE_DB", str(ctx["credential_store"].db_path))
        patch.setenv("ARKSCOPE_SA_DB", str(case[1].db_path))
        patch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(case[1].assets.root.parent))
        tokens = Tokens()
        credentials = dependencies.get_credential_store
        token_store = dependencies.get_oauth_token_store
        patch.setattr(dependencies, "get_credential_store", lambda: ctx["credential_store"])
        patch.setattr(dependencies, "get_oauth_token_store", lambda: tokens)
        (target / "synthetic-scope.json").write_text(case[3].model_dump_json())
        peer, prepared, calls = Peer(), {}, []
        real_images = images.prepare_article_images_async

        async def prepare_images(article, **kwargs):
            result = await real_images(article, **kwargs)
            prepared[article.article_id] = result
            return result

        patch.setattr(images, "prepare_article_images_async", prepare_images)

        class Adapter:
            batch = None

            async def run(self, *, route, request):
                review_wire_payload(route, request=request)
                review_transport_controls(route, request=request, supported_parameters=frozenset({"effort"}))
                runtime = app.state.sa_article_review_runtime
                calls.append(request["stage"])
                (target / "synthetic-calls.json").write_text(json.dumps(calls))
                if runtime.capabilities._active:
                    if not hasattr(peer, "probe"):
                        peer.bind(runtime.capabilities, {"preview_id": next(iter(runtime.capabilities._active))})
                    return peer.answer(route, request)
                if self.batch is None:
                    preflight = next(reversed(runtime.application.preflights.values()))[1]
                    self.batch = FakeTransport(case, preflight.packet)
                    self.batch.images = prepared
                return await self.batch.run(route=route, request=request)

        transport = dispatch.ProductReviewTransport()
        transport.adapters["claude"] = Adapter()
        patch.setattr(dispatch, "ProductReviewTransport", lambda: transport)
        app = create_app()
        app.dependency_overrides[credentials] = lambda: ctx["credential_store"]
        app.dependency_overrides[token_store] = lambda: tokens
        try:
            await uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=int(os.environ["ARKSCOPE_API_PORT"]),
                                               log_level="warning")).serve()
        finally:
            case_fixture.close()
            config.close()


if __name__ == "__main__":
    asyncio.run(serve())
