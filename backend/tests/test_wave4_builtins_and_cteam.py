"""Regression tests for Wave-4 promoted builtin factors, EA v2.12 guards, C-Team & Deep Specs."""

from __future__ import annotations

import inspect
import math
import re
from codecs import BOM_UTF8
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from aulab.api.routes import _EA_METADATA
from aulab.data.session import add_trading_day_column
from aulab.domain import TradingCostModel
from aulab.engine.runner import run_backtest_from_df, validate_strategy_source
from aulab.engine.trade_journal import _build_magic_lookup, _infer_magic
from aulab.strategies.builtin import BUILTIN_STRATEGIES

WAVE4_IDS: tuple[str, ...] = (
    "builtin_w4_s12_voss_cross",
    "builtin_w4_s12_itrend_trigger_hook",
    "builtin_w4_s4_ehlers_fisher",
    "builtin_w4_s6_raff_risk_projection_8h_wick_risk",
    "builtin_w4_s6_raff_entry_atr_12h_atr_risk",
    "builtin_w4_s6_norm_gap_rejection_12h_thrust_break",
    "builtin_w4_s4_dema_turn",
    "builtin_w4_s9_session_range_position",
    "builtin_w4_s10_range_pct_8h_wick_sar",
    "builtin_w4_s2_l_skew_body",
)


def _synthetic_zero_volume_xau_1h(n_bars: int = 900) -> pd.DataFrame:
    start = datetime(2025, 1, 2, 0, 0, tzinfo=UTC)
    rows = []
    px = 2600.0
    for i in range(n_bars):
        ts = start + timedelta(hours=i)
        drift = 0.25 * math.sin(i / 40.0) + 0.08 * math.cos(i / 9.0) + 0.05
        o = px
        c = max(100.0, px + drift * 6.0)
        h = max(o, c) + 2.5 + abs(math.sin(i / 7.0)) * 2.0
        lo = min(o, c) - 2.5 - abs(math.cos(i / 11.0)) * 2.0
        rows.append(
            {
                "timestamp": ts,
                "open": o,
                "high": h,
                "low": lo,
                "close": c,
                "volume": 0.0,
                "open_interest": 0.0,
            }
        )
        px = c
    df = pd.DataFrame(rows)
    return add_trading_day_column(df, "XAU")


def test_wave4_builtins_discovered_sandbox_clean_and_zero_vol_safe() -> None:
    assert len(BUILTIN_STRATEGIES) >= 83
    df = _synthetic_zero_volume_xau_1h(900)
    cost = TradingCostModel(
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
    for sid in WAVE4_IDS:
        assert sid in BUILTIN_STRATEGIES, f"Missing promoted Wave-4 builtin: {sid}"
        cls = BUILTIN_STRATEGIES[sid]
        src = inspect.getsource(inspect.getmodule(cls))
        validate_strategy_source(src)
        result, *_ = run_backtest_from_df(
            bars_df=df,
            strategy_cls=cls,
            instrument="XAU",
            timeframe="1h",
            cost=cost,
            user_params={},
            close_on_end=True,
        )
        assert result.metrics.final_equity > 0


def test_trade_journal_infer_magic_handles_underscored_ea_comments_and_cteam() -> None:
    assert _infer_magic("", "AuLab_Hedge_L1_IB_202661") == 202661
    assert _infer_magic("0", "AuLab_BTeamS4_L1_SMC_202671") == 202671
    assert _infer_magic("", "AuLab_C_202682") == 202682
    # Explicit non-zero integer magic column MUST always override comments
    assert _infer_magic("884422", "AuLab_BTeamS4_L1_SMC_202671") == 884422

    lookup = _build_magic_lookup(_EA_METADATA)
    assert lookup[202681][0] == "builtin_contango_tr_drift_st"
    assert lookup[202682][0] == "builtin_mtf_1d_wick_sar"
    assert lookup[202683][0] == "builtin_mtf_6h_calm_qstick_st"


def test_ea_v212_guards_and_cteam_registered() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    ea_dir = repo_root / "ea" / "mt5"

    assert "AuLab_HedgingCTeam_Dynamic_XAU_1h.mq5" in _EA_METADATA
    assert _EA_METADATA["AuLab_HedgingCTeam_Dynamic_XAU_1h.mq5"]["hedging_magic"] == 202680

    for fname in (
        "AuLab_HedgingPro3in1_Dynamic_XAU_1h.mq5",
        "AuLab_HedgingBTeamS4_Dynamic_XAU_1h.mq5",
        "AuLab_NettingPro3in1_Dynamic_XAU_1h.mq5",
        "AuLab_HedgingCTeam_Dynamic_XAU_1h.mq5",
    ):
        raw = (ea_dir / fname).read_bytes()
        assert raw.startswith(BOM_UTF8), f"{fname} missing UTF-8 BOM"
        text = raw.decode("utf-8-sig")
        assert not re.search(r"\b\d+L\b", text), f"{fname} contains unsupported L integer suffix"
        assert "OrderCheck(" in text
        assert "ResultRetcode()" in text
        assert "GlobalVariablesFlush()" in text

    for fname in (
        "AuLab_HedgingPro3in1_Dynamic_XAU_1h.mq5",
        "AuLab_HedgingBTeamS4_Dynamic_XAU_1h.mq5",
        "AuLab_NettingPro3in1_Dynamic_XAU_1h.mq5",
    ):
        text = (ea_dir / fname).read_text(encoding="utf-8-sig")
        assert "AcquireInstanceLock()" in text
        assert "GlobalVariableSetOnCondition(" in text
        assert 'version   "2.12"' in text

    b_text = (ea_dir / "AuLab_HedgingBTeamS4_Dynamic_XAU_1h.mq5").read_text(encoding="utf-8-sig")
    assert "hasPendingSl" in b_text

    n_text = (ea_dir / "AuLab_NettingPro3in1_Dynamic_XAU_1h.mq5").read_text(encoding="utf-8-sig")
    assert "ConserveVirtualBook(" in n_text


def test_frontend_deep_specs_cover_all_builtin_strategies() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    specs_file = repo_root / "frontend" / "src" / "data" / "strategyDeepSpecs.ts"
    if not specs_file.exists():
        pytest.skip("frontend directory not present")
    text = specs_file.read_text(encoding="utf-8")
    spec_keys = set(re.findall(r"^\s{2}(builtin_[a-z0-9_]+):\s*\{", text, flags=re.MULTILINE))
    runtime_keys = set(BUILTIN_STRATEGIES.keys())
    missing = sorted(runtime_keys - spec_keys)
    orphans = sorted(spec_keys - runtime_keys)
    assert not missing, f"Missing Deep Specs in frontend: {missing}"
    assert not orphans, f"Orphan Deep Specs in frontend: {orphans}"
