(function (root) {
  "use strict";

  function contextError(evidence) {
    var error = new Error('Article document changed during capture');
    error.code = 'article_context_changed';
    error.evidence = evidence || null;
    return error;
  }

  function validatePolicy(value) {
    function require(ok) {if (!ok) throw new Error('comment_scan_policy_invalid');}
    if (value === null || value === undefined) return null;
    require(value && typeof value === 'object' && !Array.isArray(value));
    require(['recent','history'].includes(value.scope) && value.coverage === 'unverified');
    require(['displayed_date_browser_local_if_unzoned','comment_event_time_v1'].includes(value.date_basis));
    function instant(raw) {
      require(typeof raw === 'string');
      var match = raw.match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{3}|\d{6}))?)?(Z|([+-])(\d{2}):(\d{2}))$/);
      require(match);
      var year=+match[1], month=+match[2], day=+match[3];
      var hour=+match[4], minute=+match[5], second=+(match[6] || 0);
      require(year>=1 && month>=1 && month<=12 && day>=1 && day<=31
        && hour<=23 && minute<=59 && second<=59);
      var wall=new Date(0);
      wall.setUTCFullYear(year,month-1,day);
      wall.setUTCHours(hour,minute,second,0);
      require(wall.getUTCFullYear()===year && wall.getUTCMonth()===month-1 && wall.getUTCDate()===day);
      var offset=0;
      if (match[8] !== 'Z') {
        require(+match[10]<=23 && +match[11]<=59);
        offset=(+match[10]*60 + +match[11])*60000*(match[9]==='+' ? 1 : -1);
      }
      // Match native's exact duration check, without Date.parse rollover or microsecond loss.
      return BigInt(wall.getTime()-offset)*1000n + BigInt((match[7] || '').padEnd(6,'0'));
    }
    var reference=instant(value.reference_at);
    if (value.scope === 'recent') {
      require(value.window_days === 30 && reference-instant(value.cutoff_at) === BigInt(30*86400000)*1000n);
    } else require(value.window_days === null && value.cutoff_at === null);
    var counts=['recent_count','older_count','unknown_date_count','context_count','deferred_historical_controls'];
    counts.forEach(function (key) {require(Number.isSafeInteger(value[key]) && value[key]>=0 && value[key]<=1000000);});
    require(value.context_count<=value.older_count);
    var result={};
    ['scope','window_days','reference_at','cutoff_at','date_basis','coverage'].concat(counts)
      .forEach(function (key) {result[key]=value[key];});
    return result;
  }

  function commentPolicy(comments, scope, nowMs) {
    scope = scope === 'history' ? 'history' : 'recent';
    var cutoff = nowMs - 30 * 86400000;
    var referenceAt = new Date(nowMs).toISOString(), cutoffAt = new Date(cutoff).toISOString();
    var referenceEvent = referenceAt.replace('Z','000+00:00'), cutoffEvent = cutoffAt.replace('Z','000+00:00');
    var byId = new Map(), selected = new Set(), kinds = new Map();
    var counts = {recent_count:0,older_count:0,unknown_date_count:0,context_count:0};
    comments.forEach(function (row) {
      byId.set(row.comment_id, row);
      var event = root.SACommentTime ? root.SACommentTime.normalizeCommentTime(row.comment_time) : null;
      var date = event && event.comment_event_at;
      var kind = !date || date > referenceEvent ? 'unknown' : date >= cutoffEvent ? 'recent' : 'older';
      kinds.set(row.comment_id, kind);
      counts[kind === 'unknown' ? 'unknown_date_count' : kind + '_count']++;
      if (scope === 'history' || kind !== 'older') selected.add(row.comment_id);
    });
    // Resolve context before filtering; parent age never determines reply age.
    Array.from(selected).forEach(function (id) {
      var seen = new Set();
      for (var row = byId.get(id); row && row.parent_comment_id && !seen.has(row.parent_comment_id);) {
        seen.add(row.parent_comment_id);
        row = byId.get(row.parent_comment_id);
        if (row) selected.add(row.comment_id);
      }
    });
    var priorities = {};
    comments.forEach(function (row) {
      if (kinds.get(row.comment_id) === 'older' && selected.has(row.comment_id) && scope !== 'history') counts.context_count++;
      priorities[row.dom_index] = selected.has(row.comment_id) ? 0 : 2;
    });
    // Priority is not retention: already materialized older rows cost no extra
    // provider request and remain available as context. Nothing is deleted.
    return {comments:comments,
      priorities:priorities, summary:validatePolicy(Object.assign({scope:scope,window_days:scope === 'recent' ? 30 : null,
        reference_at:referenceAt,cutoff_at:scope === 'recent' ? cutoffAt : null,
        date_basis:'comment_event_time_v1',coverage:'unverified',
        deferred_historical_controls:0},counts))};
  }

  // Events are observations, not cancellable navigation or a request counter.
  function watchNavigation(tabs, tabId, initialUrl) {
    var events = [], count = 0;
    function record(kind) {count++; if (events.length < 16) events.push(kind);}
    function updated(id, change) {
      if (id !== tabId) return;
      if (change.status === 'loading') record('document_loading');
      else if (change.url && change.url.split('#')[0] !== initialUrl.split('#')[0]) record('url_changed');
    }
    function removed(id) {if (id === tabId) record('tab_closed');}
    function created(tab) {if (tab.openerTabId === tabId) record('new_context');}
    tabs.onUpdated.addListener(updated);
    tabs.onRemoved.addListener(removed);
    tabs.onCreated.addListener(created);
    function evidence() {return {event_count:count, events:events.slice()};}
    return {
      assert:function () {if (count) throw contextError(evidence());},
      evidence:evidence,
      close:function () {
        tabs.onUpdated.removeListener(updated);
        tabs.onRemoved.removeListener(removed);
        tabs.onCreated.removeListener(created);
      },
    };
  }

  // Isolated-world witness also detects same-URL reloads and BFCache restoration.
  function documentState(options) {
    function articleId(value) {
      try {
        var url = new URL(value, location.href);
        if (url.protocol !== 'https:' || url.hostname !== 'seekingalpha.com'
            || url.username || url.password || url.port) return null;
        var match = url.pathname.match(/^\/(?:alpha-picks\/articles|article)\/(\d+)(?:-[^/]*)?\/?$/);
        return match ? match[1] : null;
      } catch (_) {return null;}
    }
    var canonical = document.querySelector('link[rel="canonical"][href]');
    var valid = articleId(location.href) === String(options.articleId)
      && (!canonical || articleId(canonical.href) === String(options.articleId));
    if (options.detailUrl !== undefined) valid = valid && articleId(options.detailUrl) === String(options.articleId);
    var state = globalThis.__arkCommentDocument;
    if (options.phase === 'begin' && valid) {
      if (state) removeEventListener('pagehide', state.onHide);
      state = {token:options.token,hidden:false};
      state.onHide = function () {state.hidden = true;};
      addEventListener('pagehide', state.onHide);
      globalThis.__arkCommentDocument = state;
    }
    var ok = valid && !!state && state.token === options.token && !state.hidden;
    if (options.phase === 'end' && state && state.token === options.token) {
      removeEventListener('pagehide', state.onHide);
      delete globalThis.__arkCommentDocument;
    }
    return {ok:ok, url:location.href};
  }

  function startAtComments() {
    var headings = Array.from(document.querySelectorAll('h2, h3, h4, [role="heading"]'));
    var anchor = headings.find(function (node) {
      return !node.closest('article') && /^comments(?:\s*\([\d,]+\))?$/i.test(node.textContent.trim());
    }) || document.querySelector('[class*="border-t-share-separator-thin"]');
    if (!anchor) return {positioned:false};
    var rect = anchor.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0 || !Number.isFinite(rect.top)) return {positioned:false};
    window.scrollTo(0, window.scrollY + rect.top);
    return {positioned:true};
  }

  function createScrollDiagnostics() {
    var observations = [], seen = 0, incomplete = 0, hidden = 0, renderWaits = 0, maxRoundMs = 0;
    var firstUnresolved = null;
    function number(value) {
      return Number.isFinite(value) && value >= 0 && value <= Number.MAX_SAFE_INTEGER ? value : null;
    }
    function boolean(value) {return typeof value === 'boolean' ? value : null;}
    function tag(value) {
      return ['a','button','div','span','section','article','main','body','html','form',
        'input','ul','ol','li','p','nav','aside','header','footer'].includes(value) ? value : 'other';
    }
    function control(item) {
      var reason = ['nested_control','outside_comment_controls','label_unrecognized','link_new_context',
        'link_navigation','form_submission'].includes(item.reason) ? item.reason : 'other';
      var label = typeof item.label === 'string' ? item.label.slice(0, 100) : '';
      return {tag:tag(item.tag), reason:reason,
        intent:/\brepl(?:y|ies)\b/i.test(label) ? 'replies' : /\bcomments?\b/i.test(label) ? 'comments' : 'other',
        in_comment_scope:boolean(item.in_comment_scope), has_href:typeof item.href === 'string',
        ancestor_tags:(Array.isArray(item.ancestors) ? item.ancestors.slice(0, 4) : [])
          .map(function (parent) {return tag(parent && parent.tag);})};
    }
    return {
      observe:function (check, round, elapsedMs, roundMs) {
        check = check || {};
        var progress = null, raw = check.progress;
        var geometryKeys = ['scroll_y_before','scroll_y_after','document_height','viewport_height'];
        if (raw && geometryKeys.every(function (key) {return number(raw[key]) !== null;})) {
          progress = {};
          geometryKeys.forEach(function (key) {progress[key] = raw[key];});
        }
        var audit = check.control_audit || {};
        var controls = (Array.isArray(audit.items) ? audit.items.slice(0, 64) : [])
          .filter(function (item) {return item && item.unresolved === true;});
        var observation = {
          round:round, elapsed_ms:number(elapsedMs), round_ms:number(roundMs),
          comments:number(check.comments), at_bottom:boolean(check.atBottom),
          loading:boolean(check.loading), click_count:number(check.click_count),
          traversal_steps:number(check.traversal_steps), render_wait_incomplete:boolean(check.render_wait_incomplete),
          visibility_state:['visible','hidden'].includes(check.visibility_state) ? check.visibility_state : null,
          document_has_focus:boolean(check.document_has_focus), progress:progress,
          budget_exhausted:boolean(check.budget_exhausted),
          unresolved_count:number(audit.unresolved_candidates),
          unresolved_controls:controls.slice(0, 4).map(control),
          unresolved_controls_truncated:controls.length > 4 || audit.omitted_count > 0,
        };
        observation.complete = progress !== null && observation.comments !== null && observation.at_bottom !== null;
        seen++;
        if (!observation.complete) incomplete++;
        if (observation.visibility_state === 'hidden') hidden++;
        if (observation.render_wait_incomplete === true) renderWaits++;
        if (!firstUnresolved && observation.unresolved_count > 0) firstUnresolved = observation;
        maxRoundMs = Math.max(maxRoundMs, observation.round_ms || 0);
        observations.push(observation);
        // Keep initial control evidence and the tail without growing with the thread.
        if (observations.length > 12) observations.splice(1, 1);
        return observation;
      },
      summary:function () {
        return {observations:observations.slice(), omitted_observations:seen - observations.length,
          first_unresolved_observation:firstUnresolved,
          incomplete_observations:incomplete, hidden_rounds:hidden,
          render_wait_incomplete_rounds:renderWaits, max_round_ms:maxRoundMs};
      },
    };
  }

  function createScanMetrics() {
    var stages = ['read_comments_ms','classify_controls_ms','click_controls_ms','loading_ms','traversal_ms'];
    var summary = {rounds:0,measured_rounds:0,max_round_ms:0,round_ms_total:0,bottom_rounds:0,loading_rounds:0,
      unresolved_rounds:0,render_wait_rounds:0,clicks:0,traversal_steps:0,max_stable_bottom_rounds:0,
      timing_measured_rounds:0,timing_unavailable_rounds:0,timed_round_ms_total:0,
      dispatch_to_entry_ms_total:0,page_execution_ms_total:0,exit_to_receipt_ms_total:0};
    stages.forEach(function (key) {summary[key] = 0;});
    function number(value) {return Number.isSafeInteger(value) && value >= 0 ? value : 0;}
    function add(key, value) {summary[key] = Math.min(Number.MAX_SAFE_INTEGER, summary[key] + number(value));}
    function clock(value) {return Number.isFinite(value) && value >= 0 && value <= Number.MAX_SAFE_INTEGER;}
    function intervals(page, boundary, roundMs) {
      if (!page || !boundary || !clock(page.time_origin_ms) || !page.time_origin_ms
          || !clock(boundary.time_origin_ms) || !boundary.time_origin_ms
          || boundary.receipt_time_origin_ms !== boundary.time_origin_ms
          || !clock(page.entry_ms) || !clock(page.exit_ms) || page.exit_ms < page.entry_ms
          || !clock(boundary.dispatch_ms) || !clock(boundary.receipt_ms)
          || !Number.isSafeInteger(roundMs) || roundMs < 0
          || roundMs !== Math.floor(boundary.receipt_ms - boundary.dispatch_ms)) return null;
      // Translate relative clocks using their origins, never the wall clock.
      var offset = page.time_origin_ms - boundary.time_origin_ms;
      var times = [offset + page.entry_ms - boundary.dispatch_ms, page.exit_ms - page.entry_ms,
        boundary.receipt_ms - (offset + page.exit_ms)];
      if (!times.every(clock)) return null;
      times = times.map(Math.floor);
      if (times.reduce(function (sum, value) {return sum + value;}, 0) > roundMs) return null;
      return times;
    }
    return {
      observe:function (check, roundMs, boundary) {
        check = check || {};
        add('rounds', 1);
        add('round_ms_total', roundMs);
        summary.max_round_ms = Math.max(summary.max_round_ms, number(roundMs));
        if (check.atBottom === true) add('bottom_rounds', 1);
        if (check.loading === true) add('loading_rounds', 1);
        if (check.control_audit && check.control_audit.unresolved_candidates > 0) add('unresolved_rounds', 1);
        if (check.render_wait_incomplete === true) add('render_wait_rounds', 1);
        add('clicks', check.click_count);
        add('traversal_steps', check.traversal_steps);
        var times = check.stage_timings;
        if (times && stages.every(function (key) {return Number.isSafeInteger(times[key]) && times[key] >= 0;})) {
          add('measured_rounds', 1);
          stages.forEach(function (key) {add(key, times[key]);});
        }
        var timing = intervals(check.page_timing, boundary, roundMs);
        if (timing) {
          add('timing_measured_rounds', 1);
          add('timed_round_ms_total', roundMs);
          add('dispatch_to_entry_ms_total', timing[0]);
          add('page_execution_ms_total', timing[1]);
          add('exit_to_receipt_ms_total', timing[2]);
        } else add('timing_unavailable_rounds', 1);
      },
      stableBottom:function (rounds) {summary.max_stable_bottom_rounds = Math.max(summary.max_stable_bottom_rounds, number(rounds));},
      summary:function () {return Object.assign({}, summary);},
    };
  }

  // Serialized by scripting.executeScript: keep DOM helpers inside this function.
  async function scanPage(options) {
    var pageEnteredAt = performance.now(), pageTimeOrigin = performance.timeOrigin;
    options = options || {};
    var stageTimings = {read_comments_ms:0,classify_controls_ms:0,click_controls_ms:0,loading_ms:0,traversal_ms:0};
    var phaseStarted = performance.now();
    function endPhase(name) {
      var now = performance.now();
      stageTimings[name] = Math.max(0, Math.floor(now - phaseStarted));
      phaseStarted = now;
    }
    function finish(result, phase) {
      endPhase(phase);
      result.stage_timings = stageTimings;
      result.page_timing = {time_origin_ms:pageTimeOrigin,entry_ms:pageEnteredAt,exit_ms:performance.now()};
      return result;
    }
    function expired() {return Number.isFinite(options.deadlineMs) && Date.now() >= options.deadlineMs;}
    if (expired()) return finish({budget_exhausted:true}, 'read_comments_ms');
    if (options.token && (!globalThis.__arkCommentDocument
        || globalThis.__arkCommentDocument.token !== options.token
        || globalThis.__arkCommentDocument.hidden)) return finish({page_changed:true}, 'read_comments_ms');
    if (options.startAtComments) globalThis.SACommentCapture.startAtComments();
    var rowSelector = '[class*="border-t-share-separator-thin"]';
    var commentEls = document.querySelectorAll(rowSelector);
    var scrollBefore = window.scrollY;
    var atBottom = (window.innerHeight + window.scrollY) >= (document.body.scrollHeight - 200);
    var pageMiddle = document.body.scrollHeight / 2;
    var controls = Array.from(document.querySelectorAll('button, a, [role="button"]'));
    if (expired()) return finish({comments:commentEls.length,budget_exhausted:true}, 'read_comments_ms');
    var initialUrl = location.href.split('#')[0];
    var readComments = globalThis.__arkReadComments ? globalThis.__arkReadComments({includeDomIndex:true}).comments : [];
    var activity = null, documentState = globalThis.__arkCommentDocument;
    if (options.trackProgress && documentState && documentState.token === options.token) {
      var seen = documentState.seenComments || (documentState.seenComments = new Map());
      activity = {new_ids:0,expanded_comments:0};
      readComments.forEach(function (row) {
        var length = typeof row.comment_text === 'string' ? row.comment_text.length : 0;
        if (!seen.has(row.comment_id)) activity.new_ids++;
        else if (length > seen.get(row.comment_id)) activity.expanded_comments++;
        seen.set(row.comment_id, Math.max(length, seen.get(row.comment_id) || 0));
      });
    }
    var policy = globalThis.SACommentCapture.commentPolicy(readComments,
      options.scope, Number.isFinite(options.nowMs) ? options.nowMs : Date.now());
    var rowIndices = new Map(Array.from(commentEls).map(function (row, index) {return [row,index];}));
    if (expired()) return finish({comments:commentEls.length,budget_exhausted:true}, 'read_comments_ms');
    endPhase('read_comments_ms');

    function inReplyFooter(element) {
      // Observed SA layout: parent row + reply list ending in a separate footer.
      var footer = element.parentElement;
      var replies = footer && footer.parentElement;
      var parentRow = replies && replies.previousElementSibling;
      if (!footer || !footer.matches('div.mb-18.ml-52') || footer.children.length !== 1
          || footer.firstElementChild !== element || !replies || replies.tagName !== 'DIV'
          || !replies.classList.contains('print:block') || replies.lastElementChild !== footer
          || !parentRow || !parentRow.matches(rowSelector) || replies.parentElement.children.length !== 2) return false;
      var rows = Array.from(replies.children).slice(0, -1);
      return rows.length > 0 && rows.every(function (wrapper) {
        var row = wrapper.firstElementChild;
        return wrapper.tagName === 'DIV' && wrapper.children.length === 1 && row
          && row.matches(rowSelector) && row.classList.contains('pl-52');
      });
    }

    function inCommentScope(element) {
      if (element.closest(rowSelector) || inReplyFooter(element)) return true;
      for (var parent = element.parentElement; parent; parent = parent.parentElement) {
        if (parent.matches('body, main, article, .paywall-full-content')) return false;
        var heading = parent.querySelector('h2, h3, h4, [role="heading"]');
        if (heading && /^comments(?:\s*\([\d,]+\))?$/i.test(heading.textContent.trim())
            && parent.querySelector(rowSelector) && !parent.querySelector('article')) return true;
      }
      return false;
    }

    function unavailable(element) {
      if (element.disabled || element.getAttribute('aria-disabled') === 'true'
          || element.closest('[inert]')) return 'control_disabled';
      var style = getComputedStyle(element);
      var rect = element.getBoundingClientRect();
      if (element.offsetParent === null || style.display === 'none' || style.visibility === 'hidden'
          || rect.width <= 0 || rect.height <= 0) return 'control_hidden';
      return null;
    }

    function rejection(element, label) {
      if (element.parentElement && element.parentElement.closest('button, a, [role="button"]')) return 'nested_control';
      if (!inCommentScope(element)) return 'outside_comment_controls';
      var inlineText = element.closest('[class*="break-words"]');
      var textExpansion = inlineText && /^(?:show|read|see) more(?:\s*\.\.\.)?$/i.test(label);
      if (/^(?:show|read|see) less$/i.test(label)) return 'already_expanded';
      if (!textExpansion && !/^(?:show|load|view|see)\s+(?:(?:all|more|previous|older|\d+)\s+)*(?:comments?|replies|reply)(?:\s*\([\d,]+\))?$/i.test(label)) {
        return 'label_unrecognized';
      }
      var inactive = unavailable(element);
      if (inactive) return inactive;
      var link = element.closest('a[href]');
      if (link) {
        var href = link.getAttribute('href').trim();
        var base = document.querySelector('base[target]');
        var target = (link.getAttribute('target') || base && base.getAttribute('target') || '_self').toLowerCase();
        if (target !== '_self' || link.hasAttribute('download')) return 'link_new_context';
        if (!href.startsWith('#') || new URL(link.href).href.split('#')[0] !== initialUrl) return 'link_navigation';
      }
      var button = element.closest('button, input');
      if (button && button.form && button.type !== 'button') return 'form_submission';
      return null;
    }

    function describe(element, label, legacy, reason, index) {
      var link = element.closest('a[href]'), href = null;
      var ancestors = [];
      for (var parent = element.parentElement; parent && ancestors.length < 4; parent = parent.parentElement) {
        ancestors.push({tag:parent.tagName.toLowerCase(),role:parent.getAttribute('role'),
          classes:Array.from(parent.classList).slice(0, 6).map(function (name) {return name.slice(0, 80);})});
      }
      if (link) {
        try {
          var parsed = new URL(link.href);
          href = parsed.protocol === 'https:' || parsed.protocol === 'http:'
            ? parsed.origin + parsed.pathname : parsed.protocol;
        } catch (_) { href = 'invalid'; }
      }
      return {index:index, tag:element.tagName.toLowerCase(), label:label.slice(0, 100),
        role:element.getAttribute('role'), href:href, in_comment_scope:inCommentScope(element),
        legacy:legacy, guarded:reason === null, reason:reason, ancestors:ancestors};
    }

    function isLegacy(element) {
      var lower = (element.innerText || '').trim().toLowerCase();
      var rect = element.getBoundingClientRect();
      return element.matches('button, a') && rect.top + window.scrollY >= pageMiddle
        && (lower.indexOf('show') >= 0 || lower.indexOf('load more') >= 0 || lower.indexOf('more repl') >= 0)
        && element.offsetParent !== null;
    }
    function isReaderProfileLink(element, label) {
      if (!element.matches('a[href]') || !element.closest(rowSelector)
          || element.hasAttribute('aria-expanded') || element.hasAttribute('aria-controls')
          || element.hasAttribute('aria-haspopup')
          || /^(?:show|read|see) more(?:\s*\.\.\.)?$/i.test(label)) return false;
      var role = (element.getAttribute('role') || '').trim().toLowerCase();
      if (role && role !== 'link') return false;
      try {
        var url = new URL(element.href);
        return url.origin === location.origin && /^\/(?:user|author)\/[^/]+(?:\/|$)/.test(url.pathname);
      } catch (_) {return false;}
    }
    var candidates = controls.map(function (element, index) {
      if (expired()) return {element:element,reason:"budget_exhausted",legacy:false,unresolved:false,priority:1};
      var label = (element.innerText || '').trim().replace(/\s+/g, ' ');
      var legacy = isLegacy(element);
      var reason = rejection(element, label);
      var description = describe(element, label, legacy, reason, index);
      var replyIntent = /^(?:show|load|view|see)\s+(?:(?:all|more|previous|older|newer|newest|latest|additional|hidden|\d+)\s+)*(?:comments?|replies|reply)(?:\s*\([\d,]+\))?$/i.test(label);
      var unresolved = reason !== null && ['control_hidden','control_disabled','already_expanded'].indexOf(reason) === -1
        && (replyIntent || legacy && description.in_comment_scope) && !unavailable(element);
      // A reader name can contain "show" without being an expansion control.
      if (reason === 'label_unrecognized' && !replyIntent && isReaderProfileLink(element, label)) unresolved = false;
      var row = element.closest(rowSelector);
      var priority = row && policy.priorities[rowIndices.get(row)];
      var textExpansion = element.closest('[class*="break-words"]')
        && /^(?:show|read|see) more(?:\s*\.\.\.)?$/i.test(label);
      // Hidden replies have unknown dates even when their parent is old.
      var deferred = reason === null && options.strategy !== 'observe'
        && policy.summary.scope === 'recent' && textExpansion && priority === 2;
      if (deferred) policy.summary.deferred_historical_controls++;
      description.deferred_historical = Boolean(deferred);
      return {element:element, legacy:legacy, reason:reason, unresolved:unresolved, description:description,
        priority:priority === 0 ? 0 : 1,deferred:deferred};
    });
    var accepted = new Set(candidates.filter(function (item) {return item.reason === null;})
      .map(function (item) {return item.element;}));
    candidates.forEach(function (item) {
      if (item.reason !== 'nested_control' || !item.unresolved) return;
      // A duplicate is covered only when its outer control is actually accepted.
      for (var parent = item.element.parentElement; parent; parent = parent.parentElement) {
        if (accepted.has(parent)) {item.unresolved = false; break;}
      }
    });
    var relevant = candidates.filter(function (item) {return item.legacy || item.reason === null || item.unresolved;});
    var audit = {legacy_candidates:candidates.filter(function (item) {return item.legacy;}).length,
      guarded_candidates:candidates.filter(function (item) {return item.reason === null;}).length,
      unresolved_candidates:candidates.filter(function (item) {return item.unresolved;}).length,
      items:relevant.slice(0, 64).map(function (item) {return Object.assign({unresolved:item.unresolved},item.description);}),
      omitted_count:Math.max(0, relevant.length - 64), clicked_indices:[]};
    var clicked = false, clickCount = 0, changed = false;
    var ordered = candidates.slice();
    if (options.strategy !== 'observe') ordered.sort(function (a,b) {return a.priority - b.priority;});
    endPhase('classify_controls_ms');
    for (var i = 0; i < ordered.length; i++) {
      if (expired()) break;
      var item = ordered[i];
      if (options.strategy === 'observe' ? !isLegacy(item.element) : item.reason !== null) continue;
      if (item.deferred) continue;
      if (!item.element.isConnected) continue;
      if (location.href.split('#')[0] !== initialUrl) {changed = true; break;}
      // Recheck after earlier clicks, which may have changed a later control.
      if (options.strategy !== 'observe' && rejection(item.element,
          (item.element.innerText || '').trim().replace(/\s+/g, ' ')) !== null) continue;
      item.element.click();
      clicked = true;
      clickCount++;
      if (audit.clicked_indices.length < 64) audit.clicked_indices.push(item.description.index);
    }
    changed = changed || location.href.split('#')[0] !== initialUrl;
    endPhase('click_controls_ms');

    var loading = false;
    var loadingNodes = document.querySelectorAll(
      '[aria-busy="true"], [role="progressbar"], [class*="loading"], [class*="spinner"]'
    );
    for (var l = 0; l < loadingNodes.length; l++) {
      var loadingRect = loadingNodes[l].getBoundingClientRect();
      var loadingTop = loadingRect.top + window.scrollY;
      var loadingStyle = getComputedStyle(loadingNodes[l]);
      if (loadingTop >= pageMiddle && loadingRect.width > 0 && loadingRect.height > 0
          && loadingStyle.display !== 'none' && loadingStyle.visibility !== 'hidden') {
        loading = true;
        break;
      }
    }
    endPhase('loading_ms');
    var traversalSteps = 0, renderIncomplete = false;
    if (!changed && !expired()) {
      var advance = window.innerHeight;
      if (options.strategy !== 'observe') {
        // Locate the materialized frontier, but render intermediate viewports:
        // an IntersectionObserver may sit before already expanded replies.
        for (var r = 0; r < commentEls.length; r++) {
          if (expired()) break;
          var rect = commentEls[r].getBoundingClientRect();
          var bottom = Number.isFinite(rect.bottom) ? rect.bottom : rect.top + rect.height;
          if (rect.width > 0 && rect.height > 0 && Number.isFinite(bottom)) {
            advance = Math.max(advance, bottom - window.innerHeight);
          }
        }
      }
      if (advance <= window.innerHeight || options.strategy === 'observe') {
        window.scrollBy(0, window.innerHeight);
        traversalSteps++;
      } else {
        var deadline = Math.min(Date.now() + 500,
          Number.isFinite(options.deadlineMs) ? options.deadlineMs : Infinity);
        for (var step = 0; step < 8 && advance > 0 && Date.now() < deadline; step++) {
          if (location.href.split('#')[0] !== initialUrl) {changed = true; break;}
          var before = window.scrollY;
          window.scrollBy(0, Math.min(advance, window.innerHeight * 0.75));
          traversalSteps++;
          var moved = window.scrollY - before;
          if (moved <= 0) break;
          advance -= moved;
          var painted = await new Promise(function (resolve) {
            var first, second;
            var timer = setTimeout(function () {
              cancelAnimationFrame(first); cancelAnimationFrame(second); resolve(false);
            }, Math.max(1, Math.min(100, deadline - Date.now())));
            first = requestAnimationFrame(function () {
              second = requestAnimationFrame(function () {clearTimeout(timer); resolve(true);});
            });
          });
          if (!painted) {renderIncomplete = true; break;}
          if (options.token && (!globalThis.__arkCommentDocument
              || globalThis.__arkCommentDocument.token !== options.token
              || globalThis.__arkCommentDocument.hidden)) {changed = true; break;}
          if (document.querySelectorAll(rowSelector).length !== commentEls.length) break;
        }
      }
    }
    changed = changed || location.href.split('#')[0] !== initialUrl;
    return finish({comments:commentEls.length, atBottom:atBottom, clicked:clicked,activity:activity,
      budget_exhausted:expired(),
      click_count:clickCount, loading:loading || renderIncomplete, page_changed:changed, control_audit:audit,
      traversal_steps:traversalSteps,render_wait_incomplete:renderIncomplete,
      visibility_state:document.visibilityState,document_has_focus:document.hasFocus(),
      recency:policy.summary,
      progress:{scroll_y_before:scrollBefore,scroll_y_after:window.scrollY,
        document_height:document.body.scrollHeight,viewport_height:window.innerHeight}}, 'traversal_ms');
  }

  root.SACommentCapture = Object.freeze({scanPage:scanPage, startAtComments:startAtComments, documentState:documentState,
    watchNavigation:watchNavigation, contextError:contextError,commentPolicy:commentPolicy,validatePolicy:validatePolicy,
    createScrollDiagnostics:createScrollDiagnostics,createScanMetrics:createScanMetrics});
}(globalThis));
