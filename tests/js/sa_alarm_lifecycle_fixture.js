// Installed only in a temporary Firefox profile, with no nativeMessaging or site access.
// The alarm listener, automatic queue, admission client and both list-save producers are real.
const actualCreateAlarm = chrome.alarms.create;
const fixtureBoot = crypto.randomUUID();
browser.storage.local.set({fixtureBoot});
chrome.alarms.create = (name, info) => {
  if (["alpha-picks-auto-sync", "market-news-auto-sync"].includes(name)) {
    return actualCreateAlarm(name, {when: Date.now() + 1500, periodInMinutes: info.periodInMinutes});
  }
  return actualCreateAlarm(name, info);
};

let routine;
async function fixtureNative(msg) {
  if (msg.action === "sa_acquisition_control") {
    if (msg.operation === "begin_task") {
      routine = {operation: msg.task_operation, trigger: msg.trigger};
      return {status:"ok", task_id:"c".repeat(32), token:"b".repeat(32), generation:1};
    }
    if (msg.operation === "admit_navigation") {
      return {status:"ok", allowed:true, replayed:false, attempt_id:"d".repeat(32)};
    }
    if (msg.operation === "finish_task") return {status:"ok", acquisition:{task_id:"c".repeat(32)}};
    return {status:"ok", is_owner:true, policy:{}, generation:1, ledger_id:"a".repeat(32)};
  }
  if (msg.action === "save_market_news" || msg.action === "save_articles_meta") {
    const payload = {action:msg.action, boot:fixtureBoot, routine, rows:msg.items || msg.articles};
    const reply = await fetch(FIXTURE_HOST, {method:"POST", body:JSON.stringify(payload)});
    return await reply.json();
  }
  if (msg.action === "get_extension_action_limits") return {status:"ok", article_settings:{comment_repair_interval_seconds:0}};
  return {status:"ok", persisted:true};
}
chrome.runtime.sendNativeMessage = (_, msg, cb) =>
  fixtureNative(msg).then(cb, () => cb({status:"error", error_code:"fixture_transport_error"}));
chrome.runtime.connectNative = () => {
  const listeners = new Set();
  return {onMessage:{addListener:fn=>listeners.add(fn), removeListener:fn=>listeners.delete(fn)},
    onDisconnect:{addListener(){}, removeListener(){}}, disconnect(){},
    postMessage(){queueMicrotask(()=>listeners.forEach(fn=>fn({status:"ok"})));}};
};

let tab = 0;
chrome.tabs.create = async () => ({id: ++tab});
chrome.tabs.update = chrome.tabs.get = async id => ({id, status:"complete"});
chrome.tabs.query = async () => [];
chrome.tabs.remove = async () => {};
waitForAlphaPicksTableReady = waitForArticlesReady = waitForMarketNewsReady = async () => ({ok:true});
waitForTabLoad = waitForMarketNewsPageLoad = scrollToLoadAll = scrollMarketNews = sleep = async () => {};
injectScraper = async () => ({picks:[{symbol:"QXZZ"}]});
injectArticlesListScraper = async () => [{article_id:"fixture-article"}];
injectMarketNewsScraper = async () => [{news_id:"fixture-news"}];
