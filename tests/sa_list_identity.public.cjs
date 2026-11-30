const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM } = require("jsdom");
const code = fs.readFileSync(path.join(__dirname, "../extensions/sa_alpha_picks/article_identity.js"), "utf8");
const date = "Apr 4, 2096";
const link = (id, label = id) => '<a href="/symbol/' + id + '">' + label + "</a>";
const mark = inner => '<span data-test-id="post-list-ticker">' + inner + "</span>";
function read(html) {
  const dom = new JSDOM("<article><h2>Example headline</h2><span>" + date +
    "</span>" + html + "<span>3 Comments</span></article>",
    {url:"https://seekingalpha.com/alpha-picks/articles/", runScripts:"outside-only"});
  try {
    dom.window.eval(code);
    return dom.window.ArkScopeArticleIdentity.extractListTicker(dom.window.document.querySelector("article"), date);
  } finally { dom.window.close(); }
}

const ext = path.join(__dirname, "../extensions/sa_alpha_picks");
function scrape(tags, title = "A company-specific research article") {
  const url = "/alpha-picks/articles/17-example";
  const dom = new JSDOM('<article data-test-id="post-list-item"><a data-test-id="post-list-item-title" href="' +
    url + '">' + title + '</a><time>' + date + '</time>' + tags + '</article>', {
    url:"https://seekingalpha.com/", runScripts:"outside-only",
  });
  try {
    Object.defineProperty(dom.window.HTMLElement.prototype, "innerText", {get() { return this.textContent; }});
    dom.window.eval(code);
    if (fs.existsSync(path.join(ext, "list_comments.js"))) dom.window.eval(fs.readFileSync(path.join(ext,"list_comments.js"),"utf8"));
    return JSON.parse(JSON.stringify(dom.window.eval(fs.readFileSync(path.join(ext, "scrape_articles_list.js"), "utf8"))[0]));
  } finally { dom.window.close(); }
}
function tagged(symbol) {
  return '<a data-test-id="post-list-ticker" href="/symbol/' + symbol + '#listing">' + symbol + '</a>';
}
for (const [name, tags, primary, type] of [
  ["primary before alternate market", ["QZQ", "QZQ:XEX"], "QZQ", "analysis"],
  ["primary after alternate market", ["QZQ:XEX", "QZQ"], "QZQ", "analysis"],
  ["two different primary symbols", ["QZX", "QZQ"], null, "analysis"],
  ["sole alternate is not a primary", ["QZQ:XEX"], null, "analysis"],
  ["distinct securities with one qualified", ["QZQ", "QZX:XEX"], null, "analysis"],
  ["duplicate badges remain evidence", ["QZQ", "QZQ"], "QZQ", "analysis"],
  ["untagged", [], null, "commentary"],
]) test(name, () => {
  const row = scrape(tags.map(tagged).join(""));
  assert.equal(row.ticker, primary);
  assert.equal(row.list_ticker, primary);
  assert.equal(row.article_type, type);
  assert.deepEqual(row.raw_data?.list_ticker_badges ?? [], tags.map(label => ({ label, href: "/symbol/"+label+"#listing" })));
});
test("a recap with multiple badges is still a recap", () => {
  assert.equal(scrape(tagged("QZQ")+tagged("QZX"), "A synthetic market recap").article_type, "recap");
});
for (const [name, input, expected] of [
  ["two badges for one security", mark(link("QZQ") + link("QZQ")), "QZQ"],
  ["two distinct listings are ambiguous", mark(link("QZQ") + link("QZX")), null],
  ["two unmarked links cannot be resolved by DOM order", link("QZQ") + link("QZX"), null],
  ["a labeled security takes priority over an unrelated link", link("QZX") + mark(link("QZQ")), "QZQ"],
  ["display space with a corroborating dotted link", mark(link("QZQ.A", "QZQ A")), "QZQ.A"],
  ["display dash with a corroborating dotted link", mark(link("QZQ.A", "QZQ-A")), "QZQ.A"],
  ["link and label conflict", mark(link("QZQ", "QZX")), null],
  ["do not infer an identity from an external link", mark('<a href="https://example.invalid/symbol/QZQ">QZQ</a>'), null],
  ["do not collapse legitimate repeated letters", mark(link("QZQZ")), "QZQZ"],
  ["exact leaf label remains usable", mark("QZQ"), "QZQ"],
  ["unlabeled adjacent text does not form a ticker", "<i>QZQ</i><i>QZX</i>", null],
  ["unlinked ambiguous nested text", mark("<i>QZQ</i><i>QZX</i>"), null],
]) {
  test(name, () => assert.equal(read(input), expected));
}
