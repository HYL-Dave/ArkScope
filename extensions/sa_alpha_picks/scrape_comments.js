// scrape_comments.js — Injected into SA Alpha Picks article page
// Extracts comments from the article page.
//
// SA DOM structure (as of 2026-03):
//   Comments are lazy-loaded by scrolling, inside paywall-full-content.
//   Each comment is a div with class containing "border-t" + "separator".
//   Structure per comment:
//     div.border-t-share-separator-thin
//       └─ div (avatar + content)
//           ├─ username (link or text)
//           ├─ date ("Feb 17, 2142, 3:02 PM" or relative variants)
//           ├─ badges ("Premium", "Investing Group")
//           └─ div.break-words (comment text)

(function () {
  "use strict";

  // Reuse the same date/parser semantics during traversal and final extraction.
  globalThis.__arkReadComments = readComments;
  return readComments();

  function readComments(options) {
    var commentEls = document.querySelectorAll('[class*="border-t-share-separator-thin"]');
    var timeObservation = observeCommentTime();
    var comments = [];
    var parsedRows = new Map();
    for (var i = 0; i < commentEls.length; i++) {
      var parsed = parseComment(commentEls[i], timeObservation);
      if (parsed) {
        if (options && options.includeDomIndex) parsed.dom_index = i;
        comments.push(parsed);
        parsedRows.set(commentEls[i], parsed);
      }
    }
    resolveReplyParents(comments);
    if (!options || !options.includeDomIndex) {
      observeThreadRoots(commentEls, parsedRows, comments);
    }
    return { comments: comments };
  }

  function observeThreadRoots(elements, parsedRows, comments) {
    var idCounts = new Map();
    comments.forEach(function (comment) {
      idCounts.set(comment.comment_id, (idCounts.get(comment.comment_id) || 0) + 1);
      comment.root_comment_id = null;
      comment.root_relation_source = "unknown";
      comment.structure_version = 1;
      comment.structure_snapshot_complete = false;
      comment.addressed_comment_id = comment.parent_comment_id;
      comment.addressed_relation_source = comment.parent_comment_id ? "mention_inferred" : "unknown";
    });
    function isRow(el) {
      return el && el.tagName === 'DIV' && el.classList.contains('border-t-share-separator-thin');
    }
    // Observed Firefox shape: root + reply container, with one row per wrapper.
    // A missing parent or mention match is not evidence of DOM membership.
    Array.from(elements).forEach(function (root) {
      var group = root.parentElement;
      var replies = root.nextElementSibling;
      if (!isRow(root) || root.classList.contains('pl-52') || !group || group.tagName !== 'DIV'
          || group.firstElementChild !== root) return;
      if (group.children.length === 1) {
        var list = group.parentElement;
        var scope = list && list.parentElement;
        if (!list || list.tagName !== 'DIV' || !scope || !scope.classList.contains('paywall-full-content')
            || !Array.from(scope.querySelectorAll('h2,h3,h4,[role="heading"]')).some(function (heading) {
              return !list.contains(heading) && /^comments\s*\([\d,]+\)$/i.test(heading.textContent.trim());
            })) return;
      } else if (group.children.length !== 2 || !replies || replies.tagName !== 'DIV'
          || !replies.classList.contains('print:block') || isRow(replies)) return;
      var members = [root];
      var valid = Array.from(replies ? replies.children : []).every(function (wrapper, index) {
        if (wrapper.tagName !== 'DIV') return false;
        if (wrapper.classList.contains('mb-18') && wrapper.classList.contains('ml-52')) {
          return index === replies.children.length - 1
            && !wrapper.querySelector('[class*="border-t-share-separator-thin"]');
        }
        var row = wrapper.firstElementChild;
        if (wrapper.children.length !== 1 || !isRow(row) || !row.classList.contains('pl-52')
            || row.querySelector('[class*="border-t-share-separator-thin"]')) return false;
        members.push(row);
        return true;
      });
      if (!valid || root.querySelector('[class*="border-t-share-separator-thin"]')
          || !members.every(function (row) {
            var parsed = parsedRows.get(row);
            return parsed && idCounts.get(parsed.comment_id) === 1;
          })) return;
      members.forEach(function (row) {
        var parsed = parsedRows.get(row);
        parsed.root_comment_id = parsedRows.get(root).comment_id;
        parsed.root_relation_source = "dom";
      });
    });
    var complete = comments.length === elements.length && comments.length > 0
      && comments.every(function (comment) { return comment.root_relation_source === 'dom'; });
    comments.forEach(function (comment) { comment.structure_snapshot_complete = complete; });
  }

  function parseComment(el, timeObservation) {
    var textEl = el.querySelector('div[class*="break-words"]');
    var text = normalizeWhitespace(textEl ? textEl.innerText : "");
    if (!text || text.length < 3) return null;

    var commenter = extractCommenter(el);
    var commentDate = extractCommentDate(el, textEl);
    var upvotes = extractUpvotes(el);

    var hash = 0;
    var raw = (commenter || "") + ":" + (commentDate || "") + ":" + text.substring(0, 100);
    for (var h = 0; h < raw.length; h++) {
      hash = (hash << 5) - hash + raw.charCodeAt(h);
      hash |= 0;
    }

    var comment = {
      comment_id: "syn_" + Math.abs(hash).toString(36),
      parent_comment_id: null,
      commenter: commenter.substring(0, 200),
      comment_text: text,
      upvotes: upvotes,
      comment_date: commentDate,
    };
    if (timeObservation) comment.comment_time = extractCommentTime(el, textEl, timeObservation);
    return comment;
  }

  function observeCommentTime() {
    var observedAt;
    try { observedAt = new Date().toISOString(); }
    catch (_) { return null; }
    var browserTimezone = null;
    try {
      var zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
      if (typeof zone === 'string' && zone.length > 0 && zone.length <= 64) browserTimezone = zone;
    } catch (_) { /* Relative evidence stays unanchored without a browser zone. */ }
    return {observed_at: observedAt, browser_timezone: browserTimezone};
  }

  function extractCommentTime(el, textEl, observation) {
    var evidence = {version: 1, kind: 'unavailable', raw: '',
      observed_at: observation.observed_at, browser_timezone: observation.browser_timezone};
    function inHeader(node) {
      return node.closest('[class*="border-t-share-separator-thin"]') === el
        && (!textEl || (!textEl.contains(node) && !node.contains(textEl)
          && (node.compareDocumentPosition(textEl) & Node.DOCUMENT_POSITION_FOLLOWING)));
    }
    function select(kind, raw) {
      if (typeof raw === 'string' && raw.length <= 160) {
        evidence.kind = kind;
        evidence.raw = raw;
      }
      return evidence;
    }
    var times = el.querySelectorAll('time[datetime]');
    for (var i = 0; i < times.length; i++) {
      if (!inHeader(times[i])) continue;
      var raw = times[i].getAttribute('datetime');
      if (raw && raw.trim()) return select('dom_datetime', raw);
    }

    // This evidence path never calls or changes the legacy identity date parser.
    var headerDate = /^(?:(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+\d{1,2},?\s+\d{4}(?:,?\s+\d{1,2}:\d{2}\s*(?:AM|PM))?|(?:Today|Yesterday)(?:,?\s+\d{1,2}:\d{2}\s*(?:AM|PM))?|\d{4}-\d{2}-\d{2}(?:T\S+)?|\d{1,2}\/\d{1,2}\/\d{4}(?:,?\s+\d{1,2}:\d{2}\s*(?:AM|PM))?)$/i;
    var nodes = el.querySelectorAll('time, span, a, div');
    for (var j = 0; j < nodes.length; j++) {
      var node = nodes[j];
      if (!inHeader(node) || node.matches('a[href*="/user/"], a[href*="/author/"]')) continue;
      var text = node.innerText;
      if (typeof text !== 'string' || !text.trim() || text.length > 160) continue;
      if (node.tagName === 'TIME' || headerDate.test(normalizeWhitespace(text))) return select('header_text', text);
    }
    return evidence;
  }

  function extractCommenter(el) {
    var commenter = "";
    var nameEl = el.querySelector('a[href*="/user/"]') || el.querySelector('a[href*="/author/"]');
    if (nameEl) commenter = normalizeWhitespace(nameEl.innerText);
    if (commenter) return commenter;

    var spans = el.querySelectorAll('span, a, strong');
    for (var i = 0; i < spans.length; i++) {
      var text = normalizeWhitespace(spans[i].innerText);
      if (text.length > 2 && text.length < 40 && text.indexOf('\n') < 0) {
        return text;
      }
    }
    return "";
  }

  function extractCommentDate(el, textEl) {
    var timeEl = Array.from(el.querySelectorAll('time[datetime]')).find(function (node) {
      return !textEl || !textEl.contains(node);
    });
    if (timeEl) {
      var datetimeAttr = normalizeDatetimeAttr(timeEl.getAttribute('datetime'));
      if (datetimeAttr) return datetimeAttr;
      var timeText = normalizeTextDate(timeEl.innerText);
      if (timeText) return timeText;
    }

    var candidates = [];
    var seen = {};

    function addCandidate(value) {
      var normalized = normalizeWhitespace(value);
      if (!normalized || seen[normalized]) return;
      seen[normalized] = true;
      candidates.push(normalized);
    }

    var nodes = el.querySelectorAll('span, a, div');
    for (var i = 0; i < nodes.length; i++) {
      var node = nodes[i];
      if (textEl && (textEl.contains(node) || node.contains(textEl))) continue;
      var text = normalizeWhitespace(node.innerText);
      if (!text || text.length > 80 || text.indexOf('\n') >= 0) continue;
      addCandidate(text);
    }

    for (var j = 0; j < candidates.length; j++) {
      var parsed = normalizeTextDate(candidates[j]);
      if (parsed) return parsed;
    }
    return null;
  }

  function extractUpvotes(el) {
    var upvotes = 0;
    var allSpans = el.querySelectorAll('span, button');
    for (var i = 0; i < allSpans.length; i++) {
      var text = normalizeWhitespace(allSpans[i].innerText);
      if (/^\d+$/.test(text)) {
        var value = parseInt(text, 10);
        if (value > 0 && value < 10000) {
          upvotes = value;
          break;
        }
      }
    }
    return upvotes;
  }

  function resolveReplyParents(comments) {
    for (var i = 0; i < comments.length; i++) {
      var mentionTokens = extractLeadingMentionTokens(comments[i].comment_text);
      if (!mentionTokens.length) continue;

      var candidatesByName = {};
      for (var j = i - 1; j >= 0; j--) {
        var prior = comments[j];
        if (!prior.commenter || candidatesByName[prior.commenter]) continue;
        candidatesByName[prior.commenter] = {
          comment_id: prior.comment_id,
          index: j,
          tokens: tokenizeName(prior.commenter),
        };
      }

      var matches = [];
      for (var name in candidatesByName) {
        if (!Object.prototype.hasOwnProperty.call(candidatesByName, name)) continue;
        var candidate = candidatesByName[name];
        var score = scoreMentionMatch(mentionTokens, candidate.tokens);
        if (score <= 0) continue;
        matches.push({
          score: score,
          token_count: candidate.tokens.length,
          index: candidate.index,
          comment_id: candidate.comment_id,
        });
      }

      if (!matches.length) continue;

      matches.sort(function (a, b) {
        if (b.score !== a.score) return b.score - a.score;
        if (b.token_count !== a.token_count) return b.token_count - a.token_count;
        return b.index - a.index;
      });

      if (
        matches.length > 1 &&
        matches[1].score === matches[0].score &&
        matches[1].token_count === matches[0].token_count
      ) {
        continue;
      }
      comments[i].parent_comment_id = matches[0].comment_id;
    }
  }

  function scoreMentionMatch(mentionTokens, commenterTokens) {
    if (!mentionTokens.length || !commenterTokens.length) return 0;
    if (isTokenPrefix(commenterTokens, mentionTokens)) {
      return 100 + commenterTokens.length;
    }
    if (commenterTokens[0] === mentionTokens[0]) {
      return commenterTokens.length === 1 ? 10 : 1;
    }
    return 0;
  }

  function isTokenPrefix(expectedTokens, actualTokens) {
    if (expectedTokens.length > actualTokens.length) return false;
    for (var i = 0; i < expectedTokens.length; i++) {
      if (expectedTokens[i] !== actualTokens[i]) return false;
    }
    return true;
  }

  function extractLeadingMentionTokens(text) {
    if (!text || text.charAt(0) !== '@') return [];
    var raw = text.substring(1, 120);
    return tokenizeName(raw);
  }

  function tokenizeName(value) {
    var normalized = normalizeWhitespace(value)
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, ' ')
      .trim();
    return normalized ? normalized.split(/\s+/) : [];
  }

  function normalizeWhitespace(value) {
    return (value || '').replace(/\s+/g, ' ').trim();
  }

  function normalizeDatetimeAttr(value) {
    var text = normalizeWhitespace(value);
    if (!/^\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$/.test(text)) return null;

    var parsed = Date.parse(text);
    if (!isNaN(parsed)) return serializeLocalDate(new Date(parsed));
    return null;
  }

  function normalizeTextDate(value) {
    var text = normalizeWhitespace(value);
    if (!text) return null;

    var parsed = parseDateText(text);
    if (!parsed) return null;
    return serializeLocalDate(parsed);
  }

  function parseDateText(text) {
    var relativeMatch = text.match(/\b(Today|Yesterday)\b[,]?\s+(\d{1,2}:\d{2}\s*(?:AM|PM))/i);
    if (relativeMatch) {
      var now = new Date();
      var dayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate());
      if (/^yesterday$/i.test(relativeMatch[1])) {
        dayStart.setDate(dayStart.getDate() - 1);
      }
      var relDate = applyClockTime(dayStart, relativeMatch[2]);
      if (relDate) return relDate;
    }

    var isoMatch = text.match(/\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?\b/);
    if (isoMatch) {
      var isoParsed = Date.parse(isoMatch[0]);
      if (!isNaN(isoParsed)) return new Date(isoParsed);
    }

    var absMatch = text.match(/\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?\s+\d{1,2},\s*\d{4},?\s+\d{1,2}:\d{2}\s*(?:AM|PM)\b/i);
    if (absMatch) {
      var cleaned = absMatch[0].replace(/Sept/i, 'Sep');
      var absParsed = Date.parse(cleaned);
      if (!isNaN(absParsed)) return new Date(absParsed);
    }

    var numericMatch = text.match(/\b\d{1,2}\/\d{1,2}\/\d{4},?\s+\d{1,2}:\d{2}\s*(?:AM|PM)\b/i);
    if (numericMatch) {
      var numericParsed = Date.parse(numericMatch[0]);
      if (!isNaN(numericParsed)) return new Date(numericParsed);
    }

    return null;
  }

  function serializeLocalDate(date) {
    var year = String(date.getFullYear());
    var month = String(date.getMonth() + 1).padStart(2, '0');
    var day = String(date.getDate()).padStart(2, '0');
    var hours = String(date.getHours()).padStart(2, '0');
    var minutes = String(date.getMinutes()).padStart(2, '0');
    var seconds = String(date.getSeconds()).padStart(2, '0');
    return year + '-' + month + '-' + day + 'T' + hours + ':' + minutes + ':' + seconds;
  }

  function applyClockTime(baseDate, clockText) {
    var match = clockText.match(/(\d{1,2}):(\d{2})\s*(AM|PM)/i);
    if (!match) return null;
    var hours = parseInt(match[1], 10);
    var minutes = parseInt(match[2], 10);
    var meridiem = match[3].toUpperCase();
    if (hours === 12) hours = 0;
    if (meridiem === 'PM') hours += 12;

    var result = new Date(baseDate.getTime());
    result.setHours(hours, minutes, 0, 0);
    return result;
  }
})();
