// Synthetic allowlist only; these example IDs are not live pilot targets.
// Passive count evidence from known reply footers, never comment/profile text.
(function () {
  "use strict";
  const match = location.pathname.match(/^\/(?:alpha-picks\/articles|article)\/(9500126|9500129)(?:-[^/]*)?\/?$/);
  if (location.origin !== "https://seekingalpha.com" || !match) return {error:"not_pilot_article"};
  const footers = Array.from(document.querySelectorAll('div.mb-18.ml-52'));
  const names = ['data-count', 'data-reply-count', 'data-replies-count', 'data-total', 'data-total-count'];
  const allowedNames = new Set([...names, 'class', 'data-test-id', 'type', 'aria-label', 'title',
    'role', 'aria-expanded', 'aria-controls', 'disabled']);
  function countLabel(text) {
    const found = text.trim().match(/^(?:see|show|load)\s+(?:(\d{1,7})\s+)?more\s+replies(?:\s*\((\d{1,7})\))?$/i);
    return {recognized:!!found, count:found && (found[1] || found[2]) ? Number(found[1] || found[2]) : null};
  }
  const items = footers.slice(0,24).map(footer => {
    const control = footer.querySelector('button, a, [role="button"]') || footer;
    const label = countLabel(control.textContent || '');
    const aria = countLabel(control.getAttribute('aria-label') || '');
    const title = countLabel(control.getAttribute('title') || '');
    const numeric = [];
    for (const node of [footer, control]) {
      for (const name of names) {
        const value = node.getAttribute(name);
        if (value !== null && /^\d{1,7}$/.test(value)) numeric.push({name, value:Number(value)});
      }
    }
    return {tag:control.tagName.toLowerCase(), label_recognized:label.recognized,
      label_count:label.count, aria_count:aria.count, title_count:title.count,
      numeric_count_attributes:numeric,
      attribute_names:Array.from(control.attributes).map(attr=>attr.name).filter(name=>allowedNames.has(name)),
      other_attribute_count:Array.from(control.attributes).filter(attr=>!allowedNames.has(attr.name)).length};
  });
  return {article_id:match[1], comment_rows:document.querySelectorAll('[class*="border-t-share-separator-thin"]').length,
    reply_footers:footers.length, omitted_footers:Math.max(0,footers.length-items.length), items};
})();
