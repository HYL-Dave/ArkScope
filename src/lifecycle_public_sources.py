"""Validate stored lifecycle source URLs and read receipts without network access."""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields
import ipaddress
import re
from urllib.parse import quote, unquote, urlsplit, urlunsplit


class SourceReadError(ValueError):
    """Typed, content-free retrieval or citation failure."""


def _public_address(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    if not address.is_global or address.is_multicast or address.is_unspecified:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None or address.sixtofour is not None or address.teredo is not None:
            return False
    return True


def canonical_source_url(value: str) -> str:
    if (type(value) is not str or not value
            or "\\" in value or any(ord(ch) <= 32 or ord(ch) == 127 for ch in value)):
        raise SourceReadError("unsafe_source_url")
    try:
        encoded = value.encode("utf-8")
    except UnicodeError:
        raise SourceReadError("unsafe_source_url") from None
    if len(encoded) > 1000:
        raise SourceReadError("unsafe_source_url")
    decoded = unquote(value)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in decoded):
        raise SourceReadError("unsafe_source_url")
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise SourceReadError("unsafe_source_url") from None
    if (parts.scheme != "https" or not host or port not in (None, 443)
            or parts.username is not None or parts.password is not None):
        raise SourceReadError("unsafe_source_url")
    host = host.rstrip(".").lower()
    if not host.isascii() or "%" in host:
        raise SourceReadError("unsafe_source_url")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
        if (host in {"localhost", "localhost.localdomain"} or host.endswith(".localhost")
                or len(host) > 253 or "." not in host
                or any(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) is None
                       for label in host.split("."))):
            raise SourceReadError("unsafe_source_url")
    if address is not None and not _public_address(host):
        raise SourceReadError("unsafe_source_url")
    authority = f"[{host}]" if ":" in host else host
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
    query = quote(parts.query, safe="/%?:@!$&'()*+,;=-._~")
    result = urlunsplit(("https", authority, path, query, ""))
    if len(result) > 1000:
        raise SourceReadError("unsafe_source_url")
    return result


@dataclass(frozen=True)
class SourceReadObservation:
    request_index: int
    status: int | None
    framing: str | None
    content_encoding: str | None
    declared_body_bytes: int | None
    received_body_bytes: int
    decoded_body_bytes: int
    result_code: str


def validate_source_read_report(value, *, max_requests):
    if (type(value) is not dict or set(value) != {"requests", "observations"}
            or type(value["requests"]) is not int or not 0 <= value["requests"] <= max_requests
            or type(value["observations"]) is not list or len(value["observations"]) > value["requests"]):
        raise SourceReadError("source_read_report_invalid")
    expected = {field.name for field in fields(SourceReadObservation)}
    previous, observations = 0, []
    for item in value["observations"]:
        if (type(item) is not dict or set(item) != expected
                or type(item["request_index"]) is not int or not previous < item["request_index"] <= value["requests"]
                or (item["status"] is not None and (type(item["status"]) is not int or not 100 <= item["status"] <= 599))
                or item["framing"] not in (None, "chunked", "content_length", "close_delimited")
                or item["content_encoding"] not in (None, "identity", "gzip", "unsupported")
                or any(type(item[key]) is not int or not 0 <= item[key] < 2 ** 53
                       for key in ("received_body_bytes", "decoded_body_bytes"))
                or (item["declared_body_bytes"] is not None and
                    (type(item["declared_body_bytes"]) is not int or not 0 <= item["declared_body_bytes"] < 2 ** 53))
                or type(item["result_code"]) is not str or re.fullmatch(r"[a-z_]{1,100}", item["result_code"]) is None):
            raise SourceReadError("source_read_report_invalid")
        observations.append(asdict(SourceReadObservation(**item)))
        previous = item["request_index"]
    return {"requests": value["requests"], "observations": observations}
