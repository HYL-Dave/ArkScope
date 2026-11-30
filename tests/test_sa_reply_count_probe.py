"""The diagnostic reports count hints, never claims that they are totals."""

import json

from tests.test_sa_comment_thread_structure import row, run_dom, thread


SCRIPT = "tests/sa_comment_acceptance/inspect_reply_counts.js"


def test_reply_count_probe_distinguishes_plain_label_and_numeric_hints():
    root = row("PRIVATE_AUTHOR", "2026-08-24T09:50:00", "PRIVATE_BODY See More Replies (123)")
    html = thread(root, footer=True) + thread(root, footer=True).replace(
        "<button>See More Replies", '<button data-reply-count="14" title="PRIVATE_TITLE" data-private_name="hidden">See More Replies (7)')
    result = run_dom(html, SCRIPT)
    assert result["unchanged"] and result["sideEffects"] == 0 and not result["printed"]
    report = result["result"]
    assert report["reply_footers"] == 2
    assert report["items"][0]["label_recognized"]
    assert report["items"][0]["label_count"] is None
    assert report["items"][1]["label_count"] == 7
    assert report["items"][1]["numeric_count_attributes"] == [{"name":"data-reply-count", "value":14}]
    assert "private" not in json.dumps(report).lower()


def test_reply_count_probe_is_bounded_and_article_scoped():
    html = thread(row("PRIVATE", "2026-08-24", "PRIVATE"), footer=True) * 100
    report = run_dom(html, SCRIPT)["result"]
    assert len(report["items"]) == 24 and report["omitted_footers"] == 76
    assert len(json.dumps(report)) < 32768
    assert run_dom(html, SCRIPT, article_id="999")["result"] == {"error":"not_pilot_article"}
