(function (root) {
  "use strict";

  var TICKER = "[A-Z][A-Z.]{0,9}";
  var ABSOLUTE_DATE = /^(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+\d{1,2},\s+\d{4}$/;

  function normalizeTicker(value) {
    var text = String(value || "").trim().toUpperCase();
    return new RegExp("^" + TICKER + "$").test(text) ? text : null;
  }

  function linkedSymbol(anchor) {
    try {
      var url = new URL(anchor.getAttribute("href"), "https://seekingalpha.com/");
      if (url.origin !== "https://seekingalpha.com" && url.origin !== "https://www.seekingalpha.com") return null;
      if (url.username || url.password) return null;
      var part = /^\/symbol\/([a-z]+(?:\.[a-z]+)?)(?::([a-z0-9]{1,12}))?\/?$/i.exec(decodeURIComponent(url.pathname));
      var symbol = part && normalizeTicker(part[1]);
      if (!symbol) return null;
      var label = anchor.textContent.trim().toUpperCase();
      var suffix = part[2] ? ":" + part[2].toUpperCase() : "";
      // Treat a display separator as a class separator only when the link corroborates it.
      if (label !== symbol + suffix &&
          !(symbol.includes(".") && label.replace(/^([A-Z]+)[ -]([A-Z]+)(:|$)/, "$1.$2$3") === symbol + suffix)) return null;
      return {symbol: symbol, qualified: Boolean(suffix)};
    } catch (_) { return null; }
  }

  function listIdentity(card, dateText) {
    var result = { ticker: null, status: "unknown", badges: [] };
    if (!card) return result;
    var owner = card.closest("article");
    var scoped = selector => Array.from(card.querySelectorAll(selector)).filter(node => node.closest("article") === owner);
    var marked = scoped('[data-test-id="post-list-ticker"], [data-testid="post-list-ticker"]');
    var nodes = new Set();
    for (var badge of marked) {
      var links = badge.matches("a") ? [badge] : badge.querySelectorAll("a");
      for (var link of links.length ? links : [badge]) nodes.add(link);
    }
    if (!marked.length) nodes = new Set(scoped('a[href*="/symbol/"]'));
    var symbols = new Set(), bare = new Set(), invalid = false;
    for (var node of nodes) {
      var anchor = node.matches("a");
      var id = anchor ? linkedSymbol(node) : !node.childElementCount && {symbol: normalizeTicker(node.textContent)};
      if (!id || !id.symbol) { invalid = true; continue; }
      result.badges.push({label: node.textContent, href: anchor ? node.getAttribute("href") : null});
      symbols.add(id.symbol);
      if (!id.qualified) bare.add(id.symbol);
    }
    if (!result.badges.length || invalid || !ABSOLUTE_DATE.test(String(dateText || "").trim())) return result;
    if (symbols.size === 1 && bare.size === 1) {
      result.status = "primary";
      result.ticker = bare.values().next().value;
    } else {
      result.status = "ambiguous";
    }
    return result;
  }

  function extractListTicker(card, dateText) {
    return listIdentity(card, dateText).ticker;
  }

  function extractDetailTicker(doc, h1) {
    if (!doc || !h1) return null;
    var scope = h1.parentElement;
    for (var depth = 0; scope && depth < 4; depth += 1, scope = scope.parentElement) {
      var text = String(scope.innerText || scope.textContent || "").replace(/\s+/g, " ");
      var match = text.match(/\(([A-Z][A-Z.]{0,9})\)\s+Stock\b/);
      if (match) return normalizeTicker(match[1]);
    }
    return null;
  }

  root.ArkScopeArticleIdentity = {
    normalizeTicker: normalizeTicker,
    listIdentity: listIdentity,
    extractListTicker: extractListTicker,
    extractDetailTicker: extractDetailTicker,
  };
})(typeof globalThis !== "undefined" ? globalThis : this);
