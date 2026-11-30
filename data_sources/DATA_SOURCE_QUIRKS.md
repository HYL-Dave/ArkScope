# Data Source Quirks

短索引：本專案實測過程中發現的「官方文檔聲稱 vs 實際行為」差異。

每條 entry 採短摘要 + 指向 detailed source。新加 entry 請放最上方
（newest-first），不要放 detail；detail 寫到對應的 evaluation/guide
doc。

---

## Seeking Alpha Alpha Picks — Open/Closed dual membership

- **Observed (2026-05-29)**: Some picks can appear in both Open/Current and
  Closed/Removed tabs with the same `(symbol, picked_date)`. This was observed
  for two issuers; their identities are not required to reproduce the case.
- **Implication**: This is a source-state inconsistency, not an extension
  scraper bug. Storage must preserve tab membership instead of treating
  `(symbol, picked_date)` as globally unique.
- **Storage contract**: The local capture schema records `closed_date` and
  identifies picks by `(symbol, picked_date, portfolio_status)` so both
  memberships remain visible.

---

## Finnhub Free Tier — 新聞歷史深度

- **聲稱**: 1 年（見 [API_SPECIFICATIONS.md](./API_SPECIFICATIONS.md)
  Finnhub 新聞 API §呼叫限制歷史紀錄）
- **實測 (2025-12-14)**: ~7 天
- **歷史替代方向**: 當時評估改用 Massive Free Tier；不代表現在的免費方案仍符合需求。
- 原完整評估已退役。重新採用前須查核重評時實際可取得的歷史範圍、額度與條款，不以這筆舊觀察作現行保證。
