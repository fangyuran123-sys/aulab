# AuLab Weekend Multi-Channel Quant Mining — Milestone-1 Report (Tracks W01–W100)

- **Date**: 2026-12-06
- **Scope**: 100 independent non-TradingView global quant strategy mining tracks (~800 zero-optimization pure-OHLC strategies tested) + 3 institutional cross-exchange & walk-forward portfolio audits (`W59`, `W86`, `W98`).
- **Anti-Overfitting Discipline**: Zero parameter optimization (fixed textbook/author defaults only), 100% pure-OHLC zero-volume-safe, zero `EMA(150)`/`EMA(200)` crutch, strict causal Next-Bar Open + slippage execution, official dual-channel Alpha Gate (`alpha_gate.py check`), 6-width exit sensitivity plateau, `2bp+3bp` high-friction stress on both `xau-dukascopy-bid-1h` (6.5Y) and `xau-market-1h` (OTC), 4-macro-regime breakdown, and strict `r <= 0.78` deduplication against all 52 pre-existing builtin strategies.

---

## 1. Five Empirically Proven Structural Laws of 1h Gold (`XAUUSD`)

1. **Low-Turnover Institutional Shell (`max 1 submitted entry / XAU Trading Day` + `close-based Chandelier extreme`)**: Verified 4/4 on matched re-tests (W58) — cuts trade count `8%–22%` while improving Sharpe and PF and avoiding the `500–900` trade high-friction erosion observed in uncapped hourly oscillators.
2. **Undefeated `IAR` Inverse-ATR-Percentile Sizing (`0.25% × (1.5 - p_atr(100))`, `[0.125%, 0.375%]`)**: Beat **12 of 12** competing sizing laws across W34 & W76 (Fixed Risk, Inverse VoV, CHOP, Kurtosis, Garman-Klass, Vol Term-Structure, CPPI, Conviction Rank, 4H Kumo Scale, Fractional Kelly, Asymmetric L/S IAR, 3-Factor Vote) on balanced two-feed Sharpe.
3. **Exit Regime Symmetry Split**: Fast hourly breakout catalysts (`Soldiers+Elder`, `VR(4)×TR Drift`) prefer asymmetric **`5.0L / 3.0S`** exits, whereas slow calendar anchors (`Monthly Opening-Week IB`) and pure-auction open-to-close commitment engines (`Chande Qstick`, `CLV×TR Drift`, `BOP×VR(4)`, `Ehlers RVI-10`, `Calm-ATR×Qstick`) prefer symmetric **`5.0L / 5.0S`** exits.
4. **Exit-Orthogonal Diversification (Zero Chandelier)**: Replacing Chandelier stops with **Wilder Parabolic SAR (`0.02/0.20`)** or **HL2-anchored `Supertrend(10, 3.0)`** slashes correlation against all 52 registered builtins down to **`0.21–0.40`** and cuts single-sleeve MDD to **`4.8%–7.4%`**, halving multi-strategy portfolio drawdown.
5. **Zero-Donchian Open-to-Close Commitment & Calm-Vol Launchpad**: Pure body-vigor & close-location catalysts (`Chande Qstick`, `CLV×TR Drift`, `Livshin BOP`, `Ehlers RVI-10`) outperform traditional moving-average/Donchian CTA systems with `<0.50` correlation and `PF 1.61–2.75`, while gating entries by a calm volatility state (`ATR(14)/Close <= P35` or `ATR(5)/ATR(20) < 0.85`) unlocks `+12%..+36%` crisis alpha in 2022 and 4/4 cross-exchange profitability (`XAU / OTC / COMEX GC / SHFE AU`).

---

## 2. Institutional Walk-Forward & Cross-Exchange Proof (`W86` & `W98`)

- **52-Builtin Deduplication**: All 25 Wave-2/W82–W91 champions cleared the `r <= 0.78` correlation cap against all 52 pre-existing builtins (max `r <= 0.731`).
- **Full-Sample Non-Redundant Frontier (`W98`)**: Starting from the Top-6 S-tier benchmarks (`1.265` nominal / `0.806` stressed Sharpe, `9.04%` / `13.27%` MDD), adding non-redundant weekend champions lifted:
  - **Top-14**: **`1.574`** nominal (`5.03%` MDD, Calmar `1.998`) / **`1.198`** stressed Sharpe
  - **Top-16**: **`1.587`** nominal (`4.94%` MDD, Calmar `2.072`) / **`1.232`** stressed Sharpe
- **100% Causal Walk-Forward Out-of-Sample (`W98`, Zero Future Weights, Monthly 21-Session Rebalance on Trailing 252 Trading Days)**:
  - **`WF-ERC` (Shrinkage Risk Parity) on Priority Top-12**: Stressed OOS Sharpe **`0.767 → 0.998` (`+0.231`, Bootstrap `P = 91.7%`)**, Stressed MDD **`12.31% → 6.55%`**, Avg Turnover **`3.05%`**, **Frozen-Weight True OOS OTC Stressed Sharpe `1.188`** (`1.464` nominal) vs `0.771` Top-6.
  - **`WF-ERC` on Priority Top-13 (+ `Calm ATR × Qstick`)**: Stressed OOS Sharpe **`1.035` (`+0.268`, Bootstrap `P = 94.7%`)**, Stressed MDD **`6.00%`**, 2022 Stressed **`+1.69%`** (vs `-3.18%` Top-6), Mean 2022 Pairwise Correlation **`0.439`** (vs `0.601`), Frozen-Weight OTC Stressed **`1.133`**.
  - **Annual Out-of-Sample Walk-Forward Strategy Selection (`2022–2026`)**: Nominal **`1.577`** / Stressed **`1.208` (`+0.234`, `P = 92.8%`)**.

---

## 3. Milestone-1 Promoted Production Roster (10 Builtin Strategies + 10 1:1 MT5 EAs)

All 10 strategies passed **10/10 Dual-Channel Official Alpha Gate** (`alpha_gate.py check` exit code `0`), have **zero pairwise correlation `> 0.78`** (max pairwise `0.766`, max vs Top-6 `0.683`), and ship with 1:1 UTF-8 BOM MT5 EAs (`Magic 202631–202640`), live chart overlays, and Monitor Board archetype registrations:

| # | Strategy ID | Source | 6.5Y Sharpe | Return | MDD | PF | Pos Yrs | OOS PF | Cross-Exchange | MT5 EA (`Magic`) |
| --- | --- | :---: | ---: | ---: | ---: | ---: | :---: | ---: | --- | --- |
| 1 | `builtin_chande_qstick_trend` | W82 | **1.425** | +263.5% | 14.4% | 1.69 | 6/7 | 1.33 | XAU/OTC/AU | `AuLab_ChandeQstick_XAU_1h.mq5` (`202631`) |
| 2 | `builtin_monthly_open_week_ib` | W51 | **1.246** | +90.6% | **9.8%** | **2.10** | **7/7** | 54.47 | **4/4 ALL (GC/AU)** | `AuLab_MonthlyOpenWeekIB_XAU_1h.mq5` (`202632`) |
| 3 | `builtin_soldiers_elder_power` | W43 | **1.334** | +148.5% | **10.0%** | 1.90 | **7/7** | 2.14 | XAU/OTC/GC | `AuLab_SoldiersElderPower_XAU_1h.mq5` (`202633`) |
| 4 | `builtin_clv_tr_drift` | W66 | **1.178** | +97.0% | 16.4% | **2.75** | 5/7 | 4.87 | XAU/OTC | `AuLab_ClvTrDrift_XAU_1h.mq5` (`202634`) |
| 5 | `builtin_tr_drift_parabolic_sar` | W62 | 0.829 | +25.6% | **7.4%** | 1.61 | 5/7 | 2.44 | **4/4 ALL (`r<=0.36`)** | `AuLab_TrDriftParabolicSar_XAU_1h.mq5` (`202635`) |
| 6 | `builtin_vr4_tr_drift` | W69 | 0.990 | +53.1% | **8.8%** | **2.28** | **7/7** | 1.19 | **4/4 ALL (GC/AU)** | `AuLab_Vr4TrDrift_XAU_1h.mq5` (`202636`) |
| 7 | `builtin_calm_atr_qstick` | W87 | **1.117** | +189.8% | 24.3% | 1.64 | 6/7 | 1.12 | **4/4 ALL (GC/AU)** | `AuLab_CalmAtrQstick_XAU_1h.mq5` (`202637`) |
| 8 | `builtin_supertrend_iar_trend` | W67 | **1.075** | +97.7% | 14.6% | 1.47 | **7/7** | 1.95 | XAU/OTC (5/5 reg) | `AuLab_SupertrendIar_XAU_1h.mq5` (`202638`) |
| 9 | `builtin_bop_vr4_commitment` | W79 | **1.192** | +114.4% | 14.3% | **2.20** | 6/7 | 1.16 | XAU/OTC/AU | `AuLab_BopVr4Commitment_XAU_1h.mq5` (`202639`) |
| 10 | `builtin_ehlers_rvi_vigor` | W82 | **1.044** | +139.4% | 22.4% | 1.61 | 6/7 | 1.59 | **4/4 ALL (GC/AU)** | `AuLab_EhlersRviVigor_XAU_1h.mq5` (`202640`) |
