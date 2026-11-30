"""Bounded, read-only pages of retained answers, including rejected answers."""

import json
import sqlite3

from src.sa.article_review_completion import CompletionFeedback, CompletionMeta, restore_response
from src.sa.article_review_reader import (
    _Evidence, _Gap, _KEY, _bounded, _failure, _need, _open, _page, _pagination, _snapshot, _state_checkpoint,
)
from src.sa.article_review_store import BatchManifest
from src.tools.retained_read_results import content_id, page_integer


def completion_reference(step):
    rounds = step.get("completion_rounds", [])
    if not rounds:
        return None
    _need(type(rounds) is list and len(rounds) <= 3, "evidence_unavailable")
    return dict(unit_id=step["unit_id"], round_count=len(rounds), stop=step.get("completion_stop"))


def read_completion(db_path, *, batch_id, unit_id, round=0, text_offset=0, text_limit=1000,
                    snapshot_id=None, assets=None, full=False, source_ref=None, article_body=False, image_ref=None):
    prefix, snapshot = "sa_article_review_completion", None
    try:
        _page(0, 1, snapshot_id, text_offset=text_offset)
        _need(type(batch_id) is str and _KEY.fullmatch(batch_id)
              and type(unit_id) is str and _KEY.fullmatch(unit_id)
              and page_integer(round) and round <= 2
              and page_integer(text_limit, minimum=1) and text_limit <= 4000, "parameters_invalid")
        with _open(db_path) as conn:
            evidence = _Evidence(conn, assets=assets)
            evidence.root(batch_id)
            state, _ = _state_checkpoint(conn, batch_id)
            steps = [(key, step) for key, step in state["steps"].items()
                     if step.get("unit_id") == unit_id and key.split(":", 1)[0] in {"dossier", "comparison"}]
            _need(len(steps) == 1, "evidence_unavailable")
            key, step = steps[0]
            ref = completion_reference(step)
            _need(ref is not None and round < ref["round_count"], "evidence_unavailable")
            entry = step["completion_rounds"][round]
            refs = evidence.refs("batch", entry["batch_id"])
            record = json.loads(evidence.blob(refs, entry["sha256"]))
            _need(record["schema_version"] == 1 and record["batch_id"] == entry["batch_id"]
                  and record["unit_id"] == unit_id and record["status"] == entry["status"]
                  and record["status"] in {"validated", "failed"}
                  and record["request_sha256"] == entry["request_sha256"], "evidence_unavailable")
            meta = CompletionMeta.model_validate(record["completion"])
            _need(meta.round == round == entry["round"], "evidence_unavailable")
            batch = conn.execute("SELECT manifest_sha256 FROM sa_article_review_batches WHERE batch_id=?",
                                 (entry["batch_id"],)).fetchone()
            _need(batch is not None, "evidence_unavailable")
            manifest = BatchManifest.model_validate_json(evidence.blob(refs, batch[0]))
            evidence.check_identity(manifest, digest=batch[0], owner_type="batch", owner_id=entry["batch_id"])
            unit = next((u for u in manifest.units if u.unit_id == unit_id), None)
            _need(unit is not None and unit.stage == key.split(":", 1)[0], "evidence_unavailable")
            frozen = json.loads(evidence.blob(refs, unit.input.digest))
            _need(frozen["parent_batch_id"] == batch_id, "evidence_unavailable")
            _need(set(record["bodies"]) <= {"raw_json", "visible_output"}, "evidence_unavailable")
            response = dict(record["response"], raw_json=None, visible_output=None)
            for field, body in record["bodies"].items():
                _need(body["kind"] == "output", "evidence_unavailable")
                response[field] = evidence.blob(refs, body["digest"]).decode("utf-8")
            response = restore_response(response)
            feedback = (CompletionFeedback.model_validate_json(json.dumps(record["feedback"]))
                        if record["feedback"] is not None else None)
            text = response.visible_output
            _need(text is not None or response.status in {"refused", "incomplete", "failed"}, "evidence_unavailable")
            snapshot = content_id(["completion-answer-v1", batch_id, unit_id, entry, ref, record])
            _snapshot(snapshot_id, snapshot)
            _need(not article_body or source_ref is not None, "parameters_invalid")
            _need(image_ref is None or article_body and type(image_ref) is str and _KEY.fullmatch(image_ref), "parameters_invalid")
            if source_ref is not None:
                from src.sa.article_review_answer_source import answer_source
                _need(snapshot_id == snapshot, "snapshot_required")
                value = answer_source(evidence, refs, frozen, unit, source_ref, article_body=article_body, image_ref=image_ref)
                key = "image" if image_ref is not None else "saved_article" if article_body else "source"
                return {"status": "ok", "snapshot_id": snapshot, key: value}
            diagnostic = response.diagnostics.model_dump(mode="json") if response.diagnostics else None
            from src.sa.article_review_failure_view import failure_category
            result = dict(status="ok", provider="seeking_alpha", retrieval="stored",
                batch_id=batch_id, unit_id=unit_id, stage=unit.stage, round=round, completion=ref,
                answer_status=record["status"], response_status=response.status,
                body_status="retained" if text is not None else "absent", request_sha256=entry["request_sha256"],
                model=response.provenance.model, usage=response.usage.model_dump(mode="json"),
                failure=response.failure.model_dump(mode="json", exclude_none=True) if response.failure else None,
                failure_category=failure_category(response.failure, diagnostics=diagnostic),
                feedback=feedback.model_dump(mode="json") if feedback else None,
                decision_changes=record.get("decision_changes"),
                corrections=diagnostic["corrections"][:8] if diagnostic else [],
                correction_count=len(diagnostic["corrections"]) if diagnostic else 0,
                text=text if full else text[text_offset:text_offset + text_limit] if text is not None else None,
                text_pagination=_pagination(len(text), text_offset, text_limit) if not full and text is not None else None,
                snapshot_id=snapshot)
            if full and text:
                from src.sa.article_review_answer_source import answer_source
                try:
                    result["reference_ids"], result["source_articles"] = answer_source(
                        evidence, refs, frozen, unit, None, with_origins=True)
                except (_Gap, ValueError, TypeError, KeyError, OSError):
                    # An unavailable reference must not hide the retained raw answer.
                    result["reference_ids"] = []
            return result if full else _bounded(prefix, result)
    except _Gap as exc:
        return _failure(prefix, str(exc), batch_id=batch_id, snapshot_id=snapshot)
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
        return _failure(prefix, "evidence_unavailable", batch_id=batch_id, snapshot_id=snapshot)
