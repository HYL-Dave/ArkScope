"""Fake DNS/socket/HTTP only, with actual Pillow and private fixture assets."""

from datetime import datetime, timedelta, timezone
import fcntl
import gzip
import hashlib
import importlib
import io
import json
import os
import socket
import ssl
import stat
import time
import weakref

import pytest

from src.sa.article_review_assets import ReviewAssets, resolve_review_root
from src.sa.article_review_evidence import ArticleInput, BodyCoverage, ImageRef, ReferenceCoverage
from tests.test_sa_article_review_decode import invalid_png_termination, raster


HOSTS = ("static.seekingalpha.com", "media.gettyimages.com", "lh7-rt.googleusercontent.com")
URL = "https://static.seekingalpha.com/chart.png"
NOW = datetime(2026, 10, 19, tzinfo=timezone.utc)


def api():
    assert importlib.util.find_spec("src.sa.article_review_images"), "missing public image acquisition policy"
    return importlib.import_module("src.sa.article_review_images")


def article(n=1, *, gaps=("image_pixels_not_read",), status="observed_references_retained"):
    body = "Retained analysis.\n" + "\n".join(f"![chart]({URL})" for _ in range(n))
    return ArticleInput(article_id="a1", url="https://seekingalpha.com/article/1", body=body,
        body_sha256=hashlib.sha256(body.encode()).hexdigest(), title="Synthetic", article_type=None,
        ticker=None, list_ticker=None, detail_ticker=None, author=None, publication_value=None,
        publication_precision="unknown", paragraphs=(),
        images=tuple(ImageRef(id=f"r{i}", url=URL, caption="chart", paragraph_ids=()) for i in range(n)),
        body_coverage=BodyCoverage(status="available", reason_code=None, assessment_version=1,
                                   completeness="not_verified"),
        reference_coverage=ReferenceCoverage(complete=not gaps, gaps=gaps, status=status,
            image_storage="remote_references_only", observation_json=json.dumps({"status": status,
                "basis": "selected_article_dom", "extractor_version": 2, "image_storage": "remote_references_only",
                "images": {"observed": n, "retained": n}, "links": {"observed": 0, "retained": 0},
                "unsupported_embeds": 0})),
        comment_gaps=("comments_not_included",))


def authorization(a):
    return dict(schema_version=1, profile_id="fixture", batch_id="batch1", article_id=a.article_id,
        input_sha256=hashlib.sha256(a.model_dump_json().encode()).hexdigest(),
        operation="fresh", expires_at=NOW + timedelta(minutes=10))


@pytest.fixture
def assets(tmp_path):
    return ReviewAssets(resolve_review_root(profile_id="fixture", override=tmp_path / "private"), "fixture")


def fake_network(monkeypatch, *, bodies=None, addresses=None, peers=None, delays=None):
    module = api()
    bodies = list(bodies or [(200, {"Content-Type": "image/png"}, raster())])
    addresses = list(addresses or [["8.8.8.8"]] * len(bodies))
    peers = list(peers or [answers[0] for answers in addresses])
    calls = []

    def dns(host, port, *args, **kwargs):
        assert host in HOSTS, "out-of-scope network/model endpoint"
        calls.append(("dns", host))
        if delays == "dns":
            time.sleep(2)
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "",
                 (ip, port, 0, 0) if ":" in ip else (ip, port)) for ip in addresses.pop(0)]

    class Sock:
        def __init__(self, *args, **kwargs):
            self.peer = peers.pop(0)
        def settimeout(self, value):
            assert 0 < value <= 30
        def connect(self, addr):
            calls.append(("connect", addr))
            if delays == "connect":
                time.sleep(2)
        def getpeername(self):
            return (self.peer, 443)
        def sendall(self, data):
            calls.append(("request", data))
        def makefile(self, mode):
            status, headers, body = bodies.pop(0)
            wire = f"HTTP/1.1 {status} response\r\n".encode()
            wire += b"".join(f"{key}: {val}\r\n".encode() for key, val in headers.items())
            if "Transfer-Encoding" not in headers:
                wire += f"Content-Length: {len(body)}\r\n".encode()
            class Stream(io.BytesIO):
                def read(self, *args):
                    if delays == "body":
                        time.sleep(2)
                    return super().read(*args)
                def read1(self, *args):
                    return self.read(*args)
            return Stream(wire + b"\r\n" + body)
        def close(self):
            calls.append(("close",))

    class TLS:
        check_hostname = True
        verify_mode = ssl.CERT_REQUIRED
        def wrap_socket(self, sock, *, server_hostname):
            calls.append(("sni", server_hostname))
            if delays == "tls":
                time.sleep(2)
            return sock

    monkeypatch.setattr(module.socket, "getaddrinfo", dns)
    monkeypatch.setattr(module.socket, "socket", Sock)
    monkeypatch.setattr(module.ssl, "create_default_context", TLS)
    monkeypatch.setattr(module, "_tls_context", TLS, raising=False)
    return calls


def fetch(url=URL, max_bytes=10 * 1024**2):
    return api().PublicImageTransport().fetch(url, allowed_hosts=frozenset(HOSTS),
                                             deadline=time.monotonic() + 5, max_bytes=max_bytes)


def prepare(a, assets, **kwargs):
    module = api()
    from src.sa.article_review_decode import RasterDecoder
    return module.prepare_article_images(a, authorization=kwargs.pop("authorization", authorization(a)),
        assets=assets, transport=kwargs.pop("transport", module.PublicImageTransport()),
        decoder=kwargs.pop("decoder", RasterDecoder()), now=NOW, **kwargs)


def test_batch_remaining_download_budget_reaches_transport(assets):
    a = article()
    calls = []
    class Transport:
        def fetch(self, url, **kwargs):
            calls.append(kwargs["max_bytes"])
            raise TimeoutError()
    result = prepare(a, assets, authorization={**authorization(a), "max_bytes": 7}, transport=Transport())
    assert calls == [7] and not result.complete


@pytest.mark.parametrize("host", HOSTS)
def test_exact_public_hosts_deliver_pixels(monkeypatch, assets, host):
    a = article()
    a = a.model_copy(update={"images": (a.images[0].model_copy(update={"url": f"https://{host}/chart.png"}),)})
    fake_network(monkeypatch)
    result = prepare(a, assets)
    assert result.complete and not result.gaps
    ref = result.images[0]
    assert ref.ref_id == "r0" and ref.failure_code is None
    assert ref.decoder_version == "pillow-11.3.0-rgba-v2"
    assert assets.read_blob(ref.blob_sha256) == raster()
    assert assets.read_blob(ref.decoded_pixel_sha256) == bytes((19, 83, 167, 255)) * 48
    assert (ref.width, ref.height, ref.media_type, ref.observed_at) == (8, 6, "image/png", NOW)
    assert result.body_coverage.completeness == "not_verified"
    assert result.reference_coverage == a.reference_coverage
    assert result.image_versions == (dict(ref_id="r0", blob_sha256=ref.blob_sha256,
        decoded_pixel_sha256=ref.decoded_pixel_sha256, decoder_version=ref.decoder_version),)


SA_GETTY_PATH = "/cdn/s3/uploads/getty_images/1234567890/image_1234567890.jpg"
SA_IMAGE_TARGETS = (
    "/uploads/2026/10/29/chart.png?io=w640",
    "/uploads/2026/10/29/chart.jpeg?io=w480",
    "/chart.webp?io=w1",
    SA_GETTY_PATH + "?io=getty-c-w630",
    SA_GETTY_PATH + "?io=getty-c-w640",
    SA_GETTY_PATH + "?io=getty-c-w750",
    SA_GETTY_PATH,
)


@pytest.mark.parametrize("target", SA_IMAGE_TARGETS)
def test_sa_width_and_getty_urls_deliver_real_pixels(monkeypatch, assets, target):
    url = "https://static.seekingalpha.com" + target
    a = article()
    a = a.model_copy(update={"images": (a.images[0].model_copy(update={"url": url}),)})
    fake_network(monkeypatch)
    result = prepare(a, assets)
    assert result.complete and result.gaps == ()
    image = result.images[0]
    assert image.source_url == image.final_url == url
    assert image.failure_code is None and (image.width, image.height) == (8, 6)
    assert assets.read_blob(image.blob_sha256) == raster()
    assert assets.read_blob(image.decoded_pixel_sha256) == bytes((19, 83, 167, 255)) * 48


@pytest.mark.parametrize("target", SA_IMAGE_TARGETS)
def test_sa_http_request_retains_exact_original_path_and_query(monkeypatch, target):
    calls = fake_network(monkeypatch)
    url = "https://static.seekingalpha.com" + target
    response = api().PublicImageTransport()._fetch(url, frozenset(HOSTS), time.monotonic() + 5, 1024)
    requests = [entry[1] for entry in calls if entry[0] == "request"]
    assert len(requests) == 1
    assert requests[0].split(b"\r\n", 1)[0] == f"GET {target} HTTP/1.1".encode()
    assert response.final_url == url and response.data == raster()
    assert b"Authorization" not in requests[0] and b"Cookie" not in requests[0]


@pytest.mark.parametrize("query", [
    "?", "?io=", "?io=w", "?io=w0", "?io=w-640", "?io=w+640", "?io=w640.0",
    "?io=w0640", "?io=W640", "?IO=w640", "?io=w640&io=w640", "?io=w640&token=x",
    "?io=w640?token=x", "?io=w640=token", "?io=w640;token=x", "?io=w640#token",
    "?io=%77640", "?io=w640%26token=x", "?io=w640+", "?io=w640 ",
    "?io=w640\r\nX-Test:x", "?io=w\u0666\u0664\u0660", "?io=getty-c-w0",
    "?io=getty-c-w640&signature=x", "?width=640", "?io=crop-w640", "?io=w640,h480",
])
def test_sa_only_width_query_grammar_before_network(monkeypatch, query):
    calls = fake_network(monkeypatch)
    with pytest.raises(ValueError, match="image_url_unavailable"):
        api().PublicImageTransport()._fetch(URL + query, frozenset(HOSTS), time.monotonic() + 5, 1024)
    assert calls == []


@pytest.mark.parametrize("host", HOSTS[1:])
@pytest.mark.parametrize("suffix", ["/chart.png?io=w640", "/chart.png?io=getty-c-w640", SA_GETTY_PATH])
def test_sa_url_extensions_are_host_scoped(monkeypatch, host, suffix):
    calls = fake_network(monkeypatch)
    with pytest.raises(ValueError, match="image_url_unavailable"):
        api().PublicImageTransport()._fetch("https://" + host + suffix, frozenset(HOSTS),
                                           time.monotonic() + 5, 1024)
    assert calls == []


@pytest.mark.parametrize("path", [
    "/cdn/s3/uploads/getty_images/123/image_456.jpg",
    "/cdn/s3/uploads/getty_images/abc/image_abc.jpg",
    "/cdn/s3/uploads/getty_images/123/image_123.jpg/extra.png",
    "/cdn/s3/uploads/getty_images/123/image_123.svg",
    "/cdn/s3/uploads/getty_images/123/image_123.png",
    "/cdn/s3/uploads/other/123/image_123.jpg",
    "/cdn/s4/uploads/getty_images/123/image_123.jpg",
    "/cdn/s3/uploads/getty_images/../image_123.jpg",
    "/cdn/s3/uploads/getty_images/%31%32%33/image_123.jpg",
    "/cdn/s3/uploads/getty_images/123/image_123.signature.jpg",
])
def test_sa_getty_path_is_fixed_not_generic_nested_path(monkeypatch, path):
    calls = fake_network(monkeypatch)
    with pytest.raises(ValueError, match="image_url_unavailable"):
        api().PublicImageTransport()._fetch("https://static.seekingalpha.com" + path + "?io=getty-c-w640",
                                           frozenset(HOSTS), time.monotonic() + 5, 1024)
    assert calls == []


def test_sa_query_cannot_override_callers_host_scope(monkeypatch):
    calls = fake_network(monkeypatch)
    with pytest.raises(ValueError, match="image_url_unavailable"):
        api().PublicImageTransport()._fetch(URL + "?io=w640", frozenset(HOSTS[1:]),
                                           time.monotonic() + 5, 1024)
    assert calls == []


def test_sa_redirect_preserves_and_rechecks_width_query(monkeypatch):
    target = SA_GETTY_PATH + "?io=getty-c-w750"
    calls = fake_network(monkeypatch, bodies=[(302, {"Location": target}, b""),
        (200, {"Content-Type": "image/png"}, raster())])
    response = api().PublicImageTransport()._fetch(URL + "?io=w640", frozenset(HOSTS),
                                                  time.monotonic() + 5, 1024)
    assert response.final_url == "https://static.seekingalpha.com" + target
    requests = [entry[1].split(b"\r\n", 1)[0] for entry in calls if entry[0] == "request"]
    assert requests == [b"GET /chart.png?io=w640 HTTP/1.1", f"GET {target} HTTP/1.1".encode()]


@pytest.mark.parametrize("location", [
    URL + "?io=w640&signature=x", "https://media.gettyimages.com/chart.png?io=w640",
    "https://media.gettyimages.com/photo/example.jpg?s=640&signature=x",
    "https://evil.test/chart.png?io=w640", "http://static.seekingalpha.com/chart.png?io=w640",
])
def test_sa_bad_query_redirect_rejected_before_second_connection(monkeypatch, location):
    calls = fake_network(monkeypatch, bodies=[(302, {"Location": location}, b"")])
    with pytest.raises(ValueError, match="image_url_unavailable"):
        api().PublicImageTransport()._fetch(URL + "?io=w640", frozenset(HOSTS),
                                           time.monotonic() + 5, 1024)
    assert len([c for c in calls if c[0] == "dns"]) == 1
    assert len([c for c in calls if c[0] == "request"]) == 1


def test_signed_external_getty_ref_stays_unavailable(monkeypatch, assets):
    url = "https://media.gettyimages.com/photo/example.jpg?s=640&signature=fixture"
    a = article()
    a = a.model_copy(update={"images": (a.images[0].model_copy(update={"url": url}),)})
    calls = fake_network(monkeypatch)
    result = prepare(a, assets)
    assert not result.complete and result.gaps
    assert result.images[0].failure_code == "image_unavailable"
    assert result.images[0].blob_sha256 is None
    assert calls == []


@pytest.mark.parametrize("url", [
    "https://seekingalpha.com/a.png", "https://x.static.seekingalpha.com/a.png",
    "https://static.seekingalpha.com.evil.test/a.png", "http://static.seekingalpha.com/a.png",
    "https://u:p@static.seekingalpha.com/a.png", "https://static.seekingalpha.com:444/a.png",
    "https://8.8.8.8/a.png", "https://[2606:4700:4700::1111]/a.png",
    URL + "?ToKeN=x", URL + "?%73ignature=x", URL + "?%2561ccess_key=x",
    URL + "?width=100", URL + "?", URL + "#token", URL + "\n",
    "https://static.seekingalpha.com/signed/abc/image.png",
    "https://static.seekingalpha.com/%74oken/abc/image.png",
    "https://static.seekingalpha.com/image.png;signature=abc",
    "https://static.seekingalpha.com/abc=s123", "https://static.seekingalpha.com/../a.png",
])
def test_public_url_and_connection_guards(monkeypatch, url):
    fake_network(monkeypatch)
    with pytest.raises(ValueError):
        fetch(url)


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.2",
    "169.254.169.254", "0.0.0.0", "192.0.2.1", "224.0.0.1", "240.0.0.1",
    "::1", "::", "fe80::1", "fc00::1", "2001:db8::1", "ff02::1", "::ffff:8.8.8.8"])
def test_non_public_or_mixed_dns_rejected(monkeypatch, ip):
    fake_network(monkeypatch, addresses=[["8.8.8.8", ip]])
    with pytest.raises(ValueError):
        fetch()


@pytest.mark.parametrize("peer", ["127.0.0.1", "1.1.1.1", "::1"])
def test_actual_peer_must_match_pinned_public_address(monkeypatch, peer):
    fake_network(monkeypatch, peers=[peer])
    with pytest.raises(ValueError):
        fetch()


def test_tls_sni_host_no_ambient_auth_or_second_dns(monkeypatch):
    calls = fake_network(monkeypatch)
    monkeypatch.setenv("HTTPS_PROXY", "https://secret:password@127.0.0.1")
    monkeypatch.setenv("NETRC", "/must-not-read")
    # Same implementation as the bounded child; inspect deterministic syscall inputs.
    response = api().PublicImageTransport()._fetch(URL, frozenset(HOSTS), time.monotonic() + 5, 1024)
    assert response.data == raster()
    assert [x for x in calls if x[0] == "dns"] == [("dns", HOSTS[0])]
    assert ("connect", ("8.8.8.8", 443)) in calls
    assert ("sni", HOSTS[0]) in calls
    request = next(x[1] for x in calls if x[0] == "request")
    assert b"Host: static.seekingalpha.com\r\n" in request
    assert b"Authorization" not in request and b"Cookie" not in request


def test_redirect_revalidates_address(monkeypatch):
    fake_network(monkeypatch, bodies=[(302, {"Location": URL}, b""),
        (200, {"Content-Type": "image/png"}, raster())], addresses=[["8.8.8.8"], ["127.0.0.1"]])
    with pytest.raises(ValueError):
        fetch()


@pytest.mark.parametrize("location", ["https://evil.test/a.png", "http://static.seekingalpha.com/a.png",
    URL + "?Signature=x", "https://user@static.seekingalpha.com/a.png"])
def test_bad_redirects(monkeypatch, location):
    fake_network(monkeypatch, bodies=[(302, {"Location": location}, b"")])
    with pytest.raises(ValueError):
        fetch()


@pytest.mark.parametrize("count,allowed", [(3, True), (4, False)])
def test_redirect_count(monkeypatch, count, allowed):
    fake_network(monkeypatch, bodies=[(302, {"Location": URL}, b"")] * count +
        [(200, {"Content-Type": "image/png"}, raster())])
    if allowed:
        assert fetch().data == raster()
    else:
        with pytest.raises(ValueError):
            fetch()


@pytest.mark.parametrize("phase", ["dns", "connect", "tls", "body"])
def test_total_deadline_interrupts_blocking_transport(monkeypatch, phase):
    fake_network(monkeypatch, delays=phase)
    started = time.monotonic()
    with pytest.raises(ValueError):
        api().PublicImageTransport().fetch(URL, allowed_hosts=frozenset(HOSTS),
            deadline=started + 0.12, max_bytes=1024)
    assert time.monotonic() - started < 1


@pytest.mark.parametrize("headers,data", [({"Content-Type": "image/svg+xml"}, b"<svg/>"),
    ({"Content-Type": "image/png", "Content-Encoding": "gzip"}, gzip.compress(b"Z" * (11 * 1024**2))),
    ({"Content-Type": "text/html"}, raster()),
    ({"Content-Type": "image/png"}, raster("JPEG")),
    ({"Content-Type": "image/png"}, raster()[:-16]),
    ({"Content-Type": "image/png"}, b"X" * (10 * 1024**2 + 1))],
    ids=["svg", "gzip", "html", "mime-spoof", "truncated", "oversized"])
def test_non_images_spoofing_and_limits_block_all_use(monkeypatch, assets, headers, data):
    if headers.get("Content-Encoding") == "gzip":
        fake_network(monkeypatch, bodies=[(200, headers, data)])
        with pytest.raises(ValueError):
            fetch()
    fake_network(monkeypatch, bodies=[(200, headers, data)])
    result = prepare(article(), assets)
    assert not result.complete and result.gaps
    assert len(result.images) == 1 and result.images[0].failure_code


@pytest.mark.parametrize("n,kind", [(21, "count"), (1, "bytes"), (7, "aggregate"), (1, "pixels")])
def test_image_limits_are_whole_article_gates(monkeypatch, assets, n, kind):
    module = api()
    from src.sa.article_review_decode import RasterDecoder
    class Transport:
        def fetch(self, url, **kwargs):
            if kind in {"bytes", "aggregate"}:
                data = raster(padding=10 * 1024**2 - len(raster()) - 12 + (kind == "bytes"))
            elif kind == "pixels":
                data = raster(size=(8000, 5001))
            else:
                pytest.fail("count overflow must not acquire")
            return module.ImageResponse(data=data, media_type="image/png", final_url=url)
    result = prepare(article(n), assets, transport=Transport(), decoder=RasterDecoder())
    assert not result.complete
    assert len(result.images) == n
    assert result.gaps


@pytest.mark.parametrize("gaps,status", [(("image_pixels_not_read", "unsupported_embeds"), "partial"),
    (("image_pixels_not_read", "reference_capture_not_recorded"), "not_recorded"),
    (("image_pixels_not_read", "images_not_retained"), "partial")])
def test_unknown_or_missing_resources_never_certify_complete(monkeypatch, assets, gaps, status):
    fake_network(monkeypatch)
    a = article(gaps=gaps, status=status)
    result = prepare(a, assets)
    assert not result.complete
    assert result.reference_coverage == a.reference_coverage
    assert set(gaps) - {"image_pixels_not_read"} <= set(result.gaps)


def test_zero_refs_is_not_automatic_text_only_fallback(monkeypatch, assets):
    fake_network(monkeypatch)
    assert not prepare(article(0, gaps=("unsupported_embeds",)), assets).complete
    assert prepare(article(0, gaps=()), assets).complete


@pytest.mark.parametrize("change", ["extra", "article", "body", "refs", "expired", "replay", "profile", "nan"])
def test_authorization_binds_exact_frozen_input_without_io(monkeypatch, assets, change):
    a = article()
    auth = authorization(a)
    if change == "extra": auth["approved"] = True
    if change == "article": auth["article_id"] = "other"
    if change == "body": a = a.model_copy(update={"body": "changed"})
    if change == "refs": a = a.model_copy(update={"images": ()})
    if change == "expired": auth["expires_at"] = NOW
    if change == "replay": auth["operation"] = "replay"
    if change == "profile": auth["profile_id"] = "other"
    if change == "nan": auth["schema_version"] = float("nan")
    class Forbidden:
        def fetch(self, *args, **kwargs): pytest.fail("invalid authorization performed IO")
    with pytest.raises(ValueError):
        prepare(a, assets, authorization=auth, transport=Forbidden())


def test_new_bytes_same_url_new_version_and_ordered_duplicate_refs(monkeypatch, assets):
    a = article(2)
    fake_network(monkeypatch)
    first = prepare(a, assets)
    assert first.complete and [r.ref_id for r in first.images] == ["r0", "r1"]
    assert first.images[0].blob_sha256 == first.images[1].blob_sha256
    fake_network(monkeypatch, bodies=[(200, {"Content-Type": "image/png"}, raster(color=(1, 2, 3)))])
    second = prepare(a, assets)
    assert second.complete
    assert first.image_versions != second.image_versions
    assert assets.read_blob(first.images[0].blob_sha256) == raster()


def test_failed_ref_is_retained_and_final_completeness_is_gated(monkeypatch, assets):
    a = article(2)
    a = a.model_copy(update={"images": (a.images[0], a.images[1].model_copy(update={"url": "https://evil.test/x"}))})
    fake_network(monkeypatch)
    result = prepare(a, assets)
    assert not result.complete
    assert [r.ref_id for r in result.images] == ["r0", "r1"]
    assert result.images[0].blob_sha256 and result.images[1].failure_code


def test_preparation_shares_remaining_deadline_with_real_decoder(monkeypatch, assets):
    module = api()
    monkeypatch.setattr(module, "IMAGE_SECONDS", 0.15)
    class SlowTransport:
        def fetch(self, url, **kwargs):
            time.sleep(0.14)
            return module.ImageResponse(data=raster(size=(1024, 1024)), media_type="image/png", final_url=url)
    start = time.monotonic()
    result = prepare(article(), assets, transport=SlowTransport())
    assert not result.complete
    assert time.monotonic() - start < 1


@pytest.mark.parametrize("status", ["unknown", "partial", "not_recorded", "unavailable"])
def test_unrecognized_or_partial_coverage_never_defaults_safe(monkeypatch, assets, status):
    fake_network(monkeypatch)
    result = prepare(article(status=status), assets)
    assert not result.complete


@pytest.mark.parametrize("case", ["body", "embed-observation", "missing-observation"])
def test_unusable_body_or_observed_resource_gap_blocks(monkeypatch, assets, case):
    fake_network(monkeypatch)
    a = article()
    if case == "body":
        a = a.model_copy(update={"body_coverage": a.body_coverage.model_copy(update={"status": "unusable"})})
    else:
        observation = {"unsupported_embeds": 1} if case == "embed-observation" else {"images": {"observed": 2, "retained": 1}}
        a = a.model_copy(update={"reference_coverage": a.reference_coverage.model_copy(
            update={"observation_json": json.dumps(observation)})})
        a = ArticleInput.model_validate(a.model_dump())
    assert not prepare(a, assets).complete


@pytest.mark.parametrize("fmt,mime", [("JPEG", "image/jpeg"), ("WEBP", "image/webp")])
def test_actual_other_codecs_through_public_pipeline(monkeypatch, assets, fmt, mime):
    fake_network(monkeypatch, bodies=[(200, {"Content-Type": mime}, raster(fmt))])
    result = prepare(article(), assets)
    assert result.complete and result.images[0].media_type == mime


def test_public_ipv6_and_tls_errors(monkeypatch):
    fake_network(monkeypatch, addresses=[["2606:4700:4700::1111"]])
    assert fetch().data == raster()
    fake_network(monkeypatch)
    class InvalidTLS:
        check_hostname = True
        verify_mode = ssl.CERT_REQUIRED
        def wrap_socket(self, *args, **kwargs):
            raise ssl.SSLCertVerificationError("fixture certificate mismatch")
    monkeypatch.setattr(api().ssl, "create_default_context", InvalidTLS)
    monkeypatch.setattr(api(), "_tls_context", InvalidTLS)
    with pytest.raises(ValueError):
        fetch()


@pytest.mark.parametrize("wire,headers,limit,ok", [
    (b"3\r\nabc\r\n0\r\n\r\n", {"Transfer-Encoding": "chunked"}, 1024, True),
    (b"3\r\nabc\r\n", {"Transfer-Encoding": "chunked"}, 1024, False),
    (b"1\r\na\r\n" * 100 + b"0\r\n\r\n", {"Transfer-Encoding": "chunked"}, 512, False),
    (b"3\r\nabc\r\n0\r\n\r\n", {"Transfer-Encoding": "gzip"}, 1024, False),
    (b"3\r\nabc\r\n0\r\n\r\n", {"Transfer-Encoding": "chunked", "Content-Length": "3"}, 1024, False),
], ids=["chunked", "truncated-chunk", "wire-overhead", "unsupported-transfer", "ambiguous-length"])
def test_chunk_framing_and_wire_cap(monkeypatch, wire, headers, limit, ok):
    fake_network(monkeypatch, bodies=[(200, {"Content-Type": "image/png", **headers}, wire)])
    if ok:
        assert fetch(max_bytes=limit).data == b"abc"
    else:
        with pytest.raises(ValueError):
            fetch(max_bytes=limit)


@pytest.mark.parametrize("status", [401, 403, 404, 429, 500])
def test_errors_never_retry_or_return_pixels(monkeypatch, status):
    fake_network(monkeypatch, bodies=[(status, {"Content-Type": "image/png"}, raster())])
    with pytest.raises(ValueError):
        fetch()


def test_serial_processing_retains_metadata_not_pixel_buffers(monkeypatch, assets):
    from src.sa.article_review_decode import RasterDecoder
    a = article(3)
    a = a.model_copy(update={"images": tuple(r.model_copy(update={"url": f"https://{HOSTS[0]}/{r.id}.png"}) for r in a.images)})
    fake_network(monkeypatch)
    references = []
    class TrackingDecoder(RasterDecoder):
        def decode(self, data, *, max_pixels):
            assert all(ref() is None for ref in references), "previous raster still retained"
            decoded = super().decode(data, max_pixels=max_pixels)
            references.append(weakref.ref(decoded))
            return decoded
    result = prepare(a, assets, decoder=TrackingDecoder())
    assert result.complete and len(references) == 3
    assert all(ref() is None for ref in references)
    assert all("pixels" not in item for item in result.model_dump()["images"])


@pytest.mark.parametrize("change", ["extra", "nan", "mutable", "inconsistent"])
def test_result_contract_is_closed_frozen_and_consistent(monkeypatch, assets, change):
    fake_network(monkeypatch)
    result = prepare(article(), assets)
    value = result.model_dump()
    if change == "mutable":
        with pytest.raises(ValueError):
            result.complete = False
        return
    if change == "extra": value["provider_page_complete"] = True
    if change == "nan": value["images"][0]["width"] = float("nan")
    if change == "inconsistent": value["images"][0]["failure_code"] = "missing"
    with pytest.raises(ValueError):
        api().ImagePreparation.model_validate(value)


def test_frozen_producer_handoff_and_task2_versions(monkeypatch, assets, tmp_path):
    from src.sa.article_body_capture import encode_capture
    from src.sa.article_review_evidence import ReviewScope, freeze_review_input
    from src.sa.article_review_fingerprints import dossier_key
    from tests.sa_article_review_fixtures import create_review_case, read_snapshot
    from tests.test_sa_article_review_fingerprints import GENERATION
    body = "Revenue and valuation support this retained investment analysis.\n\n" + f"![chart]({URL})\n\n![chart again]({URL})"
    path = tmp_path / "input.db"
    writer, _ = create_review_case(path, body=body)
    capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
                   images=dict(observed=2, retained=2), unsupported_embeds=0)
    writer.execute("UPDATE sa_articles SET body_capture_json=?", (encode_capture(body, capture),))
    writer.commit()
    writer.close()
    with read_snapshot(path) as conn:
        packet = freeze_review_input(conn, scope=ReviewScope(mode="articles", article_ids=("a000",),
            allow_v12_fixture_state=True), profile_id="fixture", source_store_id="fixture-store")
    a = packet.articles[0]
    fake_network(monkeypatch)
    result = prepare(a, assets)
    assert result.complete
    assert tuple(r.ref_id for r in result.images) == tuple(r.id for r in a.images)
    assert result.body_coverage.completeness == "not_verified"
    assert len(dossier_key(a, image_versions=result.image_versions, generation=GENERATION)) == 64


@pytest.mark.parametrize("failure", [False, True], ids=["successful-bytes", "failed-budget"])
def test_aggregate_budget_prevents_later_acquisition(assets, failure):
    a = article(8)
    a = a.model_copy(update={"images": tuple(r.model_copy(update={"url": f"https://{HOSTS[0]}/{r.id}.png"}) for r in a.images)})
    calls = []
    data = raster(padding=10 * 1024**2 - len(raster()) - 12)
    class Transport:
        def fetch(self, url, *, max_bytes, **kwargs):
            calls.append(max_bytes)
            if failure or len(data) > max_bytes:
                raise ValueError("bounded transport failed")
            return api().ImageResponse(data=data, media_type="image/png", final_url=url)
    result = prepare(a, assets, transport=Transport())
    assert not result.complete and len(result.images) == 8
    assert calls == [10 * 1024**2] * 6 + [4 * 1024**2]
    assert result.images[-1].failure_code


def test_tls_context_does_not_enable_ambient_key_logging(monkeypatch, tmp_path):
    keylog = tmp_path / "must-not-create-keys.log"
    monkeypatch.setenv("SSLKEYLOGFILE", str(keylog))
    module = api()
    assert hasattr(module, "_tls_context"), "missing explicit non-ambient TLS context"
    context = module._tls_context()
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert context.keylog_filename is None and not keylog.exists()


@pytest.mark.parametrize("exception", [SystemExit, KeyboardInterrupt])
def test_transport_child_never_unwinds_into_caller(monkeypatch, tmp_path, exception):
    module = api()
    escaped = tmp_path / "child-escaped"
    def interrupted_dns(*args, **kwargs):
        raise exception()
    monkeypatch.setattr(module.socket, "getaddrinfo", interrupted_dns)
    try:
        fetch()
    except (SystemExit, KeyboardInterrupt):
        escaped.write_text("child unwound into parent-owned caller", encoding="ascii")
        os._exit(42)
    except ValueError:
        pass
    else:
        pytest.fail("interrupted transport succeeded")
    assert not escaped.exists(), "transport child escaped its ownership boundary"


@pytest.mark.parametrize("kind", ["missing-crc", "bad-crc", "trailing-byte"])
def test_png_container_failure_blocks_article(monkeypatch, assets, kind):
    data = invalid_png_termination(kind)
    fake_network(monkeypatch, bodies=[(200, {"Content-Type": "image/png"}, data)])
    result = prepare(article(), assets)
    assert not result.complete
    assert len(result.images) == 1 and result.images[0].failure_code
    assert result.images[0].decoded_pixel_sha256 is None
    assert assets.read_blob(result.images[0].blob_sha256) == data


@pytest.mark.parametrize("publication", ["original", "pixels"])
@pytest.mark.parametrize("block", ["flock", "fsync"])
def test_publication_deadline_kills_and_reaps_worker(monkeypatch, assets, tmp_path, publication, block):
    module = api()
    image_seconds = 5.0
    blocked_seconds = 3 * image_seconds
    assets.put_blob(b"initialize the fixture namespace")
    marker = tmp_path / "publication-worker"
    trigger_read, trigger_write = os.pipe()
    ready_read, ready_write = os.pipe()
    holder = None
    if block == "flock":
        holder = os.fork()
        if holder == 0:
            try:
                os.close(trigger_write)
                os.close(ready_read)
                if os.read(trigger_read, 1):
                    fd = os.open(assets.root / "blobs/sha256", os.O_RDONLY | os.O_DIRECTORY)
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    os.write(ready_write, b"r")
                    time.sleep(blocked_seconds)
            finally:
                os._exit(0)
    original_put = ReviewAssets.put_blob
    original_fsync = os.fsync
    active = False
    stalled = False

    def put(self, data):
        nonlocal active
        active = (data.startswith(b"\x89PNG") if publication == "original"
                  else data == bytes((19, 83, 167, 255)) * 48)
        if active and block == "flock":
            marker.write_text(str(os.getpid()), encoding="ascii")
            os.write(trigger_write, b"t")
            assert os.read(ready_read, 1) == b"r"
        return original_put(self, data)

    def fsync(fd):
        nonlocal stalled
        if active and not stalled and stat.S_ISREG(os.fstat(fd).st_mode):
            stalled = True
            marker.write_text(str(os.getpid()), encoding="ascii")
            time.sleep(blocked_seconds)
        return original_fsync(fd)

    class Transport:
        def fetch(self, url, **kwargs):
            return module.ImageResponse(data=raster(), media_type="image/png", final_url=url)

    monkeypatch.setattr(module, "IMAGE_SECONDS", image_seconds)
    monkeypatch.setattr(ReviewAssets, "put_blob", put)
    if block == "fsync":
        monkeypatch.setattr(os, "fsync", fsync)
    try:
        started = time.monotonic()
        with pytest.raises(ValueError, match="^review_publication_deadline$"):
            prepare(article(), assets, transport=Transport())
        elapsed = time.monotonic() - started
        assert marker.exists(), "the selected publication did not reach its blocking syscall"
        assert elapsed < image_seconds + 1.0, f"publication exceeded deadline: {elapsed:.3f}s"
        pid = int(marker.read_text(encoding="ascii"))
        assert pid != os.getpid(), "publication ran in the uncancellable caller"
        with pytest.raises(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
        with pytest.raises(ValueError, match="review_owner_unusable"):
            assets.read_blob(hashlib.sha256(b"initialize the fixture namespace").hexdigest())
    finally:
        if holder is not None:
            os.kill(holder, 9)
            os.waitpid(holder, 0)
        for fd in (trigger_read, trigger_write, ready_read, ready_write):
            os.close(fd)


def test_cancelled_publication_blocks_remaining_references(monkeypatch, assets):
    module = api()
    calls = []
    original = ReviewAssets.put_blob

    def stalled(self, data):
        digest = original(self, data)
        time.sleep(2)
        return digest

    class Transport:
        def fetch(self, url, **kwargs):
            calls.append(url)
            return module.ImageResponse(data=raster(), media_type="image/png", final_url=url)

    monkeypatch.setattr(ReviewAssets, "put_blob", stalled)
    monkeypatch.setattr(module, "IMAGE_SECONDS", 0.5)
    a = article(3)
    with pytest.raises(ValueError, match="^review_publication_deadline$"):
        prepare(a, assets, transport=Transport())
    assert len(calls) == 1, "cancelled owner was retried for later references"


@pytest.mark.parametrize("ending", ["timeout", "expired_return"])
def test_download_deadline_does_not_start_publication_or_invalidate_owner(monkeypatch, assets, ending):
    module = api()
    clock = [10.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    def forbidden(*args, **kwargs):
        pytest.fail("no publication may start after acquisition used the deadline")
    monkeypatch.setattr(assets, "put_blob_before", forbidden)
    class Transport:
        def fetch(self, url, **kwargs):
            if ending == "timeout":
                raise TimeoutError("synthetic download deadline")
            clock[0] = kwargs["deadline"] + 0.01
            return module.ImageResponse(data=raster(), media_type="image/png", final_url=url)
    result = prepare(article(), assets, transport=Transport())
    assert not result.complete and result.images[0].failure_code == "image_unavailable"
    assets.assert_usable()
    digest = assets.put_blob(b"independent work is still permitted")
    assert assets.read_blob(digest) == b"independent work is still permitted"
