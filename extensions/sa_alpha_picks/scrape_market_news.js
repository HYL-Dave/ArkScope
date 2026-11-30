// scrape_market_news.js — Injected into Seeking Alpha /market-news page.
// Extracts recent market-news metadata only; no article body scraping.

(function () {
  "use strict";

  function absUrl(href) {
    try {
      return new URL(href, location.origin).href.split("#")[0];
    } catch (_) {
      return href || "";
    }
  }

  function unique(values) {
    var seen = {};
    var out = [];
    for (var i = 0; i < values.length; i++) {
      var v = (values[i] || "").trim().toUpperCase();
      if (!v || seen[v]) continue;
      seen[v] = true;
      out.push(v);
    }
    return out;
  }

  function extractNewsId(url) {
    var m = (url || "").match(/\/news\/(\d+)/);
    return m ? m[1] : "";
  }

  function findCard(anchor) {
    var article = anchor.closest("article");
    if (article) return article;
    var current = anchor;
    var best = anchor;
    for (var i = 0; i < 7 && current && current.parentElement; i++) {
      current = current.parentElement;
      var text = (current.innerText || "").trim();
      if (!text) continue;
      if (text.length > 2000) break;
      best = current;
      if (current.tagName && ["ARTICLE", "LI"].indexOf(current.tagName.toUpperCase()) >= 0) break;
      if (/\b(Save|Copy Link|Comments?)\b/i.test(text) && text.indexOf(anchor.innerText.trim()) >= 0) break;
    }
    return best;
  }

  function extractTickers(card) {
    var tickers = [];
    var links = card.querySelectorAll('a[href*="/symbol/"]');
    for (var i = 0; i < links.length; i++) {
      var href = links[i].getAttribute("href") || links[i].href || "";
      var fromHref = href.match(/\/symbol\/([^/?#]+)/);
      if (fromHref) {
        tickers.push(decodeURIComponent(fromHref[1]).replace(/:.*$/, ""));
        continue;
      }
      var text = (links[i].innerText || "").trim();
      var m = text.match(/^([A-Z][A-Z0-9.:-]{0,14})\b/);
      if (m) tickers.push(m[1].replace(/:.*$/, ""));
    }
    return unique(tickers);
  }

  var observed = new Date();
  var observedTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  var sourceTimezone = "America/New_York";
  var sourceFormatter;
  try {
    sourceFormatter = new Intl.DateTimeFormat("en-US-u-ca-gregory-nu-latn", {
      timeZone: sourceTimezone, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
    });
  } catch (_) { /* Missing source-zone support leaves wall clocks unknown. */ }
  var observedClock = sourceClock(observed);
  var dayOffsets = new Map();
  var datePattern = /^(?:(Sun|Mon|Tue|Wed|Thu|Fri|Sat),?\s+)?(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+(\d{1,2})(?:,\s*(\d{4}))?(?:,?\s+(\d{1,2}):(\d{2})\s*(AM|PM))?$/i;
  var relativePattern = /^(Today|Yesterday),?\s+(\d{1,2}):(\d{2})\s*(AM|PM)$/i;

  function sourceClock(date) {
    if (!sourceFormatter) return null;
    var parts = {};
    sourceFormatter.formatToParts(date).forEach(function (part) {
      if (part.type !== "literal") parts[part.type] = Number(part.value);
    });
    return parts;
  }

  function clockAsUTC(parts) {
    return Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second);
  }

  function wallInstant(year, month, day, hour, minute) {
    var wall = Date.UTC(year, month - 1, day, hour, minute);
    var key = [year, month, day].join("-");
    if (!dayOffsets.has(key)) {
      var offsets = new Set();
      // Ask IANA rules for offsets on both sides of a possible transition.
      // Round-tripping below rejects gaps and refuses either side of a fold.
      for (var delta = -1; delta <= 1; delta++) {
        var probe = wall + delta * 86400000;
        offsets.add(clockAsUTC(sourceClock(new Date(probe))) - probe);
      }
      dayOffsets.set(key, offsets);
    }
    var matches = [];
    dayOffsets.get(key).forEach(function (offset) {
      var candidate = wall - offset;
      if (clockAsUTC(sourceClock(new Date(candidate))) === wall) matches.push(candidate);
    });
    return matches.length === 1 ? matches[0] : null;
  }

  function isPublicationLabel(text) {
    return /^now!?$/i.test(text) || relativePattern.test(text) || datePattern.test(text);
  }

  function extractPublishedText(card) {
    var excluded = 'a, h1, h2, h3, h4, h5, h6, button, p, script, style';
    var explicit = card.querySelectorAll('time, [data-test-id="post-list-date"], [data-testid="post-list-date"]');
    for (var i = 0; i < explicit.length; i++) {
      if (explicit[i].closest(excluded)) continue;
      var label = (explicit[i].innerText || "").trim();
      if (isPublicationLabel(label)) return label;
    }
    // Read whole metadata lines only. Link labels and headlines are never dates,
    // including a symbol link whose entire label is NOW.
    var walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
    var node;
    while ((node = walker.nextNode())) {
      if (node.parentElement.closest(excluded)) continue;
      var scopes = [node];
      for (var parent = node.parentElement; parent && parent !== card; parent = parent.parentElement) {
        if (parent.matches(excluded) || parent.querySelector(excluded) || (parent.textContent || "").length > 120) break;
        scopes.unshift(parent);
      }
      for (var k = 0; k < scopes.length; k++) {
        var lines = (scopes[k].textContent || "").split("\n");
        for (var j = 0; j < lines.length; j++) {
          var text = lines[j].trim();
          if (isPublicationLabel(text)) return text;
        }
      }
    }
    return "";
  }

  function parsePublication(text) {
    var evidence = {
      published_at: null, published_date: null, published_precision: "unknown",
      published_source: "unknown", published_timezone: sourceTimezone,
      published_observed_at: observed.toISOString(),
    };
    if (!text) return evidence;
    if (/^now!?$/i.test(text)) {
      evidence.published_at = observed.toISOString();
    } else {
      if (!observedClock) return evidence;
      var relative = text.match(relativePattern);
      var absolute = text.match(datePattern);
      var date, hour, minute, ampm;
      if (relative) {
        // SA combines a browser-relative calendar day with an Eastern clock.
        date = new Date(Date.UTC(observed.getFullYear(), observed.getMonth(), observed.getDate()));
        if (/yesterday/i.test(relative[1])) date.setUTCDate(date.getUTCDate() - 1);
        hour = +relative[2]; minute = +relative[3]; ampm = relative[4];
      } else if (absolute) {
        var month = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"].indexOf(absolute[2].toLowerCase());
        var day = +absolute[3];
        var year = absolute[4] ? +absolute[4] : observedClock.year;
        if (!absolute[4] && (month + 1 > observedClock.month || (month + 1 === observedClock.month && day > observedClock.day))) year--;
        // This UTC value is calendar arithmetic only, never a publication instant.
        date = new Date(Date.UTC(year, month, day));
        if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month || date.getUTCDate() !== day) return evidence;
        if (year > observedClock.year || (year === observedClock.year &&
            (month + 1 > observedClock.month || (month + 1 === observedClock.month && day > observedClock.day)))) return evidence;
        if (absolute[1] && ["sun", "mon", "tue", "wed", "thu", "fri", "sat"][date.getUTCDay()] !== absolute[1].toLowerCase()) return evidence;
        if (!absolute[5]) {
          evidence.published_date = String(year).padStart(4, "0") + "-" + String(month + 1).padStart(2, "0") + "-" + String(day).padStart(2, "0");
          evidence.published_precision = "date";
          evidence.published_source = "card_date";
          return evidence;
        }
        hour = +absolute[5]; minute = +absolute[6]; ampm = absolute[7];
      } else return evidence;
      if (hour < 1 || hour > 12 || minute > 59) return evidence;
      hour = hour % 12 + (ampm.toUpperCase() === "PM" ? 12 : 0);
      var instant = wallInstant(date.getUTCFullYear(), date.getUTCMonth() + 1, date.getUTCDate(), hour, minute);
      if (instant === null || instant > observed.getTime()) return evidence;
      evidence.published_at = new Date(instant).toISOString();
    }
    evidence.published_precision = "timestamp";
    evidence.published_source = "card_time";
    return evidence;
  }

  function extractSummary(card, title, publishedText) {
    var lines = (card.innerText || "")
      .split("\n")
      .map(function (s) { return s.trim(); })
      .filter(Boolean);
    var rejected = {
      "Save": true,
      "Copy Link": true,
      "Comments": true,
    };
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i];
      if (line === title || line === publishedText || rejected[line]) continue;
      if (/^\d+\s+Comments?$/i.test(line)) continue;
      if (/^[A-Z][A-Z0-9.:-]{0,14}\s+[+-]?\d/.test(line)) continue;
      if (line.length >= 40) return line;
    }
    return "";
  }

  var anchors = document.querySelectorAll('a[href*="/news/"]');
  var byId = {};
  var items = [];

  for (var i = 0; i < anchors.length; i++) {
    var anchor = anchors[i];
    var url = absUrl(anchor.getAttribute("href") || anchor.href || "");
    var newsId = extractNewsId(url);
    var title = (anchor.innerText || "").trim().replace(/\s+/g, " ");
    if (!newsId || !title || anchor.matches('[data-test-id="post-list-comments"]') ||
        (!anchor.matches('[data-test-id="post-list-item-title"]') && title.length < 12)) continue;
    if (byId[newsId]) continue;

    var card = findCard(anchor);
    var cardText = (card.innerText || "").trim();
    var publishedText = extractPublishedText(card);
    var item = {
      news_id: newsId,
      url: url,
      title: title,
      published_text: publishedText,
      ...parsePublication(publishedText),
      tickers: extractTickers(card),
      ...ArkScopeListComments.observation(card, url, observed.toISOString()),
      summary: extractSummary(card, title, publishedText),
      category: "market-news",
      raw_data: {
        card_text: cardText,
        scraped_url: location.href,
        publication_observed_at: observed.toISOString(),
        publication_timezone: sourceTimezone,
        publication_browser_timezone: observedTimezone,
      },
    };
    byId[newsId] = true;
    items.push(item);
  }

  return items;
})();
