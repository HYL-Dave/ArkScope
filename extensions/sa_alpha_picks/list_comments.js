(function (root) {
  "use strict";
  function observation(card, articleUrl, observedAt) {
    var unknown = { comments_count_observed_at: null };
    if (!card) return unknown;
    var article = new URL(articleUrl, location.href);
    if (article.origin !== location.origin) return unknown;
    var count;
    for (var link of card.querySelectorAll('a[data-test-id="post-list-comments"]')) {
      if ((link.closest("article") || link.closest("li")) !== card || !link.hasAttribute("href")) continue;
      var target;
      try { target = new URL(link.getAttribute("href") || "", location.href); }
      catch (_) { return unknown; }
      if (target.origin !== article.origin || target.pathname !== article.pathname) continue;
      // The badge can also contain a hidden copy of the headline.
      var label = Array.from(link.childNodes)
        .filter(node => node.nodeType === 3).map(node => node.nodeValue).join("").trim();
      var match = /^(\d+|[1-9]\d{0,2}(?:,\d{3})+)\s+comments?$/i.exec(label);
      if (!match) return unknown;
      var next = Number(match[1].replace(/,/g, ""));
      if (!Number.isSafeInteger(next) || (count !== undefined && count !== next)) return unknown;
      count = next;
    }
    return count === undefined ? unknown : { comments_count: count, comments_count_observed_at: observedAt };
  }
  root.ArkScopeListComments = { observation: observation };
})(globalThis);
