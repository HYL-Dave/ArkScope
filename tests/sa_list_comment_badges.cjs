const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { JSDOM } = require("jsdom");
const ext = join(__dirname, "../extensions/sa_alpha_picks");

for (const [kind, path, script] of [
  ["Alpha Picks", "/alpha-picks/articles/", "scrape_articles_list.js"],
  ["market news", "/news/", "scrape_market_news.js"],
]) {
  const href = path + "11-example";
  const badge = (text, target = href) =>
    '<a data-test-id="post-list-comments" href="' + target + '#scroll_comments">' + text + '</a>';
  const title = 'A synthetic headline with 72 Comments';
  const card = (url, body) => '<article data-test-id="post-list-item"><h3><a data-test-id="post-list-item-title" href="' +
    url + '">' + title + '</a></h3><span data-test-id="post-list-date">Apr 4, 2096</span>' + body + '</article>';
  function scrape(html) {
    const dom = new JSDOM(html, { url: "https://seekingalpha.com/", runScripts: "outside-only" });
    try {
      Object.defineProperty(dom.window.HTMLElement.prototype, "innerText", {get() { return this.textContent; }});
      dom.window.eval(readFileSync(join(ext, "article_identity.js"), "utf8"));
      dom.window.eval(readFileSync(join(ext, "list_comments.js"), "utf8"));
      return JSON.parse(JSON.stringify(dom.window.eval(readFileSync(join(ext, script), "utf8"))));
    } finally { dom.window.close(); }
  }
  for (const [name, markup, expected] of [
    ["thousands and hidden title", badge('1,570 Comments<span hidden>Other headline: 901 Comments</span>'), 1570],
    ["singular and nonbreaking space", badge('1&nbsp;Comment'), 1],
    ["explicit zero", badge('0 Comments'), 0],
    ["no year-prefix surgery", badge('20,960 Comments'), 20960],
    ["missing badge is not a measured zero", '<p>97 Comments</p>', undefined],
    ["hidden child alone is not an observation", badge('<span hidden>75 Comments</span>'), undefined],
    ["malformed grouping is not a suffix", badge('1,57 Comments'), undefined],
    ["conflicting badges are unknown", badge('6 Comments') + badge('8 Comments'), undefined],
    ["duplicate consistent badges", badge('6 Comments') + badge('6 Comments'), 6],
    ["wrong article cannot supply a count", badge('23 Comments', path+'19-other'), undefined],
  ]) test(kind + ': ' + name, () => {
    const [row] = scrape(card(href, markup));
    assert.equal(row.comments_count, expected);
    if (expected === undefined) assert.equal(row.comments_count_observed_at, null);
    else assert.match(row.comments_count_observed_at, /^\d{4}-.*Z$/);
  });
  test(kind + ': adjacent and nested cards do not lend each other counts', () => {
    const other = path + '12-other';
    const rows = scrape(card(href, card(other, badge('7 Comments', other))) + card(path+'13-third', ''));
    assert.deepEqual(rows.map(r => r.comments_count), [undefined, 7, undefined]);
  });
  test(kind + ': a badge preceding the title is not itself a headline', () => {
    const row = scrape('<article data-test-id="post-list-item">' +
      badge('101 Comments<span hidden>Another long headline</span>') +
      '<a data-test-id="post-list-item-title" href="'+href+'">Short title</a></article>')[0];
    assert.equal(row.title, 'Short title');
    assert.equal(row.comments_count, 101);
  });
}
