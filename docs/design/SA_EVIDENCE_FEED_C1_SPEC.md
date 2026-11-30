# Layer C-1 — SA Evidence Feed + News-surface SA filter

> **Status:** IMPLEMENTED / RECONCILED 2026-07-03. The locked plan was already executed in master before the 2026-07-02 priority-map refresh: `b3ebd21` backend+route+agent tool, `a71d317` backend verification follow-ups, `3d717d6` News surface, `61982e3` hardening, `1abf3e9` / `52df08b` snippet cleanup. Focused verification on 2026-07-03: `tests/test_sa_feed.py` = 14 passed. No new implementation plan is needed.
> **Scope:** a SA evidence feed/search endpoint + agent tool, and a Seeking Alpha source/filter inside the EXISTING News (新聞·事件) surface. NOT a new page.
> **Predecessors:** SA hard cutover (SA_CUTOVER_3D_RUNBOOK) + follow-up #1 (comment-signal port Layer A, get_sa_comment_focus Layer B, v1.2 stopwords) — all done.

## 1. Why

Follow-up #1 made SA *comment* intelligence agent-queryable (`get_sa_comment_focus`), but SA *articles / market-news / Alpha-Picks* content still has no unified, searchable, clickable surface in the app, and the agent has no single SA evidence-feed primitive. C-1 fills "where do I see SA content" + "stable agent evidence query" with the smallest useful surface. C-2 (AI Research) depends on these primitives, so they come first.

## 2. Backend — `GET /sa/feed` + `get_sa_feed` tool

- New tool `get_sa_feed(dal, q=None, ticker=None, item_type=None, days=30, limit=50, offset=0)` in `src/tools/sa_tools.py`; SA-local dispatch uses the dedicated capture capability and returns `requires_local_sa` when that capability is unavailable.
- **DEDICATED query — do NOT compose `get_sa_articles` + `get_sa_market_news`.** A two-reader merge gives unreliable total/ordering/pagination. UNION-normalize `sa_articles` + `sa_market_news` in one query.
- `item_type` accepts `article`, `market_news`, `alpha_picks`, or no filter. Alpha Picks is a filter, not a third row type. It uses the captured SA product URL and matching article ID, or an explicit canonical pick-to-article link. A similar-looking title is not evidence of membership.
- **Normalized item shape:**
  ```json
  {
    "type": "article | market_news",
    "id": "<article_id | news_id>",
    "title": "...",
    "tickers": [],
    "published_at": "...",
    "url": "...",
    "source": "seeking_alpha",
    "snippet": "...",
    "has_detail": true,
    "comments_count": 0,
    "detail_route": "/sa/articles/<article_id>"
  }
  ```
  - `has_detail` + `comments_count` let the UI tell "clickable detail" from "metadata only" (article: body_markdown present; market_news: body_markdown present).
  - `detail_route`: stable hint so the frontend doesn't reconstruct type/id. Article → `/sa/articles/{article_id}`. Market news → `/sa/market-news/{news_id}/capture` for stored metadata, summary and body (never a provider fetch).
- **Filters:**
  - `ticker` → column (`sa_articles.ticker`) / junction (`sa_market_news_tickers`), NOT text search.
  - `days` → published window (`published_date` / `published_at`), lexicographic compare on canonical UTC TEXT.
  - `q` search semantics (FTS5 mirrors exist: `sa_articles_fts`, `sa_market_news_fts`):
    - empty → pure time sort.
    - `len(q) < 3` OR contains special symbols → **LIKE fallback** (SA is full of short tickers/abbrevs; FTS is unfriendly to short tokens).
    - normal text → FTS5 tokenized AND.
- **Returns (mirror `/news/feed`):** `{available, items[], total, by_type{}, by_day{}, window_days, query}` — newest-first, paginated (limit/offset over the merged ordered list), accurate total/facets.
- **Route:** `GET /sa/feed` in `src/api/routes/seeking_alpha.py`, param signature mirroring `/news/feed`.
- Detail/comments are NOT reimplemented — the feed links to existing `/sa/articles/{id}`, `get_sa_comment_focus`, `list_high_value_comments`.

## 3. Agent tool

Register `get_sa_feed` in all THREE places (see `reference_agent_tool_registration` memory): ToolRegistry (`_register_sa_tools`) + OpenAI bridge wrapper + Anthropic bridge schema/import/dispatch. Returns the evidence feed (NO summary — the agent composes). Future AI Research (C-2) consumes the same primitive. Bump the suite's tool-count assertions +1 (registry, both bridges, news category, name sets, `tools_registered`).

## 4. Frontend — `News.tsx` SA filter (v1; needs visual verification via run/verify)

- Browse source filter: **Market news / Seeking Alpha / Alpha Picks**. Choosing Alpha Picks searches all dates by default; a narrower date range is still available.
- When Seeking Alpha: SA item-type filter **All / Analysis Articles / Market News** (display labels — never raw `article`/`market_news`).
- Reuse the existing q / ticker / days / load-more controls.
- Item card: ticker chips, date, **source badge**, **comments_count**, snippet.
- Select the title to read the retained capture. The external source action opens the OS default browser; the copy action copies the same validated URL. Neither action recaptures an item.
- The date filter includes an all-dates archive search for both types. Individual stock pages keep classified relationships; News does not ask for portfolio/market/sector keys.
- Stars bookmark a source in this local profile. The Starred view searches titles, tickers and source names and can filter by source. It does not copy article text. Earlier stars remain bookmarks.
- Checkboxes build a separate working selection across searches, views and sources. Select all matches includes later pages; a page-read failure does not partially select them. Clear selection does not remove bookmarks, and handing off a selection does not clear it. AI Research opens an unsent question; only SA analysis articles can prefill relationship review.
- General market news uses an exact retained capture reference, not a fresh ticker search. The reader distinguishes retained body, summary only and headline only. AI Research pages and reader translations check the source edition. The reader permits larger text and a wider view. Reader versions use the configured translation or summary route; simply opening a version tab does not dispatch.
- Opening the original and copying it use the same validated link. The Linux isolation instance uses the desktop OpenURI portal on its existing session bus; a failed or cancelled handoff is reported in place. The ordinary desktop continues to use the system default browser.

## 5. Tests (backend — app-free)

- `get_sa_feed` unit on a seeded `sa_capture.db`: item_type filter; ticker filter (column + junction); q FTS path + LIKE-fallback path + short-token/symbol path; days window; pagination (limit/offset + **accurate total**); facets (by_type/by_day); has_detail/comments_count/detail_route correctness per type; unavailable local capability; empty result.
- `/sa/feed` route: **handler-level** smoke (call the route handler directly with a fake DAL — NOT TestClient; see `feedback_route_unit_tests`).

## 6. Execution order (one clean round)

1. `get_sa_feed` query + tests.
2. `/sa/feed` route.
3. Register `get_sa_feed` (ToolRegistry + OpenAI + Anthropic bridges) + count-assert bumps.
4. News surface SA filter.
5. GUI visual check (run the app).

Then **C-2 (AI Research / Chat surface)** — the open-ended-question entry; needs these evidence primitives so it isn't "just a chat box".

## 7. Out of scope (C-1)

- AI Research / Chat surface → **C-2**.
- ticker-detail SA sections (recent articles, Alpha Picks status, high-value comments, per-ticker comment focus) → **C-3**.
- candidate soft-catalog confidence/filter (the DD/DB/AU/SB/SA ambiguous-symbol layer beyond v1.2 stopwords).
- `extract_sa_comment_signals` scheduling → decide after the Monday soak final health check.
