# AuLab Weekend Multi-Channel Quant Mining — Final Executive Report (Tracks W01–W172)

- **Date**: 2026-12-07
- **Scope**: 172 completed independent research tracks (~1,500+ pure-OHLC strategies, multi-timeframe bridges, trade-management/conviction sizing ablations, cross-exchange explicit roll-neutral futures audits, and institutional portfolio allocator tournaments).
- **Production Release Total**:
  - **Builtin Strategies**: `52 → 62` (Milestone-1, `e83af55`) **`→ 73`** (Wave-3 Final Release, **+21 strictly deduplicated champions**).
  - **1:1 UTF-8 BOM MT5 EAs**: `30 → 40` (Milestone-1, `Magic 202631–202640`) **`→ 51`** (Wave-3 Final Release, **`Magic 202641–202651`**).
  - **Portfolio Engine**: Upgraded `/portfolio/analyze` and `/portfolio/simulate` with strictly causal monthly **`WF-ERC` (85/15 diagonal-shrunk covariance) + `3pp Deadband`** rebalancing (`PortfolioAllocationMode = "fixed_weights" | "wf_erc" | "wf_erc_deadband"`), leg limit expanded `8 → 24`, plus flagship Wave-3 portfolio presets in `PortfolioView.tsx`.
- **Anti-Overfitting & Domain Invariants**: Zero parameter optimization (fixed textbook/author defaults only), 100% pure-OHLC zero-volume-safe, causal Next-Bar Open + slippage execution, `Trading Session` day boundaries (DST-aware `AU/GC/XAU`, zero raw UTC distortion), read-only market PG (`SELECT` only), and strict USD (`XAU`/`GC`) vs CNY (`AU`) separation.

---

## 1. Executive Breakthroughs (Wave-3: W101–W172)

1. **Five-Timeframe `+0h` Zero-Delay Trading-Day Hosted Architecture (`W141` / `W155` / `W162` / `W167`)**:
   - Instead of rewriting the engine or running separate multi-timeframe feeds, `BucketSealer` (`backend/aulab/strategies/builtin/_mtf_sealer.py`) seals causal `6H`, `8H`, `12H`, and `1d` macro candles at exact **XAU Trading-Day terminal `1h` bars** (DST-aware `21:00/22:00 UTC`), firing signals on the **exact `+0h` native timestamp** (`99.37%` exact `+0h` fills, `r = 0.9987–1.0000` vs native macro feeds).
   - Running all 5 frequencies (`1h + 6H + 8H + 12H + 1d`) on standard `1h` charts/backtests cuts portfolio stressed drawdown nearly in half (`5.95% → 2.46%–2.48%`).
2. **All-Time #1 Zero-Chandelier `1h` Champion (`W133` + `W138` + `W163` + `W168`)**:
   - **`builtin_first2h_ib_clv_st`** (`First-2h Session IB × CLV(6) + SuperTrend(14, 4.5)` with W168 smooth linear `[0.5, 1.0]` CLV conviction ramp) achieved **Duka stressed Sharpe `1.438` (`~9.15%` MDD)** and **OTC stressed Sharpe `2.124`**, `max |r| (62) = 0.435`, survived extreme `30bp RT` (`5+10bp/side`) friction at `+101.3%` (`0.828` Sharpe) and `+1 bar` delayed execution at `1.282` stressed Sharpe, and lifted every Wave-3 portfolio & rebalancing policy while cutting MDD and turnover.
3. **Institutional Allocator Tournament Verdict (`W144` / `W148` / `W155` / `W171`)**:
   - Across 132 walk-forward causal allocator configurations (`2021–2026`, monthly rebalance on trailing `252` Trading Days, net of turnover), **Legacy Sample-ERC (85/15 shrunk covariance) + `3pp` Deadband** defeated `HRP (-0.129)`, `Semi-ERC (-0.083)`, `EWMA63-ERC (-0.008)`, and `Ledoit-Wolf ERC (-0.002)` on mean stressed Sharpe while cutting turnover by **~40%** (`83% → 50%/yr`).
   - **`H1-P2-Plus` (`WF-ERC + 3pp Deadband`)**: `1.530` stressed Sharpe, **`2.46%` MDD** (`1.561` Plain, `1.775` nominal).
   - **`H1-Wave3-Apex` (`WF-ERC + 3pp Deadband`)**: **`1.538` stressed Sharpe**, **`2.48%` MDD**, `50.0%/yr` churn (`1.574` Plain; **#1 under `30bp RT` extreme friction at `1.002` Sharpe / `5.43%` MDD**).
   - **`H1-Wave3-Apex-Med`**: **`1.583` Plain stressed Sharpe** (`2.77%` MDD).
4. **Cross-Exchange Explicit Roll-Neutral Futures Audit (`W137`)**:
   - Explicit 2-leg roll-neutral replay across 224 runs proved zero phantom roll-gap inflation: **15/16 `COMEX GC` (USD)** and **14/16 `SHFE AU` (CNY)** sleeves remained profitable at **3× costs**.
   - Roll-verified `GC Top-6 ERC`: `+44.59%`, Sharpe `4.162`, MDD `7.54%` (2× cost).
   - Roll-verified `AU Top-6 EW`: `+5.15%`, Sharpe `2.110`, MDD `3.75%` (63.9% peak margin fits 1× CNY 1M account).

---

## 2. Wave-3 Promoted Production Roster (11 New Builtins + 11 1:1 MT5 EAs)

Combined with Milestone-1's 10 promoted `1h` champions (`Magic 202631–202640`, see [WEEKEND_MINING_MILESTONE1_20261206.md](WEEKEND_MINING_MILESTONE1_20261206.md)), AuLab now ships **73 builtin strategies** and **51 MT5 EAs** (`Magic 202601–202651`):

| # | Strategy ID | Source | Effective TF | Exit Architecture | Key Verified Evidence | MT5 EA (`Magic`) |
| :---: | --- | :---: | :---: | --- | --- | --- |
| 1 | `builtin_first2h_ib_clv_st` | W133+W168 | `1h` | `SuperTrend(14, 4.5)` | `DUAL_PASS` · Duka str **1.438** / MDD `~9.15%`, OTC **2.124**, `7/7` yrs, survives `30bp RT` | `AuLab_First2hIbClvSt_XAU_1h.mq5` (`202641`) |
| 2 | `builtin_contango_tr_drift_chand` | W108 | `1h` | `Chandelier(5.0)` | `DUAL_PASS` · Duka `1.270/1.172` str, `2022 +6.72%`, `GC +40.6%` roll-neutral | `AuLab_ContangoTrDriftChand_XAU_1h.mq5` (`202642`) |
| 3 | `builtin_contango_tr_drift_st` | W113 | `1h` | `SuperTrend(10, 3.0)` | `DUAL_PASS` · Zero-Chand, `1.022/0.862` str, `max_r=0.455`, `GC +48.6%` roll-neutral | `AuLab_ContangoTrDriftSt_XAU_1h.mq5` (`202643`) |
| 4 | `builtin_calm_l1_median_st` | W159 | `1h` | `SuperTrend(14, 4.5)` | `DUAL_PASS` · Zero-Chand, `max_r=0.353`, `0.107` vs W133, `GC +49.9%`, lifts `P1/P2` | `AuLab_CalmL1MedianSt_XAU_1h.mq5` (`202644`) |
| 5 | `builtin_mtf_6h_calm_qstick_st` | W155/W140 | `+0h 6H` | `SuperTrend(10, 3.0)` | `DUAL_PASS` · Zero-Chand, `1.192/1.141` str, `7/7` yrs, `100%` `+0h` fills | `AuLab_Mtf6hCalmQstickSt_XAU_1h.mq5` (`202645`) |
| 6 | `builtin_mtf_6h_stoch_lock_st` | W162 | `+0h 6H` | `SuperTrend(10, 3.0)` | `DUAL_PASS` · Zero-Chand, `1.111/1.058` str, `GC +50.3%`, lifts `H1-P2-Clean` both tapes | `AuLab_Mtf6hStochLockSt_XAU_1h.mq5` (`202646`) |
| 7 | `builtin_mtf_8h_ehlers_rvi_sar` | W155/W131 | `+0h 8H` | `Slow SAR(0.01/0.10)` | `DUAL_PASS` · Zero-Chand, `1.076/0.974` str, `7/7` yrs, `2022 +18.3%`, `OTC 2.82`, `GC +53.6%` | `AuLab_Mtf8hEhlersRviSar_XAU_1h.mq5` (`202647`) |
| 8 | `builtin_mtf_8h_contango_qstick_st` | W155/W131 | `+0h 8H` | `SuperTrend(10, 2.5)` | Zero-Chand · **W144 LOO #1 (`+0.085` str)**, `1.257/1.231` str, `2.075` holdout, 4/4 exchanges | `AuLab_Mtf8hContangoQstickSt_XAU_1h.mq5` (`202648`) |
| 9 | `builtin_mtf_12h_dual_clv_wicksar` | W167/W172 | `+0h 12H` | `Wick-SAR(0.01/0.10)` | `DUAL_PASS` · Zero-Chand, `0.960/0.933` str, **MDD `9.99%`**, `7/7` yrs, `12/12` widths+, native GC margin fix | `AuLab_Mtf12hDualClvWicksar_XAU_1h.mq5` (`202649`) |
| 10 | `builtin_mtf_1d_wick_sar` | W155/W102 | `+0h 1d` | `Wick-SAR(0.01/0.10)` | Zero-Chand · **W144 LOO #2 (`+0.057`, `-1.30pp` MDD)**, MDD `~3.4%`, `max_r=0.371` | `AuLab_Mtf1dWickSar_XAU_1h.mq5` (`202650`) |
| 11 | `builtin_mtf_1d_dual_clv_wicksar` | W155/W122 | `+0h 1d` | `Wick-SAR(0.01/0.10)` | Zero-Chand · `0.808` str (`1.735` holdout), **4/4 exchanges (`GC +31.6%`, `AU +5.67%`)**, LOO `+0.048` | `AuLab_Mtf1dDualClvWicksar_XAU_1h.mq5` (`202651`) |

> **Shadow Watchlist (Not Promoted Yet, Retained in Research Record)**:
> - `W169 Compressed Asia × Keltner(24, 2.5)` (lifted 5/5 Frozen OTC books `+0.073–0.123`; only 3 OTC / 4 GC trades so far).
> - `W170 Vote 2-of-3 IB+Med+TR Keltner` (lifted 7/7 Frozen OTC books; lowered plain historical books).
> - `W161 SuperSmoother 20/48` (ultra-low corr `0.353–0.448`, lifted `P1`, weak GC).
> - `W164 4H Tukey SuperTrend` & `W165 Yang-Zhang Contango ST` (await forward evidence).

---

## 3. Why Everything Runs on `1h` Charts (Multi-Timeframe Design Note)

Users inspecting the 73 builtins or 51 MT5 EAs may notice all promoted strategies attach to `1h` charts. This is **by design**, driven by three quantitative findings:

1. **Data Depth & Friction Physics**: Full 6.5-year `XAUUSD` Dukascopy history (`~38,000` bars) is `1h`-native. Sub-hourly bars (`5m`/`15m`) suffer heavy degradation under realistic `2bp+3bp` stressed friction (`W105`), while `30m` only covers recent history (`W120`).
2. **True 5-Timeframe Comb (`1h + 6H + 8H + 12H + 1d`)**: Wave-3 explicitly researched `15m`, `30m`, `1h`, `2H`, `3H`, `4H`, `6H`, `8H`, `12H`, and `1d`. Combining `1h` tactical sleeves with `6H/8H` session-block sleeves and `12H/1d` macro Wick-SAR sleeves slashed portfolio stressed drawdown from `5.95%` to `2.46%–2.48%`, while raw UTC `3H/4H` (`W164`) and continuous rolling `48h–120h` hourly lookbacks (`W158`) lost decisively (`-0.50` to `-0.80` Sharpe).
3. **`+0h` Trading-Day Terminal Sealing (`W155`)**: `BucketSealer` aggregates `1h` bars internally into DST-aware Trading-Day `6H/8H/12H/1d` macro candles and seals them at the exact closing `1h` bar (`+0h` delay, `r = 0.99999`). Every strategy runs natively on standard `1h` feeds, `alpha_gate.py`, and MT5 `H1` charts with zero multi-feed synchronization risk.

---

## 4. Production Portfolio Blueprints & Real-Account Capital Minima (`W148` / `W171`)

### Recommended Flagship Books (Available as Presets in `PortfolioView.tsx`)
1. **Compact 6-Core 5-Timeframe Starter (`Wave-3 五周期六核精简`)**:
   - `1h`: `builtin_first2h_ib_clv_st`, `builtin_contango_tr_drift_st`
   - `6H`: `builtin_mtf_6h_calm_qstick_st`
   - `8H`: `builtin_mtf_8h_ehlers_rvi_sar`
   - `12H`: `builtin_mtf_12h_dual_clv_wicksar`
   - `1d`: `builtin_mtf_1d_dual_clv_wicksar`
   - Allocator: `WF-ERC + 3pp Deadband` (`lookback=252` Trading Days, `rebalance_turnover_bps=5.0`).
2. **Full Flagship `H1-Wave3-Apex` (18 Sleeves across 5 Timeframes)**:
   - Milestone-1 core (`10` sleeves) + Wave-3 champions (`W133+W168`, `W108`, `W113`, `W155 6H`, `W162 6H`, `W155 8H RVI`, `W155 8H Contango`, `W167 12H`, `W155 1d W102`, `W155 1d W122`, plus optional `W159 Calm L1 Median`).
   - Strictly causal `2021–2026` stressed Sharpe **`1.538`** (`2.48%` MDD, `50.0%/yr` churn) with `WF-ERC + 3pp Deadband`, and **`1.002` Sharpe** even at extreme `30bp RT` friction.

### Whole-Lot Real-Account Capital Minima (`W148`)
| Venue | Contract / Lot Step | Minimum Viable Capital | Optimal Institutional Capital | Notes |
| --- | --- | :---: | :---: | --- |
| **MT5 Spot `XAUUSD` (USD)** | `0.01` lot (`1 oz`) | **$25,000** (`6`-core) / **$50,000** (`18`-sleeve) | **$100,000+** (`98.9%` coverage, `24.8bp` TE) | Must use **Hedging** account; unique `Magic` per chart (`202631–202651`) |
| **COMEX Futures (USD)** | `MGC` (`10 oz`) / `GC` (`100 oz`) | **$50,000** (`MGC`) / **$250,000** (`GC`, `0` rejects) | **$500,000+** (`GC`) | Account strictly in USD; explicit roll-neutral verified (`W137`) |
| **SHFE `AU` Futures (CNY)** | `1` lot (`1,000g`) | **¥2,000,000** (Roll-Verified 6-core) | **¥5,000,000** (Zero-Chandelier multi-TF) | Account strictly in CNY; AU night session `21:00–02:30` belongs to next Trading Day |

---

## 5. Key Empirically Falsified Directions (Do Not Revisit)

- **Hard Exit Interference on Wide Trailing Stops (`W163`)**: Adding `TimeStop(48h)`, `Breakeven Ratchet`, or `MFE Profit-Lock` to `W133` crushed stressed Sharpe by `-0.22` to `-0.94`; only capped entry-time conviction scaling (`<= 1.0x`, `W168`) improved Sharpe and halved MDD.
- **Multi-Indicator Signal Consensus Voting (`W170`)**: Signal-level 2-of-3 / 3-of-3 consensus voting lost **25 of 25** plain historical `WF-ERC` comparisons vs combining simple atomic sleeves linearly through `WF-ERC`.
- **Volatility Backwardation Breakout (`W157`)**: Entering when `ATR(5)/ATR(20) >= 1.25` passed `0/8`; gold's edge is launching *out of* volatility Contango (`< 0.85`), not chasing post-shock expansion.
- **Raw UTC `3H/4H` & Continuous Multi-Day `1h` Lookbacks (`W158` / `W164`)**: Raw UTC boundaries broke NY session auction alignment (`0%` fill overlap vs W151), and continuous `48h–120h` hourly lookbacks trailed discrete Trading-Day `6H/8H/1d` candles by `0.50–0.80` Sharpe.
- **Static Prior-Day Floor/Camarilla Pivots (`W134`)**, **Hourly Mean-Reversion (`W112`)**, **Daily `SuperTrend(2.5)` (`W149`)**, **Non-Linear Regressions replacing `TR Drift` (`W135`)**, **Path-Geometry/Fractal/Aroon (`W142`)**, **Alligator & Pring KST (`W160`)**, **Parkinson & Permutation Entropy (`W165`)**, **Realized Semivariance (`W169`)**, and **Calm/MTF SuperSmoother (`W166`)**: all cleanly falsified on out-of-sample OTC and/or cross-exchange futures.

---

## 6. Operational MT5 Deployment Checklist

1. Open an MT5 **Hedging** account (`XAUUSD`, `H1` charts).
2. Download the desired EAs from AuLab **EA Center → Wave-3 跨周期核心** (`Magic 202641–202651`) and/or **周末挖矿精选** (`Magic 202631–202640`). All `.mq5` files are UTF-8 BOM encoded for MetaEditor.
3. Attach each EA to its own `XAUUSD H1` chart, verify `InpBrokerUtcOffsetHours` matches broker server winter UTC offset (default `2` for EET/EEST brokers), and keep each strategy's default unique `InpMagicNumber`.
4. Use AuLab **Portfolio Lab** (`WF-ERC + 3pp Deadband`) on the first trading day of each month to read target sleeve weights; only adjust per-EA `InpRiskPct` scale when a sleeve's weight drifts by more than `3pp` from the prior month.
