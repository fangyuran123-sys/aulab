"""AuLab Strategy Incubation Gate — two-track (Champion Upgrade / Low-Corr Complement) screener.

Usage (from `backend/`):
  # Screen one or more builtin strategy IDs or standalone .py files:
  uv run python scripts/alpha_gate.py check builtin_vortex_vol_expansion builtin_london_ny_momentum
  uv run python scripts/alpha_gate.py check /path/to/candidate_strategy.py

  # Re-run full deduplicated Arena leaderboard (1 strategy = 1 optimal row) and save to DB:
  uv run python scripts/alpha_gate.py refresh-arena
"""

from __future__ import annotations

import argparse
import inspect
import json
import sqlite3
import sys
import time
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from aulab.config import Settings, get_settings  # noqa: E402
from aulab.data.session import add_trading_day_column  # noqa: E402
from aulab.db import state as st  # noqa: E402
from aulab.domain import DataSourceMapping, TradingCostModel  # noqa: E402
from aulab.engine.arena import build_arena_candidates, run_arena_job  # noqa: E402
from aulab.engine.runner import load_strategy_class, run_backtest_from_df  # noqa: E402
from aulab.sdk.strategy import BaseGoldStrategy  # noqa: E402
from aulab.strategies.builtin import BUILTIN_STRATEGIES  # noqa: E402

DEFAULT_BENCHMARK_IDS: tuple[str, ...] = (
    "builtin_rsrs_keltner_dual",
    "builtin_smc_sweep",
    "builtin_kalman_hurst_regime",
)

ARENA_COST = TradingCostModel(
    initial_capital=100000.0,
    margin_mode="rate",
    margin_rate=0.05,
    fixed_margin=0.0,
    contract_size=10.0,
    commission_mode="ratio",
    commission_value=0.0001,
    slippage_mode="bps",
    slippage_value=1.0,
)

START_6Y = datetime(2020, 1, 1, tzinfo=UTC)

TRACK_LABELS: dict[str, str] = {
    "DUAL_PASS": "🚀 双通道全过 (王者替代 + 低相关互补)",
    "CHAMPION_UPGRADE": "🏆 王者替代通道 (超越最相关现役基准)",
    "LOW_CORR_COMPLEMENT": "🧩 低相关互补通道 (等风险增厚/低相关分散)",
    "REJECTED": "❌ 未通过",
}


@dataclass
class GateThresholds:
    # Track A (Champion Upgrade) standalone strength
    min_sharpe: float = 0.60
    min_ret_mdd: float = 2.50
    min_pf: float = 1.20
    # Track B (Low-Corr Complement) standalone floor (allows defensive diversifiers)
    complement_min_sharpe: float = 0.45
    complement_min_ret_mdd: float = 1.80
    complement_min_pf: float = 1.15
    # Shared structural gates
    min_trades: int = 80
    min_pos_years: int = 5
    min_oos_pf: float = 1.00
    max_corr: float = 0.60


@dataclass
class BenchmarkInfo:
    strategy_id: str
    strategy_name: str
    sharpe_6y: float
    ret_mdd_6y: float
    daily_returns: pd.Series


@dataclass
class CandidateReport:
    target: str
    strategy_id: str
    strategy_name: str
    passed: bool
    admission_track: str
    admission_label: str
    gate_sandbox: bool
    gate_multi_year: bool
    gate_oos: bool
    passed_champion_track: bool
    passed_complement_track: bool
    sharpe_6y: float
    ret_6y_pct: float
    mdd_6y_pct: float
    ret_mdd_6y: float
    pf_6y: float
    trades_6y: int
    pos_years: int
    total_years: int
    pre26_ret_pct: float
    oos_ret_pct: float
    oos_pf: float
    oos_trades: int
    most_corr_benchmark_id: str
    most_corr_benchmark_name: str
    max_corr_vs_top3: float
    corr_detail: dict[str, float]
    base_rp_sharpe: float
    new_rp_sharpe: float
    delta_rp_sharpe: float
    replace_rp_sharpe: float
    delta_replace_sharpe: float
    track_notes: list[str]
    fail_reasons: list[str]


def _load_candidate(target: str) -> tuple[type[BaseGoldStrategy], str]:
    """Load a strategy class either from BUILTIN_STRATEGIES id or a .py path via AST sandbox."""
    p = Path(target)
    if p.exists() and p.is_file():
        code = p.read_text(encoding="utf-8")
        cls = load_strategy_class(code)
        return cls, code
    if target in BUILTIN_STRATEGIES:
        cls = BUILTIN_STRATEGIES[target]
        mod = inspect.getmodule(cls)
        code = inspect.getsource(mod) if mod is not None else inspect.getsource(cls)
        loaded = load_strategy_class(code)
        return loaded, code
    raise ValueError(f"Unknown strategy id or file path: {target}")


def _read_duka_dsn(settings: Settings) -> str:
    state_url = make_url(settings.effective_state_dsn)
    source_id = "xau-dukascopy-bid-1h"
    if state_url.get_backend_name() == "sqlite":
        database = Path(state_url.database or "").resolve().as_uri()
        with closing(sqlite3.connect(f"{database}?mode=ro", uri=True)) as conn:
            row = conn.execute("SELECT dsn FROM datasources WHERE id = ?", (source_id,)).fetchone()
            dsn = row[0] if row else None
    else:
        engine = create_engine(
            state_url, execution_options={"schema_translate_map": {"aulab": settings.state_schema}}
        )
        try:
            with engine.connect() as conn:
                conn.execute(text("SET TRANSACTION READ ONLY"))
                dsn = conn.scalar(
                    select(st.DataSourceConfigRow.dsn).where(st.DataSourceConfigRow.id == source_id)
                )
        finally:
            engine.dispose()
    if not dsn:
        raise ValueError(f"Datasource {source_id} has no configured DSN")
    return dsn


def _load_market_frames() -> tuple[pd.DataFrame, pd.DataFrame, datetime]:
    """Read-only load of 6.5y Dukascopy 1h bars and recent OTC XAUUSD 1h OOS bars."""
    settings = get_settings()
    duka_dsn = _read_duka_dsn(settings)

    eng_d = create_engine(duka_dsn, future=True)
    try:
        with eng_d.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            df_6y = pd.read_sql(
                text(
                    "SELECT ts AS timestamp, open, high, low, close, bid_volume AS volume "
                    "FROM public.dukascopy_xauusd_1h "
                    "WHERE symbol = 'XAUUSD' AND ts >= '2019-12-01' AND ts <= '2026-06-30 23:59:59+00' "
                    "ORDER BY ts ASC"
                ),
                conn,
            )
    finally:
        eng_d.dispose()
    df_6y["timestamp"] = pd.to_datetime(df_6y["timestamp"], utc=True)

    eng_live = create_engine(settings.market_pg_dsn, future=True)
    try:
        with eng_live.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            df_oos = pd.read_sql(
                text(
                    "SELECT data_timestamp AS timestamp, open_price AS open, high_price AS high, "
                    "low_price AS low, close_price AS close, volume "
                    "FROM public.market_bars_1h "
                    "WHERE vt_symbol = 'XAUUSD.OTC' ORDER BY data_timestamp ASC"
                ),
                conn,
            )
    finally:
        eng_live.dispose()
    df_oos["timestamp"] = pd.to_datetime(df_oos["timestamp"], utc=True)
    if df_oos.empty:
        raise ValueError("No OOS rows found in public.market_bars_1h for XAUUSD.OTC")
    oos_warmup_idx = min(100, max(0, len(df_oos) - 1))
    oos_start = df_oos["timestamp"].iloc[oos_warmup_idx].to_pydatetime()
    return df_6y, df_oos, oos_start


def _effective_profit_factor(metrics: Any) -> float:
    """Return numeric PF; treat 100%-win-rate (zero-loss) positive runs as 999.0 instead of 0."""
    if metrics.profit_factor is not None:
        return float(metrics.profit_factor)
    if int(metrics.total_trades) > 0 and float(metrics.total_return_pct) > 0.0:
        return 999.0
    return 0.0


def _daily_returns_from_result(res: Any) -> pd.Series:
    eq_df = pd.DataFrame([{"timestamp": p.timestamp, "eq": p.equity} for p in res.equity_curve])
    if eq_df.empty:
        return pd.Series(dtype=float)
    eq_df["timestamp"] = pd.to_datetime(eq_df["timestamp"], utc=True)
    eq_df = add_trading_day_column(eq_df, "XAU")
    d_eq = eq_df.groupby("trading_day", sort=True)["eq"].last().dropna()
    return d_eq.pct_change().dropna()


def _risk_parity_sharpe(ret_map: dict[str, pd.Series]) -> float:
    """Equal-risk (volatility-normalized) portfolio Sharpe so low-vol strategies get fair weight."""
    if not ret_map:
        return 0.0
    df = pd.DataFrame(ret_map).fillna(0.0)
    norm_cols: list[pd.Series] = []
    for col in df.columns:
        s = df[col]
        sd = float(s.std())
        if sd > 1e-12:
            norm_cols.append(s / sd)
    if not norm_cols:
        return 0.0
    port = pd.concat(norm_cols, axis=1).mean(axis=1)
    p_std = float(port.std())
    if p_std <= 1e-12:
        return 0.0
    return float(port.mean() / p_std * np.sqrt(252.0))


def _build_benchmarks(df_6y: pd.DataFrame) -> dict[str, BenchmarkInfo]:
    bench: dict[str, BenchmarkInfo] = {}
    for sid in DEFAULT_BENCHMARK_IDS:
        cls = BUILTIN_STRATEGIES.get(sid)
        if cls is None:
            continue
        res, _, _ = run_backtest_from_df(
            bars_df=df_6y,
            strategy_cls=cls,
            instrument="XAU",
            timeframe="1h",
            cost=ARENA_COST,
            user_params={},
            close_on_end=True,
            trade_start_time=START_6Y,
        )
        m = res.metrics
        rm = (
            float(m.total_return_pct) / float(m.max_drawdown_pct)
            if float(m.max_drawdown_pct) > 1e-9
            else 0.0
        )
        bench[sid] = BenchmarkInfo(
            strategy_id=sid,
            strategy_name=cls.strategy_name,
            sharpe_6y=float(m.sharpe_ratio or 0.0),
            ret_mdd_6y=rm,
            daily_returns=_daily_returns_from_result(res),
        )
    return bench


def evaluate_candidate(
    target: str,
    df_6y: pd.DataFrame,
    df_oos: pd.DataFrame,
    oos_start: datetime,
    benchmarks: dict[str, BenchmarkInfo],
    th: GateThresholds,
) -> CandidateReport:
    fail_reasons: list[str] = []
    track_notes: list[str] = []

    try:
        cls, _ = _load_candidate(target)
        gate_sandbox = True
    except Exception as exc:
        return CandidateReport(
            target=target,
            strategy_id="invalid",
            strategy_name=target,
            passed=False,
            admission_track="REJECTED",
            admission_label=TRACK_LABELS["REJECTED"],
            gate_sandbox=False,
            gate_multi_year=False,
            gate_oos=False,
            passed_champion_track=False,
            passed_complement_track=False,
            sharpe_6y=0.0,
            ret_6y_pct=0.0,
            mdd_6y_pct=0.0,
            ret_mdd_6y=0.0,
            pf_6y=0.0,
            trades_6y=0,
            pos_years=0,
            total_years=7,
            pre26_ret_pct=0.0,
            oos_ret_pct=0.0,
            oos_pf=0.0,
            oos_trades=0,
            most_corr_benchmark_id="",
            most_corr_benchmark_name="",
            max_corr_vs_top3=1.0,
            corr_detail={},
            base_rp_sharpe=0.0,
            new_rp_sharpe=0.0,
            delta_rp_sharpe=0.0,
            replace_rp_sharpe=0.0,
            delta_replace_sharpe=0.0,
            track_notes=[],
            fail_reasons=[f"AST_SANDBOX 失败: {exc}"],
        )

    res6, _, _ = run_backtest_from_df(
        bars_df=df_6y,
        strategy_cls=cls,
        instrument="XAU",
        timeframe="1h",
        cost=ARENA_COST,
        user_params={},
        close_on_end=True,
        trade_start_time=START_6Y,
    )
    res_oos, _, _ = run_backtest_from_df(
        bars_df=df_oos,
        strategy_cls=cls,
        instrument="XAU",
        timeframe="1h",
        cost=ARENA_COST,
        user_params={},
        close_on_end=True,
        trade_start_time=oos_start,
    )

    m6 = res6.metrics
    mo = res_oos.metrics
    sh6 = float(m6.sharpe_ratio or 0.0)
    ret6 = float(m6.total_return_pct)
    mdd6 = float(m6.max_drawdown_pct)
    rm6 = ret6 / mdd6 if mdd6 > 1e-9 else 0.0
    pf6 = _effective_profit_factor(m6)
    tr6 = int(m6.total_trades)

    # Shared structural Gate: Trade count
    gate_trades = tr6 >= th.min_trades
    if not gate_trades:
        fail_reasons.append(f"交易笔数 {tr6} < {th.min_trades}")

    # Shared structural Gate: Multi-year stability (anti single-year luck)
    yr_pnl: dict[int, float] = {}
    for tr in res6.trades:
        if tr.exit_time is not None:
            y = tr.exit_time.year
            yr_pnl[y] = yr_pnl.get(y, 0.0) + float(tr.net_pnl)
    years = list(range(2020, 2027))
    pos_years = sum(1 for y in years if yr_pnl.get(y, 0.0) > 0.0)
    pre26_ret_pct = (
        sum(yr_pnl.get(y, 0.0) for y in range(2020, 2026)) / ARENA_COST.initial_capital * 100.0
    )
    gate_multi_year = pre26_ret_pct > 0.0 and pos_years >= th.min_pos_years
    if not gate_multi_year:
        if pre26_ret_pct <= 0.0:
            fail_reasons.append(f"2020-2025前6年净收益 {pre26_ret_pct:+.2f}% <= 0%")
        if pos_years < th.min_pos_years:
            fail_reasons.append(f"正收益年份 {pos_years}/7 < {th.min_pos_years}/7")

    # Shared structural Gate: Recent live OOS verification
    oos_ret = float(mo.total_return_pct)
    oos_pf = _effective_profit_factor(mo)
    oos_tr = int(mo.total_trades)
    gate_oos = oos_tr > 0 and oos_pf >= th.min_oos_pf and oos_ret >= 0.0
    if not gate_oos:
        fail_reasons.append(f"近期OOS未达标 (Ret={oos_ret:+.2f}%, PF={oos_pf:.2f}, Tr={oos_tr})")

    # Correlation & Equal-Risk (Risk Parity) Portfolio evaluation vs Top 3
    cand_ret = _daily_returns_from_result(res6)
    corr_detail: dict[str, float] = {}
    for b_id, b_info in benchmarks.items():
        if b_id == cls.strategy_id:
            continue
        joined = pd.concat([cand_ret, b_info.daily_returns], axis=1).dropna()
        c_val = float(joined.iloc[:, 0].corr(joined.iloc[:, 1])) if len(joined) > 20 else 0.0
        corr_detail[b_id] = round(c_val, 3)

    if corr_detail:
        most_corr_id = max(corr_detail, key=lambda k: corr_detail[k])
        max_corr = corr_detail[most_corr_id]
        incumbent = benchmarks[most_corr_id]
        most_corr_name = incumbent.strategy_name
    else:
        most_corr_id = ""
        most_corr_name = ""
        max_corr = 0.0
        incumbent = None

    base_map = {k: v.daily_returns for k, v in benchmarks.items()}
    base_rp_sh = _risk_parity_sharpe(base_map)

    # 4-strategy augmented equal-risk portfolio
    aug_map = {k: v.daily_returns for k, v in benchmarks.items() if k != cls.strategy_id}
    aug_map[cls.strategy_id] = cand_ret
    new_rp_sh = _risk_parity_sharpe(aug_map)
    delta_rp_sh = new_rp_sh - base_rp_sh

    # 3-strategy replacement equal-risk portfolio (replacing most-correlated incumbent)
    if most_corr_id:
        rep_map = {
            k: v.daily_returns
            for k, v in benchmarks.items()
            if k not in (most_corr_id, cls.strategy_id)
        }
        rep_map[cls.strategy_id] = cand_ret
        replace_rp_sh = _risk_parity_sharpe(rep_map)
    else:
        replace_rp_sh = new_rp_sh
    delta_replace_sh = replace_rp_sh - base_rp_sh

    # --- Track A: 🏆 王者替代通道 (Champion Upgrade) ---
    champ_strength = (
        sh6 >= th.min_sharpe and rm6 >= th.min_ret_mdd and pf6 >= th.min_pf and gate_trades
    )
    beats_incumbent = False
    if incumbent is not None:
        beats_sh = sh6 > incumbent.sharpe_6y
        beats_rm = rm6 > incumbent.ret_mdd_6y
        beats_rep = delta_replace_sh > 0.0
        beats_incumbent = beats_sh or beats_rm or beats_rep
        if champ_strength and beats_incumbent:
            wins = []
            if beats_sh:
                wins.append(f"Sharpe {sh6:.3f} > {incumbent.sharpe_6y:.3f}")
            if beats_rm:
                wins.append(f"Ret/MDD {rm6:.2f}x > {incumbent.ret_mdd_6y:.2f}x")
            if beats_rep:
                wins.append(f"替换组合ΔSharpe {delta_replace_sh:+.3f}")
            track_notes.append(f"王者替代: 击败最相关基准「{most_corr_name}」({', '.join(wins)})")
    else:
        beats_incumbent = champ_strength
    passed_champion = champ_strength and beats_incumbent

    # --- Track B: 🧩 低相关互补通道 (Low-Corr Complement) ---
    comp_strength = (
        sh6 >= th.complement_min_sharpe
        and rm6 >= th.complement_min_ret_mdd
        and pf6 >= th.complement_min_pf
        and gate_trades
    )
    low_corr_ok = max_corr < th.max_corr
    rp_boost_ok = delta_rp_sh > 0.0
    passed_complement = comp_strength and (low_corr_ok or rp_boost_ok)
    if passed_complement:
        reasons = []
        if low_corr_ok:
            reasons.append(f"max_corr={max_corr:.2f} < {th.max_corr:.2f}")
        if rp_boost_ok:
            reasons.append(f"等风险组合ΔSharpe={delta_rp_sh:+.3f}")
        track_notes.append(f"低相关互补: {', '.join(reasons)}")

    shared_ok = gate_sandbox and gate_trades and gate_multi_year and gate_oos
    if shared_ok and passed_champion and passed_complement:
        admission_track = "DUAL_PASS"
        passed = True
    elif shared_ok and passed_champion:
        admission_track = "CHAMPION_UPGRADE"
        passed = True
    elif shared_ok and passed_complement:
        admission_track = "LOW_CORR_COMPLEMENT"
        passed = True
    else:
        admission_track = "REJECTED"
        passed = False
        if not passed_champion and not passed_complement:
            fail_reasons.append(
                f"王者通道未达标(需Sh>={th.min_sharpe:.2f}&RM>={th.min_ret_mdd:.2f}&PF>={th.min_pf:.2f}且击败「{most_corr_name}」)"
            )
            fail_reasons.append(
                f"互补通道未达标(需Sh>={th.complement_min_sharpe:.2f}&RM>={th.complement_min_ret_mdd:.2f}&PF>={th.complement_min_pf:.2f}"
                f"且max_corr<{th.max_corr:.2f}或等风险ΔSh>0，实测Sh={sh6:.3f}/corr={max_corr:.2f}/ΔSh={delta_rp_sh:+.3f})"
            )

    return CandidateReport(
        target=target,
        strategy_id=cls.strategy_id,
        strategy_name=cls.strategy_name,
        passed=passed,
        admission_track=admission_track,
        admission_label=TRACK_LABELS[admission_track],
        gate_sandbox=gate_sandbox,
        gate_multi_year=gate_multi_year,
        gate_oos=gate_oos,
        passed_champion_track=passed_champion,
        passed_complement_track=passed_complement,
        sharpe_6y=round(sh6, 3),
        ret_6y_pct=round(ret6, 2),
        mdd_6y_pct=round(mdd6, 2),
        ret_mdd_6y=round(rm6, 2),
        pf_6y=round(pf6, 2),
        trades_6y=tr6,
        pos_years=pos_years,
        total_years=len(years),
        pre26_ret_pct=round(pre26_ret_pct, 2),
        oos_ret_pct=round(oos_ret, 2),
        oos_pf=round(oos_pf, 2),
        oos_trades=oos_tr,
        most_corr_benchmark_id=most_corr_id,
        most_corr_benchmark_name=most_corr_name,
        max_corr_vs_top3=round(max_corr, 3),
        corr_detail=corr_detail,
        base_rp_sharpe=round(base_rp_sh, 3),
        new_rp_sharpe=round(new_rp_sh, 3),
        delta_rp_sharpe=round(delta_rp_sh, 3),
        replace_rp_sharpe=round(replace_rp_sh, 3),
        delta_replace_sharpe=round(delta_replace_sh, 3),
        track_notes=track_notes,
        fail_reasons=fail_reasons,
    )


def cmd_check(args: argparse.Namespace) -> int:
    targets: list[str] = (
        sorted(BUILTIN_STRATEGIES.keys()) if args.all_builtin else list(args.targets)
    )
    if not targets:
        print("请指定至少一个策略 ID / 文件路径，或传入 --all-builtin", file=sys.stderr)
        return 2

    th = GateThresholds(
        min_sharpe=args.min_sharpe,
        min_ret_mdd=args.min_ret_mdd,
        min_pf=args.min_pf,
        complement_min_sharpe=args.complement_min_sharpe,
        complement_min_ret_mdd=args.complement_min_ret_mdd,
        complement_min_pf=args.complement_min_pf,
        min_trades=args.min_trades,
        min_pos_years=args.min_pos_years,
        min_oos_pf=args.min_oos_pf,
        max_corr=args.max_corr,
    )

    t0 = time.time()
    df_6y, df_oos, oos_start = _load_market_frames()
    benchmarks = _build_benchmarks(df_6y)

    reports: list[CandidateReport] = []
    for target in targets:
        rep = evaluate_candidate(target, df_6y, df_oos, oos_start, benchmarks, th)
        reports.append(rep)

    if args.json:
        print(json.dumps([asdict(r) for r in reports], ensure_ascii=False, indent=2))
    else:
        print(
            f"\n=== AuLab 策略入库双通道验钞报告 (共 {len(reports)} 个候选，耗时 {time.time() - t0:.1f}s) ==="
        )
        print(
            f"公共底线: 沙箱合规 | 交易>={th.min_trades}笔 | 正收益年>={th.min_pos_years}/7 & 前6年>0 | OOS PF>={th.min_oos_pf:.2f}\n"
            f"通道A [王者替代]: Sh>={th.min_sharpe:.2f} & RM>={th.min_ret_mdd:.2f} & PF>={th.min_pf:.2f} 且击败最相关Top3基准\n"
            f"通道B [低相关互补]: Sh>={th.complement_min_sharpe:.2f} & RM>={th.complement_min_ret_mdd:.2f} & PF>={th.complement_min_pf:.2f} "
            f"且 (max_corr<{th.max_corr:.2f} 或 等风险组合ΔSharpe>0)\n"
        )
        for r in reports:
            badge = "PASS ✅" if r.passed else "FAIL ❌"
            print(f"[{badge}] {r.admission_label} — {r.strategy_name} ({r.strategy_id})")
            print(
                f"   6.5Y: Sh={r.sharpe_6y:.3f} Ret={r.ret_6y_pct:+.2f}% MDD={r.mdd_6y_pct:.2f}% "
                f"RM={r.ret_mdd_6y:.2f}x PF={r.pf_6y:.2f} Tr={r.trades_6y} | "
                f"正年={r.pos_years}/{r.total_years} 前6年={r.pre26_ret_pct:+.2f}%"
            )
            print(
                f"   OOS : Ret={r.oos_ret_pct:+.2f}% PF={r.oos_pf:.2f} Tr={r.oos_trades} | "
                f"最相关基准={r.most_corr_benchmark_name} ({r.max_corr_vs_top3:.2f}) | "
                f"等风险组合Sh {r.base_rp_sharpe:.3f}->加仓{r.new_rp_sharpe:.3f}({r.delta_rp_sharpe:+.3f}) / 替换{r.replace_rp_sharpe:.3f}({r.delta_replace_sharpe:+.3f})"
            )
            if r.track_notes:
                print(f"   入库依据: {' ; '.join(r.track_notes)}")
            if r.fail_reasons:
                print(f"   未通过项: {' ; '.join(r.fail_reasons)}")

    return 0 if all(r.passed for r in reports) else 1


def cmd_refresh_arena(_args: argparse.Namespace) -> int:
    t0 = time.time()
    settings = get_settings()
    store = st.init_state_store(settings)
    with store.session() as db:
        ds = db.execute(
            text("SELECT * FROM aulab.datasources WHERE id = 'xau-dukascopy-bid-1h'")
        ).mappings().one()
        mapping = DataSourceMapping(
            id=ds["id"],
            name=ds["name"],
            instrument=ds["instrument"],
            dsn=ds["dsn"],
            schema_name=ds["schema_name"],
            table_name=ds["table_name"],
            symbol_pattern=ds["symbol_pattern"],
            source_timeframe=ds["source_timeframe"],
            source_timezone=ds["source_timezone"],
            ts_col=ds["ts_col"],
            symbol_col=ds["symbol_col"],
            open_col=ds["open_col"],
            high_col=ds["high_col"],
            low_col=ds["low_col"],
            close_col=ds["close_col"],
            volume_col=ds["volume_col"],
            oi_col=ds["oi_col"],
        )

    candidates = build_arena_candidates()
    config = {
        "instrument": "XAU",
        "datasource_id": "xau-dukascopy-bid-1h",
        "contract_mode": "single",
        "contract": "XAUUSD",
        "roll_adjust": "backward_additive",
        "timeframe_mode": "auto",
        "start_time": "2020-01-01T00:00:00Z",
        "end_time": "2026-06-30T23:59:59Z",
        "multi_start_count": 0,
        "warmup_bars": 250,
        "close_on_end": True,
        "cost_override": ARENA_COST.model_dump(mode="json"),
    }
    job = {
        "datasource": mapping.model_dump(mode="json"),
        "default_pg_dsn": settings.market_pg_dsn,
        "cost": ARENA_COST.model_dump(mode="json"),
        "instrument": "XAU",
        "contract_mode": "single",
        "contract": "XAUUSD",
        "roll_adjust": "backward_additive",
        "timeframe_mode": "auto",
        "start_time": "2020-01-01T00:00:00Z",
        "end_time": "2026-06-30T23:59:59Z",
        "warmup_bars": 250,
        "multi_start_count": 0,
        "close_on_end": True,
        "candidates": candidates,
    }

    results = run_arena_job(job)
    now = datetime.now(UTC)
    with store.session() as db:
        row = st.ArenaRunRow(
            status="succeeded",
            instrument="XAU",
            datasource_id="xau-dukascopy-bid-1h",
            config_json=json.dumps(config, ensure_ascii=False),
            progress_done=len(candidates),
            progress_total=len(candidates),
            results_json=json.dumps(results, ensure_ascii=False),
            created_at=now,
            finished_at=now,
        )
        db.add(row)
        db.commit()
        print(
            f"Saved ArenaRunRow id={row.id} ({len(results)} unique strategies from {len(candidates)} candidates) in {time.time() - t0:.1f}s"
        )
    for idx, item in enumerate(results, 1):
        m = item["metrics"]
        ret = m["total_return_pct"]
        mdd = m["max_drawdown_pct"]
        rm = ret / mdd if mdd > 0 else 0.0
        print(
            f"{idx:2d}. {item['strategy_name']:30s} | tf={item['timeframe']:3s} | "
            f"Sh={m.get('sharpe_ratio', 0):6.3f} | Ret={ret:+7.2f}% | MDD={mdd:5.2f}% | "
            f"RM={rm:5.2f}x | PF={m.get('profit_factor', 0):4.2f}"
        )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="AuLab Strategy Incubation Gate & Arena Refresher")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_check = sub.add_parser("check", help="Run two-track admission check on strategy IDs or .py files")
    p_check.add_argument("targets", nargs="*", help="Builtin strategy_id(s) or path(s) to .py files")
    p_check.add_argument("--all-builtin", action="store_true", help="Audit all builtin strategies")
    p_check.add_argument("--min-sharpe", type=float, default=0.60, help="Track A Champion min Sharpe")
    p_check.add_argument("--min-ret-mdd", type=float, default=2.50, help="Track A Champion min Ret/MDD")
    p_check.add_argument("--min-pf", type=float, default=1.20, help="Track A Champion min PF")
    p_check.add_argument(
        "--complement-min-sharpe", type=float, default=0.45, help="Track B Complement min Sharpe"
    )
    p_check.add_argument(
        "--complement-min-ret-mdd", type=float, default=1.80, help="Track B Complement min Ret/MDD"
    )
    p_check.add_argument(
        "--complement-min-pf", type=float, default=1.15, help="Track B Complement min PF"
    )
    p_check.add_argument("--min-trades", type=int, default=80)
    p_check.add_argument("--min-pos-years", type=int, default=5)
    p_check.add_argument("--min-oos-pf", type=float, default=1.00)
    p_check.add_argument("--max-corr", type=float, default=0.60)
    p_check.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_check.set_defaults(func=cmd_check)

    p_ref = sub.add_parser("refresh-arena", help="Re-run deduplicated full Arena and save to DB")
    p_ref.set_defaults(func=cmd_refresh_arena)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
