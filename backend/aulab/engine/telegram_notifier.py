"""Telegram Bot API sender and background closed-bar signal monitor."""

from __future__ import annotations

import asyncio
import html
import json
import logging
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from aulab.config import Settings
from aulab.data.session import TIMEFRAME_MINUTES
from aulab.db.market_pg import load_bars_df
from aulab.db.state import DataSourceConfigRow, StateStore, StrategyDraftRow, TelegramAlertConfigRow
from aulab.domain import (
    DataSourceMapping,
    LiveChartResponse,
    LiveSignalEvent,
    TelegramWatchTarget,
)
from aulab.engine.live_signal import build_live_chart_snapshot
from aulab.strategies.builtin import BUILTIN_STRATEGIES

logger = logging.getLogger(__name__)
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def mask_bot_token(token: str) -> str:
    """Mask Telegram bot token for safe display in API responses."""
    clean = token.strip()
    if not clean:
        return ""
    if len(clean) <= 10:
        return "*" * len(clean)
    return f"{clean[:6]}...{clean[-4:]}"


def send_telegram_message(
    bot_token: str,
    chat_id: str,
    text: str,
    timeout: float = 10.0,
) -> None:
    """Send an HTML-formatted message directly via the official Telegram Bot HTTP API."""
    token = bot_token.strip()
    cid = chat_id.strip()
    if not token or not cid:
        raise ValueError("Bot Token and Chat ID are required")

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = json.dumps(
        {
            "chat_id": cid,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram HTTP {exc.code}: {detail}") from exc
    except Exception as exc:
        raise RuntimeError(f"Telegram request failed: {exc}") from exc

    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API rejected message: {payload.get('description', payload)}")


def format_telegram_signal(snapshot: LiveChartResponse, signal: LiveSignalEvent) -> str:
    """Format a newly closed bar signal into a concise mobile-friendly Telegram alert."""
    action_map = {
        "BUY": "🟢 做多信号 (BUY)",
        "SELL": "🔴 做空信号 (SELL)",
        "CLOSE": "🟡 平仓/止损提醒 (CLOSE)",
    }
    ts_bj = signal.timestamp.astimezone(_SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M")
    lines = [
        f"<b>{action_map.get(signal.action, signal.action)} · {html.escape(snapshot.contract)} ({html.escape(snapshot.timeframe)})</b>",
        f"策略: {html.escape(snapshot.strategy_name)}",
        f"收盘确认价: <b>{signal.price:.2f}</b>",
    ]
    if signal.sl_price is not None:
        lines.append(
            f"参考止损 SL: <b>{signal.sl_price:.2f}</b> (距离 ${snapshot.suggested_sl_distance:.2f})"
        )
    lines.append(
        f"手工 {snapshot.manual_lots:.2f} 手预计风险: <b>${snapshot.estimated_risk_usd:.2f}</b>"
    )
    if signal.reason:
        lines.append(f"说明: {html.escape(signal.reason)}")
    lines.append(f"K线时间: {ts_bj} (UTC+8)")
    return "\n".join(lines)


def _load_strategy_code(strategy_id: str, store: StateStore) -> str | None:
    if strategy_id in BUILTIN_STRATEGIES:
        import inspect

        cls = BUILTIN_STRATEGIES[strategy_id]
        mod = inspect.getmodule(cls)
        return inspect.getsource(mod) if mod is not None else inspect.getsource(cls)
    with store.session() as db:
        draft = db.get(StrategyDraftRow, strategy_id)
        return draft.code if draft else None


def _row_to_mapping(row: DataSourceConfigRow) -> DataSourceMapping:
    return DataSourceMapping(
        id=row.id,
        name=row.name,
        instrument=row.instrument,  # type: ignore[arg-type]
        dsn=row.dsn,
        schema_name=row.schema_name,
        table_name=row.table_name,
        symbol_pattern=row.symbol_pattern,
        source_timeframe=row.source_timeframe,
        source_timezone=row.source_timezone,
        ts_col=row.ts_col,
        symbol_col=row.symbol_col,
        open_col=row.open_col,
        high_col=row.high_col,
        low_col=row.low_col,
        close_col=row.close_col,
        volume_col=row.volume_col,
        oi_col=row.oi_col,
    )


def check_and_notify_once(
    store: StateStore,
    settings: Settings,
    now_utc: datetime | None = None,
) -> int:
    """Evaluate all watched strategies once and push newly confirmed signals to Telegram."""
    now = now_utc or datetime.now(UTC)
    with store.session() as db:
        cfg = db.get(TelegramAlertConfigRow, "default")
        if cfg is None or not cfg.enabled or not cfg.bot_token.strip() or not cfg.chat_id.strip():
            return 0
        raw_watches = json.loads(cfg.watches_json or "[]")
        watches = [TelegramWatchTarget(**w) for w in raw_watches]
        if not watches:
            return 0
        ds_row = db.get(DataSourceConfigRow, cfg.datasource_id)
        if ds_row is None:
            return 0
        ds_mapping = _row_to_mapping(ds_row)
        bot_token = cfg.bot_token
        chat_id = cfg.chat_id
        contract = cfg.contract or ds_mapping.symbol_pattern
        manual_lots = float(cfg.manual_lots)
        lot_oz = float(cfg.lot_oz)
        is_bootstrap = cfg.last_checked_at is None
        seen_ids: list[str] = json.loads(cfg.sent_signal_ids_json or "[]")

    seen_set = set(seen_ids)
    max_days = max(18 if w.timeframe == "1h" else (6 if w.timeframe == "5m" else 10) for w in watches)
    raw_df: pd.DataFrame = load_bars_df(
        mapping=ds_mapping,
        default_dsn=settings.market_pg_dsn,
        start_time=now - timedelta(days=max_days),
        end_time=now + timedelta(minutes=2),
        contract=contract,
    )

    sent_count = 0
    errors: list[str] = []
    for watch in watches:
        code = _load_strategy_code(watch.strategy_id, store)
        if not code:
            continue
        try:
            snap = build_live_chart_snapshot(
                raw_df=raw_df,
                strategy_code=code,
                instrument=ds_mapping.instrument,
                contract=contract,
                timeframe=watch.timeframe,
                source_timeframe=ds_mapping.source_timeframe,
                user_params=watch.params,
                manual_lots=manual_lots,
                lot_oz=lot_oz,
                now_utc=now,
            )
        except Exception as exc:
            errors.append(f"{watch.strategy_id}: {exc}")
            continue

        sig = snap.latest_signal
        if sig is None or sig.id in seen_set:
            continue

        # Bootstrap poll records existing signals without re-sending historical notifications.
        if is_bootstrap:
            seen_set.add(sig.id)
            seen_ids.append(sig.id)
            continue

        freshness = timedelta(minutes=TIMEFRAME_MINUTES.get(watch.timeframe, 15) * 2 + 5)
        if (now - sig.timestamp) > freshness:
            seen_set.add(sig.id)
            seen_ids.append(sig.id)
            continue

        try:
            send_telegram_message(bot_token, chat_id, format_telegram_signal(snap, sig))
            seen_set.add(sig.id)
            seen_ids.append(sig.id)
            sent_count += 1
        except Exception as exc:
            errors.append(str(exc))

    with store.session() as db:
        cfg = db.get(TelegramAlertConfigRow, "default")
        if cfg is not None:
            cfg.last_checked_at = now
            cfg.sent_signal_ids_json = json.dumps(seen_ids[-200:])
            if sent_count > 0:
                cfg.last_sent_at = now
            cfg.last_error = "; ".join(errors)[:500] if errors else None
            db.commit()
    return sent_count


async def telegram_monitor_loop(store: StateStore, settings: Settings) -> None:
    """Background async loop polling PG bars when Telegram notifications are enabled."""
    while True:
        interval = 20
        try:
            with store.session() as db:
                cfg = db.get(TelegramAlertConfigRow, "default")
                enabled = bool(cfg and cfg.enabled and cfg.bot_token.strip() and cfg.chat_id.strip())
                if cfg:
                    interval = max(10, int(cfg.poll_interval_sec))
            if enabled:
                await asyncio.to_thread(check_and_notify_once, store, settings)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Telegram monitor tick failed: %s", exc)
        await asyncio.sleep(interval)
