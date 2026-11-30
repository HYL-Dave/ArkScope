(function (root) {
  "use strict";

  var FIELDS = ["version", "kind", "raw", "observed_at", "browser_timezone"];
  var ISO = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?(Z|([+-])(\d{2}):?(\d{2}))$/;
  var ABSOLUTE = /^([a-z]+)\.?\s+(\d{1,2}),?\s+(\d{4}),?\s+(\d{1,2}):(\d{2})\s*(AM|PM)$/i;
  var RELATIVE = /^(Today|Yesterday),?\s+(\d{1,2}):(\d{2})\s*(AM|PM)$/i;
  var MONTHS = {
    jan: 1, january: 1, feb: 2, february: 2, mar: 3, march: 3,
    apr: 4, april: 4, may: 5, jun: 6, june: 6, jul: 7, july: 7,
    aug: 8, august: 8, sep: 9, sept: 9, september: 9,
    oct: 10, october: 10, nov: 11, november: 11, dec: 12, december: 12,
  };

  function empty(reason) {
    return {
      comment_event_at: null,
      comment_event_source: reason,
      comment_event_raw: null,
      comment_event_observed_at: null,
      comment_event_browser_timezone: null,
    };
  }

  function wallMillis(year, month, day, hour, minute, second) {
    if (year < 1 || year > 9999 || month < 1 || month > 12 || day < 1 || day > 31
        || hour < 0 || hour > 23 || minute < 0 || minute > 59 || second < 0 || second > 59) return null;
    var date = new Date(0);
    date.setUTCFullYear(year, month - 1, day);
    date.setUTCHours(hour, minute, second, 0);
    return date.getUTCFullYear() === year && date.getUTCMonth() + 1 === month
      && date.getUTCDate() === day && Number.isFinite(date.getTime()) ? date.getTime() : null;
  }

  function awareTime(value) {
    if (typeof value !== "string" || value.length > 64) return null;
    var match = ISO.exec(value);
    if (!match) return null;
    var wall = wallMillis(+match[1], +match[2], +match[3], +match[4], +match[5], +(match[6] || 0));
    if (wall === null || +match[10] > 23 || +match[11] > 59) return null;
    var offset = match[8] === "Z" ? 0 : (+match[10] * 60 + +match[11]) * (match[9] === "+" ? 1 : -1);
    var millis = wall - offset * 60000;
    var year = new Date(millis).getUTCFullYear();
    if (year < 1 || year > 9999) return null;
    // Keep sub-millisecond digits outside Date, including for comparisons.
    return {millis: millis, fraction: (match[7] || "").padEnd(6, "0")};
  }

  function canonical(time) {
    return new Date(time.millis).toISOString().slice(0, 19) + "." + time.fraction + "+00:00";
  }

  function formatter(zone) {
    if (typeof zone !== "string" || !zone || zone.length > 64
        || !/^[A-Za-z][A-Za-z0-9._+/-]*$/.test(zone)) return null;
    try {
      return new Intl.DateTimeFormat("en-US-u-ca-gregory-nu-latn", {
        timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
      });
    } catch (_) { return null; }
  }

  function clockParts(format, millis) {
    var parts = {};
    format.formatToParts(new Date(millis)).forEach(function (part) {
      if (part.type !== "literal") parts[part.type] = Number(part.value);
    });
    return parts;
  }

  function easternInstant(wall) {
    var format = formatter("America/New_York");
    if (!format) return {reason: "unknown_invalid"};
    function localMillis(millis) {
      var parts = clockParts(format, millis);
      return wallMillis(parts.year, parts.month, parts.day, parts.hour, parts.minute, parts.second);
    }
    // Probe IANA offsets on both sides of a transition, then round-trip the wall clock.
    var offsets = new Set();
    for (var day = -1; day <= 1; day++) {
      var probe = new Date(wall);
      probe.setUTCDate(probe.getUTCDate() + day);
      var local = localMillis(probe.getTime());
      if (local !== null) offsets.add(local - probe.getTime());
    }
    var candidates = [];
    offsets.forEach(function (offset) {
      var millis = wall - offset;
      if (localMillis(millis) === wall) candidates.push(millis);
    });
    if (candidates.length !== 1) return {reason: candidates.length ? "unknown_dst_fold" : "unknown_dst_gap"};
    return {millis: candidates[0], fraction: "000000"};
  }

  function hour24(hour, minute, period) {
    if (hour < 1 || hour > 12 || minute < 0 || minute > 59) return null;
    return hour % 12 + (period.toUpperCase() === "PM" ? 12 : 0);
  }

  function normalize(evidence) {
    if (evidence === null || evidence === undefined) return empty("unknown_missing");
    if (typeof evidence !== "object" || Array.isArray(evidence)) return empty("unknown_invalid");
    var keys = Reflect.ownKeys(evidence);
    if (keys.length !== FIELDS.length || !FIELDS.every(function (key) { return keys.indexOf(key) >= 0; })
        || evidence.version !== 1 || ["dom_datetime", "header_text", "unavailable"].indexOf(evidence.kind) < 0
        || typeof evidence.raw !== "string" || evidence.raw.length > 160
        || (evidence.browser_timezone !== null && (typeof evidence.browser_timezone !== "string"
          || evidence.browser_timezone.length > 64))) return empty("unknown_invalid");

    var result = empty("unknown_missing");
    var observed = awareTime(evidence.observed_at);
    var browser = formatter(evidence.browser_timezone);
    result.comment_event_raw = evidence.raw;
    result.comment_event_observed_at = observed ? canonical(observed) : null;
    result.comment_event_browser_timezone = browser ? evidence.browser_timezone : null;
    function unknown(reason) {
      result.comment_event_source = reason;
      return result;
    }
    if (!observed) return unknown("unknown_observation");
    var raw = evidence.raw.trim();
    if (!raw || evidence.kind === "unavailable") return result;

    var instant = awareTime(raw);
    var source = "dom_offset_v1";
    if (!instant) {
      var absolute = ABSOLUTE.exec(raw), relative = RELATIVE.exec(raw);
      var year, month, day, hour, minute;
      if (absolute) {
        year = +absolute[3]; month = MONTHS[absolute[1].toLowerCase()]; day = +absolute[2];
        minute = +absolute[5]; hour = hour24(+absolute[4], minute, absolute[6]);
        source = "dom_absolute_et_v1";
      } else if (relative) {
        if (!browser) return unknown("unknown_anchor");
        var parts = clockParts(browser, observed.millis);
        var calendar = new Date(wallMillis(parts.year, parts.month, parts.day, 0, 0, 0));
        if (relative[1].toLowerCase() === "yesterday") calendar.setUTCDate(calendar.getUTCDate() - 1);
        year = calendar.getUTCFullYear(); month = calendar.getUTCMonth() + 1; day = calendar.getUTCDate();
        minute = +relative[3]; hour = hour24(+relative[2], minute, relative[4]);
        source = "dom_relative_browser_et_v1";
      } else {
        return unknown(ISO.test(raw) ? "unknown_invalid" : "unknown_shape");
      }
      var wall = hour === null ? null : wallMillis(year, month, day, hour, minute, 0);
      if (wall === null) return unknown("unknown_invalid");
      instant = easternInstant(wall);
      if (instant.reason) return unknown(instant.reason);
    }
    if (instant.millis > observed.millis || (instant.millis === observed.millis && instant.fraction > observed.fraction)) {
      return unknown("unknown_future");
    }
    result.comment_event_at = canonical(instant);
    result.comment_event_source = source;
    return result;
  }

  function normalizeCommentTime(evidence) {
    try { return normalize(evidence); }
    catch (_) { return empty("unknown_invalid"); }
  }

  var api = Object.freeze({normalizeCommentTime: normalizeCommentTime});
  root.SACommentTime = api;
  if (typeof module === "object" && module.exports) module.exports = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
