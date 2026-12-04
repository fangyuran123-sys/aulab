"""StartLux-Decision SystemOne client for live signal co-pilot reviews and sweep overfitting audits."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from aulab.config import Settings
from aulab.domain import (
    LiveChartResponse,
    LiveSignalEvent,
    MonitorAiReviewResponse,
    MonitorBoardResponse,
    SignalAiReviewResponse,
    SweepAiAuditResponse,
    SweepTrialAiAudit,
    SweepTrialResult,
)

_REGIME_LABELS_ZH = {
    "trend_continuation": "顺势延续",
    "mean_reversion": "均值回归",
    "chop_trap": "震荡假突破风险",
}

_VERDICT_LABELS_ZH = {
    "live_candidate": "可实盘候选",
    "needs_caution": "需谨慎复核",
    "reject_overfit": "疑似过拟合",
}


def post_systemone(
    api_url: str,
    state: Any,
    questions: dict[str, Any],
    timeout: float = 12.0,
) -> dict[str, Any]:
    """Call StartLux-Decision `/v1/systemone` directly, bypassing system proxies (`--noproxy '*'`)."""
    url = api_url.strip()
    if not url:
        raise ValueError("StartLux Decision API URL is not configured")

    body = json.dumps({"state": state, "questions": questions}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            err_msg = json.loads(raw).get("error", raw)
        except Exception:
            err_msg = raw
        raise RuntimeError(f"StartLux HTTP {exc.code}: {err_msg}") from exc
    except Exception as exc:
        raise RuntimeError(f"StartLux request failed: {exc}") from exc


def _build_live_state_payload(
    snapshot: LiveChartResponse,
    signal: LiveSignalEvent | None,
) -> dict[str, Any]:
    recent_bars = snapshot.bars[-16:] if snapshot.bars else []
    compact_bars = [
        {
            "o": b.get("open"),
            "h": b.get("high"),
            "l": b.get("low"),
            "c": b.get("close"),
        }
        for b in recent_bars
    ]
    overlay_tail = {
        ov.name: round(ov.points[-1].value, 2)
        for ov in snapshot.overlays
        if ov.points
    }
    target_sig = signal or snapshot.latest_signal or (snapshot.signals[-1] if snapshot.signals else None)
    return {
        "instrument": snapshot.instrument,
        "contract": snapshot.contract,
        "timeframe": snapshot.timeframe,
        "strategy": snapshot.strategy_name,
        "position_state": snapshot.position_state,
        "last_price": snapshot.last_price,
        "atr_value": snapshot.atr_value,
        "suggested_sl_distance": snapshot.suggested_sl_distance,
        "forming_hint": snapshot.forming_hint,
        "hints": snapshot.hint_details,
        "indicators_latest": overlay_tail,
        "recent_ohlc_bars": compact_bars,
        "signal_to_review": (
            {
                "action": target_sig.action,
                "price": target_sig.price,
                "sl_price": target_sig.sl_price,
                "order_type": target_sig.order_type,
                "reason": target_sig.reason,
                "is_latest_bar": target_sig.is_latest_bar,
            }
            if target_sig
            else None
        ),
    }


def _as_dict(val: Any) -> dict[str, Any]:
    return val if isinstance(val, dict) else {}


def _as_float(val: Any, default: float | None = None) -> float | None:
    if val is None:
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _normalize_score_1_to_5(raw_score: Any, legend: dict[str, Any] | None = None) -> float | None:
    """Convert SystemOne score (0..4) to 1..5 while guarding against 1-indexed endpoints."""
    val = _as_float(raw_score)
    if val is None:
        return None
    # SystemOne uses 0-indexed keys ("0".."4") by default; if already > 4.0 treat as 1-indexed.
    is_zero_indexed = (not legend) or ("0" in legend) or (0 in legend)
    shifted = (val + 1.0) if (is_zero_indexed and val <= 4.0) else val
    return round(max(1.0, min(5.0, shifted)), 2)


def review_live_signal(
    snapshot: LiveChartResponse,
    signal: LiveSignalEvent | None,
    settings: Settings,
) -> SignalAiReviewResponse:
    """Evaluate a live gold chart snapshot / closed-bar signal via StartLux-Decision."""
    state = _build_live_state_payload(snapshot, signal)
    questions = {
        "regime": {
            "type": "choice",
            "instructions": (
                "Classify the current gold market structure and trade setup quality "
                "based on indicators, ATR, recent OHLC bars, and signal_to_review."
            ),
            "criteria": {
                "trend_continuation": "Clear directional structure aligned with indicators/sweep/breakout",
                "mean_reversion": "Stretched move reverting toward fair value or band mean",
                "chop_trap": "Tight sideways range or conflicting indicators with whipsaw risk",
            },
        },
        "execute": {
            "type": "noul",
            "instructions": (
                "Is the current setup structurally clean and favorable for executing "
                "or holding the signal without obvious whipsaw danger?"
            ),
        },
        "quality": {
            "type": "score",
            "instructions": "Rate setup structural quality from 1 (weakest) to 5 (strongest).",
            "criteria": ["1_poor", "2_weak", "3_fair", "4_good", "5_strong"],
        },
    }

    raw = post_systemone(
        settings.decision_api_url,
        state=state,
        questions=questions,
        timeout=settings.decision_timeout_sec,
    )
    answers = _as_dict(raw.get("answers"))
    reg = _as_dict(answers.get("regime"))
    exe = _as_dict(answers.get("execute"))
    qual = _as_dict(answers.get("quality"))

    choice = reg.get("choice")
    conf = _as_float(reg.get("confidence"))
    noul_prob = _as_float(exe.get("noul"))
    legend = _as_dict(qual.get("legend"))
    score_1_to_5 = _normalize_score_1_to_5(qual.get("score"), legend)

    probs_raw = _as_dict(qual.get("probabilities"))
    probs_named: dict[str, float] = {}
    for k, v in probs_raw.items():
        fv = _as_float(v)
        if fv is not None:
            probs_named[str(legend.get(k, k))] = round(fv, 4)

    choice_zh = _REGIME_LABELS_ZH.get(str(choice), str(choice or "未判定"))
    parts = [choice_zh]
    if conf is not None:
        parts[0] = f"{choice_zh} ({conf * 100:.0f}%)"
    if noul_prob is not None:
        parts.append(f"可执行把握 {noul_prob * 100:.0f}%")
    if score_1_to_5 is not None:
        parts.append(f"质量 {score_1_to_5:.1f}/5")

    return SignalAiReviewResponse(
        model=str(raw.get("model") or "StartLux-Decision"),
        latency_ms=round(_as_float(raw.get("latency_ms"), 0.0) or 0.0, 1),
        regime_choice=str(choice) if choice is not None else None,
        regime_confidence=round(conf, 4) if conf is not None else None,
        execute_prob=round(noul_prob, 4) if noul_prob is not None else None,
        quality_score=score_1_to_5,
        quality_probs=probs_named,
        summary=" · ".join(parts),
    )


def audit_sweep_trials(
    strategy_name: str,
    instrument: str,
    timeframe: str,
    trials: list[SweepTrialResult],
    settings: Settings,
    top_n: int = 6,
) -> SweepAiAuditResponse:
    """Audit top sweep parameter sets for IS-to-OOS overfitting and robustness."""
    picked = [t for t in trials if t.passed_min_trades][:top_n] or trials[:top_n]
    audits: list[SweepTrialAiAudit] = []
    model_name = "StartLux-Decision"

    questions = {
        "overfit": {
            "type": "noul",
            "instructions": (
                "Does this parameter set show signs of in-sample overfitting "
                "(e.g. sharp IS-to-OOS drop, low trade count, or poor multi-start consistency)?"
            ),
        },
        "verdict": {
            "type": "choice",
            "instructions": "Categorize this parameter candidate for live deployment readiness.",
            "criteria": {
                "live_candidate": "Consistent IS/OOS Sharpe and return with controlled drawdown",
                "needs_caution": "Mixed OOS or moderate drawdown needing smaller size or review",
                "reject_overfit": "Likely overfit, negative OOS, or excessive drawdown",
            },
        },
        "robustness": {
            "type": "score",
            "instructions": "Score out-of-sample robustness from 1 (fragile) to 5 (highly robust).",
            "criteria": ["1_fragile", "2_weak", "3_moderate", "4_solid", "5_robust"],
        },
    }

    for trial in picked:
        state = {
            "strategy": strategy_name,
            "instrument": instrument,
            "timeframe": timeframe,
            "params": trial.params,
            "passed_min_trades": trial.passed_min_trades,
            "in_sample": {
                "return_pct": trial.is_metrics.total_return_pct,
                "max_drawdown_pct": trial.is_metrics.max_drawdown_pct,
                "sharpe": trial.is_metrics.sharpe_ratio,
                "profit_factor": trial.is_metrics.profit_factor,
                "trades": trial.is_metrics.total_trades,
                "win_rate_pct": trial.is_metrics.win_rate_pct,
            },
            "out_of_sample": (
                {
                    "return_pct": trial.oos_metrics.total_return_pct,
                    "max_drawdown_pct": trial.oos_metrics.max_drawdown_pct,
                    "sharpe": trial.oos_metrics.sharpe_ratio,
                    "trades": trial.oos_metrics.total_trades,
                }
                if trial.oos_metrics
                else None
            ),
            "multi_start": (
                {
                    "positive_count": trial.multi_start.positive_count,
                    "start_count": trial.multi_start.start_count,
                    "mean_return_pct": trial.multi_start.mean_return_pct,
                    "min_return_pct": trial.multi_start.min_return_pct,
                    "worst_drawdown_pct": trial.multi_start.worst_drawdown_pct,
                }
                if trial.multi_start
                else None
            ),
        }
        raw = post_systemone(
            settings.decision_api_url,
            state=state,
            questions=questions,
            timeout=settings.decision_timeout_sec,
        )
        model_name = str(raw.get("model") or model_name)
        ans = _as_dict(raw.get("answers"))
        overfit_obj = _as_dict(ans.get("overfit"))
        overfit_p = _as_float(overfit_obj.get("noul"), 0.5)
        verdict = _as_dict(ans.get("verdict"))
        rob_obj = _as_dict(ans.get("robustness"))
        rob_score = _normalize_score_1_to_5(rob_obj.get("score"), _as_dict(rob_obj.get("legend")))
        verdict_conf = _as_float(verdict.get("confidence"))
        audits.append(
            SweepTrialAiAudit(
                trial_index=trial.trial_index,
                overfit_prob=round(overfit_p if overfit_p is not None else 0.5, 4),
                robust_score=rob_score if rob_score is not None else 3.0,
                verdict_choice=str(verdict["choice"]) if verdict.get("choice") is not None else None,
                verdict_confidence=round(verdict_conf, 4) if verdict_conf is not None else None,
            )
        )

    return SweepAiAuditResponse(model=model_name, audits=audits)


def format_verdict_zh(choice: str | None) -> str:
    return _VERDICT_LABELS_ZH.get(str(choice), str(choice or "--"))


def review_monitor_board(
    board: MonitorBoardResponse,
    settings: Settings,
) -> MonitorAiReviewResponse:
    """Synthesize a second-opinion macro judgment across all monitored S/A strategies."""
    s = board.summary
    state = {
        "instrument": board.instrument,
        "contract": board.contract,
        "last_price": board.last_price,
        "change_24h_pct": board.change_24h_pct,
        "atr_value": board.atr_value,
        "counts": {
            "total": s.total_count,
            "long": s.long_count,
            "short": s.short_count,
            "flat": s.flat_count,
            "s_tier_long": s.s_tier_long,
            "s_tier_short": s.s_tier_short,
            "s_tier_flat": s.s_tier_flat,
        },
        "weighted_consensus": s.weighted_consensus,
        "regime_label": s.regime_label,
        "avg_bars_held": s.avg_bars_held,
        "crowding_level": s.crowding_level,
        "profitable_ratio": (
            round(s.profitable_count / s.holding_count, 2) if s.holding_count > 0 else None
        ),
        "archetypes": [
            {
                "label": a.label,
                "long": a.long_count,
                "short": a.short_count,
                "flat": a.flat_count,
                "bias": a.bias,
            }
            for a in s.archetypes
        ],
        "long_sl_cluster": (
            s.long_sl_cluster.model_dump(mode="json") if s.long_sl_cluster else None
        ),
        "short_sl_cluster": (
            s.short_sl_cluster.model_dump(mode="json") if s.short_sl_cluster else None
        ),
        "forming_alert_count": s.forming_alert_count,
        "recent_transitions": [
            {
                "strategy": ev.strategy_name,
                "tier": ev.tier,
                "action": ev.action,
                "price": ev.price,
            }
            for ev in s.recent_transitions[:6]
        ],
    }
    questions = {
        "regime": {
            "type": "choice",
            "instructions": (
                f"Classify the overall gold market regime from the {s.total_count}-strategy quantitative "
                "monitor consensus, archetype alignment, holding freshness, and stop clusters."
            ),
            "criteria": {
                "trend_continuation": "Strong multi-archetype directional alignment with healthy trend structure",
                "mean_reversion": "Overextended / crowded positioning ripe for pullback or mean reversion",
                "chop_trap": "Conflicting archetypes or low consensus indicating choppy range risk",
            },
        },
        "follow_consensus": {
            "type": "noul",
            "instructions": (
                "Is the current quantitative strategy consensus reliable enough to align "
                "directional trades with it rather than fading or staying flat?"
            ),
        },
        "conviction": {
            "type": "score",
            "instructions": "Rate overall directional conviction from 1 (very uncertain) to 5 (high conviction).",
            "criteria": ["1_poor", "2_weak", "3_fair", "4_good", "5_strong"],
        },
    }

    raw = post_systemone(
        settings.decision_api_url,
        state=state,
        questions=questions,
        timeout=settings.decision_timeout_sec,
    )
    ans = _as_dict(raw.get("answers"))
    reg = _as_dict(ans.get("regime"))
    fol = _as_dict(ans.get("follow_consensus"))
    conv = _as_dict(ans.get("conviction"))

    choice = reg.get("choice")
    conf = _as_float(reg.get("confidence"))
    act_p = _as_float(fol.get("noul"))
    conv_score = _normalize_score_1_to_5(conv.get("score"), _as_dict(conv.get("legend")))

    reg_zh = _REGIME_LABELS_ZH.get(str(choice), str(choice or "未知"))
    conf_txt = f"{conf * 100:.0f}%" if conf is not None else "--"
    act_txt = f"{act_p * 100:.0f}%" if act_p is not None else "--"
    conv_txt = f"{conv_score:.2f}/5" if conv_score is not None else "--"
    summary_text = f"宏观结构：{reg_zh}（置信度 {conf_txt}） · 共识可信度 {act_txt} · 方向把握 {conv_txt}"

    return MonitorAiReviewResponse(
        model=str(raw.get("model") or "systemone"),
        latency_ms=round(_as_float(raw.get("latency_ms"), 0.0) or 0.0, 1),
        regime_choice=str(choice) if choice is not None else None,
        regime_confidence=round(conf, 4) if conf is not None else None,
        action_prob=round(act_p, 4) if act_p is not None else None,
        conviction_score=conv_score,
        summary=summary_text,
    )
