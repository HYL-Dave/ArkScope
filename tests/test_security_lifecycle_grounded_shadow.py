"""The archived evaluation manifest still describes its original synthetic inputs."""

from __future__ import annotations

import json
from pathlib import Path


_FIXTURES = Path(__file__).parent / "fixtures"
_MANIFEST = _FIXTURES / "security_lifecycle_grounded_shadow.json"
_LEGACY = _FIXTURES / "security_lifecycle_legacy_37.json"


def _payload(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_shadow_manifest_binds_reviewed_case_identity_and_discloses_a_to_b_n1():
    manifest = _payload(_MANIFEST)
    legacy_rows = _payload(_LEGACY)["rows"]
    actual = {
        (
            row["ticker"],
            row["cik"],
            row["source_ref"],
            row["evidence_url"],
            row["event_type"],
        )
        for row in legacy_rows
    }
    for ticker, case in manifest["cases"].items():
        for row in case["snapshot_rows"]:
            assert (
                ticker,
                row["cik"],
                row["source_ref"],
                row["evidence_url"],
                row["event_type"],
            ) in actual

    assert manifest["source_text_provenance"] == (
        "synthetic_source_shape_not_captured_provider_bytes"
    )
    assert manifest["market_snapshot_provenance"] == (
        "synthetic_ibkr_contract_shape"
    )
    assert manifest["listing_snapshot_provenance"] == (
        "synthetic_nasdaq_directory_shape"
    )
    assert all(case["listing_snapshot"] for case in manifest["cases"].values())
    assert manifest["network_calls"] == 0
    assert manifest["historical_a_to_b_coverage"] == 1
    assert [
        ticker
        for ticker, case in manifest["cases"].items()
        if case["historical_identity_change"]
    ] == ["HAPN"]
