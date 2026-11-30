// Synthetic allowlist only; these example IDs are not live pilot targets.
// Passive pilot evidence: no comment prose, navigation, requests or DOM writes.
(function () {
  "use strict";
  const match = location.pathname.match(/^\/(?:alpha-picks\/articles|article)\/(9500126|9500129)(?:-[^/]*)?\/?$/);
  if (location.origin !== "https://seekingalpha.com" || !match) return {error:"not_pilot_article"};
  const rows = Array.from(document.querySelectorAll('[class*="border-t-share-separator-thin"]'));
  const indices = new Map(rows.map((row, index) => [row, index]));
  const flagClasses = [
    ["border-t-share-separator-thin", "row"], ["pl-52", "reply_indent"],
    ["print:block", "print_block"], ["mb-18", "footer_margin"],
    ["ml-52", "footer_indent"], ["paywall-full-content", "content_scope"],
  ];
  const flags = el => flagClasses.filter(([name]) => el.classList.contains(name)).map(([, name]) => name);
  const describe = el => ({tag:el.tagName.toLowerCase(), flags:flags(el), row_index:indices.get(el) ?? null});
  function ancestry(row) {
    const result = [];
    for (let el = row.parentElement; el && result.length < 4; el = el.parentElement) {
      result.push({...describe(el), child_count:el.children.length,
        children:Array.from(el.children).slice(0,4).map(describe)});
    }
    return result;
  }
  function date(row) {
    const body = row.querySelector('div[class*="break-words"]');
    const iso = /^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?$/;
    const local = /^(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) \d{1,2}, \d{4}, \d{1,2}:\d{2} (?:AM|PM)$/;
    for (const el of row.querySelectorAll('time,span,a,div')) {
      if (body && (body.contains(el) || el.contains(body))) continue;
      const value = (el.getAttribute('datetime') || el.textContent || '').trim();
      if (iso.test(value) || local.test(value)) return value;
    }
    return null;
  }
  const selected = new Map(), shapes = new Set();
  for (let index = 0; index < Math.min(rows.length,5000); index++) {
    const row = rows[index], ancestors = ancestry(row);
    const shape = JSON.stringify({row:flags(row), ancestors:ancestors.map(el => ({
      flags:el.flags, child_count:el.child_count, children:el.children.map(child => ({
        flags:child.flags, is_row:child.row_index !== null,
      })),
    }))});
    if (index < 8 || (!shapes.has(shape) && selected.size < 24)) {
      selected.set(index, {row_index:index, row_flags:flags(row), date:date(row), ancestors});
    }
    shapes.add(shape);
  }
  const report = {schema_version:1, article_id:match[1], comment_rows:rows.length,
    inspected_rows:Math.min(rows.length,5000), omitted_rows:rows.length-selected.size,
    samples:Array.from(selected.values())};
  console.log("[SA] threadGroups", JSON.stringify(report));
  return report;
})();
