"""The explicit trial admits up to twenty images without widening other limits."""

from dataclasses import replace

import pytest

from tools.dev.sa_review_trial import real_inputs as api
from tests.test_sa_article_review_decode import raster
from tests.test_sa_article_review_trial_real_inputs import (
    NOW, FakeDecoder, FakeTransport, assets_for, cases, image_approval, unavailable_images,
)


@pytest.mark.parametrize("count", [13, 15, 20])
def test_prepared_manifest_accepts_all_approved_image_references(tmp_path, count):
    selected = cases(api, count)
    images = (unavailable_images(selected[0].packet.articles[0]),)
    prepared = api.PreparedRealInput(cases=selected, images=images,
        assets_root=str(tmp_path / "not-created"), profile_id="fixture")
    assert prepared.cases == selected and prepared.images == images
    assert len(prepared.images[0].images) == count
    assert not prepared.images[0].complete and prepared.images[0].gaps == ("image_unavailable",)
    assert not (tmp_path / "not-created").exists()


@pytest.mark.parametrize("count", [13, 15, 20])
@pytest.mark.parametrize("missing", [False, True])
def test_image_preparation_retains_every_approved_reference_with_existing_bounds(tmp_path, count, missing):
    selected = cases(api, count)
    article = selected[0].packet.articles[0]
    assets = assets_for(tmp_path)
    approval = image_approval(api, selected, assets, max_bytes=64 * 1024 * 1024)
    transport = FakeTransport(missing=(article.images[-1].url,) if missing else ())
    decoder = FakeDecoder()
    prepared = api.prepare_images(selected, assets=assets, approval=approval,
        transport=transport, decoder=decoder, now=NOW)
    result = prepared.images[0]
    assert prepared.cases == selected and len(prepared.images) == 1
    assert [(image.ref_id, image.source_url) for image in result.images] == [
        (ref.id, ref.url) for ref in article.images]
    assert len(result.images) == len(transport.calls) == count
    assert len(decoder.calls) == count - int(missing)
    assert all(kwargs["max_bytes"] == 10 * 1024 * 1024 for _, kwargs in transport.calls)
    assert all(max_pixels == 40_000_000 for _, max_pixels in decoder.calls)
    assert result.complete is not missing
    assert result.body_coverage == article.body_coverage
    assert result.reference_coverage == article.reference_coverage
    if missing:
        assert result.images[-1].failure_code == "image_unavailable"
        assert result.images[-1].decoded_pixel_sha256 is None and "image_unavailable" in result.gaps
    else:
        assert not result.gaps and all(image.failure_code is None for image in result.images)


def test_twenty_one_images_reject_entire_preparation_before_any_fetch(tmp_path):
    selected = cases(api, 1) + cases(api, 21, case_id="case2", article_id="a2")
    assets = assets_for(tmp_path)
    approval = image_approval(api, selected, assets)
    transport, decoder = FakeTransport(), FakeDecoder()
    with pytest.raises(ValueError, match="trial_real_image_count_limit"):
        api.prepare_images(selected, assets=assets, approval=approval,
            transport=transport, decoder=decoder, now=NOW)
    assert not transport.calls and not decoder.calls
    images = tuple(unavailable_images(case.packet.articles[0]) for case in selected)
    with pytest.raises(ValueError, match="trial_real_image_count_limit"):
        api.PreparedRealInput(cases=selected, images=images, assets_root=str(assets.root), profile_id="fixture")


def test_twenty_image_cap_is_per_article_not_combined_cases(tmp_path):
    selected = cases(api, 20) + cases(api, 20, case_id="case2", article_id="a2")
    images = tuple(unavailable_images(case.packet.articles[0]) for case in selected)
    prepared = api.PreparedRealInput(cases=selected, images=images,
        assets_root=str(tmp_path / "assets"), profile_id="fixture")
    assert [len(image.images) for image in prepared.images] == [20, 20]


def test_twenty_images_do_not_increase_explicit_article_byte_budget(tmp_path):
    selected = cases(api, 20)
    assets = assets_for(tmp_path)
    approval = image_approval(api, selected, assets, max_bytes=len(raster()))
    transport, decoder = FakeTransport(), FakeDecoder()
    prepared = api.prepare_images(selected, assets=assets, approval=approval,
        transport=transport, decoder=decoder, now=NOW)
    result = prepared.images[0]
    assert len(transport.calls) == len(decoder.calls) == 1
    assert transport.calls[0][1]["max_bytes"] == approval.max_bytes
    assert len(result.images) == 20 and result.images[0].failure_code is None
    assert all(image.failure_code == "image_article_byte_limit" for image in result.images[1:])
    assert not result.complete and "image_article_byte_limit" in result.gaps


@pytest.mark.parametrize("fault", ["expired", "article_byte_limit"])
def test_twenty_images_do_not_relax_approval_or_article_byte_ceiling(tmp_path, fault):
    selected = cases(api, 20)
    assets = assets_for(tmp_path)
    approval = image_approval(api, selected, assets)
    approval = replace(approval, **({"expires_at": NOW} if fault == "expired"
                                   else {"max_bytes": 64 * 1024 * 1024 + 1}))
    transport, decoder = FakeTransport(), FakeDecoder()
    expected = "trial_real_approval_expired" if fault == "expired" else "trial_real_image_byte_limit_required"
    with pytest.raises(ValueError, match=expected):
        api.prepare_images(selected, assets=assets, approval=approval,
            transport=transport, decoder=decoder, now=NOW)
    assert not transport.calls and not decoder.calls
