from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from data_sources.listing_authority_transport import (
    MASSIVE_TICKERS_URL,
    NASDAQ_LISTED_URL,
    OTHER_LISTED_URL,
    ListingHttpPayload,
    ListingRequestBudget,
    ListingTransportFailure,
)


_AT = "2026-08-28T22:00:00Z"
_FIXTURES = Path(__file__).parent / "fixtures" / "listing_authority"


def _fixture(name: str) -> bytes:
    return (_FIXTURES / name).read_bytes()


def _context(ticker: str = "AAPL"):
    from src.security_lifecycle_listing_evidence import IdentityContext

    return IdentityContext(current_ticker=ticker)


def test_listing_identity_needs_only_the_market_ticker():
    from dataclasses import FrozenInstanceError, fields

    context = _context("QXQA")
    assert [field.name for field in fields(context)] == ["current_ticker"]
    assert context.current_ticker == "QXQA"
    with pytest.raises(FrozenInstanceError):
        context.current_ticker = "QXQB"


def _massive_url(ticker: str, active: bool, market: str) -> str:
    state = "true" if active else "false"
    return (
        f"{MASSIVE_TICKERS_URL}?ticker={ticker}&active={state}"
        f"&market={market}&limit=2"
    )


def _massive_record(
    body: bytes,
    ticker: str,
    *,
    expected_active: bool,
    market: str = "stocks",
):
    from src.security_lifecycle_listing_evidence import parse_massive_ticker

    return parse_massive_ticker(
        body,
        ticker,
        expected_active=expected_active,
        market=market,
        retrieved_at=_AT,
        source_url=_massive_url(ticker, expected_active, market),
    )


def _assert_failure(code: str, call) -> None:
    from src.security_lifecycle_listing_evidence import ListingEvidenceFailure

    with pytest.raises(ListingEvidenceFailure) as captured:
        call()
    assert captured.value.code == code
    assert str(captured.value) == code
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None


def test_nasdaq_parser_preserves_matching_component_and_per_file_hashes() -> None:
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    nasdaq = _fixture("nasdaqlisted.txt")
    other = _fixture("otherlisted.txt")
    snapshot = parse_nasdaq_directories(
        nasdaq_bytes=nasdaq,
        other_bytes=other,
        retrieved_at=_AT,
    )

    assert [
        (row.directory, row.listing_status, row.primary_exchange)
        for row in snapshot.lookup("aapl")
    ] == [("nasdaq_listed", "active", "XNAS")]
    assert [
        (row.directory, row.listing_status, row.primary_exchange)
        for row in snapshot.lookup("IBM")
    ] == [("other_listed", "active", "XNYS")]
    assert [
        (row.directory, row.listing_status, row.source_document_sha256)
        for row in snapshot.lookup("DOESNOTEXIST")
    ] == [
        ("nasdaq_listed", "not_found", hashlib.sha256(nasdaq).hexdigest()),
        ("other_listed", "not_found", hashlib.sha256(other).hexdigest()),
    ]
    assert snapshot.lookup("DOESNOTEXIST")[0].source_url == NASDAQ_LISTED_URL
    assert snapshot.lookup("DOESNOTEXIST")[1].source_url == OTHER_LISTED_URL


def test_nasdaq_parser_accepts_published_footer_with_empty_delimited_columns():
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    # Nasdaq's Symbol Directory Definitions puts mmddyyyyHH:MM in field one.
    def published(name):
        lines = _fixture(name).splitlines()
        lines[-1] = b"File Creation Time: 0828202617:03" + b"|" * 7
        return b"\n".join(lines) + b"\n"
    nasdaq, other = published("nasdaqlisted.txt"), published("otherlisted.txt")
    snapshot = parse_nasdaq_directories(nasdaq_bytes=nasdaq, other_bytes=other, retrieved_at=_AT)
    assert snapshot.lookup("AAPL")[0].listing_status == "active"
    assert snapshot.lookup("IBM")[0].listing_status == "active"
    absent = snapshot.lookup("ARCH")
    assert [row.listing_status for row in absent] == ["not_found", "not_found"]
    assert [row.source_document_sha256 for row in absent] == [hashlib.sha256(nasdaq).hexdigest(), hashlib.sha256(other).hexdigest()]
    assert {row.source_as_of for row in absent} == {"2026-08-28"}


@pytest.mark.parametrize("footer", (
    b"File Creation Time: 0828202617:03||||||",
    b"File Creation Time: 0828202617:03||||||||",
    b"File Creation Time: 0828202617:03|ignored||||||",
    b"File Creation Time: 0828202625:03|||||||",
    b"File Creation Time: 0230202617:03|||||||",
    b"File Creation Time: 0828202617:03:00|||||||",
))
def test_published_nasdaq_footer_still_requires_exact_shape_and_valid_time(footer):
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories
    lines = _fixture("nasdaqlisted.txt").splitlines()
    lines[-1] = footer
    _assert_failure("listing_directory_schema_mismatch", lambda: parse_nasdaq_directories(
        nasdaq_bytes=b"\n".join(lines) + b"\n", other_bytes=_fixture("otherlisted.txt"), retrieved_at=_AT))


@pytest.mark.parametrize("stamp", ("0827202617:03", "0829202617:03"))
def test_published_nasdaq_footer_still_rejects_stale_and_future_dates(stamp):
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories
    lines = _fixture("nasdaqlisted.txt").splitlines()
    lines[-1] = ("File Creation Time: " + stamp + "|" * 7).encode()
    _assert_failure("listing_directory_stale", lambda: parse_nasdaq_directories(
        nasdaq_bytes=b"\n".join(lines) + b"\n", other_bytes=_fixture("otherlisted.txt"), retrieved_at=_AT))


def test_other_listed_accepts_its_seven_field_footer_without_changing_rows():
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    lines = _fixture("otherlisted.txt").splitlines()
    lines[-1] = b"File Creation Time: 0828202617:03||||||"
    other = b"\n".join(lines) + b"\n"
    snapshot = parse_nasdaq_directories(
        nasdaq_bytes=_fixture("nasdaqlisted.txt"), other_bytes=other, retrieved_at=_AT)
    assert snapshot.lookup("IBM")[0].listing_status == "active"
    assert [row.listing_status for row in snapshot.lookup("ARCH")] == ["not_found", "not_found"]
    assert snapshot.other_listed.source_document_sha256 == hashlib.sha256(other).hexdigest()
    assert snapshot.other_listed.file_created_at == "2026-08-28T17:03:00"


@pytest.mark.parametrize("footer", (
    b"File Creation Time: 0828202617:03|||||",
    b"File Creation Time: 0828202617:03||||||||",
    b"File Creation Time: 0828202617:03|ignored|||||",
    b"File Creation Time: 0828202625:03||||||",
))
def test_other_listed_footer_extension_still_rejects_invalid_shape(footer):
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    lines = _fixture("otherlisted.txt").splitlines()
    lines[-1] = footer
    _assert_failure("listing_directory_schema_mismatch", lambda: parse_nasdaq_directories(
        nasdaq_bytes=_fixture("nasdaqlisted.txt"), other_bytes=b"\n".join(lines) + b"\n", retrieved_at=_AT))


@pytest.mark.parametrize("symbol", ("PFD$", "PFD$A", "PFD$Z"))
def test_other_listed_preferred_symbol_is_preserved_and_never_becomes_common_stock(symbol):
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    lines = _fixture("otherlisted.txt").splitlines()
    lines.insert(1, f"{symbol}|Preferred fixture|N|PFDpA|N|100|N|PFD-A".encode())
    other = b"\n".join(lines) + b"\n"
    snapshot = parse_nasdaq_directories(
        nasdaq_bytes=_fixture("nasdaqlisted.txt"), other_bytes=other, retrieved_at=_AT)
    assert symbol in snapshot.other_listed.symbols
    assert symbol in snapshot.other_listed.rows
    assert snapshot.lookup("IBM")[0].listing_status == "active"
    for ticker in ("PFD", "PFDA", "PFD.A", "PFD-A"):
        assert [row.listing_status for row in snapshot.lookup(ticker)] == ["not_found", "not_found"]
    _assert_failure("listing_status_unresolved", lambda: snapshot.lookup(symbol))

    # A provider-specific identifier remains subject to duplicate detection.
    lines.insert(1, lines[1])
    _assert_failure("listing_directory_schema_mismatch", lambda: parse_nasdaq_directories(
        nasdaq_bytes=_fixture("nasdaqlisted.txt"), other_bytes=b"\n".join(lines) + b"\n", retrieved_at=_AT))


@pytest.mark.parametrize("symbol", ("$A", "PFD$$A", "PFD$AA", "PFD$1", "PFD*", "PFD@"))
def test_other_listed_does_not_admit_arbitrary_symbol_punctuation(symbol):
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    other = _fixture("otherlisted.txt").replace(b"IBM|", symbol.encode() + b"|", 1)
    _assert_failure("listing_directory_schema_mismatch", lambda: parse_nasdaq_directories(
        nasdaq_bytes=_fixture("nasdaqlisted.txt"), other_bytes=other, retrieved_at=_AT))


def test_act_preferred_symbol_grammar_does_not_expand_nasdaq_symbol_grammar():
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    nasdaq = _fixture("nasdaqlisted.txt").replace(b"AAPL|", b"PFD$A|", 1)
    _assert_failure("listing_directory_schema_mismatch", lambda: parse_nasdaq_directories(
        nasdaq_bytes=nasdaq, other_bytes=_fixture("otherlisted.txt"), retrieved_at=_AT))


def test_unknown_exchange_on_explicit_test_issue_is_excluded_not_a_live_listing():
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    lines = _fixture("otherlisted.txt").splitlines()
    lines.insert(1, b"TESTM|Test fixture|M|TESTM|N|100|Y|TESTM")
    snapshot = parse_nasdaq_directories(
        nasdaq_bytes=_fixture("nasdaqlisted.txt"), other_bytes=b"\n".join(lines) + b"\n", retrieved_at=_AT)
    assert "TESTM" in snapshot.other_listed.symbols
    assert "TESTM" not in snapshot.other_listed.rows
    assert [row.listing_status for row in snapshot.lookup("TESTM")] == ["not_found", "not_found"]
    assert snapshot.lookup("IBM")[0].primary_exchange == "XNYS"


@pytest.mark.parametrize(("exchange", "test_issue"), (("M", "N"), ("?", "Y"), ("MM", "Y"), ("", "Y")))
def test_unknown_exchange_exception_never_applies_to_live_or_malformed_issues(exchange, test_issue):
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    lines = _fixture("otherlisted.txt").splitlines()
    lines.insert(1, f"TESTM|Test fixture|{exchange}|TESTM|N|100|{test_issue}|TESTM".encode())
    _assert_failure("listing_directory_schema_mismatch", lambda: parse_nasdaq_directories(
        nasdaq_bytes=_fixture("nasdaqlisted.txt"), other_bytes=b"\n".join(lines) + b"\n", retrieved_at=_AT))


@pytest.mark.parametrize("component", ("nasdaqlisted.txt", "otherlisted.txt"))
def test_nasdaq_parser_rejects_a_component_with_zero_source_rows(component) -> None:
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    empty_component = b"\n".join(
        (
            _fixture(component).splitlines()[0],
            b"File Creation Time: 08282026|120000",
            b"",
        )
    )
    inputs = {
        "nasdaq_bytes": _fixture("nasdaqlisted.txt"),
        "other_bytes": _fixture("otherlisted.txt"),
    }
    inputs[
        "nasdaq_bytes" if component == "nasdaqlisted.txt" else "other_bytes"
    ] = empty_component

    _assert_failure(
        "listing_directory_schema_mismatch",
        lambda: parse_nasdaq_directories(**inputs, retrieved_at=_AT),
    )


def test_nasdaq_parser_counts_source_rows_before_excluding_test_symbols() -> None:
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    nasdaq = b"\n".join(
        (
            _fixture("nasdaqlisted.txt").splitlines()[0],
            b"TESTQ|Nasdaq test symbol|Q|Y|N|100|N|N",
            b"File Creation Time: 08282026|120000",
            b"",
        )
    )
    other = b"\n".join(
        (
            _fixture("otherlisted.txt").splitlines()[0],
            b"TESTN|NYSE test symbol|N|TESTN|N|100|Y|TESTN",
            b"File Creation Time: 08282026|120000",
            b"",
        )
    )

    snapshot = parse_nasdaq_directories(
        nasdaq_bytes=nasdaq,
        other_bytes=other,
        retrieved_at=_AT,
    )

    assert [row.listing_status for row in snapshot.lookup("MISS")] == [
        "not_found",
        "not_found",
    ]


@pytest.mark.parametrize(
    ("name", "mutate", "code"),
    (
        (
            "missing_footer",
            lambda body: body.split(b"File Creation Time:", 1)[0],
            "listing_directory_schema_mismatch",
        ),
        (
            "stale_file",
            lambda body: body.replace(b"08282026|120000", b"08272026|120000"),
            "listing_directory_stale",
        ),
        (
            "changed_header",
            lambda body: body.replace(b"Symbol|Security Name", b"Ticker|Security Name"),
            "listing_directory_schema_mismatch",
        ),
        (
            "invalid_ticker",
            lambda body: body.replace(b"AAPL|", b"BAD TICKER|", 1),
            "listing_directory_schema_mismatch",
        ),
        (
            "duplicate_symbol",
            lambda body: body.replace(
                b"File Creation Time:",
                b"AAPL|Apple Duplicate|Q|N|N|100|N|N\nFile Creation Time:",
            ),
            "listing_directory_schema_mismatch",
        ),
        (
            "trailing_data",
            lambda body: body + b"UNPARSED|DATA\n",
            "listing_directory_schema_mismatch",
        ),
    ),
)
def test_nasdaq_parser_rejects_incomplete_stale_or_drifted_files(
    name, mutate, code
) -> None:
    del name
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    _assert_failure(
        code,
        lambda: parse_nasdaq_directories(
            nasdaq_bytes=mutate(_fixture("nasdaqlisted.txt")),
            other_bytes=_fixture("otherlisted.txt"),
            retrieved_at=_AT,
        ),
    )


def test_nasdaq_parser_rejects_unknown_exchange_and_cross_file_duplicates() -> None:
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    unknown_exchange = _fixture("otherlisted.txt").replace(b"|N|IBM|", b"|?|IBM|")
    _assert_failure(
        "listing_directory_schema_mismatch",
        lambda: parse_nasdaq_directories(
            nasdaq_bytes=_fixture("nasdaqlisted.txt"),
            other_bytes=unknown_exchange,
            retrieved_at=_AT,
        ),
    )

    duplicate = _fixture("otherlisted.txt").replace(b"IBM|", b"AAPL|", 1)
    _assert_failure(
        "listing_directory_schema_mismatch",
        lambda: parse_nasdaq_directories(
            nasdaq_bytes=_fixture("nasdaqlisted.txt"),
            other_bytes=duplicate,
            retrieved_at=_AT,
        ),
    )


def test_nasdaq_parser_enforces_a_bounded_row_count() -> None:
    from src.security_lifecycle_listing_evidence import (
        MAX_NASDAQ_DIRECTORY_ROWS,
        parse_nasdaq_directories,
    )

    header = _fixture("nasdaqlisted.txt").splitlines()[0]
    rows = [
        f"T{index:06d}|Fixture {index}|Q|N|N|100|N|N".encode("ascii")
        for index in range(MAX_NASDAQ_DIRECTORY_ROWS + 1)
    ]
    oversized = b"\n".join([header, *rows, b"File Creation Time: 08282026|120000", b""])

    _assert_failure(
        "listing_directory_schema_mismatch",
        lambda: parse_nasdaq_directories(
            nasdaq_bytes=oversized,
            other_bytes=_fixture("otherlisted.txt"),
            retrieved_at=_AT,
        ),
    )


def test_nasdaq_parser_maps_all_approved_other_listed_exchanges() -> None:
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    other = b"\n".join(
        (
            _fixture("otherlisted.txt").splitlines()[0],
            b"AMX|American fixture|A|AMX|N|100|N|AMX",
            b"NYS|NYSE fixture|N|NYS|N|100|N|NYS",
            b"ARC|Arca fixture|P|ARC|N|100|N|ARC",
            b"BZX|Cboe fixture|Z|BZX|N|100|N|BZX",
            b"IEX|IEX fixture|V|IEX|N|100|N|IEX",
            b"File Creation Time: 08282026|120000",
            b"",
        )
    )
    snapshot = parse_nasdaq_directories(
        nasdaq_bytes=_fixture("nasdaqlisted.txt"),
        other_bytes=other,
        retrieved_at=_AT,
    )

    assert {
        ticker: snapshot.lookup(ticker)[0].primary_exchange
        for ticker in ("AMX", "NYS", "ARC", "BZX", "IEX")
    } == {
        "AMX": "XASE",
        "NYS": "XNYS",
        "ARC": "ARCX",
        "BZX": "BATS",
        "IEX": "IEXG",
    }


def test_nasdaq_parser_accepts_valid_status_codes_and_excludes_test_symbols() -> None:
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    header = _fixture("nasdaqlisted.txt").splitlines()[0]
    nasdaq = b"\n".join(
        (
            header,
            b"STATC|Combined status C|Q|N|C|100|N|N",
            b"STATJ|Combined status J|G|N|J|100|N|N",
            b"STATK|Combined status K|S|N|K|100|N|N",
            b"TESTQ|Nasdaq test symbol|Q|Y|N|100|N|N",
            b"File Creation Time: 08282026|120000",
            b"",
        )
    )
    other_header = _fixture("otherlisted.txt").splitlines()[0]
    other = b"\n".join(
        (
            other_header,
            b"TESTN|NYSE test symbol|N|TESTN|N|100|Y|TESTN",
            b"File Creation Time: 08282026|120000",
            b"",
        )
    )

    snapshot = parse_nasdaq_directories(
        nasdaq_bytes=nasdaq,
        other_bytes=other,
        retrieved_at=_AT,
    )

    statuses = [
        snapshot.lookup(ticker)[0].listing_status
        for ticker in ("STATC", "STATJ", "STATK")
    ]
    assert statuses == [
        "active",
        "active",
        "active",
    ]
    assert [row.listing_status for row in snapshot.lookup("TESTQ")] == [
        "not_found",
        "not_found",
    ]
    assert [row.listing_status for row in snapshot.lookup("TESTN")] == [
        "not_found",
        "not_found",
    ]


def test_nasdaq_parser_rejects_a_file_dated_after_the_exchange_local_day() -> None:
    from src.security_lifecycle_listing_evidence import parse_nasdaq_directories

    _assert_failure(
        "listing_directory_stale",
        lambda: parse_nasdaq_directories(
            nasdaq_bytes=_fixture("nasdaqlisted.txt"),
            other_bytes=_fixture("otherlisted.txt"),
            retrieved_at="2026-08-28T02:00:00Z",
        ),
    )


def test_massive_parser_requires_explicit_intent_and_normalizes_inactive_date() -> None:
    record = _massive_record(
        _fixture("massive-inactive.json"), "OLD", expected_active=False
    )

    assert record.listing_status == "inactive"
    assert record.delisted_utc == "2026-08-01"
    assert record.source_as_of == _AT
    assert record.provider_last_updated_utc == "2026-08-28T12:00:00Z"
    assert (
        record.source_document_sha256
        == hashlib.sha256(_fixture("massive-inactive.json")).hexdigest()
    )


def test_massive_parser_accepts_live_rfc3339_nanoseconds_without_rewriting_body() -> None:
    body = _fixture("massive-active-nanoseconds.json")

    record = _massive_record(body, "AAPL", expected_active=True)

    assert record.provider_last_updated_utc == "2026-08-28T06:10:12Z"
    assert record.source_document_sha256 == hashlib.sha256(body).hexdigest()


@pytest.mark.parametrize("fraction_length", range(1, 10))
def test_massive_parser_accepts_each_supported_rfc3339_fraction_length(
    fraction_length: int,
) -> None:
    payload = json.loads(_fixture("massive-active-nanoseconds.json"))
    fraction = "123456789"[:fraction_length]
    payload["results"][0]["last_updated_utc"] = (
        f"2026-08-28T06:10:12.{fraction}Z"
    )
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")

    record = _massive_record(body, "AAPL", expected_active=True)

    assert record.provider_last_updated_utc == "2026-08-28T06:10:12Z"
    assert record.source_document_sha256 == hashlib.sha256(body).hexdigest()


def test_massive_parser_rejects_more_than_nine_rfc3339_fraction_digits() -> None:
    payload = json.loads(_fixture("massive-active-nanoseconds.json"))
    payload["results"][0]["last_updated_utc"] = "2026-08-28T06:10:12.1234567890Z"
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")

    _assert_failure(
        "listing_status_unresolved",
        lambda: _massive_record(body, "AAPL", expected_active=True),
    )


def test_massive_parser_returns_one_not_found_record_for_an_empty_exact_lookup() -> None:
    body = b'{"results":[],"status":"OK","request_id":"fixture-empty"}'
    record = _massive_record(body, "MISS", expected_active=True)

    assert record.ticker == "MISS"
    assert record.listing_status == "not_found"
    assert record.expected_active is True
    assert record.snapshot_complete is True
    assert record.source_document_sha256 == hashlib.sha256(body).hexdigest()


@pytest.mark.parametrize(
    ("mutation", "code"),
    (
        (
            lambda payload: payload["results"][0].pop("delisted_utc"),
            "listing_status_unresolved",
        ),
        (
            lambda payload: payload["results"][0].__setitem__(
                "delisted_utc", "2026-08-29T00:00:00Z"
            ),
            "listing_status_unresolved",
        ),
        (
            lambda payload: payload["results"][0].__setitem__("ticker", "OTHER"),
            "listing_status_unresolved",
        ),
        (
            lambda payload: payload.__setitem__("next_url", "https://secret.example"),
            "listing_status_unresolved",
        ),
        (
            lambda payload: payload["results"][0].__setitem__("cik", "not-a-cik"),
            "listing_status_unresolved",
        ),
        (
            lambda payload: payload["results"][0].__setitem__(
                "last_updated_utc", "secret-provider-timestamp"
            ),
            "listing_status_unresolved",
        ),
        (
            lambda payload: payload["results"][0].__setitem__(
                "composite_figi", "INVALID"
            ),
            "listing_status_unresolved",
        ),
        (
            lambda payload: payload["results"][0].__setitem__("active", True),
            "listing_status_unresolved",
        ),
        (
            lambda payload: payload["results"][0].__setitem__("market", "otc"),
            "listing_status_unresolved",
        ),
        (
            lambda payload: payload["results"].append(dict(payload["results"][0])),
            "listing_status_unresolved",
        ),
    ),
)
def test_massive_parser_rejects_ambiguous_or_contradictory_inactive_rows(
    mutation, code
) -> None:
    payload = json.loads(_fixture("massive-inactive.json"))
    mutation(payload)
    body = json.dumps(payload, separators=(",", ":")).encode()

    _assert_failure(
        code,
        lambda: _massive_record(body, "OLD", expected_active=False),
    )


@pytest.mark.parametrize(
    "body",
    (
        b"not-json secret-provider-surplus",
        b"[]",
        b'{"status":"ERROR","results":[]}',
        b'{"status":"OK","results":"not-a-list"}',
    ),
)
def test_massive_parser_closes_malformed_payloads_without_retaining_content(
    body,
) -> None:
    from src.security_lifecycle_listing_evidence import ListingEvidenceFailure

    with pytest.raises(ListingEvidenceFailure) as captured:
        _massive_record(body, "OLD", expected_active=False)
    assert captured.value.code == "listing_status_unresolved"
    assert "secret-provider-surplus" not in repr(captured.value)
    assert captured.value.__cause__ is None
    assert captured.value.__context__ is None


class FakeListingTransport:
    def __init__(self, payloads: dict[object, ListingHttpPayload | Exception]) -> None:
        self.payloads = dict(payloads)
        self.calls: list[object] = []
        self.closed = False

    def fetch_nasdaq(self, source_url: str, *, budget: ListingRequestBudget):
        self.calls.append(source_url)
        budget.reserve_nasdaq_request(source_url)
        value = self.payloads[source_url]
        if isinstance(value, Exception):
            raise value
        budget.record_nasdaq_body(len(value.body))
        return value

    def fetch_massive_ticker(
        self,
        ticker: str,
        *,
        expected_active: bool,
        market: str,
        api_key: str,
        budget: ListingRequestBudget,
    ):
        del api_key
        identity = (ticker, expected_active, market)
        self.calls.append(identity)
        budget.reserve_massive_request(identity)
        value = self.payloads[identity]
        if isinstance(value, Exception):
            raise value
        budget.record_massive_body(len(value.body))
        return value

    def diagnostics(self, budget: ListingRequestBudget):
        return budget.diagnostics()

    def close(self) -> None:
        self.closed = True


class SurplusDiagnosticTransport(FakeListingTransport):
    @staticmethod
    def diagnostics(_budget: ListingRequestBudget):
        return {"api_key": "secret-provider-surplus"}


def _payload(
    source_url: str,
    body: bytes,
    content_type: str,
    *,
    retrieved_at: str = _AT,
) -> ListingHttpPayload:
    return ListingHttpPayload(
        source_url=source_url,
        retrieved_at=retrieved_at,
        status_code=200,
        content_type=content_type,
        body=body,
    )


def _session_payloads() -> dict[object, ListingHttpPayload | Exception]:
    empty_stocks = b'{"results":[],"status":"OK","request_id":"empty-stocks"}'
    return {
        NASDAQ_LISTED_URL: _payload(
            NASDAQ_LISTED_URL, _fixture("nasdaqlisted.txt"), "text/plain"
        ),
        OTHER_LISTED_URL: _payload(
            OTHER_LISTED_URL, _fixture("otherlisted.txt"), "text/plain"
        ),
        ("OTCM", True, "stocks"): _payload(
            _massive_url("OTCM", True, "stocks"),
            empty_stocks,
            "application/json",
        ),
        ("OTCM", True, "otc"): _payload(
            _massive_url("OTCM", True, "otc"),
            _fixture("massive-otc.json"),
            "application/json",
        ),
        ("OLD", False, "stocks"): _payload(
            _massive_url("OLD", False, "stocks"),
            _fixture("massive-inactive.json"),
            "application/json",
        ),
    }


def test_listing_session_is_lazy_reuses_snapshot_and_memoizes_massive_lookup() -> None:
    from src.security_lifecycle_listing_evidence import ListingAuthoritySession

    transport = FakeListingTransport(_session_payloads())
    session = ListingAuthoritySession(
        transport=transport,
        budget=ListingRequestBudget.lifecycle(),
        retrieved_at=_AT,
        massive_api_key="fixture-key",
    )
    assert transport.calls == []

    first = session.lookup(
        context=_context("AAPL"),
        candidate_tickers=("OTCM",),
        require_explicit_inactive=False,
    )
    second = session.lookup(
        context=_context("AAPL"),
        candidate_tickers=("OTCM",),
        require_explicit_inactive=False,
    )

    assert transport.calls == [
        NASDAQ_LISTED_URL,
        OTHER_LISTED_URL,
        ("OTCM", True, "stocks"),
        ("OTCM", True, "otc"),
    ]
    assert first.evidence == second.evidence
    assert first.diagnostics == {
        "massive_body_bytes": 256,
        "massive_request_count": 2,
        "nasdaq_body_bytes": len(_fixture("nasdaqlisted.txt"))
        + len(_fixture("otherlisted.txt")),
        "nasdaq_request_count": 2,
    }
    assert [
        (row.adapter, json.loads(row.excerpt)["listing_status"])
        for row in first.evidence
    ] == [
        ("nasdaq_symbol_directory", "not_found"),
        ("nasdaq_symbol_directory", "not_found"),
        ("massive_reference", "not_found"),
        ("massive_reference", "active"),
    ]
    assert {fact.fact_type for fact in first.facts} == {
        "destination_venue",
        "issuer_cik",
        "security_class",
        "successor_ticker",
    }

    session.close()
    assert transport.closed is True


def test_listing_session_uses_each_transport_payload_retrieval_timestamp() -> None:
    from src.security_lifecycle_listing_evidence import ListingAuthoritySession

    payloads = _session_payloads()
    timestamps = {
        NASDAQ_LISTED_URL: "2026-08-28T21:01:00Z",
        OTHER_LISTED_URL: "2026-08-28T21:02:00Z",
        ("OTCM", True, "stocks"): "2026-08-28T21:03:00Z",
        ("OTCM", True, "otc"): "2026-08-28T21:04:00Z",
    }
    for identity, retrieved_at in timestamps.items():
        payload = payloads[identity]
        assert isinstance(payload, ListingHttpPayload)
        payloads[identity] = _payload(
            payload.source_url,
            payload.body,
            payload.content_type,
            retrieved_at=retrieved_at,
        )
    session = ListingAuthoritySession(
        transport=FakeListingTransport(payloads),
        budget=ListingRequestBudget.lifecycle(),
        retrieved_at="2026-08-28T21:59:00Z",
        massive_api_key="fixture-key",
    )

    result = session.lookup(
        context=_context("AAPL"),
        candidate_tickers=("OTCM",),
        require_explicit_inactive=False,
    )

    assert {row.source_url: row.retrieved_at for row in result.evidence} == {
        payloads[identity].source_url: retrieved_at
        for identity, retrieved_at in timestamps.items()
    }
    assert {
        json.loads(row.excerpt)["source_as_of"]
        for row in result.evidence
        if row.adapter == "massive_reference"
    } == {
        "2026-08-28T21:03:00Z",
        "2026-08-28T21:04:00Z",
    }


@pytest.mark.parametrize("component", (NASDAQ_LISTED_URL, OTHER_LISTED_URL))
def test_listing_session_validates_each_nasdaq_payload_retrieval_timestamp(
    component,
) -> None:
    from src.security_lifecycle_listing_evidence import ListingAuthoritySession

    payloads = _session_payloads()
    payload = payloads[component]
    assert isinstance(payload, ListingHttpPayload)
    payloads[component] = _payload(
        payload.source_url,
        payload.body,
        payload.content_type,
        retrieved_at="invalid-provider-timestamp",
    )
    session = ListingAuthoritySession(
        transport=FakeListingTransport(payloads),
        budget=ListingRequestBudget.lifecycle(),
        retrieved_at=_AT,
        massive_api_key=None,
    )

    result = session.lookup(
        context=_context("AAPL"),
        candidate_tickers=("AAPL",),
        require_explicit_inactive=False,
    )

    assert result.evidence == ()
    assert result.blockers == (
        "listing_status_unresolved",
        "massive_credential_missing",
    )
    assert "invalid-provider-timestamp" not in repr(result)


def test_listing_evidence_uses_exact_canonical_excerpt_bytes_and_cited_spans() -> None:
    from src.security_lifecycle_listing_evidence import ListingAuthoritySession

    transport = FakeListingTransport(_session_payloads())
    session = ListingAuthoritySession(
        transport=transport,
        budget=ListingRequestBudget.lifecycle(),
        retrieved_at=_AT,
        massive_api_key=None,
    )
    result = session.lookup(
        context=_context("AAPL"),
        candidate_tickers=("AAPL",),
        require_explicit_inactive=False,
    )

    assert len(result.evidence) == 1
    evidence = result.evidence[0]
    assert evidence.excerpt == (
        '{"authority":"nasdaq_trader","composite_figi":null,"delisted_utc":null,'
        '"directory":"nasdaq_listed","expected_active_state":true,"issuer_cik":null,'
        '"listing_status":"active","market":"stocks",'
        '"primary_exchange":"XNAS","provider_last_updated_utc":null,'
        '"security_type":null,"snapshot_complete":true,"source_as_of":"2026-08-28",'
        '"ticker":"AAPL"}'
    )
    encoded = evidence.excerpt.encode()
    assert evidence.content_sha256 == hashlib.sha256(encoded).hexdigest()
    assert (
        evidence.source_document_sha256
        == hashlib.sha256(_fixture("nasdaqlisted.txt")).hexdigest()
    )
    assert evidence.source_locator == {
        "adapter_version": "listing-authority-v1",
        "adapter": "nasdaq_symbol_directory",
        "authority": "nasdaq_trader",
        "candidate_ticker": "AAPL",
        "composite_figi": None,
        "delisted_utc": None,
        "directory": "nasdaq_listed",
        "expected_active_state": True,
        "issuer_cik": None,
        "listing_status": "active",
        "locator_kind": "listing_directory_snapshot",
        "market": "stocks",
        "primary_exchange": "XNAS",
        "provider_last_updated_utc": None,
        "security_type": None,
        "snapshot_complete": True,
        "source_as_of": "2026-08-28",
        "source_document_sha256": evidence.source_document_sha256,
    }
    assert evidence.source_published_at == "2026-08-28T12:00:00"
    assert {fact.fact_type: fact.normalized_value for fact in result.facts} == {
        "source_ticker": "AAPL",
        "source_venue": "NASDAQ",
    }
    for fact in result.facts:
        assert (fact.source_span_start, fact.source_span_end) == (0, len(encoded))
        assert fact.cited_text_sha256 == evidence.content_sha256


@pytest.mark.parametrize(
    ("failure", "expected"),
    (
        (
            ListingTransportFailure("massive_api_key_missing"),
            "massive_credential_missing",
        ),
        (ListingTransportFailure("massive_unauthorized"), "massive_access_denied"),
        (ListingTransportFailure("massive_rate_limited"), "massive_rate_limited"),
        (
            ListingTransportFailure("massive_transport_unavailable"),
            "massive_reference_unavailable",
        ),
    ),
)
def test_listing_session_maps_massive_failures_to_closed_secret_free_blockers(
    failure, expected
) -> None:
    from src.security_lifecycle_listing_evidence import ListingAuthoritySession

    payloads = _session_payloads()
    payloads[("OLD", False, "stocks")] = failure
    transport = FakeListingTransport(payloads)
    session = ListingAuthoritySession(
        transport=transport,
        budget=ListingRequestBudget.lifecycle(),
        retrieved_at=_AT,
        massive_api_key="fixture-key",
    )

    result = session.lookup(
        context=_context("OLD"),
        candidate_tickers=("OLD",),
        require_explicit_inactive=True,
    )

    assert result.blockers == (expected,)
    assert all(type(value) is int for value in result.diagnostics.values())
    assert "fixture-key" not in repr(result)


@pytest.mark.parametrize(
    ("context_ticker", "candidate_ticker"),
    (("OLD", "OLD"), ("OLD", "NEXT")),
    ids=("source-candidate", "successor-candidate"),
)
def test_listing_session_maps_massive_parser_failures_to_component_blocker(
    context_ticker,
    candidate_ticker,
) -> None:
    from src.security_lifecycle_listing_evidence import ListingAuthoritySession

    payloads = _session_payloads()
    payloads[(candidate_ticker, True, "stocks")] = _payload(
        _massive_url(candidate_ticker, True, "stocks"),
        b'{"results":"secret-provider-surplus","status":"OK"}',
        "application/json",
    )
    transport = FakeListingTransport(payloads)
    session = ListingAuthoritySession(
        transport=transport,
        budget=ListingRequestBudget.lifecycle(),
        retrieved_at=_AT,
        massive_api_key="fixture-key",
    )

    result = session.lookup(
        context=_context(context_ticker),
        candidate_tickers=(candidate_ticker,),
        require_explicit_inactive=False,
    )

    assert result.blockers == ("massive_reference_unavailable",)
    assert (candidate_ticker, True, "stocks") in transport.calls
    assert "secret-provider-surplus" not in repr(result)


def test_listing_session_requires_massive_credentials_only_when_fallback_is_needed() -> None:
    from src.security_lifecycle_listing_evidence import ListingAuthoritySession

    transport = FakeListingTransport(_session_payloads())
    session = ListingAuthoritySession(
        transport=transport,
        budget=ListingRequestBudget.lifecycle(),
        retrieved_at=_AT,
        massive_api_key=None,
    )

    nasdaq_result = session.lookup(
        context=_context("AAPL"),
        candidate_tickers=("AAPL",),
        require_explicit_inactive=False,
    )
    fallback_result = session.lookup(
        context=_context("AAPL"),
        candidate_tickers=("OTCM",),
        require_explicit_inactive=False,
    )

    assert nasdaq_result.blockers == ()
    assert fallback_result.blockers == ("massive_credential_missing",)
    assert transport.calls == [NASDAQ_LISTED_URL, OTHER_LISTED_URL]


def test_listing_session_applies_explicit_inactive_intent_to_the_queried_candidate() -> None:
    from src.security_lifecycle_listing_evidence import ListingAuthoritySession

    transport = FakeListingTransport(_session_payloads())
    session = ListingAuthoritySession(
        transport=transport,
        budget=ListingRequestBudget.lifecycle(),
        retrieved_at=_AT,
        massive_api_key="fixture-key",
    )

    result = session.lookup(
        context=_context("AAPL"),
        candidate_tickers=("OLD",),
        require_explicit_inactive=True,
    )

    assert ("OLD", False, "stocks") in transport.calls
    assert [
        json.loads(row.excerpt)["listing_status"]
        for row in result.evidence
        if row.adapter == "massive_reference"
    ] == ["inactive"]


def test_listing_session_diagnostics_are_derived_only_from_the_bounded_budget() -> None:
    from src.security_lifecycle_listing_evidence import ListingAuthoritySession

    transport = SurplusDiagnosticTransport(_session_payloads())
    session = ListingAuthoritySession(
        transport=transport,
        budget=ListingRequestBudget.lifecycle(),
        retrieved_at=_AT,
        massive_api_key=None,
    )

    result = session.lookup(
        context=_context("AAPL"),
        candidate_tickers=("AAPL",),
        require_explicit_inactive=False,
    )

    assert result.diagnostics == {
        "massive_body_bytes": 0,
        "massive_request_count": 0,
        "nasdaq_body_bytes": len(_fixture("nasdaqlisted.txt"))
        + len(_fixture("otherlisted.txt")),
        "nasdaq_request_count": 2,
    }
    assert "secret-provider-surplus" not in repr(result)
