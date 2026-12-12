# Changelog

## v6.1.0 — 2026-12-12

- Add `naked_k_longterm.py` (`long-term-observations-v1`): an opt-in, read-only long-term fundamental layer behind `--longterm`. It reports realized annual compound growth, cash-flow quality, capital returns, net cash and third-party valuation fields, and flags TTM-versus-annual free-cash-flow divergence.
- Record the layer version and status in JSON, the append-only journal and the audit event. Report `not_applicable` for funds and ETFs without look-through, and `unavailable` when annual revenue data is missing or the provider fails; a failed fetch never removes the technical report and never leaks the provider error text.
- Do not compute FCF yield across currencies, do not report a compound rate for non-positive endpoints, and drop non-finite provider values so every record stays JSON-finite.
- Keep `bige-dual-ma-v2`, all thresholds, stops, targets and risk budgets unchanged: the new layer contains no action, stop, target, position or budget field and adds no score or ranking. `validation_status` remains `UNVALIDATED`.
- Add `tests/test_naked_k_longterm.py` (13 offline tests) and `docs/long-term-observations.md`.

## v6.0.0 — 2026-12-05

- Breaking rule change: `bige-dual-ma-v1` → `bige-dual-ma-v2`. The daily compression threshold moves from a hard-coded 1% to an offline-calibrated 7.0%, and the first-pullback reference moves from the MA20/EMA20 band to MA20 alone. v1 and v2 journals and backtests must not be spliced.
- Add `naked_k_calibration.py`: frequency-only threshold calibration over a 1.00–20.00% grid, reusing the production `_setups` engine. It never inspects returns and records `returns_optimized: false`. Artifacts land in `reports/calibration/`.
- Record that **no daily threshold meets the 1–6 anchor**: the median per-ticker-quarter cluster count is 0 across the whole 1–20% grid and coverage peaks at 37%. Daily and weekly fall back to the highest-coverage threshold and are labelled `anchor_not_met_max_coverage_fallback`. 4h (6.0%) and 1h (2.0%) do meet the anchor.
- Add read-only multi-timeframe compression readouts for weekly/4h/1h under `verification.timeframes[*].compression`, with a new bandwidth/threshold/verdict/pattern-progress table inside the cross-verification block. These never produce orders, stops, targets or budgets.
- Add `readout_width_pct` to `DualMAConfig` and `compression_threshold()`; legacy float `cluster_width_pct` configs still load.
- Disclose the calibration sample, method, run date, anchor and fallback rule in every report, journal and audit record. `validation_status` remains `UNVALIDATED`.
- Fix the calibration denominator to exclude the 120-bar warmup quarters, which previously understated cluster frequency.

## v5.1.0 — 2026-11-21

- Add ten dated, per-instrument checks under `principles` (`market-principles-v1`) covering price, volume, moving averages, position discipline, market breadth, sector participation and limit events. Include evidence and missing inputs in Markdown, JSON and the append-only journal.
- Read optional current and peak position returns from the account snapshot. Accept dated market evidence through `--context-path`. Use matching Tencent A-share closing quotes for turnover and price-limit facts, and complete intraday sessions for opening and closing price moves.
- Present the project as a stock and ETF research tool. Keep the original dual-MA source attribution, trade and replay rules, risk limits, output keys and technical appendix.

- Add independent `golden-section-v1` observations for the latest qualifying rise and decline on daily and weekly bars. Show both directional 0.618 formulas, anchors, confirmation state, reference-price position and broken-origin warnings in the text report and JSON/journal.
- Disclose fixed window, duration and amplitude definitions; keep missing or provisional phases explicit and preserve adjustment/closed-bar checks. The existing dual-MA signals, exits and risk budgets remain unchanged.

## v5.0.0 — 2026-10-18

- Breaking release: replace `technical-trend-v2` with `bige-dual-ma-v1`; retain the CLI name and historical artifacts. Credit 以太坊教授幣哥's public YouTube teaching and distinguish this independent implementation from the source concepts.
- Add `dual-ma-verification-v1` after the main trading plan: weekly/daily/4h/1h evidence, conflicts, candidate retracement anchors and nearby MA/structural levels. Persist the verification without changing signals or budgets.
- Validate closed hourly bars and session-bounded 4h aggregates; expose missing Korean tails and unknown price bases, remove duplicate weekly quote rows, and normalize Yahoo daily UTC timestamps to exchange dates.
- Make the daily MA/EMA 20/60/120 system the sole trade-decision path, based on the original 以太坊教授幣哥 tutorial and explicitly documented engineering definitions.
- Introduce `bige-dual-ma-v1`: confirmed compression breakout and first MA20-band pullback; require all six averages (120 closed daily bars), with no EMA50/200 or Donchian entry fallback.
- Support fixed-R, prior compression-zone and explicitly anchored Fibonacci exits. Preserve the original entry's stop family and use the same strategy configuration in reports and offline replay.
- Add target fills, conservative same-bar stop/target ordering, actual-open revalidation and entry-specific stop management; preserve costs, long/cash semantics and marked open positions.
- Put the six-line system and its conditional plan first; move broad observations and structural levels to an advisory appendix. Preserve data checks, account limits and factual news isolation.
- Preserve historical journals and rule versions. New backtest output schema is `2.0`; software verification does not establish economic effectiveness (`UNVALIDATED`).
- Verify 309 offline tests, Tencent/Xiaomi native outputs and a ten-symbol cached replay. Update README, source attribution and the migration guide for the new trading/reporting contract.

## v4.1.0 — 2026-09-29

- Add `technical-observations-v1`: a text-only report with 33 indicator rows, confirmed-pivot patterns, price events and divergence candidates for manual judgment.
- Show bullish/bearish evidence, disagreements, unavailable values and pattern confirmation times; no scores, charts or institutional-identity inference.
- Mark conflicting ROC/Momentum directions as mixed and state moving-average positions explicitly.
- Persist observations in JSON/journal and their version in audit. Keep v2 execution/risk rules unchanged; all new observation rules remain economically UNVALIDATED.
- Add automatic EMA20/50 short-history assessment for 55–204 daily bars, with explicit missing long-term context; keep the 205+ bar direction rule and all entry/risk constraints.
- Use `technical-trend-v2` in reports, JSON, journal and audit, including history mode and sample size; preserve earlier artifacts.
- Support 55-bar production backtest warmup and explicitly unavailable EMA50/200 comparisons when long-history data is missing.
- Display both support/resistance zone bounds rather than a single midpoint or lower edge.
- Verify 281 offline tests and a Tencent live report with consistent Markdown, JSON, journal and audit; these establish software behavior, not investment effectiveness.

## v4.0.0 — 2026-09-06

- Replace naked-K/AI/Smart Money narratives with a shared daily EMA20/50/200, ADX14, ATR14 and prior-channel trend engine.
- Retain confirmed structure, explicit-anchor approximate VWAP, data audit, factual news and append-only journals.
- Separate hypothetical candidate budgets from optional, dated actual account holdings; reject invalid/stale account inputs and retired configuration.
- Remove institutional-flow inference, pseudo volume profiles, model direction synthesis and their unused code/tests.
- Replace single-bar phantom-short backtests with cost-aware long/cash multi-day replay and transparent comparisons.
- New schema: `technical-trend-v1`. Economic effectiveness remains UNVALIDATED.
- Breaking migration: removed model CLI flags, smart-money configuration and old Python advisor interfaces; retain the main CLI name and historical journal records.
- Verify 260 offline tests; model next-open fills, gap stops, costs, portfolio limits and independent walk-forward window positions explicitly.

This file keeps a concise history of user-visible changes. Git history and tags
remain the detailed implementation archive.

### Changes since v3.5.1 before the trend migration

- Require one or more explicit ticker arguments for every CLI run.
- Remove ad-hoc ticker runners and deprecated, production-unreachable trade-flow modules.
- Consolidate project documentation and keep generated reports outside the maintained tree.
- Enforce the requested news lookback after provider merging, with an explicit low-freshness fallback.
- Keep final actions, trader briefs, AI payloads, position guidance, and daily summaries semantically aligned.
- Normalize yfinance single-ticker MultiIndex data before downstream OHLCV analysis.

## v3.5.1 — 2026-08-19

- Fixed timezone-aware versus timezone-naive comparisons in recent-signal windows.
- Hardened intraday proxy collection and its public entry-point coverage.
- Removed unused intraday-flow payload fields while preserving report keys.

## v3.4.1 — 2026-08-17

- Added deterministic OHLCV volume/price proxy signals and signal-freshness handling.
- Corrected zero-position and avoid-action exposure semantics.
- These rules are uncalibrated proxy evidence; they do not identify institutions or provide probabilities.

## v3.3.1 — 2026-08-04

- Extended SEC material-event collection to both 8-K and 6-K filings.
- Preserved distinct same-day filings by accession-aware titles.
- Kept provider failures nonfatal to the technical report.

## v3.2.0 — 2026-07-21

- Added optional Finnhub news and company alias/provider metadata.
- Added multi-source news relevance scoring and provider-specific fallbacks.

## v3.1.0

- Added Korean market normalization and session timezone handling.
- Hardened the two-pass news evidence boundary and deterministic fallback.

## v3.0.0

- Split the professional naked-K workflow into focused planning, structure,
  trade, risk, portfolio, audit, backtest, and optional LLM/news modules.

## v2.0.0

- Removed the former multi-indicator advisor and focused the repository on
  candlesticks, OHLCV price structure, triggers, invalidation, targets, and journaling.
