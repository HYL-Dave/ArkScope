"""Fresh authorized public image preparation, never an approval or model API.

Task 16 supplies trusted selected-article context, not user-controlled JSON:
schema_version=1, profile_id, batch_id, article_id, input_sha256 (SHA256 of
ArticleInput.model_dump_json().encode()), operation='fresh', aware expires_at.
The caller owns selection, batch admission, authorization and replay policy.
Replay reads explicitly frozen Task 3 digests and MUST NOT call this module.

Acquisition and asset publication run in killed/reaped Linux children so libc
DNS and filesystem waits cannot defeat the shared wall deadline. Call from a
dedicated single-threaded worker (not an API thread). Publication uncertainty
retires the supplied owner; the batch must never replace it to retry later refs.
Only explicit raster path grammar is admitted; unknown path/query semantics,
HTTP content encodings and animations are unavailable, never assumed public.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import http.client
import ipaddress
import json
import math
import os
import re
import signal
import socket
import ssl
import sys
import tempfile
import threading
import time
from typing import Annotated, Literal
from urllib.parse import urljoin, urlsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from src.sa.article_review_assets import ReviewAssets, ReviewAssetError
from src.sa.article_review_decode import Digest, RasterDecoder, image_deadline
from src.sa.article_review_evidence import ArticleInput, BodyCoverage, OpaqueKey, ReferenceCoverage


PUBLIC_HOSTS = frozenset({"static.seekingalpha.com", "media.gettyimages.com", "lh7-rt.googleusercontent.com"})
IMAGE_SECONDS = 30
MAX_IMAGE_BYTES = 10 * 1024**2
MAX_ARTICLE_BYTES = 64 * 1024**2
MAX_PIXELS = 40_000_000
_MIME = {"image/png", "image/jpeg", "image/webp"}
# Deliberately narrow: tokenized paths and unfamiliar transforms need fixtures.
_PATH = re.compile(r"/(?:uploads/[0-9]{4}/[0-9]{1,2}/[0-9]{1,2}/)?[A-Za-z0-9][A-Za-z0-9_.-]{0,159}\.(?:png|jpe?g|webp)\Z", re.I)
_SA_GETTY_PATH = re.compile(r"/cdn/s3/uploads/getty_images/([0-9]+)/image_\1\.jpg\Z")
_SA_WIDTH_QUERY = re.compile(r"io=(?:getty-c-)?w[1-9][0-9]*\Z")
_ACCESS = re.compile(r"(?:^|[._/-])(?:signed|signature|token|access[-_]?key|auth|credential|secret|sig|jwt)(?:[._/-]|$)", re.I)


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)
    schema_version: Literal[1] = 1


class _Authorization(_Record):
    profile_id: OpaqueKey
    batch_id: OpaqueKey
    article_id: OpaqueKey
    input_sha256: Digest
    operation: Literal["fresh"]
    expires_at: AwareDatetime
    max_bytes: Annotated[int, Field(gt=0, le=MAX_ARTICLE_BYTES)] = MAX_ARTICLE_BYTES


class ImageResponse(_Record):
    data: bytes = Field(repr=False, exclude=True)
    media_type: Literal["image/png", "image/jpeg", "image/webp"]
    final_url: str


class PreparedImage(_Record):
    ref_id: OpaqueKey
    source_url: str
    final_url: str | None = None
    observed_at: AwareDatetime
    blob_sha256: Digest | None = None
    decoded_pixel_sha256: Digest | None = None
    decoder_version: Literal["pillow-11.3.0-rgba-v2"] | None = None
    media_type: Literal["image/png", "image/jpeg", "image/webp"] | None = None
    width: Annotated[int, Field(gt=0)] | None = None
    height: Annotated[int, Field(gt=0)] | None = None
    compressed_bytes: Annotated[int, Field(ge=0)] = 0
    failure_code: str | None = None

    @model_validator(mode="after")
    def admitted_pixels(self):
        if self.failure_code is None and any(value is None for value in (
                self.final_url, self.blob_sha256, self.decoded_pixel_sha256,
                self.decoder_version, self.media_type, self.width, self.height)):
            raise ValueError("image_ready_requires_pixels")
        return self


class ImagePreparation(_Record):
    article_id: OpaqueKey
    batch_id: OpaqueKey
    input_sha256: Digest
    images: tuple[PreparedImage, ...]
    body_coverage: BodyCoverage
    reference_coverage: ReferenceCoverage
    gaps: tuple[str, ...]
    complete: bool

    @model_validator(mode="after")
    def consistent_completeness(self):
        if self.complete and (self.gaps or any(r.failure_code is not None for r in self.images)
                              or self.body_coverage.status != "available"):
            raise ValueError("image_completeness_inconsistent")
        if len({r.ref_id for r in self.images}) != len(self.images):
            raise ValueError("image_reference_duplicate")
        return self

    @property
    def image_versions(self) -> tuple[dict, ...]:
        """Task 2's exact four-field contract; never itself an eligibility grant."""
        return tuple(dict(ref_id=r.ref_id, blob_sha256=r.blob_sha256,
            decoded_pixel_sha256=r.decoded_pixel_sha256, decoder_version=r.decoder_version)
            for r in self.images if r.failure_code is None and r.decoded_pixel_sha256 is not None)


def _url(url: str, allowed_hosts: frozenset[str]):
    if (not isinstance(url, str) or not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 for c in url)
            or any(c in url for c in "%#\\;") or len(url) > 2048):
        raise ValueError("image_url_unavailable")
    try:
        parsed = urlsplit(url)
        sa_static = parsed.hostname == "static.seekingalpha.com"
        if (parsed.scheme != "https" or parsed.hostname not in PUBLIC_HOSTS & allowed_hosts
                or parsed.username is not None or parsed.password is not None
                or parsed.port not in (None, 443)
                or not (_PATH.fullmatch(parsed.path) or (sa_static and _SA_GETTY_PATH.fullmatch(parsed.path)))
                or ("?" in url and not (sa_static and _SA_WIDTH_QUERY.fullmatch(parsed.query)))
                or ".." in parsed.path or _ACCESS.search(parsed.path)):
            raise ValueError("image_url_unavailable")
    except ValueError:
        raise ValueError("image_url_unavailable") from None
    return parsed


def _public_ip(value):
    address = ipaddress.ip_address(value)
    if (not address.is_global or address.is_multicast or address.is_reserved
            or address.is_unspecified or address.is_loopback or address.is_link_local
            or getattr(address, "ipv4_mapped", None) is not None
            or getattr(address, "sixtofour", None) is not None
            or getattr(address, "teredo", None) is not None or "%" in value):
        raise ValueError("image_address_unavailable")
    return address


def _remaining(deadline, cap=30):
    remaining = min(cap, deadline - time.monotonic())
    if remaining <= 0:
        raise ValueError("image_deadline")
    return remaining


def _tls_context():
    # create_default_context also opens ambient SSLKEYLOGFILE; do not inherit it.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    return context


class _WireReader:
    def __init__(self, stream, budget):
        self.stream, self.budget = stream, budget

    def _read(self, method, size=-1):
        limit = self.budget[0] + 1
        data = getattr(self.stream, method)(limit if size < 0 else min(size, limit))
        self.budget[0] -= len(data)
        if self.budget[0] < 0:
            raise ValueError("image_wire_limit")
        return data

    def read(self, size=-1):
        return self._read("read", size)

    def read1(self, size=-1):
        return self._read("read1", size)

    def readline(self, size=-1):
        return self._read("readline", size)

    def close(self):
        self.stream.close()

    def flush(self):
        self.stream.flush()


class _WireSocket:
    def __init__(self, sock, budget):
        self.sock, self.budget = sock, budget

    def makefile(self, mode):
        return _WireReader(self.sock.makefile(mode), self.budget)

    def sendall(self, data):
        return self.sock.sendall(data)

    def close(self):
        self.sock.close()


class PublicImageTransport:
    def fetch(self, url: str, *, allowed_hosts: frozenset[str], deadline: float,
              max_bytes: int) -> ImageResponse:
        if (sys.platform != "linux" or threading.active_count() != 1
                or type(max_bytes) is not int or not 0 < max_bytes <= MAX_IMAGE_BYTES
                or not isinstance(allowed_hosts, frozenset) or not allowed_hosts <= PUBLIC_HOSTS
                or not math.isfinite(deadline)):
            raise ValueError("image_transport_unavailable")
        _url(url, allowed_hosts)
        _remaining(deadline)
        with tempfile.TemporaryFile() as output:
            pid = os.fork()
            if pid == 0:
                try:
                    import resource
                    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
                    resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
                    resource.setrlimit(resource.RLIMIT_FSIZE, (max_bytes + 4096, max_bytes + 4096))
                    response = self._fetch(url, allowed_hosts, deadline, max_bytes)
                    output.write(json.dumps(response.model_dump()).encode() + b"\n")
                    output.write(response.data)
                    output.flush()
                    os._exit(0)
                except BaseException:
                    os._exit(1)
            reaped = False
            try:
                while True:
                    done, status = os.waitpid(pid, os.WNOHANG)
                    if done:
                        reaped = True
                        if status != 0:
                            raise ValueError("image_fetch_unavailable")
                        break
                    time.sleep(min(0.01, _remaining(deadline)))
                _remaining(deadline)
                output.seek(0)
                metadata = json.loads(output.readline(4096))
                data = output.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise ValueError("image_wire_limit")
                return ImageResponse(data=data, **metadata)
            finally:
                if not reaped:
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)

    def _fetch(self, url, allowed_hosts, deadline, max_bytes):
        wire_budget = [max_bytes]
        for hop in range(4):
            parsed = _url(url, allowed_hosts)
            answers = socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM,
                                         proto=socket.IPPROTO_TCP)
            if not answers:
                raise ValueError("image_dns_unavailable")
            for family, kind, proto, _, addr in answers:
                if family not in (socket.AF_INET, socket.AF_INET6) or kind != socket.SOCK_STREAM:
                    raise ValueError("image_dns_unavailable")
                _public_ip(addr[0])
            family, kind, proto, _, addr = answers[0]
            pinned = _public_ip(addr[0])
            sock = socket.socket(family, kind, proto)
            conn = None
            try:
                sock.settimeout(_remaining(deadline, 5))
                sock.connect(addr)
                if _public_ip(sock.getpeername()[0]) != pinned:
                    raise ValueError("image_peer_mismatch")
                context = _tls_context()
                if not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:
                    raise ValueError("image_tls_unavailable")
                sock.settimeout(_remaining(deadline, 5))
                sock = context.wrap_socket(sock, server_hostname=parsed.hostname)
                if _public_ip(sock.getpeername()[0]) != pinned:
                    raise ValueError("image_peer_mismatch")
                sock.settimeout(_remaining(deadline))
                conn = http.client.HTTPConnection(parsed.hostname, 443)
                conn.sock = _WireSocket(sock, wire_budget)
                target = parsed.path + ("?" + parsed.query if parsed.query else "")
                conn.request("GET", target, headers={"Host": parsed.hostname,
                    "Accept": "image/png, image/jpeg, image/webp", "Accept-Encoding": "identity",
                    "Connection": "close"})
                response = conn.getresponse()
                for name in ("Content-Type", "Content-Length", "Content-Encoding", "Transfer-Encoding", "Location"):
                    if len(response.headers.get_all(name, [])) > 1:
                        raise ValueError("image_ambiguous_headers")
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader("Location")
                    if not location or hop == 3:
                        raise ValueError("image_redirect_unavailable")
                    url = urljoin(url, location)
                    _url(url, allowed_hosts)
                    continue
                if response.status != 200:
                    raise ValueError("image_http_unavailable")
                mime = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
                if mime not in _MIME or response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise ValueError("image_media_unavailable")
                length = response.getheader("Content-Length")
                transfer = response.getheader("Transfer-Encoding")
                if transfer is not None and (transfer.lower() != "chunked" or length is not None):
                    raise ValueError("image_transfer_unavailable")
                if length is not None and (not re.fullmatch(r"[0-9]{1,12}", length) or int(length) > max_bytes):
                    raise ValueError("image_byte_limit")
                data = bytearray()
                while True:
                    sock.settimeout(_remaining(deadline))
                    chunk = response.read1(min(65536, max_bytes + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        raise ValueError("image_byte_limit")
                if length is not None and len(data) != int(length):
                    raise ValueError("image_truncated_transfer")
                return ImageResponse(data=bytes(data), media_type=mime, final_url=url)
            finally:
                if conn is not None:
                    conn.close()
                sock.close()
        raise ValueError("image_redirect_unavailable")


def prepare_article_images(article: ArticleInput, *, authorization: dict, assets: ReviewAssets,
                           transport: PublicImageTransport, decoder: RasterDecoder,
                           now: datetime) -> ImagePreparation:
    article = ArticleInput.model_validate(article.model_dump())
    auth = _Authorization.model_validate(authorization)
    digest = hashlib.sha256(article.model_dump_json().encode()).hexdigest()
    if (not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None
            or auth.article_id != article.article_id or auth.input_sha256 != digest
            or auth.profile_id != assets.profile_id or now >= auth.expires_at):
        raise ValueError("image_authorization_unavailable")
    if len({r.id for r in article.images}) != len(article.images):
        raise ValueError("image_reference_duplicate")
    gaps = [g for g in article.reference_coverage.gaps if g != "image_pixels_not_read"]
    if article.body_coverage.status != "available":
        gaps.append("body_unavailable")
    if article.reference_coverage.status != "observed_references_retained":
        gaps.append("reference_capture_unavailable")
    observation = json.loads(article.reference_coverage.observation_json)
    if (not isinstance(observation, dict)
            or observation.get("status") != "observed_references_retained"
            or observation.get("basis") != "selected_article_dom"
            or observation.get("extractor_version") != 2
            or observation.get("image_storage") != "remote_references_only"
            or type(observation.get("unsupported_embeds")) is not int
            or observation["unsupported_embeds"] != 0):
        gaps.append("reference_observation_unavailable")
    else:
        for kind in ("images", "links"):
            counts = observation.get(kind)
            if (not isinstance(counts, dict) or set(counts) != {"observed", "retained"}
                    or type(counts["observed"]) is not int or type(counts["retained"]) is not int
                    or counts["observed"] < 0 or counts["observed"] != counts["retained"]
                    or (kind == "images" and counts["retained"] != len(article.images))):
                gaps.append("reference_observation_unavailable")
    if not article.reference_coverage.complete and not article.reference_coverage.gaps:
        gaps.append("reference_coverage_unavailable")
    results, cached = [], {}
    total = 0
    article_failure = "image_count_limit" if len(article.images) > 20 else None
    for ref in article.images:
        fields = dict(ref_id=ref.id, source_url=ref.url, observed_at=now)
        if total >= auth.max_bytes:
            article_failure = "image_article_byte_limit"
        if article_failure:
            results.append(PreparedImage(**fields, failure_code=article_failure))
            continue
        try:
            assets.assert_usable()
            _url(ref.url, PUBLIC_HOSTS)
            if ref.url in cached:
                previous = cached[ref.url]
                total += previous.compressed_bytes
                if total > auth.max_bytes:
                    raise ValueError("image_article_byte_limit")
                results.append(previous.model_copy(update=fields))
                continue
            deadline = time.monotonic() + IMAGE_SECONDS
            # Failed requests retain their reservation: their consumed wire bytes
            # are unknown, so a timeout cannot replenish the article's budget.
            budget = min(MAX_IMAGE_BYTES, auth.max_bytes - total)
            total += budget
            response = transport.fetch(ref.url, allowed_hosts=PUBLIC_HOSTS, deadline=deadline,
                                       max_bytes=budget)
            _url(response.final_url, PUBLIC_HOSTS)
            size = len(response.data)
            if size > budget:
                raise ValueError("image_byte_limit")
            total -= budget - size
            _remaining(deadline)
            fields.update(final_url=response.final_url, compressed_bytes=size,
                          blob_sha256=assets.put_blob_before(response.data, deadline=deadline))
            with image_deadline(deadline):
                decoded = decoder.decode(response.data, max_pixels=MAX_PIXELS)
            if (decoded.width * decoded.height > MAX_PIXELS or decoded.media_type != response.media_type
                    or len(decoded.pixels) != decoded.width * decoded.height * 4
                    or hashlib.sha256(decoded.pixels).hexdigest() != decoded.decoded_pixel_sha256):
                raise ValueError("image_decode_mismatch")
            _remaining(deadline)
            pixels_digest = assets.put_blob_before(decoded.pixels, deadline=deadline)
            fields.update(decoded_pixel_sha256=pixels_digest, decoder_version=decoded.decoder_version,
                          width=decoded.width, height=decoded.height, media_type=decoded.media_type)
            # Only metadata survives this iteration, including the duplicate cache.
            del decoded, response
            _remaining(deadline)
            record = PreparedImage(**fields)
            cached[ref.url] = record
            results.append(record)
        except ReviewAssetError:
            # An unconfirmed publication is not a missing remote image. The
            # caller must interrupt this run without replacing its publisher.
            raise
        except (ValueError, OSError, TimeoutError):
            # Do not disclose untrusted exception payloads or private asset paths.
            results.append(PreparedImage(**fields, failure_code="image_unavailable"))
            gaps.append("image_unavailable")
        finally:
            # Failed decodes/publications also must release transient pixel buffers.
            if "decoded" in locals():
                del decoded
            if "response" in locals():
                del response
    if article_failure:
        gaps.append(article_failure)
    complete = not gaps and all(r.failure_code is None for r in results)
    return ImagePreparation(article_id=article.article_id, batch_id=auth.batch_id, input_sha256=digest,
        images=tuple(results), body_coverage=article.body_coverage,
        reference_coverage=article.reference_coverage, gaps=tuple(dict.fromkeys(gaps)), complete=complete)
