(function (root) {
  "use strict";
  var alarm = "saAlphaPicksCommentRepair";

  function minute(text) {
    if (!/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(text)) throw new Error("sa_article_settings_invalid");
    return Number(text.slice(0, 2)) * 60 + Number(text.slice(3));
  }

  function inWindow(settings, now) {
    var start = minute(settings.comment_repair_window_start), end = minute(settings.comment_repair_window_end);
    var current = now.getHours() * 60 + now.getMinutes();
    return start === end || (start < end ? current >= start && current < end : current >= start || current < end);
  }

  function isoTime(stamp) {
    var date = new Date(stamp);
    return Number.isFinite(date.getTime()) && date.getUTCFullYear() >= 1 && date.getUTCFullYear() <= 9999
      ? date.toISOString() : null;
  }

  function admission(settings, options) {
    options = options || {};
    var now = options.now || new Date(), stamp = now.getTime();
    function wait(reason, next) {return {allowed:false,reason:reason,next_eligible_at:isoTime(next === undefined ? stamp + 60000 : next)};}
    if (options.hold) return wait(options.hold);
    if (options.manual) return settings.comment_repair_budget_seconds > 0
      && options.nextRoutineAt <= stamp + settings.comment_repair_budget_seconds * 1000
      ? wait("waiting_for_routine_window", options.nextRoutineAt + 60000) : {allowed:true};
    if (!options.enabled || !settings.comment_repair_interval_seconds) return wait("automatic_disabled");
    if (!settings.comment_repair_budget_seconds) return wait("manual_required");
    if (!inWindow(settings, now)) {
      var next = new Date(stamp), start = minute(settings.comment_repair_window_start);
      next.setHours(Math.floor(start / 60), start % 60, 0, 0);
      if (next.getTime() <= stamp) next.setDate(next.getDate() + 1);
      return wait("outside_repair_window", next.getTime());
    }
    var last = Date.parse(options.lastAttemptAt || "");
    if (Number.isFinite(last) && last + settings.comment_repair_interval_seconds * 1000 > stamp) {
      return wait("not_due", last + settings.comment_repair_interval_seconds * 1000);
    }
    if (options.nextRoutineAt <= stamp + settings.comment_repair_budget_seconds * 1000) {
      return wait("waiting_for_routine_window", options.nextRoutineAt + 60000);
    }
    return {allowed:true};
  }

  function create(options) {
    var active = null, waiting = null;
    async function execute(manual) {
      var status = await options.status(manual);
      if (!status || status.status !== "ok") return status || {status:"deferred",reason:"collector_unavailable"};
      var admitted = await options.admission(status, manual);
      if (!admitted.allowed) {
        waiting = admitted;
        return Object.assign({status:"deferred"}, admitted);
      }
      if (!status.target) {
        waiting = {reason:"not_due",next_eligible_at:status.next_eligible_at};
        return {status:"skipped",reason:"not_due",pending_articles:status.pending_articles};
      }
      waiting = null;
      return options.enqueue(status.target, status.settings, manual);
    }
    return {
      wake:function (options) {
        if (active) return active;
        active = execute(Boolean(options && options.manual)).finally(function () {active = null;});
        return active;
      },
      get running() {return active !== null;},
      status:async function (request) {return Object.assign({},await options.status(Boolean(request && request.manual)),{running:active !== null,waiting:waiting});},
    };
  }
  root.SACommentRepair = Object.freeze({alarm:alarm,inWindow:inWindow,admission:admission,create:create,isoTime:isoTime});
}(globalThis));
