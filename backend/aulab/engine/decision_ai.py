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
    answers = raw.get("answers", {})
    reg = answers.get("regime", {})
    exe = answers.get("execute", {})
    qual = answers.get("quality", {})

    choice = reg.get("choice")
    conf = reg.get("confidence")
    noul_prob = exe.get("noul")
    raw_score = qual.get("score")
    score_1_to_5 = round(float(raw_score) + 1.0, 2) if raw_score is not None else None

    legend = qual.get("legend") or {}
    probs_raw = qual.get("probabilities") or {}
    probs_named = {
        str(legend.get(k, k)): round(float(v), 4)
        for k, v in probs_raw.items()
    }

    choice_zh = _REGIME_LABELS_ZH.get(str(choice), str(choice or "未判定"))
    parts = [choice_zh]
    if conf is not None:
        parts[0] = f"{choice_zh} ({float(conf) * 100:.0f}%)"
    if noul_prob is not None:
        parts.append(f"可执行把握 {float(noul_prob) * 100:.0f}%")
    if score_1_to_5 is not None:
        parts.append(f"质量 {score_1_to_5:.1f}/5")

    return SignalAiReviewResponse(
        model=str(raw.get("model", "StartLux-Decision")),
        latency_ms=round(float(raw.get("latency_ms", 0.0)), 1),
        regime_choice=choice,
        regime_confidence=round(float(conf), 4) if conf is not None else None,
        execute_prob=round(float(noul_prob), 4) if noul_prob is not None else None,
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
        model_name = str(raw.get("model", model_name))
        ans = raw.get("answers", {})
        overfit_p = float(ans.get("overfit", {}).get("noul", 0.5))
        verdict = ans.get("verdict", {})
        rob_raw = float(ans.get("robustness", {}).get("score", 2.0))
        audits.append(
            SweepTrialAiAudit(
                trial_index=trial.trial_index,
                overfit_prob=round(overfit_p, 4),
                robust_score=round(rob_raw + 1.0, 2),
                verdict_choice=verdict.get("choice"),
                verdict_confidence=(
                    round(float(verdict["confidence"]), 4)
                    if verdict.get("confidence") is not None
                    else None
                ),
            )
        )

    return SweepAiAuditResponse(model=model_name, audits=audits)


def format_verdict_zh(choice: str | None) -> str:
    return _VERDICT_LABELS_ZH.get(str(choice), str(choice or "--"))
