import json
import sqlite3

import pytest

from src.lifecycle_investigation.adoption import validated_read
from src.lifecycle_journal_codec import canonical_json, digest_json
from tests.lifecycle_archive_fixture import archived_decision
from tests.test_ticker_identity_history import damage_saved_rows


@pytest.mark.parametrize("change", ["payload_digest", "source_digest", "source_text"])
def test_current_adoption_rejects_changed_source_or_capture_digest(tmp_path, change):
    c = archived_decision(tmp_path, "scheduled")
    with sqlite3.connect(c["profile"]) as conn:
        material = json.loads(conn.execute("SELECT payload_json FROM lifecycle_investigation_sources").fetchone()[0])
        if change == "source_digest":
            material["text_sha256"] = "0" * 64
        elif change == "source_text":
            material["text"] += "\nContrary new material."
        digest = "0" * 64 if change == "payload_digest" else digest_json(material)
        damage_saved_rows(conn, "lifecycle_investigation_sources",
            "UPDATE lifecycle_investigation_sources SET payload_json=?,payload_sha256=?", (canonical_json(material), digest))
    with pytest.raises(ValueError, match="investigation_integrity|source_integrity"):
        validated_read(c["profile"], c["run_id"])
    assert "OLD" in c["sources"]()


@pytest.mark.parametrize("supplied", [[], ["source-999:p1"], None])
def test_current_adoption_requires_citations_from_the_recorded_model_context(tmp_path, supplied):
    c = archived_decision(tmp_path, "scheduled")
    with sqlite3.connect(c["profile"]) as conn:
        ordinal, raw = conn.execute("SELECT ordinal,payload_json FROM lifecycle_investigation_steps WHERE kind='model_request' ORDER BY ordinal DESC LIMIT 1").fetchone()
        material = json.loads(raw)
        material["supplied_passages"] = supplied
        damage_saved_rows(conn, "lifecycle_investigation_steps",
            "UPDATE lifecycle_investigation_steps SET payload_json=?,payload_sha256=? WHERE ordinal=?",
            (canonical_json(material), digest_json(material), ordinal))
    with pytest.raises(ValueError, match="investigation_integrity"):
        validated_read(c["profile"], c["run_id"])
    assert "OLD" in c["sources"]()
