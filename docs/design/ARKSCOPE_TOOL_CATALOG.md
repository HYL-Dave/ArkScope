# ArkScope Tool Catalog (canonical)

**Updated**: 2026-10-22
**Status**: CANONICAL current registry authority
**Live registry**: 62 tools; agent bridges add `delegate_to_subagent` for 63

This document describes the current `ToolRegistry`, not removed implementations
or possible future products. Historical catalog versions remain recoverable from
Git. Product boundaries belong to `ARKSCOPE_WORKBENCH_PRODUCT_SPEC.md`; provider
facts belong to `ARKSCOPE_PROVIDER_CATALOG.md`.
Registration and an intended role do not certify correct calculations, source
coverage, channel availability or execution authorization. Current repair
priorities and observed use are in
historical research usage inventory.

## 0. Rules

1. Registry name, category, and parameters come from code introspection.
2. Raw facts remain distinct from model conclusions and provider-native labels.
3. A tool that mutates state declares the narrow permission gate for that state.
4. Web search, browser automation, and deep research are separate capabilities.
5. Removed recommendation semantics are not compatibility aliases. A future
   Signals product starts from a reviewed hypothesis, evidence contract, OOS
   validation, and kill criteria.

Rebuild the list with:

```text
python -c "from src.tools.registry import create_default_registry; r=create_default_registry(); print(len(r.list_all())); print(*r.list_names(), sep='\n')"
```

## 1. Live registry

### 1.1 All 62 tools

| Tool | Category | Parameters | Current role |
|---|---|---|---|
| `get_ticker_news` | news | ticker*, days?, source?, limit? | raw ticker news |
| `search_news_by_keyword` | news | keyword*, days?, ticker?, limit? | raw keyword search |
| `get_news_brief` | news | tickers?, days? | raw count/date brief |
| `search_news_advanced` | news | query?, tickers?, days?, limit? | raw multi-ticker search |
| `detect_news_volume_anomaly` | news | ticker*, days?, as_of_date? | deterministic count-window anomaly |
| `detect_event_chains` | news | ticker*, days? | deterministic title-event sequence; impact unavailable |
| `get_sa_market_news` | news | ticker?, keyword?, limit? | captured SA market news |
| `get_sa_digest` | news | ticker*, days?, max_articles?, max_news?, max_comments?, min_comment_score? | source-labelled SA evidence digest |
| `list_high_value_comments` | news | window_days?, ticker?, min_score?, limit? | rule-based SA comment ranking |
| `get_sa_comment_focus` | news | window_days?, min_score?, limit? | local rule-based discussion focus with traceable samples, extraction gaps and whole-result budget handling |
| `get_sa_feed` | news | q?, ticker?, item_type?, days?, limit?, offset? | unified SA evidence feed |
| `get_current_quote` | prices | ticker*, source?, max_age_seconds? | quote price basis, observed feed mode and trade age; historical local fallback |
| `get_ticker_prices` | prices | ticker*, interval?, days? | local market-data bars |
| `get_price_change` | prices | ticker*, days? | deterministic price change |
| `get_sector_performance` | prices | sector*, days? | deterministic sector performance |
| `calculate_greeks` | options | S*, K*, T*, r*, sigma*, option_type?, model?, dividend_yield? | pure caller-supplied option math |
| `get_option_chain` | options | ticker*, expiry?, num_strikes?, max_expirations_for_term_structure? | live IBKR option chain |
| `get_iv_skew_analysis` | options | ticker*, expiry?, num_strikes? | live-chain skew calculation |
| `calculate_compound_growth` | calculation | start_value*, end_value*, periods* | pure caller-supplied compound growth |
| `calculate_dcf` | calculation | free_cash_flows*, discount_rate*, terminal_growth_rate*, cash?, total_debt?, shares_outstanding?, current_price? | pure caller-supplied DCF and equity bridge |
| `calculate_implied_valuation` | calculation | target_metric*, multiples*, value_basis*, cash?, total_debt?, shares_outstanding?, current_price? | pure caller-supplied multiple valuation |
| `calculate_peer_statistics` | calculation | values*, target_value? | pure caller-supplied peer statistics |
| `calculate_weighted_scenarios` | calculation | values*, weights*, labels?, current_price? | pure caller-supplied scenario weighting |
| `get_fundamentals_analysis` | analysis | ticker*, period?, freshness?, max_age_seconds? | dated local SEC/FD statements first; explicit refresh remains separately metered |
| `get_detailed_financials` | analysis | ticker*, freshness?, max_age_seconds? | local SEC static metrics, separately dated Finnhub earnings supplements and request-time qualified local valuation price; native/registry only |
| `list_sec_filings` | analysis | issuer*, forms?, filed_from?, filed_to?, include_amendments?, cursor?, limit?, freshness? | receipt-bound whole filing observations with full sources |
| `get_sec_financial_facts` | analysis | issuer*, metrics?, concepts?, fact_ids?, accession?, as_of?, period?, start?, end?, revisions?, cursor?, limit?, freshness? | exact decimal facts, revisions and immutable source provenance |
| `read_sec_filing` | analysis | filing_id*, document_id?, section_id?, query?, capture_id?, cursor?, max_chars?, freshness? | stored document indexes and whole cited UTF-8 passages |
| `get_insider_trades` | analysis | ticker*, limit? | SEC insider transactions |
| `get_watchlist_overview` | analysis | none | watchlist price and raw-news overview |
| `get_morning_brief` | analysis | none | deterministic raw-news activity brief |
| `get_peer_comparison` | analysis | ticker?, tickers?, sector? | deterministic peer metrics |
| `get_earnings_impact` | analysis | ticker*, quarters? | earnings and price-reaction facts |
| `get_analyst_consensus` | analysis | ticker* | provider-native analyst consensus |
| `check_data_freshness` | analysis | none | local freshness evidence |
| `get_ticker_data_coverage` | analysis | ticker*, target_date? | local coverage diagnostics |
| `get_economic_calendar` | analysis | country?, importance?, days_back?, days_forward?, as_of?, limit? | Finnhub economic calendar |
| `get_macro_value` | analysis | series_id*, observation_date*, as_of? | point-in-time FRED value |
| `list_security_lifecycle_reviews` | analysis | ticker?, view?, limit?, offset? | current tracking exceptions or history, collection state and source checks |
| `get_security_lifecycle_review` | analysis | review_id* | the operator's current review, including stored Web findings, exact quotations and model/auth provenance; reading never dispatches or grants action consent |
| `get_portfolio_analysis` | portfolio | tickers?, holdings? | deterministic beta/correlation/P&L analysis |
| `get_portfolio_holdings` | portfolio | account_id?, include_closed?, row_offset?, row_limit?, snapshot_id? | paged existing local holdings, no schema/account creation or sync; qualified whole-scope stored totals |
| `get_sa_alpha_picks` | portfolio | status?, sector? | captured Alpha Picks portfolio |
| `get_sa_pick_detail` | portfolio | symbol*, picked_date? | captured Alpha Pick detail |
| `refresh_sa_alpha_picks` | portfolio | none | read-only extension refresh status |
| `get_sa_articles` | portfolio | ticker?, keyword?, article_type?, limit? | captured SA article index |
| `get_sa_article_detail` | portfolio | article_id*, body_offset?, body_limit?, comment_offset?, comment_limit?, comment_id?, comment_text_offset?, comment_text_limit?, association_offset?, association_limit?, snapshot_id? | stored Markdown/comment pages and compact paged associations; no acquisition |
| `get_sa_holding_period` | portfolio | period_id*, view?, offset?, limit?, snapshot_id? | retained period/focus and paged timeline, articles or tranche references; first-observed time is not the public event time |
| `get_sa_article_review` | portfolio | batch_id*, view?, offset?, limit?, snapshot_id? | stored review units, frozen article coverage, decisions or exceptions; no commands, writes or acquisition; whole-page 8000-byte transport contract |
| `get_sa_article_review_evidence` | portfolio | decision_id*, offset?, limit?, text_offset?, text_limit?, snapshot_id? | retained decision evidence with independent row/text pages; image references, never pixels or local paths; no writes or acquisition; whole-page 8000-byte transport contract |
| `get_sa_article_research` | portfolio | target*, section?, q?, published_from?, published_to?, offset?, limit?, snapshot_id? | stored stock analysis, recent background or incidental relationships for an admitted explicit target; no writes or acquisition; whole-page 8000-byte transport contract |
| `get_sa_company_data` | analysis | ticker*, dataset?, statement?, view?, currency?, table?, observation_id?, row_offset?, row_limit?, column_offset?, column_limit? | local-only SA financials, valuation, peers and annual estimates/revisions; raw display values, units, judgments, missing reasons and stable table/two-axis pagination; no refresh or paid fallback |
| `compare_financial_sources` | analysis | ticker*, statement?, period?, sources?, end_month?, currency?, row_offset?, row_limit?, comparison_id? | source-separated stored SA/SEC/FD statement rows, units and qualified descriptive differences; no refresh, spending, FX, ratios or automatic source choice |
| `save_report` | reports | title*, tickers*, report_type*, summary*, content*, conclusion?, confidence? | local report body and metadata write |
| `list_reports` | reports | ticker?, days?, report_type?, limit? | report index read |
| `get_report` | reports | report_id?, file_path? | report read |
| `save_memory` | memory | title*, content*, category?, tickers?, tags?, importance? | local memory write |
| `recall_memories` | memory | query?, category?, tickers?, tags?, days?, limit? | memory search |
| `list_memories` | memory | category?, days?, limit? | memory index read |
| `delete_memory` | memory | memory_id* | local memory deletion |
| `web_browse` | web | url*, wait_for?, extract_links?, offset?, max_chars? | browser automation |
| `scan_alerts` | monitor | tickers? | current monitor scan |

**Withheld capability:** `execute_python_analysis` is withheld from every agent
registry and bridge. Its internal executor remains testable library code, but it
must not return to an agent surface until an enforced OS sandbox and the real
`code_execution` permission gate have executable owners. The approved packaged,
cross-platform re-admission boundary is
`docs/superpowers/specs/2026-09-03-packaged-cross-platform-python-sandbox-design.md`;
its portable Python-analysis level does not imply terminal or workspace access.

### 1.2 Evidence boundaries

- Article detail, comment focus and holdings now join both internal OAuth
  research allowlists (31 each), in addition to native API adapters. The two
  research/summarizer subagents can discover articles via `get_sa_feed` and
  follow full text/comment continuations. This is not external MCP hosting.
  Retained pages are whole JSON or actionable budget failures. Article and
  holdings IDs detect content changes but do not archive overwritten versions.
  A stored holdings value is not live; whole-scope totals disclose valuation
  coverage and withhold mixed/unknown broker-base currency aggregates.
  See [the root acquisition contract](../../DATA_ACQUISITION_AND_UPDATES.md#retained-articles-comments-and-holdings).

- The three article review/research readers also join those OAuth allowlists,
  native API adapters and research/summarizer subagents. Reads never start or
  resume a review, dispatch a provider, apply decisions, bind authority, migrate
  stores, acquire data or write state. Review `view` is `units` (default),
  `articles`, `decisions` or `exceptions`; research `section` is `stock_analysis`
  (default), `recent_background` or `incidental`. Research `target` supplies
  `level`, `target_key` and, for stock targets, an admitted `identity_id`, with
  an optional `period_id`; a ticker never substitutes for identity admission.
  Search `q` is at most 200 characters; publication bounds are inclusive ISO
  calendar dates. All three use `offset=0` and `limit` from 1 to 20, defaulting
  to 5 rows for review/research and 2 for evidence. Evidence `text_offset=0`
  and `text_limit=1000` page Unicode text independently; `text_limit` is 1 to
  4000. Nonzero row or text offsets require `snapshot_id`; changed content
  requires a fresh first page, not an archived-version read. Each response is
  a whole JSON page or an explicit `page_too_large` failure. The serialized
  transport envelope, including tool wrapping and JSON escaping, is at most
  8000 UTF-8 bytes; oversized pages are never silently truncated. Retry with
  the same snapshot and a smaller row page or evidence `text_limit`. Evidence
  refers to the retained decision closure, not today's mutable article body;
  image references do not deliver pixels, local paths or inferred chart values.

- Financial-source comparison is a stored-only reader on all four model
  transports. It compares named statement rows, not the legacy derived ratios.
  It distinguishes month-label alignment from exact period-end alignment;
  conflicting exact dates or missing/different currencies prevent arithmetic.
  SA display scale and per-share exceptions are explicit. A difference within
  half the displayed step is rounding-compatible, not proved to be caused by
  rounding; larger differences remain unexplained. Neither equality nor a
  difference establishes accounting equivalence or investment materiality.
  `comparison_id` rejects changed content between pages. SA observations can
  reopen by ID; the old SEC/FD caches do not offer historical reopening.

- Raw news tools expose title, source, timestamp, URL, excerpt, counts, and date
  ranges. They do not expose ArkScope legacy 1-5 score fields.
- `detect_news_volume_anomaly` uses raw count windows.
- `detect_event_chains` preserves deterministic event order and returns typed
  unavailable impact rather than manufacturing direction or a numeric score.
- Provider-native analyst labels, Massive source sentiment, SA community data,
  and investor risk preferences remain source-labelled distinct contracts.
- Option pricing accepts the caller's rate. Provider-backed estimates are a
  separate future capability, not a hidden network fallback.
- Lifecycle tools read the local market/profile stores only. They expose
  observation and review evidence but never search the web, write state, or
  apply an action proposal.
- The three SEC research tools default to `freshness="stored"`. Explicit
  `auto`/`refresh` can acquire, install and write; model-supplied arguments are
  not user consent. The legacy SEC financial-mapping path is separate and still
  fetches automatically. The stored default does not change Settings refresh
  or schedules.
- Financial analysis defaults to `freshness="auto"`, reusing dated local SEC/FD
  responses before acquisition. The shared financial window uses configured
  `fundamentals_sources.refresh_days` (seven days when unset). `stored` reads
  observations without HTTP or cache promotion. Optional `max_age_seconds`
  overrides the window; fiscal period and storage TTL do not prove freshness.
  `source_observations` preserves original acquisition times and periods, not a
  latest-filing guarantee. Missing authority never silently falls back to old
  data after a refresh failure. Refusals remain `acquisition_gaps`; counters are
  not a credit balance or dollar cap. Detailed financials share these controls
  in their registry/API-key adapters; their Finnhub earnings supplements default
  to one hour, independently configurable. That tool remains excluded from both
  OAuth allowlists. Stored static facts never freeze the qualified local price.
  See [reuse](../superpowers/plans/2026-09-21-local-data-reuse.md)
  and [paid governance](../superpowers/plans/2026-09-20-source-read-governance.md).
- Current quotes separate `price_basis`, `market_data_type`, price `timestamp`
  and local `received_at`. `stale=null` means unknown. Previous close, delayed,
  frozen and local-bar values cannot become current by relaxing the allowed age.

### 1.3 Permission boundaries

The following names are the intended capability taxonomy, **not a statement
that user grants are currently enforced**. `src/api/permissions.py` currently
logs through `require_permission`; legacy report/memory helpers are not uniformly
routed through even that hook. The Financial Datasets HTTP governor enforces
only its own request policy. External exposure still requires actor/capability
authorization before executing tools; logging and output redaction cannot
substitute for it.

| Capability | Gate |
|---|---|
| report or generic DB write | `db_write` |
| profile/universe mutation | `profile_state_write` |
| local code execution | `code_execution` |
| public search/fetch | `external_web_access` and metered approval where needed |
| browser automation | `external_browser_automation` |
| future multi-step research | explicit spend and external-access approval |

### 1.4 Retire-adapt

The former lifecycle case-list/detail functions remain internal compatibility
reads for stored case/audit callers. Research advertises only the current-review
pair above, using the same closed DTO as the operator API. Neither pair may
dispatch providers or approve/apply a profile transition.

The former ArkScope scoring, composite recommendation, offline RL, Phase D
recommendation-shaped implementations, and Tavily search/fetch request surfaces
are retired. Tavily retired on 2026-08-24; historical lifecycle run rows remain
readable, but no registry tool or lifecycle command can issue a new request. Git
history is the implementation archive. Reintroducing a capability requires a
new reviewed semantic and current data/provider contract; it must not restore
old modules, tables, fields, prompts, or aliases.

The following concepts remain intentional future work, without runnable legacy
scaffolds:

- Signals research with explicit hypotheses, point-in-time data, OOS evaluation,
  provenance, freshness, source coverage, and kill criteria.
- Provider-backed option estimates evaluated through the common provider rubric.
- Provider-neutral deep research that emits the structured evidence/card contract.

## 2. Maintenance

Any registry change must update this table in the same reviewed change and keep
the executable registry/catalog equality test green. Removed tools leave the
current table completely; historical rationale remains in Git rather than in
active-looking rows.
