// scrape_articles_list.js — Injected into SA Alpha Picks articles page
// Extracts ALL articles (with or without ticker).
// Returns: array of { article_id, url, title, ticker, date, comments_count, article_type }
//
// v3: Returns ALL articles (not just ticker-tagged).
// article_type auto-detected from title keywords.

(function () {
  "use strict";

  var links = document.querySelectorAll('a[href*="/alpha-picks/articles/"]');
  var seen = {};
  var articles = [];
  var observedAt = new Date().toISOString();

  for (var i = 0; i < links.length; i++) {
    var a = links[i];
    var href = a.href.split("#")[0];
    var text = a.innerText.trim();

    if (a.matches('[data-test-id="post-list-comments"]') || !text ||
        (!a.matches('[data-test-id="post-list-item-title"]') && text.length < 15)) continue;
    if (seen[href]) continue;
    seen[href] = true;

    // Extract the numeric article ID, not the title slug.
    var idMatch = href.match(/\/articles\/(\d+)/);
    var articleId = idMatch ? idMatch[1] : null;
    if (!articleId) continue;

    // Find the enclosing <article> card
    var card = a.closest("article");
    if (!card) {
      card = a.parentElement;
      while (card && card.innerText.length < 100) card = card.parentElement;
    }
    var cardText = card ? card.innerText : "";

    // Extract date
    var dateMatch = cardText.match(
      /(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+\d{1,2},\s+\d{4}/
    );
    var date = dateMatch ? dateMatch[0] : null;

    // Provider-owned identity is card-scoped and independent of title/body text.
    var identity = ArkScopeArticleIdentity.listIdentity(card, date);
    var ticker = identity.ticker;

    // Auto-detect article_type from title + ticker presence
    var articleType = detectArticleType(text, identity.badges.length > 0);

    articles.push({
      article_id: articleId,
      url: href,
      title: text.substring(0, 200),
      ticker: ticker,
      list_ticker: ticker,
      list_ticker_status: identity.status,
      list_ticker_observed_at: identity.status === "unknown" ? null : observedAt,
      ...(identity.badges.length ? { raw_data: { list_ticker_badges: identity.badges } } : {}),
      date: date,
      ...ArkScopeListComments.observation(card, href, observedAt),
      article_type: articleType,
    });
  }

  return articles.length > 0
    ? articles
    : { error: "No articles found", total_links: links.length };

  function detectArticleType(title, hasTickerBadge) {
    var t = title.toLowerCase();
    if (t.indexOf("webinar") >= 0 || t.indexOf("transcript") >= 0) return "webinar";
    if (t.indexOf("market recap") >= 0 || t.indexOf("portfolio review") >= 0) return "recap";
    if (
      t.indexOf("sold") >= 0 ||
      t.indexOf("closing") >= 0 ||
      t.indexOf("removing") >= 0 ||
      t.indexOf("initial stake") >= 0
    )
      return "removal";
    if (t.indexOf("stock buy") >= 0 || t.indexOf("stock sell") >= 0) return "analysis";
    // Has ticker → likely analysis (stock-specific article)
    if (hasTickerBadge) return "analysis";
    return "commentary";
  }
})();
