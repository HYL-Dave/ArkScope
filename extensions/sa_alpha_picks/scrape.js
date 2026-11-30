// scrape.js — Injected into SA Alpha Picks page by chrome.scripting.executeScript
// Pure DOM operations, no chrome.* API usage.
// Returns: picks plus same-injection row-count evidence.
//
// Real SA DOM structure (as of 2026-03):
//
// Current page (/alpha-picks/picks/current):
//   Header: Company | Symbol | Picked | Return | Sector | Rating | Holding% | (link)
//   Data may include a leading Company cell before Symbol.
//
// Removed page (/alpha-picks/picks/removed):
//   Header: Company | Symbol | Picked | Closed | Return | Sector | Rating | (link)
//   Data may include a leading Company cell before Symbol.
//
// Detection: URL path (most reliable)

(function () {
  "use strict";

  var isRemovedPage = location.pathname.includes("/removed");

  var rows = collectCandidateRows();
  var visibleRowCount = rows.length;
  var picks = [];

  for (var i = 0; i < rows.length; i++) {
    var cells = collectCells(rows[i]);
    var texts = [];
    for (var j = 0; j < cells.length; j++) {
      texts.push(cells[j].innerText.trim());
    }

    var link = rows[i].querySelector("a[href]");
    var detailUrl = link ? link.href : null;
    var pick;

    var symbolIndex = findSymbolIndex(texts);
    if (symbolIndex < 0) continue;
    var providerSymbol = (texts[symbolIndex] || "").trim().toUpperCase();
    var symbol = providerSymbol.endsWith("*")
      ? providerSymbol.substring(0, providerSymbol.length - 1)
      : providerSymbol;

    if (isRemovedPage) {
      pick = {
        company: "",
        symbol: symbol,
        picked_date: parseDate(texts[symbolIndex + 1]),
        closed_date: parseDate(texts[symbolIndex + 2]),
        return_pct: parsePct(texts[symbolIndex + 3]),
        sector: texts[symbolIndex + 4] || null,
        sa_rating: parseRating(texts[symbolIndex + 5]),
        holding_pct: null,
        detail_url: detailUrl,
        raw_data: { cells: texts, detail_url: detailUrl },
      };
    } else {
      pick = {
        company: "",
        symbol: symbol,
        picked_date: parseDate(texts[symbolIndex + 1]),
        return_pct: parsePct(texts[symbolIndex + 2]),
        sector: texts[symbolIndex + 3] || null,
        sa_rating: parseRating(texts[symbolIndex + 4]),
        holding_pct: parsePct(texts[symbolIndex + 5]),
        detail_url: detailUrl,
        raw_data: { cells: texts, detail_url: detailUrl },
      };
    }

    picks.push(pick);
  }

  if (visibleRowCount > 0 && picks.length === 0) {
    throw new Error("Alpha Picks rows were present but none could be parsed");
  }
  return {picks: picks, observation: {
    scope: isRemovedPage ? "closed" : "current",
    url: location.origin + location.pathname,
    observed_at: new Date().toISOString(),
    visible_data_rows: visibleRowCount,
    parsed_count: picks.length,
    skipped_count: visibleRowCount - picks.length,
  }};

  // --- Helpers ---

  function collectCandidateRows() {
    var tableRows = Array.prototype.slice.call(document.querySelectorAll("table tbody tr"));
    if (tableRows.length) return tableRows.filter(function (row) { return collectCells(row).length > 0; });
    var roleRows = Array.prototype.slice.call(document.querySelectorAll('[role="row"]'));
    return roleRows.filter(function (row) {
      return collectCells(row).length > 0;
    });
  }

  function collectCells(row) {
    var cells = row.querySelectorAll("td");
    if (cells.length) return cells;
    return row.querySelectorAll('[role="cell"], [role="gridcell"]');
  }

  function findSymbolIndex(texts) {
    for (var i = 0; i + 1 < texts.length; i++) {
      var candidate = String(texts[i] || "").trim().toUpperCase();
      if (!/^[A-Z][A-Z.]{0,9}\*?$/.test(candidate)) continue;
      if (parseDate(texts[i + 1])) return i;
    }
    return -1;
  }

  function parseDate(text) {
    if (!text) return null;
    // M/D/YYYY → YYYY-MM-DD
    var mdy = text.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})$/);
    if (mdy) {
      return mdy[3] + "-" + mdy[1].padStart(2, "0") + "-" + mdy[2].padStart(2, "0");
    }
    // ISO format
    if (/^\d{4}-\d{2}-\d{2}/.test(text)) {
      return text.substring(0, 10);
    }
    return null;
  }

  function parsePct(text) {
    if (!text) return null;
    // Remove commas (e.g. "1,571.37%")
    var cleaned = text.replace(/,/g, "");
    var m = cleaned.match(/([+-]?\d+\.?\d*)%/);
    return m ? parseFloat(m[1]) : null;
  }

  function parseRating(text) {
    if (!text) return null;
    var upper = text.trim().toUpperCase();
    var ratings = ["STRONG BUY", "BUY", "HOLD", "SELL", "STRONG SELL"];
    return ratings.indexOf(upper) >= 0 ? upper : null;
  }
})();
