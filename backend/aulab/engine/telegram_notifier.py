"""Telegram Bot API sender and background closed-bar signal monitor."""

from __future__ import annotations

import asyncio
import html
import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from hashlib import sha256
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from aulab.config import Settings
from aulab.data.macro_calendar import evaluate_macro_guard
from aulab.data.session import TIMEFRAME_MINUTES, is_monday_open_blackout
from aulab.db.market_pg import load_bars_df
from aulab.db.state import (
    DataSourceConfigRow,
    StateStore,
    StrategyDraftRow,
    TelegramAlertConfigRow,
    TelegramDeliveryRow,
)
from aulab.domain import (
    DataSourceMapping,
    LiveChartResponse,
    LiveSignalEvent,
    MonitorMacroEvent,
    SignalAiReviewResponse,
    TelegramWatchTarget,
)
from aulab.engine.decision_ai import review_live_signal
from aulab.engine.live_signal import build_live_chart_snapshot
from aulab.strategies.builtin import BUILTIN_STRATEGIES

logger = logging.getLogger(__name__)
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_PENDING_BOOTSTRAP_PREFIX = "__pending_bootstrap__:"
_TG_AI_MAX_TIMEOUT_SEC = 12.0
TELEGRAM_DEDUP_RETENTION = 1000


class TelegramRateLimitError(RuntimeError):
    def __init__(self, retry_after: int) -> None:
        self.retry_after = retry_after
        super().__init__(f"Telegram HTTP 429: retry after {retry_after}s")


def _retry_after(header: str, detail: str) -> int:
    delays = [0]
    if header:
        try:
            delays.append(int(header))
        except ValueError:
            try:
                date = parsedate_to_datetime(header)
                delays.append(int((date - datetime.now(UTC)).total_seconds()) + 1)
            except (ValueError, TypeError, OverflowError):
                pass
    try:
        delays.append(int(json.loads(detail)["parameters"]["retry_after"]))
    except (ValueError, KeyError, TypeError, OverflowError):
        pass
    return max(delays) or 20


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
        with exc:
            detail = exc.read(8192).decode("utf-8", errors="replace")
        if exc.code == 429:
            header = exc.headers.get("Retry-After", "") if exc.headers else ""
            raise TelegramRateLimitError(_retry_after(header, detail)) from exc
        raise RuntimeError(f"Telegram HTTP {exc.code}: {detail}") from exc
    except Exception as exc:
        raise RuntimeError(f"Telegram request failed: {exc}") from exc

    if not payload.get("ok"):
        if payload.get("error_code") == 429:
            raise TelegramRateLimitError(_retry_after("", json.dumps(payload)))
        raise RuntimeError(f"Telegram API rejected message: {payload.get('description', payload)}")


def _delivery_key(chat_id: str, *identity: object) -> str:
    return sha256(json.dumps((chat_id, *identity), sort_keys=True).encode()).hexdigest()


def _watch_fingerprint(watch: TelegramWatchTarget, ds_id: str, contract: str) -> dict[str, object]:
    return {
        **watch.model_dump(mode="json", exclude={"chat_id", "name", "enabled"}),
        "datasource_id": ds_id,
        "contract": contract,
    }


def scoped_telegram_seen_ids(cfg: TelegramAlertConfigRow) -> list[str]:
    """Bind legacy IDs to the configuration that was in effect before editing destinations."""
    macro_chat = str(parse_macro_alert_config(cfg.macro_config_json)["macro_chat_id"]) or cfg.chat_id
    watches = {
        watch.id: watch
        for watch in (TelegramWatchTarget(**w) for w in json.loads(cfg.watches_json or "[]"))
    }
    result: list[str] = []
    for key in json.loads(cfg.sent_signal_ids_json or "[]"):
        if key.startswith("macro:"):
            result.append(_delivery_key(macro_chat.strip(), key))
        elif key.startswith(_PENDING_BOOTSTRAP_PREFIX) or ":" not in key:
            result.append(key)
        else:
            watch_id, _, signal_id = key.partition(":")
            watch = watches.get(watch_id)
            if watch is not None:
                result.append(_delivery_key(
                    watch.chat_id.strip() or cfg.chat_id.strip(),
                    _watch_fingerprint(watch, watch.datasource_id or cfg.datasource_id,
                                       (watch.contract or cfg.contract).strip()),
                    signal_id,
                ))
    return result


def _send_once(
    store: StateStore,
    key: str,
    bot_token: str,
    chat_id: str,
    build_message: Callable[[], str],
    now_utc: datetime | None,
) -> bool:
    row = TelegramDeliveryRow
    bot_key = sha256(bot_token.encode()).hexdigest()
    now = now_utc or datetime.now(UTC)
    insert = sqlite_insert if store.is_sqlite else pg_insert
    with store.session() as db:
        if db.scalar(select(row.key).where(row.bot_key == bot_key, row.retry_at > now).limit(1)):
            return False
        reserved = db.execute(
            insert(row).values(key=key, bot_key=bot_key, status="sending", updated_at=now)
            .on_conflict_do_update(
                index_elements=[row.key],
                set_={"bot_key": bot_key, "status": "sending", "updated_at": now, "retry_at": None},
                where=(row.status == "failed") & (row.retry_at <= now),
            ).returning(row.key)
        ).scalar_one_or_none()
        db.commit()
    if reserved is None:
        return False

    status = "sent"
    retry_at = None
    error: Exception | None = None
    try:
        text = build_message()
        send_telegram_message(bot_token, chat_id, text)
    except TelegramRateLimitError as exc:
        status = "failed"
        retry_at = (now_utc or datetime.now(UTC)) + timedelta(seconds=exc.retry_after)
        error = exc
    except Exception as exc:
        status = "uncertain"
        error = exc
    # An interrupted process leaves 'sending'. Only a confirmed rejection may be retried.
    finished = now_utc or datetime.now(UTC)
    with store.session() as db:
        db.execute(update(row).where(row.key == key).values(
            status=status, updated_at=finished, retry_at=retry_at,
        ))
        if status == "sent":
            cfg = TelegramAlertConfigRow
            db.execute(update(cfg).where(
                cfg.id == "default",
                cfg.last_sent_at.is_(None) | (cfg.last_sent_at < finished),
            ).values(last_sent_at=finished))
        db.commit()
    if error is not None:
        raise error
    return True


def parse_macro_alert_config(raw_json: str | None) -> dict[str, object]:
    """Decode persisted macro alert settings with safe defaults."""
    try:
        parsed = json.loads(raw_json or "{}")
        if not isinstance(parsed, dict):
            parsed = {}
    except Exception:
        parsed = {}
    return {
        "macro_alerts_enabled": bool(parsed.get("macro_alerts_enabled", True)),
        "macro_chat_id": str(parsed.get("macro_chat_id") or "").strip(),
        "macro_yellow_enabled": bool(parsed.get("macro_yellow_enabled", True)),
        "macro_red_enabled": bool(parsed.get("macro_red_enabled", True)),
    }


def format_telegram_macro_alert(
    event: MonitorMacroEvent,
    is_test: bool = False,
) -> str:
    """Format a proactive macro countdown alert for a Telegram group or chat."""
    is_red = event.guard_level == "RED"
    test_tag = "【测试预览】" if is_test else ""
    header = (
        f"🚨 {test_tag}<b>【黄金核弹红灯 · 禁开新仓】</b>"
        if is_red
        else f"⚠️ {test_tag}<b>【黄金宏观黄灯 · 提前戒备】</b>"
    )
    ny_tz = ZoneInfo("America/New_York")
    bj_time = event.release_time_utc.astimezone(_SHANGHAI_TZ).strftime("%m-%d %H:%M")
    ny_time = event.release_time_utc.astimezone(ny_tz).strftime("%H:%M")

    mins = event.minutes_until
    if mins <= 0:
        cd_txt = "正在发布冲击中"
    elif mins < 60:
        cd_txt = f"{mins} 分钟后"
    else:
        h, m = divmod(mins, 60)
        cd_txt = f"{h} 小时 {m} 分后" if m > 0 else f"{h} 小时后"

    lines = [
        header,
        "",
        f"📅 <b>事件</b>：{html.escape(event.title)}",
        f"🕒 <b>公布时间</b>：北京时间 <b>{bj_time}</b>（美东 {ny_time} · {cd_txt}）",
    ]
    if event.forecast or event.previous:
        fp_parts: list[str] = []
        if event.forecast:
            fp_parts.append(f"预期 <code>{html.escape(event.forecast)}</code>")
        if event.previous:
            fp_parts.append(f"前值 <code>{html.escape(event.previous)}</code>")
        lines.append(f"📊 <b>市场口径</b>：{' · '.join(fp_parts)}")
    lines.append(f"🛡 <b>风控红线</b>：{html.escape(event.guidance)}")
    if is_red:
        lines.append("⛔ <b>执行纪律</b>：数据前后禁止手动新开仓或追单，已有盈利单检查保护止损。")
    else:
        lines.append("⚖️ <b>执行纪律</b>：切勿在数据前缩量横盘时地板追空/追多，若确需轻仓请将手数减半。")
    return "\n".join(lines)


def _humanize_reason(reason: str) -> str:
    """Translate internal strategy exit codes into concise Chinese labels."""
    text = reason.strip()
    if not text:
        return ""
    replacements = (
        ("session close flat", "临近收盘强平不过夜"),
        ("atr_long_exit", "多单触发 ATR 止损/追踪离场"),
        ("atr_short_exit", "空单触发 ATR 止损/追踪离场"),
        ("long_stop", "多单触发硬止损"),
        ("short_stop", "空单触发硬止损"),
        ("long_tp", "多单到达目标止盈"),
        ("short_tp", "空单到达目标止盈"),
        ("chandelier_stop", "触发吊灯移动止损离场"),
        ("chandelier", "触发吊灯移动止盈"),
        ("atr_stop", "触发 ATR 止损离场"),
        ("martingale_equity_stop", "触发整组净值熔断平仓"),
        ("martingale_long_tp", "多单网格均价止盈全平"),
        ("martingale_short_tp", "空单网格均价止盈全平"),
        ("reverted to mid", "回归布林中轨止盈"),
        ("end_of_backtest_close", "周期结束清仓"),
    )
    for eng, zh in replacements:
        if eng in text:
            return text.replace(eng, zh)
    return text


def format_telegram_signal(
    snapshot: LiveChartResponse,
    signal: LiveSignalEvent,
    rule_name: str = "",
    ai_review: SignalAiReviewResponse | None = None,
) -> str:
    """Format a newly closed bar signal into a concise mobile-friendly Telegram alert."""
    action_map = {
        "BUY": "🟢📈 【开多信号】",
        "SELL": "🔴📉 【开空信号】",
        "CLOSE": "🟡🔔 【平仓提醒】",
    }
    order_label = signal.order_type or ""
    if "多头减仓" in order_label:
        header_tag = "🟠📉 【多头减仓】"
    elif "空头减仓" in order_label:
        header_tag = "🟠📈 【空头减仓】"
    else:
        header_tag = action_map.get(signal.action, signal.action)
    ts_bj = signal.timestamp.astimezone(_SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M")
    strat_title = snapshot.strategy_name
    clean_note = rule_name.strip()
    if clean_note and clean_note != strat_title:
        strat_display = f"{strat_title}（{clean_note}）"
    else:
        strat_display = strat_title

    lines = [
        f"<b>{header_tag}黄金 {html.escape(snapshot.contract)} · {html.escape(snapshot.timeframe)}</b>",
        "",
        f"📌 <b>策略</b>：{html.escape(strat_display)}",
    ]

    macro_guard_level = "GREEN"
    macro_guard_title = ""
    macro_guard_detail = ""
    risk_alerts = []
    if signal.action in ("BUY", "SELL"):
        monday_open = is_monday_open_blackout(signal.timestamp, snapshot.instrument, 60)
        (
            macro_guard_level,
            macro_guard_title,
            macro_guard_detail,
            _upcoming,
            risk_alerts,
        ) = evaluate_macro_guard(
            signal.timestamp, snapshot.instrument, monday_open_active=monday_open
        )
        if macro_guard_level == "RED":
            lines.insert(
                1,
                f"🚨 <b>【宏观红灯 · 禁开新仓】{html.escape(macro_guard_title)}</b>",
            )
        elif macro_guard_level == "YELLOW":
            lines.insert(
                1,
                f"⚠️ <b>【宏观黄灯 · 建议半仓防反杀】{html.escape(macro_guard_title)}</b>",
            )

    if signal.action == "CLOSE":
        lines.append(f"🏷 <b>操作类型</b>：{html.escape(signal.order_type or '市价平仓 (Close Market)')}")
        lines.append(f"💵 <b>收盘参考价</b>：<code>{signal.price:.2f}</code>")
    else:
        lines.append(f"🏷 <b>建议下单</b>：{html.escape(signal.order_type or signal.action)}")
        lines.append(f"💰 <b>收盘确认价</b>：<code>{signal.price:.2f}</code>")
        if signal.entry_low is not None and signal.entry_high is not None:
            lines.append(
                f"🎯 <b>可入场区间</b>：<code>{signal.entry_low:.2f}</code> ~ <code>{signal.entry_high:.2f}</code>（点差正常且未超上限均可进）"
            )
        if signal.sl_price is not None:
            lines.append(
                f"🛡 <b>参考止损 SL</b>：<code>{signal.sl_price:.2f}</code>（距 ${snapshot.suggested_sl_distance:.2f}）"
            )
        lines.append(
            f"⚖️ <b>手数与风险</b>：<code>{snapshot.manual_lots:.2f}</code> 手 · 预计最大亏 <b>${snapshot.estimated_risk_usd:.2f}</b>"
        )
        if signal.valid_until is not None:
            valid_bj = signal.valid_until.astimezone(_SHANGHAI_TZ).strftime("%H:%M")
            lines.append(f"⏳ <b>建议有效期</b>：北京时间 <b>{valid_bj}</b> 前（过期观望或等回踩）")

    reason_zh = _humanize_reason(signal.reason)
    if reason_zh:
        lines.append(f"📝 <b>说明</b>：{html.escape(reason_zh)}")
    if signal.action in ("BUY", "SELL"):
        for alert in risk_alerts:
            icon = "🚨" if alert.severity == "danger" else "⚠️"
            lines.append(
                f"{icon} <b>时段风控</b>：{html.escape(alert.title)} — {html.escape(alert.detail)}"
            )
        if macro_guard_level == "GREEN" and macro_guard_detail:
            lines.append(f"📅 <b>宏观日历</b>：{html.escape(macro_guard_detail)}")
    if ai_review is not None:
        lines.append(f"🤖 <b>AI 复核</b>：{html.escape(ai_review.summary)}")
    lines.append(f"🕒 <b>K线时间</b>：{ts_bj}（北京时间）")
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
        if cfg is None or not cfg.enabled or not cfg.bot_token.strip():
            return 0
        raw_watches = json.loads(cfg.watches_json or "[]")
        watches = [TelegramWatchTarget(**w) for w in raw_watches]
        active_watches = [w for w in watches if w.enabled]
        macro_cfg = parse_macro_alert_config(getattr(cfg, "macro_config_json", "{}"))
        macro_alerts_enabled = bool(macro_cfg["macro_alerts_enabled"])
        macro_chat_id = str(macro_cfg["macro_chat_id"])
        macro_yellow_enabled = bool(macro_cfg["macro_yellow_enabled"])
        macro_red_enabled = bool(macro_cfg["macro_red_enabled"])
        if not active_watches and not macro_alerts_enabled:
            return 0

        bot_token = cfg.bot_token.strip()
        default_chat_id = cfg.chat_id.strip()
        default_ds_id = cfg.datasource_id
        default_contract = cfg.contract
        is_bootstrap = cfg.last_checked_at is None
        seen_ids = scoped_telegram_seen_ids(cfg)

        ds_cache: dict[str, DataSourceMapping] = {}
        for w in active_watches:
            ds_id = w.datasource_id or default_ds_id
            if ds_id not in ds_cache:
                ds_row = db.get(DataSourceConfigRow, ds_id)
                if ds_row is not None:
                    ds_cache[ds_id] = _row_to_mapping(ds_row)

    seen_set = set(seen_ids)
    # Group bar fetches by (datasource_id, contract) using the max lookback window required.
    fetch_days_by_key: dict[tuple[str, str], int] = {}
    for w in active_watches:
        ds_id = w.datasource_id or default_ds_id
        ds_mapping = ds_cache.get(ds_id)
        if ds_mapping is None:
            continue
        contract = (w.contract or default_contract or ds_mapping.symbol_pattern).strip()
        need_days = 25 if w.timeframe == "1h" else (6 if w.timeframe == "5m" else 10)
        key = (ds_id, contract)
        fetch_days_by_key[key] = max(fetch_days_by_key.get(key, 0), need_days)

    bars_cache: dict[tuple[str, str], pd.DataFrame] = {}
    errors: list[str] = []
    for (ds_id, contract), days in fetch_days_by_key.items():
        try:
            bars_cache[(ds_id, contract)] = load_bars_df(
                mapping=ds_cache[ds_id],
                default_dsn=settings.market_pg_dsn,
                start_time=now - timedelta(days=days),
                end_time=now + timedelta(minutes=2),
                contract=contract,
            )
        except Exception as exc:
            errors.append(f"{ds_id}/{contract}: {exc}")

    sent_count = 0
    newly_seen: list[str] = []
    consumed_bootstraps: set[str] = set()

    # Proactive gold macro event group alerts (T-4h YELLOW / T-1h RED for NFP, CPI, FOMC, PCE).
    if macro_alerts_enabled:
        target_macro_chat = macro_chat_id or default_chat_id
        if target_macro_chat:
            monday_open = is_monday_open_blackout(now, "XAU", blackout_minutes=60)
            _, _, _, upcoming_macro, _ = evaluate_macro_guard(
                now, "XAU", monday_open_active=monday_open, include_live_cache=True
            )
            for mev in upcoming_macro:
                if mev.guard_level not in ("RED", "YELLOW"):
                    continue
                if mev.impact not in ("CRITICAL", "HIGH"):
                    continue
                if mev.guard_level == "RED" and not macro_red_enabled:
                    continue
                if mev.guard_level == "YELLOW" and not macro_yellow_enabled:
                    continue
                if mev.minutes_until < -10:
                    continue
                event_id = f"macro:{mev.code}:{int(mev.release_time_utc.timestamp())}:{mev.guard_level}"
                macro_dedup = _delivery_key(target_macro_chat, event_id)
                if macro_dedup in seen_set:
                    continue
                try:
                    sent_count += _send_once(
                        store, macro_dedup, bot_token, target_macro_chat,
                        lambda event=mev: format_telegram_macro_alert(event), now_utc,
                    )
                except Exception as exc:
                    errors.append(f"宏观预警({mev.title}): {exc}")

    ai_settings = settings.model_copy(
        update={"decision_timeout_sec": min(float(settings.decision_timeout_sec), _TG_AI_MAX_TIMEOUT_SEC)}
    )
    for watch in active_watches:
        pending_marker = f"{_PENDING_BOOTSTRAP_PREFIX}{watch.id}"
        watch_is_bootstrap = is_bootstrap or (pending_marker in seen_set)
        if pending_marker in seen_set:
            consumed_bootstraps.add(pending_marker)

        target_chat = watch.chat_id.strip() or default_chat_id
        if not target_chat:
            errors.append(f"{watch.strategy_id}: 缺少目标 Chat ID")
            continue
        ds_id = watch.datasource_id or default_ds_id
        ds_mapping = ds_cache.get(ds_id)
        if ds_mapping is None:
            errors.append(f"{watch.strategy_id}: 数据源 {ds_id} 不存在")
            continue
        contract = (watch.contract or default_contract or ds_mapping.symbol_pattern).strip()
        raw_df = bars_cache.get((ds_id, contract))
        if raw_df is None or raw_df.empty:
            continue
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
                manual_lots=float(watch.manual_lots),
                lot_oz=float(watch.lot_oz),
                now_utc=now,
                trade_start_time=watch.trade_start_time,
            )
        except Exception as exc:
            errors.append(f"{watch.strategy_id}: {exc}")
            continue

        sig = snap.latest_signal
        if sig is None:
            continue

        dedup_key = _delivery_key(target_chat, _watch_fingerprint(watch, ds_id, contract), sig.id)
        if dedup_key in seen_set:
            continue

        # Bootstrap poll records existing signals without re-sending historical notifications.
        if watch_is_bootstrap:
            seen_set.add(dedup_key)
            newly_seen.append(dedup_key)
            continue

        freshness = timedelta(minutes=TIMEFRAME_MINUTES.get(watch.timeframe, 15) * 2 + 5)
        if (now - sig.timestamp) > freshness:
            seen_set.add(dedup_key)
            newly_seen.append(dedup_key)
            continue

        def build_message(
            snap: LiveChartResponse = snap,
            sig: LiveSignalEvent = sig,
            watch: TelegramWatchTarget = watch,
        ) -> str:
            ai_review: SignalAiReviewResponse | None = None
            if ai_settings.decision_enabled and sig.action in ("BUY", "SELL"):
                try:
                    ai_review = review_live_signal(snap, sig, ai_settings)
                except Exception as exc:
                    logger.warning("StartLux AI review skipped for %s: %s", watch.strategy_id, exc)
            return format_telegram_signal(snap, sig, rule_name=watch.name, ai_review=ai_review)

        try:
            sent_count += _send_once(store, dedup_key, bot_token, target_chat, build_message, now_utc)
        except Exception as exc:
            errors.append(f"{watch.name or watch.strategy_id}: {exc}")

    with store.edit_telegram_config() as (db, cfg):
        if cfg is not None:
            # Merge with latest DB seen_ids so concurrent PUT /api/telegram updates are never lost.
            latest_seen = scoped_telegram_seen_ids(cfg)
            merged: list[str] = [x for x in latest_seen if x not in consumed_bootstraps]
            merged_set = set(merged)
            for item in newly_seen:
                if item not in merged_set:
                    merged.append(item)
                    merged_set.add(item)
            cfg.last_checked_at = now
            cfg.sent_signal_ids_json = json.dumps(merged[-TELEGRAM_DEDUP_RETENTION:])
            cfg.last_error = "; ".join(errors)[:500] if errors else None
        delivery = TelegramDeliveryRow
        recent = select(delivery.key).order_by(delivery.updated_at.desc()).limit(TELEGRAM_DEDUP_RETENTION)
        db.execute(delete(delivery).where(
            delivery.updated_at < now - timedelta(days=7),
            delivery.retry_at.is_(None) | (delivery.retry_at <= now),
            delivery.key.not_in(recent),
        ))
        db.commit()
    return sent_count


async def telegram_monitor_loop(store: StateStore, settings: Settings) -> None:
    """Background async loop polling PG bars when Telegram notifications are enabled."""
    while True:
        interval = 20
        try:
            with store.session() as db:
                cfg = db.get(TelegramAlertConfigRow, "default")
                enabled = bool(cfg and cfg.enabled and cfg.bot_token.strip())
                if cfg:
                    interval = max(10, int(cfg.poll_interval_sec))
            if enabled:
                await asyncio.to_thread(check_and_notify_once, store, settings)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Telegram monitor tick failed: %s", exc)
        await asyncio.sleep(interval)
