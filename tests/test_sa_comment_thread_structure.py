"""DOM membership, distinct from mention-inferred reply targets."""

import json
import subprocess

import pytest

from tests.test_sa_extension_reconciliation_flow import ROOT


def row(name, date, text, *, reply=False):
    return (
        '<div class="flex border-t-share-separator-thin print:block'
        + (' pl-52' if reply else '')
        + f'"><a href="/user/{name}">{name}</a><time datetime="{date}">{date}</time>'
        + f'<div class="break-words">{text}</div></div>'
    )


def thread(root, *replies, footer=False):
    return '<div>' + root + '<div class="print:block">' + ''.join(
        '<div>' + reply + '</div>' for reply in replies
    ) + ('<div class="mb-18 ml-52"><button>See More Replies</button></div>' if footer else '') + '</div></div>'


def run_dom(html, script_path, *, article_id="9500129", after="null"):
    script = r"""
      const fs=require('node:fs'), {JSDOM}=require('jsdom');
      const input=JSON.parse(fs.readFileSync(0,'utf8'));
      const w=new JSDOM(input.html,{url:'https://seekingalpha.com/alpha-picks/articles/'+input.article_id,
        runScripts:'outside-only'}).window;
      Object.defineProperty(w.HTMLElement.prototype,'innerText',{get(){return this.textContent || '';}});
      let sideEffects=0, printed=[];
      w.console.log=(...args)=>printed.push(args);
      for(const name of ['click','scrollIntoView']) w.HTMLElement.prototype[name]=()=>{sideEffects++;};
      for(const name of ['fetch','scrollBy','scrollTo']) w[name]=()=>{sideEffects++;};
      w.XMLHttpRequest.prototype.open=()=>{sideEffects++;};
      w.Storage.prototype.setItem=()=>{sideEffects++;};
      const before=w.document.documentElement.outerHTML;
      const result=w.eval(fs.readFileSync(input.script_path,'utf8'));
      process.stdout.write(JSON.stringify({result, printed, sideEffects,
        unchanged:before===w.document.documentElement.outerHTML, after:w.eval(input.after)}));
    """
    run = subprocess.run(
        ["node", "-e", script], input=json.dumps(dict(html=html, script_path=script_path,
                                                     article_id=article_id, after=after)),
        cwd=ROOT, text=True, capture_output=True, check=True, timeout=10,
    )
    return json.loads(run.stdout)


def test_thread_probe_is_passive_bounded_and_content_free():
    root = row("PRIVATE_NAME", "2026-08-24T09:50:00", "PRIVATE COMMENT")
    reply = row("PRIVATE_REPLY", "2026-08-25T09:38:00", "@PRIVATE_NAME PRIVATE BODY", reply=True)
    html = '<article>PRIVATE TITLE</article>' + thread(root, reply, footer=True) * 300
    result = run_dom(html, "tests/sa_comment_acceptance/inspect_thread_groups.js")
    report = result["result"]
    assert result["sideEffects"] == 0 and result["unchanged"]
    assert report["article_id"] == "9500129" and report["comment_rows"] == 600
    assert 1 <= len(report["samples"]) <= 24
    assert report["omitted_rows"] == 600 - len(report["samples"])
    assert len(json.dumps(report).encode()) < 32768
    assert "PRIVATE" not in json.dumps(report)
    assert result["printed"] == [["[SA] threadGroups", json.dumps(report, separators=(",", ":"))]]
    reply_sample = report["samples"][1]
    assert reply_sample["row_index"] == 1
    assert reply_sample["row_flags"] == ["row", "reply_indent", "print_block"]
    assert reply_sample["ancestors"][0]["child_count"] == 1
    assert reply_sample["ancestors"][1]["flags"] == ["print_block"]
    assert reply_sample["ancestors"][2]["children"][0]["row_index"] == 0


def test_thread_probe_rejects_other_articles_and_has_no_row_text_fallback():
    script = "tests/sa_comment_acceptance/inspect_thread_groups.js"
    assert run_dom("<body></body>", script, article_id="999")["result"] == {"error": "not_pilot_article"}
    result = run_dom(row("private", "bad", "Aug 25, 2026, 9:38 AM"), script)["result"]
    assert result["samples"][0]["date"] is None


def test_thread_probe_includes_one_sample_of_other_dom_shapes():
    root = row("root", "2026-08-24T09:50:00", "Root content")
    reply = row("reply", "2026-08-25T09:38:00", "Reply content", reply=True)
    standalone = row("standalone", "2026-08-01T00:00:00", "Other shape")
    html = thread(root, reply) * 30 + '<section>' + standalone + '</section>'
    report = run_dom(html, "tests/sa_comment_acceptance/inspect_thread_groups.js")["result"]
    assert any(sample["row_index"] == 60 for sample in report["samples"])


def captured(html):
    return run_dom(html, "extensions/sa_alpha_picks/scrape_comments.js")["result"]["comments"]


def observed_thread():
    # Same container shape as the retained 9500139 passive Firefox export;
    # dates follow the operator's 9500129 screenshots, prose is synthetic.
    return thread(
        row("root", "2026-08-24T09:50:00", "Root content"),
        row("first", "2026-08-25T09:28:00", "@root A first reply", reply=True),
        row("second", "2026-08-25T09:38:00", "@first A later reply", reply=True),
        row("last", "2026-08-30T17:57:00", "No leading mention in expanded reply", reply=True),
    )


def test_dom_root_is_independent_of_mention_target_and_reply_date():
    comments = captured(observed_thread())
    root, first, second, last = comments
    assert [c.get("root_comment_id") for c in comments] == [root["comment_id"]] * 4
    assert all(c["root_relation_source"] == "dom" for c in comments)
    assert all(c["structure_version"] == 1 and c["structure_snapshot_complete"] for c in comments)
    assert second["addressed_comment_id"] == first["comment_id"]
    assert second["addressed_relation_source"] == "mention_inferred"
    assert last["addressed_comment_id"] is None


def test_leading_mention_does_not_turn_a_dom_root_into_a_reply():
    html = observed_thread() + thread(row("newroot", "2026-08-20T00:00:00", "@root Another topic"))
    comments = captured(html)
    assert comments[-1].get("root_comment_id") == comments[-1]["comment_id"]
    assert comments[-1]["addressed_comment_id"] == comments[0]["comment_id"]
    # Preserve the previous field for retained historical consumers; it is not
    # the source of structure and the new reader must identify it as inferred.
    assert comments[-1]["parent_comment_id"] == comments[0]["comment_id"]


@pytest.mark.parametrize("replacement", [
    ('class="print:block">', 'class="unknown-container">'),
    (' print:block pl-52', ' print:block'),
    ('<div><div class="flex', '<section><div class="flex'),
])
def test_unknown_group_shapes_do_not_fall_back_to_mentions(replacement):
    html = observed_thread().replace(*replacement)
    comments = captured(html)
    assert comments
    assert all(c.get("root_relation_source") == "unknown" for c in comments)
    assert all(c["root_comment_id"] is None and not c["structure_snapshot_complete"] for c in comments)


def test_skipped_rendered_row_prevents_complete_structure_claim():
    html = observed_thread() + thread(row("empty", "2026-08-01T00:00:00", ""))
    comments = captured(html)
    assert len(comments) == 4
    assert all(c.get("root_relation_source") == "dom" for c in comments)
    assert not any(c["structure_snapshot_complete"] for c in comments)


def test_duplicate_synthetic_ids_cannot_assert_unique_root_membership():
    comments = captured(observed_thread() + observed_thread())
    assert len(comments) == 8
    assert all(c.get("root_relation_source") == "unknown" for c in comments)
    assert not any(c["structure_snapshot_complete"] for c in comments)


def test_uncontained_indented_row_is_unknown_not_an_independent_root():
    comments = captured(row("reply", "2026-08-25T09:38:00", "A reply", reply=True))
    assert comments[0].get("root_relation_source") == "unknown"
    assert comments[0]["root_comment_id"] is None


def test_structure_is_observed_at_extraction_not_recomputed_each_scroll_round():
    result = run_dom(observed_thread(), "extensions/sa_alpha_picks/scrape_comments.js",
                     after="__arkReadComments({includeDomIndex:true})")
    assert all(c["root_relation_source"] == "dom" for c in result["result"]["comments"])
    assert [c["dom_index"] for c in result["after"]["comments"]] == list(range(4))
    assert not any("root_relation_source" in c for c in result["after"]["comments"])


@pytest.mark.parametrize("in_scope", [True, False])
def test_observed_standalone_root_requires_the_actual_comments_list(in_scope):
    # 9500129 passive Chrome observation, Oct 11: Aug 10 07:58 has no reply
    # container. Its group is a direct child of the list below the heading.
    html = '<div><div>' + row("solo", "2026-08-10T07:58:00", "@root A separate topic") + '</div></div>'
    if in_scope:
        html = '<div class="paywall-full-content"><div><h3>Comments (1,120)</h3></div>' + html + '</div>'
    result = captured(html)[0]
    assert result.get("root_relation_source") == ("dom" if in_scope else "unknown")
    assert result["root_comment_id"] == (result["comment_id"] if in_scope else None)


def evidence(comment_id, root_id, *, text=None, addressed=None):
    return dict(comment_id=comment_id, root_comment_id=root_id, root_relation_source="dom",
                structure_version=1, structure_snapshot_complete=True,
                addressed_comment_id=addressed,
                addressed_relation_source="mention_inferred" if addressed else "unknown",
                commenter=comment_id, comment_text=text or ("Content of " + comment_id),
                comment_date="2026-08-24T09:50:00", parent_comment_id=None)


def test_real_js_to_native_remaps_root_and_addressee_not_only_parent():
    from src.sa_native_host import _normalize_comment_ids

    raw = captured(observed_thread())
    normalized = _normalize_comment_ids("9500129", raw)
    assert normalized[0]["comment_id"] != raw[0]["comment_id"]
    assert [c["root_comment_id"] for c in normalized] == [normalized[0]["comment_id"]] * 4
    assert normalized[2]["addressed_comment_id"] == normalized[1]["comment_id"]
    assert all(c["structure_snapshot_complete"] for c in normalized)
    assert raw[0]["root_comment_id"] == raw[0]["comment_id"]


def test_writer_remaps_structure_to_retained_identity_without_replacing_ids():
    from src.sa_native_host import _normalize_comment_ids
    from src.tools.backends.sa_capture_backend import _prepare_comments_for_upsert

    raw = [evidence("syn_root", "syn_root"), evidence("syn_reply", "syn_root", addressed="syn_root")]
    normalized = _normalize_comment_ids("9500129", raw)
    existing = [dict(normalized[0], id=1, comment_id="retained-root-id", comment_date=None),
                dict(normalized[1], id=2, comment_id="retained-reply-id", comment_date=None)]
    prepared = _prepare_comments_for_upsert(existing, normalized)
    assert [c["comment_id"] for c in prepared] == ["retained-root-id", "retained-reply-id"]
    assert [c["root_comment_id"] for c in prepared] == ["retained-root-id"] * 2
    assert prepared[1]["addressed_comment_id"] == "retained-root-id"


@pytest.mark.parametrize("stage", ["native", "writer"])
@pytest.mark.parametrize("problem", ["missing_root", "chain", "conflict", "unknown_version", "invalid_type"])
def test_invalid_structure_stays_unknown_and_cannot_be_complete(stage, problem):
    from src.sa_native_host import _normalize_comment_ids
    from src.tools.backends.sa_capture_backend import _prepare_comments_for_upsert

    raw = [evidence("root", "root"), evidence("reply", "root", addressed="root")]
    if problem == "missing_root":
        raw[1]["root_comment_id"] = "other-article-root"
    elif problem == "chain":
        raw[0]["root_comment_id"] = "reply"
    elif problem == "conflict":
        raw.append(dict(raw[1], root_comment_id="reply"))
    elif problem == "unknown_version":
        raw[1]["structure_version"] = 2
    else:
        raw[1]["root_comment_id"] = ["root"]
    result = _normalize_comment_ids("9500129", raw) if stage == "native" else _prepare_comments_for_upsert([], raw)
    reply = next(c for c in result if c["commenter"] == "reply")
    assert reply["root_comment_id"] is None
    assert reply["root_relation_source"] == "unknown"
    assert not any(c["structure_snapshot_complete"] for c in result)


def test_legacy_comments_do_not_acquire_fabricated_dom_evidence():
    from src.sa_native_host import _normalize_comment_ids
    from src.tools.backends.sa_capture_backend import _prepare_comments_for_upsert

    raw = [{"comment_id":"old", "commenter":"old", "comment_text":"Legacy comment"}]
    normalized = _normalize_comment_ids("9500129", raw)
    prepared = _prepare_comments_for_upsert([], normalized)
    assert "root_relation_source" not in prepared[0]
    assert "structure_version" not in prepared[0]


@pytest.mark.parametrize("stage", ["native", "writer"])
@pytest.mark.parametrize("source", ["mention_inferred", "unknown", None])
@pytest.mark.parametrize("unverified_row", ["root", "reply"])
def test_non_dom_source_cannot_verify_root_or_dependent_reply(stage, source, unverified_row):
    from src.sa_native_host import _normalize_comment_ids
    from src.tools.backends.sa_capture_backend import _prepare_comments_for_upsert

    raw = [evidence("root", "root"), evidence("reply", "root", addressed="root")]
    next(row for row in raw if row["comment_id"] == unverified_row)["root_relation_source"] = source
    rows = _normalize_comment_ids("9500129", raw) if stage == "native" else _prepare_comments_for_upsert([], raw)
    by_author = {row["commenter"]: row for row in rows}
    assert by_author["reply"]["root_comment_id"] is None
    assert by_author["reply"]["root_relation_source"] == "unknown"
    if unverified_row == "root":
        assert by_author["root"]["root_comment_id"] is None
        assert by_author["root"]["root_relation_source"] == "unknown"
    assert not any(row["structure_snapshot_complete"] for row in rows)
