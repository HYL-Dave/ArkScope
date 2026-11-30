# ArkScope Terminology and Language Policy

> **Status: ADOPTED TERMINOLOGY POLICY; WRITTEN REVIEW APPROVED WITH P2.8
> SLICE 4.1, 2026-07-19; APP-WIDE I18N AUTONYM ADDENDUM WRITTEN REVIEW
> APPROVED; I18N-2 SETTINGS TERMINOLOGY ADDENDUM ADOPTED, 2026-07-20;
> P2.8 SLICE 5 TERMINOLOGY ADDENDUM WRITTEN REVIEW APPROVED, 2026-07-22;
> I18N-3 EXPLORE TERMINOLOGY ADDENDUM WRITTEN REVIEW APPROVED, 2026-07-23;
> I18N-4/5 REMAINING-SURFACES ADDENDUM ADOPTED AND LIVE, 2026-07-24;
> COVERAGE V2 SESSION-TRUTH ADDENDUM WRITTEN - INDEPENDENT IMPLEMENTATION
> REVIEW PENDING, 2026-07-26.**
> This is the single repository authority for product-facing English and
> Traditional Chinese terminology. Other documents link here instead of
> copying canonical term tables.

## 1. Scope

This document owns:

- canonical English and Traditional Chinese product terms;
- which professional terms remain English in Traditional Chinese copy;
- rules for mixed-language labels and sentences;
- visible-label versus search-alias behavior; and
- the process for adding or changing a cross-surface term.

It does not choose the runtime i18n library, locale detection, string-key
format, fallback implementation, or migration sequence. Those belong to the
separate app-wide i18n decision document.

English and Traditional Chinese remain target interfaces. The current product
has not completed that runtime migration; this policy prevents new copy from
drifting while the implementation is designed.

## 2. Language Rules

### 2.1 Locale owns grammar

English UI uses English grammar. Traditional Chinese UI uses natural
Traditional Chinese grammar. Copy must not be assembled as word-for-word
translation fragments that read unnaturally in either locale.

### 2.2 Preserve professional English when translation loses meaning

Keep a term in English when it is a proper name, protocol, model/product name,
widely used AI or finance abbreviation, stable identifier, or a professional
term whose forced Chinese translation is less precise.

Examples include `Provider`, `OAuth`, `Agent`, `NAV`, `P&L`, `EBITDA`, `ETF`,
`FRED`, model names, ticker symbols, and series IDs.

Preserving an English term does not require English grammar around it. For
example, `Provider 登入與憑證` is valid Traditional Chinese mixed copy.

### 2.3 Prefer mature non-lossy Traditional Chinese

Use established Traditional Chinese where it is natural and equally precise.
Examples include `總經資料`, `全部標的`, `自選股`, `持倉`, `風險意願`, and
`風險承受能力`.

### 2.4 Mixed professional language is the default

Traditional Chinese is not an all-Chinese translation target. A professional
English term may remain inside an otherwise Traditional Chinese label or
sentence when §2.2 applies.

### 2.5 Do not duplicate the same label in two languages

A visible label must not repeat one concept as `譯文 · Original`,
`譯文 / Original`, or parenthetical translation by default. For example,
`總體經濟與行事曆 · Macro / Calendar` is not an accepted naming pattern.

Parallel bilingual display is allowed only for a case-specific product need
with its reason recorded in the owning design. It is not a global display mode.

Recorded exception: after the app-wide i18n release gate passes, the Settings
PageHeader language selector may show `繁體中文` and `English` together as
locale autonyms. The options remain self-named regardless of the current
locale so a user can always recognize the return path. This exception applies
only to the selector options and does not authorize duplicate bilingual labels
elsewhere.

### 2.6 Search aliases need not be visible

English and Traditional Chinese aliases may be indexed in registry keywords or
localized search metadata. Searchability does not require both aliases to be
printed in the interface.

## 3. Canonical Terms

| Concept | English interface | Traditional Chinese interface | Rule or note |
| --- | --- | --- | --- |
| Full tracked inventory | Universe | 全部標的 | Never translate Universe as `宇宙`. |
| Curated or filtered subset | Pool | 池 | Use in compounds such as `標的池`; never use for Research threads. |
| Daily research list | Watchlist | 自選股 | A working view over profile state. |
| Broker portfolio surface | Holdings | 持倉 | Distinct from Universe and Watchlist. |
| Listed instrument symbol | Ticker | Ticker | Real values remain stable identifiers; generic input hints may use this term instead of a hard-coded example symbol. |
| Primary work surface | Home | 工作台 | Default Shell destination. |
| Event/news surface | News | 新聞·事件 | Canonical Shell destination label. |
| AI research surface | AI Research | AI 研究 | Distinct from the broader Research workflow group. |
| Shell workflow group | Explore | 探索 | Contains Home, Watchlist, Universe, and News. |
| Research workflow group | Research | 研究 | Workflow group label, not a thread pool. |
| Saved Research threads | Research history | 研究歷史 | History Drawer and related commands; do not call it a pool. |
| Research provenance surface | Evidence and run details | 證據與執行詳情 | Chrome around source/tool/run content; the content itself remains original. |
| Monitoring workflow group | Monitor | 追蹤 | Contains the Holdings surface. |
| System diagnostics surface | System / Health | System / Health | Preserve the established mixed professional label. |
| Structured §2 output | AI card | AI 卡片 | Carries per-claim traceability. |
| Tag classification facet | Category | 類別 | System-owned facet label; tag values remain source/user content. |
| Tag thematic facet | Theme | 主題 | System-owned facet label; do not translate the stored value. |
| Tag origin facet | Provenance | 來源依據 | Describes why a tag exists; distinct from its source identifier. |
| Provider taxonomy level | Industry | Industry | Preserve the professional taxonomy label so it is not conflated with Sector. |
| Provider taxonomy level | Sector | Sector | Preserve the professional taxonomy label so it is not conflated with Industry. |
| Non-editable classification | Read-only | 唯讀 | State label only; editability remains data-driven. |
| User work ordering | Priority | 優先順序 | Avoid the less natural `優先級` in product chrome. |
| Priority values | High / Medium / Low | 高 / 中 / 低 | Display labels only; persisted IDs remain `high/medium/low`. |
| Aggregated analyst view | Consensus | 共識 | Source values remain unchanged. |
| News body availability | Full content / Headline only | 有內文 / 僅標題 | Availability axis; unknown remains a distinct state. |
| Recoverable news body state | Content pending | 內文待處理 | Use only when a real retrieval path exists. |
| Terminal news body state | Source does not provide full text | 來源未提供內文 | Does not imply a future retry. |
| Application preferences | Settings | 設定 | Product surface, not System diagnostics. |
| Settings workflow group | AI and Models | AI 與模型 | Owns Provider, model-routing, and runtime controls. |
| Settings workflow group | Personalization | 個人化 | Owns the current Investor Profile surface. |
| Settings workflow group | Data and Sync | 資料與同步 | Owns data-source, storage, news, and macro controls. |
| Provider settings section | Provider Sign-in and Credentials | Provider 登入與憑證 | Preserve `Provider` in Traditional Chinese. |
| Model settings section | Model and Task Routing | 模型與任務路由 | Refers to per-task Provider/model selection. |
| Model picker group | Available for this task | 可供此任務使用 | Eligibility is semantic metadata, never inferred from the label. |
| Model picker group | Visible to this sign-in | 此登入可見 | Visible does not imply eligible for the selected task. |
| Model picker group | Other models | 其他模型 | Grouping is not itself a verification verdict; item-level state carries any restriction. |
| Model picker group | Current route | 目前路由 | The persisted route, even when absent from discovery. |
| Model compatibility note | Legacy sidecar compatibility mode | 舊 sidecar 相容模式 | Compose from `baseLabel` plus explicit compatibility; never parse a decorated label. |
| Model-list channel state | Showing built-in model candidates. | 目前顯示內建候選模型。 | Provider-level `seed_only` state describes the catalog source, not whether the SDK can report models. |
| SDK model-list state | SDK candidates · Account access unverified | SDK 候選模型 · 帳號權限未驗證 | `sdk_candidate` is initialization metadata, not an entitlement or task-test result. |
| Stale API-key model row | Not in the last model list | 上次模型清單未包含 | Pair with the exact model-list observation time; it is not an auth-path verdict. |
| Exact-model entitlement pending | This model is not yet confirmed for this sign-in. Verify the model list again. | 尚未確認此登入可用此模型；請重新驗證模型清單 | A usage bucket may prompt revalidation but never grants execution. |
| Reviewed model/auth release block | Claude OAuth is not enabled; controlled live validation and a version update are required | Claude OAuth 尚未開放；需經受控 live 驗證與版本更新 | Used for Fable 5.1 OAuth policy; it is not a self-clearing discovery state. |
| Subscription plan metadata | Provider-reported plan | Provider 回報方案 | Diagnostic display only; raw values such as `prolite` are not entitlement tiers. |
| Fixed AI task | Content translation | 內容翻譯 | `card_translation` remains the durable identifier; former wording may remain only as an invisible search alias. |
| Fixed-task runtime section | Fixed AI Task Runtime Limits | 固定 AI 任務執行限制 | Covers card synthesis and translation runtime bounds. |
| Research runtime section | AI Research Runtime Limits | AI 研究執行限制 | Covers AI Research session and run bounds. |
| Investor settings section | Investor Profile | 投資人設定 | Current profile, calibration, and personalization owner. |
| Data-source settings section | Data Sources and Schedules | 資料來源與排程 | Operational health, configuration, and schedules. |
| Market-data settings section | Market Data | 市場資料 | Do not duplicate the English label in zh-Hant. |
| News-data settings section | News Data | 新聞資料 | Do not use the former bilingual status heading. |
| Market-data coverage subsection | Trading-day / Price Coverage | 交易日 / 價格覆蓋 | A coverage diagnostic, not a separate Calendar feature. |
| Canonical market-data coverage session | Regular trading hours (RTH) | 正規交易時段（RTH） | Coverage compares exact slot starts inside the reviewed session; `rth` remains the stable ID. |
| Current US-equity coverage scope | US-listed equity proxy | 美國上市股票代理範圍 | A declared proxy scope, not a claim that every symbol is XNYS-listed; `us_listed_equity_proxy` remains the stable ID. |
| AI/data service owner | Provider | Provider | Preserve English in Traditional Chinese copy. |
| Delegated authorization protocol | OAuth | OAuth | Preserve protocol name. |
| AI acting component | Agent | Agent | Preserve professional AI term unless an owning domain records a narrower term. |
| Net asset value | NAV | NAV | Preserve finance abbreviation. |
| Profit and loss | P&L | P&L | Preserve finance abbreviation. |
| Earnings before interest, taxes, depreciation, and amortization | EBITDA | EBITDA | Preserve finance abbreviation. |
| Exchange-traded fund | ETF | ETF | Preserve finance abbreviation. |
| Federal Reserve Economic Data | FRED | FRED | Proper product/data-source name. |
| Macro data Settings section | Macro Data | 總經資料 | Natural Chinese is precise; do not duplicate `Macro`. |
| Willingness to accept investment risk | Risk appetite | 風險意願 | Do not use `風險胃納`. |
| Financial ability to absorb loss | Risk capacity | 風險承受能力 | Distinct from willingness. |
| Assistant stance: disabled | Off | 關閉 | Profile and stance are not applied. |
| Assistant stance: objective | Neutral | 中性 | Analysis remains materially unpersonalized. |
| Assistant stance: user-aligned | Investor-aligned | 對齊投資人 | Follows the investor's preferred style while retaining risks. |
| Assistant stance: counterbalancing | Complementary | 互補投資人 | Intentionally counters likely blind spots. |
| Assistant stance: downside-first | Strict risk control | 嚴格風控 | Prioritizes downside, concentration, liquidity, and invalidation. |
| Assistant stance: valuation-first | Valuation rationalist | 估值理性派 | Emphasizes intrinsic value and margin of safety. |
| Assistant stance: growth-first | Growth opportunity | 成長機會派 | Emphasizes catalysts, durability, execution, and optionality. |
| Risk mismatch: none | Aligned | 一致 | Risk appetite and risk capacity do not conflict. |
| Risk mismatch: appetite higher | Risk appetite above capacity | 風險意願高於承受能力 | Willingness exceeds financial capacity. |
| Risk mismatch: capacity higher | Risk capacity above appetite | 承受能力高於風險意願 | Financial capacity exceeds stated willingness. |
| Risk mismatch: unknown | Not assessed | 未評估 | Inputs are insufficient for a mismatch assessment. |
| Calibration topic: loss response | How you respond to losses | 遇到虧損時怎麼做 | Plain-language topic label; never expose `loss_response`. |
| Calibration topic: financial capacity | What your finances allow | 資金能承受多少 | Explain Risk capacity without assuming finance vocabulary. |
| Calibration topic: time horizon | How long you invest | 預計持有多久 | Plain-language topic label. |
| Calibration topic: concentration | Single-position limit | 單一持股上限 | Do not use bare `Concentration` as the visible topic label. |
| Calibration topic: avoided risks | Risks you avoid | 不碰哪些風險 | Plain-language topic label. |
| Calibration topic: behavioral patterns | Behavioral patterns to watch | 容易受哪些行為影響 | Disclosure may explain examples; label remains concise. |
| Calibration topic: investment approach | Research approaches you prefer | 偏好的研究方法 | Covers profile preset and preferred edge. |
| Calibration topic: assistant style | How you want AI to work with you | 希望 AI 如何配合 | Covers the closed Assistant Stance set. |
| Investor workspace mode | Summary | 摘要 | Default and only anchor destination. |
| Investor workspace mode | Edit Profile | 編輯 Profile | Preserve `Profile` in mixed zh-Hant product copy. |
| Investor workspace mode | Calibration | 校準 | Guided Investor Profile interview. |
| Investor workspace mode | Proposal Review | 提案檢視 | Review mode, not a Settings anchor. |
| Calibration action, no active session | Start Calibration | 開始校準 | State-aware Summary command. |
| Calibration action, resumable session | Continue Calibration | 繼續校準 | State-aware Summary command. |
| Proposal action | Review Proposal | 檢視提案 | Exists only for a pending proposal. |
| Calibration early-exit action | Propose Now | 直接產生提案 | May create only a covered-topic partial proposal. |
| Proposal acceptance action | Approve Proposal | 核准提案 | Applies only the reviewed partial patch. |
| Proposal rejection action | Reject Proposal | 拒絕提案 | Records rejection without changing Profile fields. |
| Investor workspace return action | Back to Summary | 返回摘要 | Returns to a freshly read effective Summary where required. |
| Unknown calibration topic | Other topic | 其他主題 | Honest compatibility fallback; raw ID is Developer Mode only. |
| Current personalization disclosure | Current personalization context | 目前的個人化 context | Exact backend source content that would be used now. |
| Historical run personalization disclosure | Context used for this run | 本次 run 使用的個人化 context | Exact persisted source content; distinct from current settings. |
| Portfolio event surface | Portfolio activity | 投資組合活動 | Broker/manual facts plus user annotations. |
| Portfolio account view | Account details | 帳戶明細 | Distinct from the compact account overview summary. |
| Portfolio capture view | Sync history | 同步紀錄 | Read-only capture and reconciliation history; ArkScope does not place orders. |

Universe, Pool, Watchlist, and Holdings describe different product concepts even
when they read from related local profile data. They are not interchangeable
aliases.

## 4. Labels, Sentences, and Identifiers

- Stable technical identifiers remain unchanged and are not localized.
- Provider/model names, ticker symbols, series IDs, API field names, and error
  codes remain source text where shown legitimately.
- User-facing explanations localize the surrounding sentence and must not leak
  raw exceptions or internal module names.
- Acronyms may receive a concise explanation in supporting copy when needed,
  but the control label remains the canonical acronym.
- A term can have invisible search aliases without adding visible bilingual
  clutter.

## 5. Authority and Change Process

1. New cross-surface terms and changes to canonical pairs are made here first.
2. Domain specs may define specialized vocabulary but must link here for shared
   concepts and cannot silently redefine them.
3. Product specs that previously copied term tables retain only a link to this
   authority.
4. Registry labels, search keywords, tests, and Design Kit copy are synchronized
   in the owning implementation slice.
5. A proposed bilingual-label exception records its audience and reason in the
   owning design before implementation.

The app-wide i18n decision at
[`2026-07-20-app-wide-i18n-decision.md`](../superpowers/specs/2026-07-20-app-wide-i18n-decision.md)
may add locale-specific string keys and translation workflow metadata, but it
does not create a competing terminology table.
