// scrape_detail.js — Injected into SA Alpha Picks detail page by chrome.scripting.executeScript
// Extracts article content as structured Markdown.
// Returns: { title, author, body_markdown, body_capture, url, scraped_at } or { error, ... }
//
// Uses recursive TreeWalker (not querySelectorAll) to avoid nested content duplication.

(function () {
  "use strict";

  var COMMENT_ROW = '[class*="border-t-share-separator-thin"]';
  var ARTICLE_LEGAL_SENTENCES = [
    "i/we have no stock, option or similar derivative position in any of the companies mentioned, " +
      "and no plans to initiate any such positions within the next 72 hours.",
    "i wrote this article myself, and it expresses my own opinions.",
    "i am not receiving compensation for it (other than from seeking alpha).",
    "i have no business relationship with any company whose stock is mentioned in this article.",
    "past performance is no guarantee of future results.",
    "no recommendation or advice is being given as to whether any investment is suitable for a particular investor.",
    "any views or opinions expressed above may not reflect those of seeking alpha as a whole.",
    "seeking alpha is not a licensed securities dealer, broker or us investment adviser or investment bank.",
    "our analysts are third party authors that include both professional investors and individual investors " +
      "who may not be licensed or certified by any institute or regulatory body.",
  ];
  var commentExclusions = new Set();
  var articleExclusionCache = new WeakMap();
  var textCache = new WeakMap();
  var bodyTextCache = new WeakMap();
  var displayCache = new WeakMap();
  var narrativeCache = new WeakMap();
  var captureManifest = {
    schema_version: 1,
    extractor_version: 2,
    links: { observed: 0, retained: 0 },
    images: { observed: 0, retained: 0 },
    unsupported_embeds: 0,
  };
  var referenceCache = new WeakMap();
  if (document.body) classifyCommentUnits(document.body);

  // Prefer provider-owned content containers. Generic <article> nodes can be
  // disclosure cards, and the page may contain more than one content container.
  var providerSelectors = [
    '[data-test-id="content-container"]',
    '[data-testid="content-container"]',
    '[data-test-id="article-body"]',
    '[data-testid="article-body"]',
    ".paywall-full-content",
    "#content-body",
  ];
  var extractionSelector = providerSelectors.concat(["article", "main"]).join(",");
  var container = findLargestContainer(providerSelectors);
  if (!container) {
    container = findLargestContainer(["article", "main"]);
  }
  if (!container) {
    return {
      error: "Article container not found",
      selectors_tried: [
        '[data-test-id="content-container"]',
        '[data-testid="content-container"]',
        '[data-test-id="article-body"]',
        '[data-testid="article-body"]',
        ".paywall-full-content",
        "#content-body",
        "article",
        "main",
      ],
      page_text_length: (document.body ? document.body.innerText.length : 0),
    };
  }

  // --- Metadata ---
  var title = "";
  var h1 = document.querySelector("h1");
  if (h1) title = h1.innerText.trim();
  var detailTicker = ArkScopeArticleIdentity.extractDetailTicker(document, h1);

  var author = "";
  var authorEl =
    document.querySelector('[data-testid="author-name"]') ||
    document.querySelector('a[href*="/author/"]');
  if (authorEl) author = authorEl.innerText.trim();

  // --- Publish date ---
  var publishDate = null;
  var publication = null;
  var publicationReason = null;
  if (isMarketNewsPage()) {
    var newsPublication = extractNewsPublication();
    publication = newsPublication.publication;
    publicationReason = newsPublication.reason;
    if (publication) {
      var dateParts = new Intl.DateTimeFormat("en-US-u-ca-gregory-nu-latn", {
        timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit",
      }).formatToParts(new Date(publication.published_at));
      var dateValues = {};
      dateParts.forEach(function (part) { dateValues[part.type] = part.value; });
      publishDate = dateValues.year + "-" + dateValues.month + "-" + dateValues.day;
    }
  } else {
    // Alpha Picks keeps its separate calendar-date contract until phase 1b.
    var timeEl = document.querySelector('time[datetime]');
    if (timeEl) {
      publishDate = timeEl.getAttribute('datetime').substring(0, 10);
    }
  }
  if (!publishDate) {
    // Try date pattern in page text near the title
    var headerArea = document.querySelector('header') || container;
    var dateMatch = (headerArea.innerText || '').match(
      /(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+\d{1,2},\s+\d{4}/
    );
    if (dateMatch) publishDate = dateMatch[0];
  }

  // --- Body → Markdown (TreeWalker) ---
  var bodyMd = extractMarkdown(container);
  if (isMarketNewsPage()) {
    bodyMd = cleanMarketNewsMarkdown(bodyMd, title);
  }

  return {
    title: title,
    author: author,
    publish_date: publishDate,
    publication: isMarketNewsPage() ? publication : null,
    ...(isMarketNewsPage() ? { publication_reason: publicationReason } : {}),
    detail_ticker: detailTicker,
    detail_ticker_observed_at: detailTicker ? new Date().toISOString() : null,
    body_markdown: bodyMd,
    body_capture: isMarketNewsPage() ? null : captureManifest,
    url: location.href,
    scraped_at: new Date().toISOString(),
  };

  function extractNewsPublication() {
    var observed = new Date();
    var values = [];
    var excludedScope = COMMENT_ROW + ', aside, nav, footer, p, ul, ol, table, blockquote, ' +
      '[data-test-id*="recommend"], [data-testid*="recommend"], [data-test-id*="related"], [data-testid*="related"]';

    function unknown(reason) { return { publication: null, reason: reason }; }
    function newsIdentity(raw) {
      if (typeof raw !== "string" || !raw.trim()) return null;
      try {
        var url = new URL(raw, location.href);
        if (url.protocol !== "https:" || !/^(?:www\.)?seekingalpha\.com$/.test(url.hostname) ||
            url.port || url.username || url.password) return null;
        var match = url.pathname.match(/^\/news\/(\d+)(?:-|\/|$)/);
        return match ? match[1] : null;
      } catch (_) { return null; }
    }

    var currentId = newsIdentity(location.href);
    if (!currentId) return unknown("identity_unverified");
    var identities = Array.from(document.head.querySelectorAll('link[rel="canonical"], meta[property="og:url"]'));
    if (identities.some(function (node) {
      return newsIdentity(node.getAttribute(node.tagName === "LINK" ? "href" : "content")) !== currentId;
    })) return unknown("identity_unverified");

    var metas = document.head.querySelectorAll('meta[property="article:published_time"]');
    if (identities.length) metas.forEach(function (node) { values.push(node.getAttribute("content")); });

    function primaryTitleScope(scope) {
      if (!h1 || !scope || scope.contains(container)) return false;
      if (Array.from(scope.querySelectorAll("h1,h2,h3,h4,h5,h6")).some(function (heading) { return heading !== h1; })) return false;
      if (Array.from(scope.querySelectorAll('a[href*="/news/"]')).some(function (link) {
        return newsIdentity(link.getAttribute("href")) !== currentId;
      })) return false;
      return scope.contains(h1) || scope.previousElementSibling === h1;
    }

    function primaryMetadata(node) {
      var scope = node.closest('[data-test-id="article-meta"], [data-testid="article-meta"], [data-test-id="post-date"], [data-testid="post-date"]');
      for (; scope && scope !== document.body; scope = scope.parentElement) {
        if (primaryTitleScope(scope)) return true;
        if (scope.contains(container)) break;
      }
      return false;
    }

    document.querySelectorAll('time[datetime]').forEach(function (node) {
      if (hasExcludedAncestor(node) || node.closest(excludedScope + ', [itemprop="dateModified"]') || inCommentOnlyContext(node)) return;
      if (!h1 || node.closest("article") !== h1.closest("article")) return;
      var header = node.closest("header");
      var scoped = primaryMetadata(node) || primaryTitleScope(header);
      var value = node.getAttribute("datetime");
      if (scoped && !/^\d{4}-\d{2}-\d{2}$/.test(value)) values.push(value);
    });

    function collectStructured(node) {
      if (!node || typeof node !== "object") return;
      if (Array.isArray(node)) { node.forEach(collectStructured); return; }
      var types = Array.isArray(node["@type"]) ? node["@type"] : [node["@type"]];
      if (types.includes("NewsArticle")) {
        var ownIds = [];
        [node.url, node["@id"], node.mainEntityOfPage].forEach(function (value) {
          if (value != null) ownIds.push(newsIdentity(typeof value === "object" ? value["@id"] : value));
        });
        if (ownIds.length && ownIds.every(function (id) { return id === currentId; }) && node.datePublished != null) {
          values.push(node.datePublished);
        }
      }
      // Deliberately do not descend into hasPart, itemListElement or comments.
      if (Array.isArray(node["@graph"])) node["@graph"].forEach(collectStructured);
    }
    document.querySelectorAll('script[type="application/ld+json"]').forEach(function (script) {
      if (script.closest(excludedScope)) return;
      if (!document.head.contains(script) && hasExcludedAncestor(script.parentElement)) return;
      try { collectStructured(JSON.parse(script.textContent)); } catch (_) { /* Not publication evidence. */ }
    });
    if (!values.length) return unknown(metas.length && !identities.length ? "identity_unverified" : "unavailable");

    function exactInstant(value) {
      if (typeof value !== "string") return null;
      var match = value.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d+))?)?(Z|[+-](\d{2}):(\d{2}))$/i);
      if (!match || +match[1] < 1000 || +match[4] > 23 || +match[5] > 59 || +(match[6] || 0) > 59 ||
          +(match[9] || 0) > 23 || +(match[10] || 0) > 59) return null;
      var day = new Date(Date.UTC(+match[1], +match[2] - 1, +match[3]));
      if (day.getUTCFullYear() !== +match[1] || day.getUTCMonth() + 1 !== +match[2] || day.getUTCDate() !== +match[3]) return null;
      var instant = Date.parse(value);
      return Number.isFinite(instant) ? instant : null;
    }
    var instants = values.map(exactInstant);
    if (instants.some(function (value) { return value === null; })) return unknown("invalid");
    if (instants.some(function (value) { return value > observed.getTime(); })) return unknown("future");
    if (new Set(instants).size !== 1) return unknown("conflict");
    return { publication: {
      published_at: new Date(instants[0]).toISOString(), published_date: null,
      published_precision: "timestamp", published_source: "detail_time",
      published_timezone: "America/New_York", published_observed_at: observed.toISOString(),
    }, reason: null };
  }

  function findLargestContainer(selectors) {
    var best = null;
    var bestLength = 0;
    for (var i = 0; i < selectors.length; i++) {
      var nodes = document.querySelectorAll(selectors[i]);
      for (var j = 0; j < nodes.length; j++) {
        if (hasExcludedAncestor(nodes[j])) continue;
        if (inCommentOnlyContext(nodes[j])) continue;
        var length = retainedText(nodes[j], !isMarketNewsPage()).text.trim().length;
        var eligible = length > 200 || (!isMarketNewsPage() && hasShortProviderProse(nodes[j]));
        if (eligible && length > bestLength) {
          best = nodes[j];
          bestLength = length;
        }
      }
    }
    return best;
  }

  function hasShortProviderProse(node) {
    var bodyId = /^(?:article-body|content-container)$/;
    if (!bodyId.test(node.getAttribute("data-test-id") || "") &&
        !bodyId.test(node.getAttribute("data-testid") || "")) return false;

    // Short-body eligibility, not completeness: require an exact provider marker
    // and a retained paragraph with two complete sentences of at least four words.
    // No character floor here; generic containers still require >200 characters.
    var paragraphs = node.matches("p") ? [node] : node.querySelectorAll("p");
    var segmenter = new Intl.Segmenter("en", { granularity: "sentence" });
    for (var i = 0; i < paragraphs.length; i++) {
      if (hasExcludedAncestor(paragraphs[i])) continue;
      var text = retainedText(paragraphs[i], true).text.replace(/\s+/g, " ").trim();
      if (/^(?:short placeholder|content (?:is )?(?:temporarily )?(?:unavailable|loading))\b/i.test(text) ||
          /^(?:(?:please )?(?:sign|log) in|subscribe to (?:read|continue))\b/i.test(text)) continue;
      var sentences = Array.from(segmenter.segment(text)).filter(function (part) {
        var sentence = part.segment.trim();
        return /[.!?]["')\]]*$/.test(sentence) && sentence.split(/\s+/).length >= 4;
      });
      if (sentences.length >= 2) return true;
    }
    return false;
  }

  // --- Core extraction ---

  function extractMarkdown(root) {
    if (hasExcludedAncestor(root)) return "";
    var parts = [];
    var inline = [];
    function finishInline() {
      var text = inline.join("").trim();
      if (text) parts.push(text);
      inline = [];
    }
    var children = root.childNodes;
    for (var i = 0; i < children.length; i++) {
      var node = children[i];
      if (node.nodeType !== 1 && node.nodeType !== 3) continue;
      if (isExcluded(node)) continue;
      if (node.nodeType === 3 || (!isBlock(node) && /^(A|IMG|SPAN|STRONG|EM|B|I|CODE|SMALL|SUB|SUP|BR)$/.test(node.tagName || ""))) {
        inline.push(inlineMarkdown(node));
        continue;
      }
      finishInline();
      var md = nodeToMarkdown(node);
      if (md) parts.push(md);
    }
    finishInline();
    return parts.join("\n\n");
  }

  function escapeLabel(text) {
    return text.replace(/\\/g, "\\\\").replace(/([\[\]`*_<>!])/g, "\\$1").replace(/\s+/g, " ").trim();
  }

  function referenceUrl(raw, image) {
    if (typeof raw !== "string" || !raw.trim() || /[\u0000-\u001f\u007f]/.test(raw)) return null;
    try {
      // Resolve against the verified page, not an untrusted <base> element.
      var url = new URL(raw, location.href);
      if (url.username || url.password || !url.hostname ||
          (image ? url.protocol !== "https:" : !/^https?:$/.test(url.protocol))) return null;
      return url.href.replace(/[<>\\|`]/g, function (char) { return encodeURIComponent(char); });
    } catch (_) { return null; }
  }

  function imageMarkdown(node) {
    if (isMarketNewsPage()) return "";
    if (referenceCache.has(node)) return referenceCache.get(node);
    captureManifest.images.observed++;
    var candidates = [node.currentSrc, node.getAttribute("src"), node.getAttribute("data-src"),
      node.getAttribute("data-original"), node.getAttribute("data-lazy-src")];
    var url = null;
    for (var i = 0; i < candidates.length && !url; i++) url = referenceUrl(candidates[i], true);
    var label = escapeLabel(node.getAttribute("alt") || node.getAttribute("title") || "Image");
    var title = (node.getAttribute("title") || "").replace(/\s+/g, " ").trim();
    var titlePart = title && escapeLabel(title) !== label ? ' "' + title.replace(/([\\"])/g, "\\$1") + '"' : "";
    var result = url ? "![" + label + "](<" + url + ">" + titlePart + ")"
      : "[Image reference unavailable: " + label + (titlePart ? "; " + escapeLabel(title) : "") + "]";
    if (url) captureManifest.images.retained++;
    referenceCache.set(node, result);
    return result;
  }

  function inlineMarkdown(node, inLabel) {
    if (isMarketNewsPage()) return retainedText(node).text;
    if (isExcluded(node)) return "";
    if (node.nodeType === 3) return inLabel ? escapeLabelText(node.textContent || "") : node.textContent || "";
    if (node.nodeType !== 1) return "";
    if (node.tagName === "BR") return "\n";
    if (node.tagName === "IMG") return imageMarkdown(node);
    if (/^(SVG|CANVAS|IFRAME|VIDEO|AUDIO|OBJECT|EMBED)$/.test((node.tagName || "").toUpperCase())) {
      if (!referenceCache.has(node)) {
        captureManifest.unsupported_embeds++;
        referenceCache.set(node, "[Embedded visual or media not captured]");
      }
      return referenceCache.get(node);
    }
    if (node.tagName === "A" && node.hasAttribute("href")) {
      if (referenceCache.has(node)) return referenceCache.get(node);
      captureManifest.links.observed++;
      var href = referenceUrl(node.getAttribute("href"), false);
      var label = inlineChildren(node, true).trim() || escapeLabel(node.getAttribute("aria-label") || "Source link");
      var result = href ? "[" + label + "](<" + href + ">)" : label;
      if (href) captureManifest.links.retained++;
      referenceCache.set(node, result);
      return result;
    }
    // Preserve the established rendered-text/whitespace behavior when there is
    // no structured reference to serialize. Excluded descendants stay excluded.
    if (!node.querySelector("a[href],img,svg,canvas,iframe,video,audio,object,embed")) {
      var text = retainedText(node).text;
      return inLabel ? escapeLabelText(text) : text;
    }
    return inlineChildren(node, inLabel);
  }

  function escapeLabelText(text) {
    return text.replace(/\\/g, "\\\\").replace(/([\[\]`*_<>!])/g, "\\$1");
  }

  function inlineChildren(node, inLabel) {
    var parts = [];
    for (var i = 0; i < node.childNodes.length; i++) {
      var child = node.childNodes[i];
      var text = inlineMarkdown(child, inLabel);
      var block = isBlock(child);
      if (block && parts.length && !parts[parts.length - 1].endsWith("\n")) parts.push("\n");
      if (text) parts.push(text);
      if (block && text && !text.endsWith("\n")) parts.push("\n");
    }
    return parts.join("");
  }

  function hasExcludedAncestor(node) {
    for (var current = node; current; current = current.parentElement) {
      if (isExcluded(current)) return true;
    }
    return false;
  }

  function hasRetainedNarrative(root) {
    if (narrativeCache.has(root)) return narrativeCache.get(root);
    var nodes = root.querySelectorAll("p, ul, ol, table, blockquote");
    for (var i = 0; i < nodes.length; i++) {
      if (!hasExcludedAncestor(nodes[i]) && retainedText(nodes[i]).text.trim()) {
        narrativeCache.set(root, true);
        return true;
      }
    }
    narrativeCache.set(root, false);
    return false;
  }

  function inCommentOnlyContext(node) {
    for (var current = node; current; current = current.parentElement) {
      if (current.matches(extractionSelector) && current.querySelector(COMMENT_ROW) &&
          !hasRetainedNarrative(current)) return true;
    }
    return false;
  }

  function displayOf(node) {
    if (!displayCache.has(node)) displayCache.set(node, getComputedStyle(node).display);
    return displayCache.get(node);
  }

  function isBlock(node) {
    return node.nodeType === 1 && /^(block|flow-root|flex|grid|list-item|table|table-row)$/.test(displayOf(node));
  }

  // Preserve rendered text when unchanged; never recover an excluded subtree
  // through a parent, list item or table cell's unfiltered innerText.
  // Headings remain in Markdown but do not establish a usable article body.
  function retainedText(node, bodyOnly) {
    var cache = bodyOnly ? bodyTextCache : textCache;
    if (cache.has(node)) return cache.get(node);
    var result;
    if (node.nodeType === 3) {
      result = { text: node.textContent || "", pruned: false };
    } else if (node.nodeType !== 1) {
      result = { text: "", pruned: false };
    } else if (isExcluded(node) || (bodyOnly && /^H[1-6]$/.test(node.tagName))) {
      result = { text: "", pruned: true };
    } else if (node.tagName === "BR") {
      result = { text: "\n", pruned: false };
    } else {
      var parts = [];
      var pruned = false;
      for (var i = 0; i < node.childNodes.length; i++) {
        var element = node.childNodes[i];
        var child = retainedText(element, bodyOnly);
        var block = isBlock(element);
        if (block && parts.length && !parts[parts.length - 1].endsWith("\n")) parts.push("\n");
        if (child.text) parts.push(child.text);
        if (block && child.text && !child.text.endsWith("\n")) parts.push("\n");
        pruned = pruned || child.pruned;
      }
      result = { text: pruned ? parts.join("") : (node.innerText || ""), pruned: pruned };
    }
    cache.set(node, result);
    return result;
  }

  // Only a known row anchors a comment group. Unknown prose breaks sibling
  // grouping, and a mixed parent is never excluded as a whole. Do not mutate
  // the page: the comment scraper runs against this same DOM afterward.
  function classifyCommentUnits(node) {
    if (node.nodeType === 3) return node.textContent.trim() ? "content" : "empty";
    if (node.nodeType !== 1) return "empty";
    if (isExcluded(node)) {
      return node.matches(COMMENT_ROW) || node.querySelector(COMMENT_ROW) ? "comment" : "control";
    }
    if (/^H[1-6]$/.test(node.tagName) &&
        /^comments(?:\s*\([0-9,]+\))?$/i.test((node.innerText || "").trim())) return "heading";

    var units = [];
    var run = [];
    var anchored = false;
    var covered = 0;
    function finishRun() {
      if (anchored) {
        for (var r = 0; r < run.length; r++) commentExclusions.add(run[r]);
        covered += run.length;
      }
      run = [];
      anchored = false;
    }
    for (var i = 0; i < node.childNodes.length; i++) {
      var child = node.childNodes[i];
      var kind = classifyCommentUnits(child);
      if (kind === "empty") continue;
      units.push(kind);
      if (kind === "content") {
        finishRun();
      } else {
        run.push(child);
        anchored = anchored || kind === "comment";
      }
    }
    finishRun();
    if (!units.length) return "empty";
    if (covered === units.length) {
      commentExclusions.add(node);
      return "comment";
    }
    if (units.every(function (kind) { return kind === "control"; })) return "control";
    if (units.every(function (kind) { return kind === "heading" || kind === "control"; })) return "heading";
    return "content";
  }

  function isMarketNewsPage() {
    return /^\/news\//.test(location.pathname || "");
  }

  function cleanMarketNewsMarkdown(markdown, titleText) {
    if (!markdown) return markdown;
    titleText = (titleText || "").trim();
    var titleHeading = titleText ? "# " + titleText : "";

    var lines = markdown.split(/\r?\n/);
    var cleaned = [];
    for (var i = 0; i < lines.length; i++) {
      cleaned.push(lines[i].replace(/\s+$/, ""));
    }

    while (cleaned.length > 0 && !cleaned[0].trim()) cleaned.shift();

    var keptHeading = false;
    var out = [];
    if (
      cleaned.length > 0 &&
      cleaned[0].trim() === titleHeading
    ) {
      out.push(cleaned[0].trim());
      keptHeading = true;
      cleaned = cleaned.slice(1);
    }

    var start = 0;
    while (start < cleaned.length) {
      var current = cleaned[start].trim();
      if (!current) {
        start += 1;
        continue;
      }
      if (isMarketNewsBodyLine(current)) break;
      start += 1;
    }

    cleaned = cleaned.slice(start);

    var tail = [];
    for (var j = 0; j < cleaned.length; j++) {
      var line = cleaned[j].trim();
      if (!line) {
        tail.push("");
        continue;
      }
      if (isMarketNewsSectionStart(line)) break;
      if (isMarketNewsNoiseLine(line)) continue;
      tail.push(line);
    }

    out = out.concat(tail);

    var deduped = [];
    var seenTitleHeading = keptHeading;
    for (var d = 0; d < out.length; d++) {
      var normalized = out[d].trim ? out[d].trim() : out[d];
      if (!normalized) {
        deduped.push(out[d]);
        continue;
      }
      if (titleText && normalized === titleText) continue;
      if (titleHeading && normalized === titleHeading) {
        if (seenTitleHeading) continue;
        seenTitleHeading = true;
      }
      deduped.push(out[d]);
    }

    var compact = [];
    var blank = false;
    for (var k = 0; k < deduped.length; k++) {
      var entry = deduped[k].trim ? deduped[k].trim() : deduped[k];
      if (!entry) {
        if (!blank && compact.length > 0) compact.push("");
        blank = true;
        continue;
      }
      compact.push(entry);
      blank = false;
    }
    while (compact.length > 0 && !compact[compact.length - 1]) compact.pop();

    if (!keptHeading && compact.length > 0 && titleHeading) {
      compact.unshift(titleHeading);
    }

    return compact.join("\n");
  }

  function isMarketNewsBodyLine(line) {
    if (!line) return false;
    if (isMarketNewsNoiseLine(line)) return false;
    if (isMarketNewsSectionStart(line)) return false;

    if (/^- (?!Share$|Save$|Play$|Comments?$)/.test(line) && line.length >= 20) {
      return true;
    }

    if (/^[A-Z].{60,}$/.test(line) && !/\b(?:AM|PM)\s+ET\b/.test(line)) {
      return true;
    }

    return false;
  }

  function isMarketNewsSectionStart(line) {
    return /^(?:##|###)\s+(?:More on|Recommended For You|Related Stocks|Related news|Read more on|More Trending News)\b/i.test(
      line || ""
    ) || /^(?:See More|Source\s*\|)\b/i.test(
      line || ""
    );
  }

  function isMarketNewsNoiseLine(line) {
    line = line || "";
    if (!line) return false;

    if (
      /^(?:- )?(?:Share|Save|Play|Comments?)$/i.test(line) ||
      /^\((?:<)?\d+\s*min\)$/i.test(line) ||
      /^\(\d+\)$/.test(line) ||
      /^Follow Seeking Alpha on Google\b/i.test(line) ||
      /^See More\b/i.test(line) ||
      /^Source\s*\|/i.test(line) ||
      /\bPlease check back later\b/i.test(line) ||
      /\bContent error\b/i.test(line) ||
      /\bSomething went wrong\b/i.test(line) ||
      /\btemporarily unavailable\b/i.test(line)
    ) {
      return true;
    }

    if (
      /^By:\s+/i.test(line) ||
      /\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+\d{1,2},\s+\d{4}/.test(line) ||
      /\b(?:Today|Yesterday),?\s+\d{1,2}:\d{2}\s*(?:AM|PM)\b/i.test(line) ||
      /\b(?:AM|PM)\s+ET\b/.test(line)
    ) {
      return true;
    }

    return false;
  }

  function nodeToMarkdown(node) {
    // Recursive exclusion: check at every level
    if (isExcluded(node)) return null;

    var tag = node.tagName ? node.tagName.toLowerCase() : "";
    if (tag === "img") return imageMarkdown(node);
    // Image-only wrappers have no innerText. Visit them before the text guard.
    if (["div", "section", "figure", "picture", "article", "main"].includes(tag)) {
      return extractMarkdown(node) || null;
    }
    if (tag === "ul" || tag === "ol") {
      // :scope > li — direct children only, avoid nested list duplication
      var items = node.querySelectorAll(":scope > li");
      var lines = [];
      for (var j = 0; j < items.length; j++) {
        if (isExcluded(items[j])) continue;
        var prefix = tag === "ol" ? j + 1 + ". " : "- ";
        lines.push(prefix + inlineMarkdown(items[j]).trim());
      }
      return lines.join("\n");
    }

    if (tag === "table") return tableToMarkdown(node);

    var text = inlineMarkdown(node).trim();
    if (!text) return null;
    if (tag === "h1") return "# " + text;
    if (tag === "h2") return "## " + text;
    if (tag === "h3") return "### " + text;
    if (tag === "h4") return "#### " + text;
    if (tag === "blockquote") return "> " + text.replace(/\n/g, "\n> ");

    // p, span, etc. — direct text
    return text;
  }

  // --- Exclusion ---

  function isArticleBoilerplate(node) {
    var metadataId = /^(?:author-name|post-page-meta|post-date|post-primary-tickers)$/;
    if (metadataId.test(node.getAttribute("data-test-id") || "") ||
        metadataId.test(node.getAttribute("data-testid") || "")) return true;
    if (node.matches("time[datetime]") && node.parentElement && isBlock(node.parentElement)) {
      var standalone = Array.from(node.parentElement.childNodes).every(function (sibling) {
        return sibling === node || isBlock(sibling) ||
          (sibling.nodeType !== 1 && sibling.nodeType !== 3) || !sibling.textContent.trim();
      });
      if (standalone) return true;
    }

    // Only classify a standalone rendered block. Never discard a mixed parent
    // from its combined text, or an inline mention inside an analysis paragraph.
    if (!isBlock(node)) return false;
    var descendants = node.querySelectorAll("*");
    for (var i = 0; i < descendants.length; i++) {
      if (isBlock(descendants[i])) return false;
    }
    var text = (node.innerText || "").replace(/\u2019/g, "'").replace(/\s+/g, " ").trim();
    if (/^(?:Analyst's|Seeking Alpha's) Disclosure\s*(?::|$)/i.test(text)) return true;
    if (/^By:\s+[^.!?]{1,120}$/i.test(text)) return true;

    // Split-label layouts can leave the legal paragraphs unlabelled. Require
    // the entire block to consist of known sentences, not just a legal prefix.
    var remaining = text.toLowerCase();
    while (remaining) {
      var matched = false;
      for (var j = 0; j < ARTICLE_LEGAL_SENTENCES.length; j++) {
        var sentence = ARTICLE_LEGAL_SENTENCES[j];
        if (remaining.startsWith(sentence)) {
          remaining = remaining.slice(sentence.length).trim();
          matched = true;
          break;
        }
      }
      if (!matched) return false;
    }
    return !!text;
  }

  function isExcluded(node) {
    if (commentExclusions.has(node)) return true;
    if (node.matches && node.matches(COMMENT_ROW + ', button, input, select, textarea, [role="button"]')) return true;
    // Tag-based exclusion
    var tag = node.tagName ? node.tagName.toLowerCase() : "";
    if (
      tag === "nav" ||
      tag === "footer" ||
      tag === "aside" ||
      tag === "script" ||
      tag === "style"
    )
      return true;

    // Match semantic class tokens, not incidental substrings such as
    // "no-sidebar" or "commentary-layout" on an article's ancestors.
    var cls = typeof node.className === "string" ? node.className : "";
    var classes = cls.split(/\s+/);
    for (var i = 0; i < classes.length; i++) {
      if (/^(?:ad-|related-|cta-|(?:promo|comments?|sidebar|newsletter)(?:[-_]|$))/.test(classes[i])) return true;
    }
    if (node.nodeType !== 1) return false;
    if (displayOf(node) === "none") return true;
    if (isMarketNewsPage()) return false;
    if (!articleExclusionCache.has(node)) {
      articleExclusionCache.set(node, isArticleBoilerplate(node));
    }
    return articleExclusionCache.get(node);
  }

  // --- Table → Markdown ---

  function tableToMarkdown(table) {
    var rows = table.rows;
    var caption = !isMarketNewsPage() && table.caption ? inlineMarkdown(table.caption).trim() : "";
    if (rows.length === 0) return caption;
    var lines = [];
    for (var r = 0; r < rows.length; r++) {
      if (hasExcludedAncestor(rows[r])) continue;
      var cells = rows[r].cells;
      var line = "| ";
      for (var c = 0; c < cells.length; c++) {
        line += inlineMarkdown(cells[c]).trim().replace(/\|/g, "\\|") + " | ";
      }
      var first = lines.length === 0;
      lines.push(line);
      if (first) {
        var sep = "| ";
        for (var s = 0; s < cells.length; s++) sep += "--- | ";
        lines.push(sep);
      }
    }
    return (caption ? caption + "\n\n" : "") + lines.join("\n");
  }
})();
