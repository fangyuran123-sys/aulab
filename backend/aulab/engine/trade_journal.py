"""MT5 Account History statement parser & multi-dimensional live trade attribution engine."""

from __future__ import annotations

import base64
import csv
import io
import re
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from typing import Any
from zoneinfo import ZoneInfo

from aulab.data.macro_calendar import evaluate_macro_guard
from aulab.data.session import is_monday_open_blackout
from aulab.domain import (
    JournalAnalysisResponse,
    JournalBucketStats,
    JournalCurvePoint,
    JournalTradeItem,
)

_SH_TZ = ZoneInfo("Asia/Shanghai")

_DATETIME_FORMATS: tuple[str, ...] = (
    "%Y.%m.%d %H:%M:%S",
    "%Y.%m.%d %H:%M",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
)


class _SimpleTableParser(HTMLParser):
    """Lightweight stdlib HTML table extractor for MT5 ReportHistory exports."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._in_tr = False
        self._in_cell = False
        self._cur_row: list[str] = []
        self._cur_cell: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._in_tr = True
            self._cur_row = []
        elif self._in_tr and t in ("td", "th"):
            self._in_cell = True
            self._cur_cell = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._in_cell and t in ("td", "th"):
            self._in_cell = False
            self._cur_row.append("".join(self._cur_cell).strip())
        elif self._in_tr and t == "tr":
            self._in_tr = False
            if any(cell for cell in self._cur_row):
                self.rows.append(self._cur_row)

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cur_cell.append(data)


def _decode_bytes(raw: bytes) -> str:
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig")
    for enc in ("utf-8", "utf-16-le", "gb18030", "latin-1"):
        try:
            text = raw.decode(enc)
            if "\x00" not in text:
                return text
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_float(val: str) -> float:
    cleaned = re.sub(r"[\s$¥€£]", "", val)
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1]
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif re.fullmatch(r"[+-]?[1-9]\d{0,2}(,\d{3})+", cleaned):
        cleaned = cleaned.replace(",", "")
    else:
        cleaned = cleaned.replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def _parse_mt5_datetime(val: str, broker_utc_offset_hours: int) -> datetime | None:
    s = val.strip()
    if not s:
        return None
    # Try ISO format first (with or without Z/offset)
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            return dt.astimezone(UTC)
        return (dt - timedelta(hours=broker_utc_offset_hours)).replace(tzinfo=UTC)
    except ValueError:
        pass

    for fmt in _DATETIME_FORMATS:
        try:
            dt = datetime.strptime(s, fmt)
            return (dt - timedelta(hours=broker_utc_offset_hours)).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def _session_bucket_bjt(dt_utc: datetime) -> tuple[str, str]:
    hr = dt_utc.astimezone(_SH_TZ).hour
    if 6 <= hr < 14:
        return "asia", "亚盘 (06:00–14:00 BJT)"
    if 14 <= hr < 20:
        return "europe", "欧盘 (14:00–20:00 BJT)"
    if hr >= 20 or hr < 2:
        return "us_core", "美盘主力 (20:00–02:00 BJT)"
    return "late_us", "尾盘清晨 (02:00–06:00 BJT)"


def _build_magic_lookup(ea_metadata: dict[str, dict[str, Any]]) -> dict[int, tuple[str, str]]:
    lookup: dict[int, tuple[str, str]] = {}
    for meta in ea_metadata.values():
        magic = int(meta.get("hedging_magic") or 0)
        if magic > 0:
            sid = str(meta.get("strategy_id") or "")
            raw_title = str(meta.get("title") or sid)
            short_title = raw_title.split("(")[0].strip()
            lookup[magic] = (sid, short_title)
    # Built-in sub-leg Magic numbers for AuLab_HedgingPro3in1_Dynamic_XAU_1h (A-Team: Base 202660 + 1/2/3)
    lookup.setdefault(202661, ("builtin_first2h_ib_clv_st", "A组3合1·腿1 首2hIB×CLV"))
    lookup.setdefault(202662, ("builtin_mtf_8h_contango_qstick_st", "A组3合1·腿2 8H升水×Qstick"))
    lookup.setdefault(202663, ("builtin_contango_tr_drift_chand", "A组3合1·腿3 1h升水×TR"))
    # Built-in sub-leg Magic numbers for AuLab_HedgingBTeamS4_Dynamic_XAU_1h (B-Team S4: Base 202670 + 1/2/3)
    lookup.setdefault(202671, ("builtin_smc_sweep", "B组S4·腿1 SMC扫流动性"))
    lookup.setdefault(202672, ("builtin_soldiers_elder_power", "B组S4·腿2 三兵Elder"))
    lookup.setdefault(202673, ("builtin_monthly_open_week_ib", "B组S4·腿3 月度首周IB"))
    # Built-in sub-leg Magic numbers for AuLab_HedgingCTeam_Dynamic_XAU_1h (C-Team: Base 202680 + 1/2/3)
    lookup.setdefault(202681, ("builtin_contango_tr_drift_st", "C组跨周期·腿1 1h升水×TR(ST)"))
    lookup.setdefault(202682, ("builtin_mtf_1d_wick_sar", "C组跨周期·腿2 日线Wick-SAR"))
    lookup.setdefault(202683, ("builtin_mtf_6h_calm_qstick_st", "C组跨周期·腿3 6H冷静Qstick"))
    return lookup


def _infer_magic(magic_raw: str, comment: str) -> int:
    explicit = magic_raw.strip()
    if explicit:
        raw_match = re.fullmatch(r"([0-9]+)(?:\.0+)?", explicit)
        if not raw_match:
            return 0
        magic = int(raw_match.group(1))
        if magic:
            return magic
    tagged = re.search(
        r"AuLab_(?:Hedge_L[123]_(?:IB|8H|TR)|BTeamS4_L[123]_(?:SMC|SLD|MIB)|C)_([0-9]+)",
        comment.strip(),
    )
    if tagged:
        return int(tagged.group(1))
    m_digits = re.search(r"(?<![0-9])(2026\d{2})(?![0-9])", comment)
    if m_digits:
        return int(m_digits.group(1))
    low = comment.lower()
    comment_hints = (
        ("first2h", 202641),
        ("qstick", 202631),
        ("soldiers", 202633),
        ("ldnny", 202607),
        ("londonny", 202607),
        ("rangefilter", 202617),
    )
    for token, mg in comment_hints:
        if token in low:
            return mg
    return 0


def _normalize_direction(raw: str) -> str | None:
    low = raw.strip().lower()
    if low in ("buy", "long", "买", "多", "做多"):
        return "BUY"
    if low in ("sell", "short", "卖", "空", "做空"):
        return "SELL"
    return None


def _pick_cell(row: list[str], col_map: dict[str, int], key: str) -> str:
    idx = col_map.get(key)
    if idx is None or idx >= len(row):
        return ""
    return row[idx].strip()


def _parse_html_positions(
    text: str,
    broker_utc_offset_hours: int,
) -> list[dict[str, Any]]:
    parser = _SimpleTableParser()
    parser.feed(text)

    records: list[dict[str, Any]] = []
    in_positions = False
    header_map: dict[str, int] = {}

    for row in parser.rows:
        joined = " ".join(row).lower()
        if len(row) <= 3:
            if any(k in joined for k in ("positions", "持仓", "closed transactions", "已平仓")):
                in_positions = True
                header_map = {}
                continue
            if in_positions and any(
                k in joined for k in ("orders", "deals", "订单", "成交", "results", "balance")
            ):
                in_positions = False
                continue

        # Detect header row dynamically (works even if section banner wasn't isolated)
        low_cells = [c.strip().lower() for c in row]
        if ("symbol" in low_cells or "交易品种" in low_cells or "品种" in low_cells) and (
            "profit" in low_cells or "获利" in low_cells or "盈亏" in low_cells
        ):
            in_positions = True
            header_map = {}
            time_cols: list[int] = []
            price_cols: list[int] = []
            for idx, col in enumerate(low_cells):
                if col in ("time", "open time", "时间", "开仓时间"):
                    time_cols.append(idx)
                elif col in ("close time", "平仓时间"):
                    header_map["close_time"] = idx
                elif col in ("position", "ticket", "order", "订单", "仓位"):
                    header_map.setdefault("ticket", idx)
                elif col in ("symbol", "交易品种", "品种"):
                    header_map["symbol"] = idx
                elif col in ("type", "类型", "方向"):
                    header_map["direction"] = idx
                elif col in ("volume", "lots", "交易量", "手数"):
                    header_map["volume"] = idx
                elif col in ("price", "open price", "价位", "开仓价"):
                    price_cols.append(idx)
                elif col in ("close price", "平仓价"):
                    header_map["close_price"] = idx
                elif col in ("commission", "手续费"):
                    header_map["commission"] = idx
                elif col in ("swap", "库存费", "隔夜息"):
                    header_map["swap"] = idx
                elif col in ("profit", "获利", "盈亏"):
                    header_map["profit"] = idx
                elif col in ("magic", "魔术号"):
                    header_map["magic"] = idx
                elif col in ("comment", "注释", "备注"):
                    header_map["comment"] = idx
            if time_cols:
                header_map["open_time"] = time_cols[0]
                if "close_time" not in header_map and len(time_cols) >= 2:
                    header_map["close_time"] = time_cols[1]
            if price_cols:
                header_map["open_price"] = price_cols[0]
                if "close_price" not in header_map and len(price_cols) >= 2:
                    header_map["close_price"] = price_cols[1]
            continue

        if not in_positions or not header_map:
            continue

        direction = _normalize_direction(_pick_cell(row, header_map, "direction"))
        if direction is None:
            continue
        open_dt = _parse_mt5_datetime(_pick_cell(row, header_map, "open_time"), broker_utc_offset_hours)
        close_dt = _parse_mt5_datetime(_pick_cell(row, header_map, "close_time"), broker_utc_offset_hours) or open_dt
        if open_dt is None or close_dt is None:
            continue
        symbol = _pick_cell(row, header_map, "symbol")
        if not symbol:
            continue
        vol = _parse_float(_pick_cell(row, header_map, "volume"))
        if vol <= 0:
            continue

        records.append(
            {
                "ticket": _pick_cell(row, header_map, "ticket") or str(len(records) + 1),
                "symbol": symbol,
                "direction": direction,
                "volume_lots": vol,
                "open_time_utc": open_dt,
                "close_time_utc": close_dt,
                "open_price": _parse_float(_pick_cell(row, header_map, "open_price")),
                "close_price": _parse_float(_pick_cell(row, header_map, "close_price")),
                "commission_usd": _parse_float(_pick_cell(row, header_map, "commission")),
                "swap_usd": _parse_float(_pick_cell(row, header_map, "swap")),
                "profit_usd": _parse_float(_pick_cell(row, header_map, "profit")),
                "magic_raw": _pick_cell(row, header_map, "magic"),
                "comment": _pick_cell(row, header_map, "comment"),
            }
        )

    return records


def _parse_csv_positions(
    text: str,
    broker_utc_offset_hours: int,
) -> list[dict[str, Any]]:
    header = next((line for line in text.splitlines() if line.strip()), "")
    try:
        delimiter = csv.Sniffer().sniff(header, delimiters=",;\t").delimiter
    except csv.Error:
        return []
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [r for r in reader if any(c.strip() for c in r)]
    if len(rows) < 2:
        return []

    headers = [c.strip().lower() for c in rows[0]]
    col_map: dict[str, int] = {}
    time_cols: list[int] = []
    price_cols: list[int] = []
    for idx, h in enumerate(headers):
        if h in ("ticket", "position", "order", "id", "订单", "仓位"):
            col_map.setdefault("ticket", idx)
        elif h in ("symbol", "instrument", "交易品种", "品种"):
            col_map["symbol"] = idx
        elif h in ("type", "direction", "side", "类型", "方向"):
            col_map["direction"] = idx
        elif h in ("volume", "lots", "size", "手数", "交易量"):
            col_map["volume"] = idx
        elif h in ("open_time", "open time", "entry_time", "time", "开仓时间", "时间"):
            time_cols.append(idx)
        elif h in ("close_time", "close time", "exit_time", "平仓时间"):
            col_map["close_time"] = idx
        elif h in ("open_price", "open price", "entry_price", "price", "开仓价", "价位"):
            price_cols.append(idx)
        elif h in ("close_price", "close price", "exit_price", "平仓价"):
            col_map["close_price"] = idx
        elif h in ("commission", "comm", "手续费"):
            col_map["commission"] = idx
        elif h in ("swap", "隔夜息", "库存费"):
            col_map["swap"] = idx
        elif h in ("profit", "pnl", "net_pnl", "获利", "盈亏"):
            col_map["profit"] = idx
        elif h in ("magic", "magic_number", "魔术号"):
            col_map["magic"] = idx
        elif h in ("comment", "note", "备注", "注释"):
            col_map["comment"] = idx

    if time_cols:
        col_map["open_time"] = time_cols[0]
        if "close_time" not in col_map and len(time_cols) >= 2:
            col_map["close_time"] = time_cols[1]
    if price_cols:
        col_map["open_price"] = price_cols[0]
        if "close_price" not in col_map and len(price_cols) >= 2:
            col_map["close_price"] = price_cols[1]

    records: list[dict[str, Any]] = []
    for row in rows[1:]:
        direction = _normalize_direction(_pick_cell(row, col_map, "direction"))
        if direction is None:
            continue
        open_dt = _parse_mt5_datetime(_pick_cell(row, col_map, "open_time"), broker_utc_offset_hours)
        close_dt = _parse_mt5_datetime(_pick_cell(row, col_map, "close_time"), broker_utc_offset_hours) or open_dt
        if open_dt is None or close_dt is None:
            continue
        vol = _parse_float(_pick_cell(row, col_map, "volume"))
        if vol <= 0:
            continue
        records.append(
            {
                "ticket": _pick_cell(row, col_map, "ticket") or str(len(records) + 1),
                "symbol": _pick_cell(row, col_map, "symbol") or "XAUUSD",
                "direction": direction,
                "volume_lots": vol,
                "open_time_utc": open_dt,
                "close_time_utc": close_dt,
                "open_price": _parse_float(_pick_cell(row, col_map, "open_price")),
                "close_price": _parse_float(_pick_cell(row, col_map, "close_price")),
                "commission_usd": _parse_float(_pick_cell(row, col_map, "commission")),
                "swap_usd": _parse_float(_pick_cell(row, col_map, "swap")),
                "profit_usd": _parse_float(_pick_cell(row, col_map, "profit")),
                "magic_raw": _pick_cell(row, col_map, "magic"),
                "comment": _pick_cell(row, col_map, "comment"),
            }
        )
    return records


def _summarize_bucket(key: str, label: str, items: list[JournalTradeItem]) -> JournalBucketStats:
    n = len(items)
    wins = sum(1 for t in items if t.net_pnl_usd > 0)
    losses = sum(1 for t in items if t.net_pnl_usd < 0)
    net = sum(t.net_pnl_usd for t in items)
    gp = sum(t.net_pnl_usd for t in items if t.net_pnl_usd > 0)
    gl = abs(sum(t.net_pnl_usd for t in items if t.net_pnl_usd < 0))
    pf = round(gp / gl, 2) if gl > 1e-6 else (99.0 if gp > 0 else None)
    avg_hold = sum(t.holding_hours for t in items) / n if n > 0 else 0.0
    return JournalBucketStats(
        key=key,
        label=label,
        trades=n,
        wins=wins,
        losses=losses,
        win_rate_pct=round((wins / n) * 100.0, 1) if n > 0 else 0.0,
        net_pnl_usd=round(net, 2),
        avg_pnl_usd=round(net / n, 2) if n > 0 else 0.0,
        profit_factor=pf,
        avg_holding_hours=round(avg_hold, 1),
    )


def analyze_mt5_statement(
    content_base64: str,
    filename: str,
    ea_metadata: dict[str, dict[str, Any]],
    broker_utc_offset_hours: int = 2,
) -> JournalAnalysisResponse:
    """Decode an MT5 HTML/CSV account history file and compute full attribution diagnostics."""
    try:
        raw_bytes = base64.b64decode(content_base64)
    except Exception as exc:
        raise ValueError(f"账单内容 Base64 解码失败: {exc}") from exc

    text = _decode_bytes(raw_bytes)
    low_head = text[:2000].lower()
    is_html = filename.lower().endswith((".html", ".htm")) or "<table" in low_head or "<html" in low_head
    raw_records = (
        _parse_html_positions(text, broker_utc_offset_hours)
        if is_html
        else _parse_csv_positions(text, broker_utc_offset_hours)
    )
    if not raw_records:
        raise ValueError(
            "未识别到有效平仓交易记录。请在 MT5「账户历史 → 右键报告 → HTML」或导出含 Time/Symbol/Type/Volume/Profit 列的 CSV。"
        )
    return _build_journal_response(raw_records, filename, ea_metadata, broker_utc_offset_hours)


def _build_journal_response(
    raw_records: list[dict[str, Any]],
    filename: str,
    ea_metadata: dict[str, dict[str, Any]],
    broker_utc_offset_hours: int,
) -> JournalAnalysisResponse:
    magic_map = _build_magic_lookup(ea_metadata)
    trades: list[JournalTradeItem] = []

    for rec in raw_records:
        open_dt: datetime = rec["open_time_utc"]
        close_dt: datetime = rec["close_time_utc"]
        magic = _infer_magic(str(rec.get("magic_raw", "")), str(rec.get("comment", "")))
        if magic in magic_map:
            sid, sname = magic_map[magic]
            is_manual = False
        elif magic > 0:
            sid, sname = None, f"其他 EA (Magic {magic})"
            is_manual = False
        else:
            sid, sname = None, "手动干预 / 人工单"
            is_manual = True

        comm = float(rec["commission_usd"])
        swap = float(rec["swap_usd"])
        prof = float(rec["profit_usd"])
        net_pnl = round(prof + comm + swap, 2)
        hold_h = max(0.0, (close_dt - open_dt).total_seconds() / 3600.0)
        _sess_key, sess_label = _session_bucket_bjt(open_dt)

        monday_open = is_monday_open_blackout(open_dt, "XAU", blackout_minutes=60)
        mg_level, _mg_title, _mg_det, mg_events, mg_alerts = evaluate_macro_guard(
            open_dt, "XAU", monday_open_active=monday_open, include_live_cache=False
        )
        macro_title = ""
        if mg_alerts:
            macro_title = mg_alerts[0].title
        elif mg_level != "GREEN" and mg_events:
            macro_title = mg_events[0].title

        trades.append(
            JournalTradeItem(
                ticket=str(rec["ticket"]),
                symbol=str(rec["symbol"]),
                direction=rec["direction"],
                volume_lots=round(float(rec["volume_lots"]), 3),
                open_time_utc=open_dt,
                close_time_utc=close_dt,
                open_price=round(float(rec["open_price"]), 2),
                close_price=round(float(rec["close_price"]), 2),
                commission_usd=round(comm, 2),
                swap_usd=round(swap, 2),
                profit_usd=round(prof, 2),
                net_pnl_usd=net_pnl,
                magic=magic,
                is_manual=is_manual,
                strategy_id=sid,
                strategy_name=sname,
                comment=str(rec.get("comment", "")),
                holding_hours=round(hold_h, 1),
                session_label=sess_label,
                macro_guard_level=mg_level,
                macro_event_title=macro_title,
            )
        )

    trades.sort(key=lambda t: t.close_time_utc)
    n = len(trades)
    wins = sum(1 for t in trades if t.net_pnl_usd > 0)
    losses = sum(1 for t in trades if t.net_pnl_usd < 0)
    gross_profit = sum(t.net_pnl_usd for t in trades if t.net_pnl_usd > 0)
    gross_loss = abs(sum(t.net_pnl_usd for t in trades if t.net_pnl_usd < 0))
    net_total = sum(t.net_pnl_usd for t in trades)
    tot_comm = sum(t.commission_usd for t in trades)
    tot_swap = sum(t.swap_usd for t in trades)
    pf = round(gross_profit / gross_loss, 2) if gross_loss > 1e-6 else (99.0 if gross_profit > 0 else None)

    # Equity curve, max drawdown & consecutive losses
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    cur_consec = 0
    max_consec = 0
    curve: list[JournalCurvePoint] = []
    for idx, t in enumerate(trades, start=1):
        cum = round(cum + t.net_pnl_usd, 2)
        if cum > peak:
            peak = cum
        dd = round(peak - cum, 2)
        if dd > max_dd:
            max_dd = dd
        if t.net_pnl_usd < 0:
            cur_consec += 1
            max_consec = max(max_consec, cur_consec)
        elif t.net_pnl_usd > 0:
            cur_consec = 0
        curve.append(
            JournalCurvePoint(
                index=idx,
                close_time_utc=t.close_time_utc,
                cumulative_pnl_usd=cum,
                drawdown_usd=dd,
                trade_pnl_usd=t.net_pnl_usd,
                label=f"{t.strategy_name} ({t.direction} {t.volume_lots}手)",
            )
        )

    # Attribution 1: EA vs Manual
    ea_items = [t for t in trades if not t.is_manual]
    man_items = [t for t in trades if t.is_manual]
    ea_vs_manual = [
        _summarize_bucket("ea", "🤖 EA 自动执行单", ea_items),
        _summarize_bucket("manual", "✋ 人工手动单 (Magic=0)", man_items),
    ]

    # Attribution 2: By Strategy / Magic
    by_strat_map: dict[str, tuple[str, list[JournalTradeItem]]] = {}
    for t in trades:
        k = f"magic_{t.magic}" if t.magic > 0 else "manual"
        lbl = f"{t.strategy_name} (#{t.magic})" if t.magic > 0 else "手动干预 / 人工单"
        by_strat_map.setdefault(k, (lbl, []))[1].append(t)
    by_strategy = sorted(
        [_summarize_bucket(k, lbl, grp) for k, (lbl, grp) in by_strat_map.items()],
        key=lambda b: b.net_pnl_usd,
        reverse=True,
    )

    # Attribution 3: By Session (Beijing time)
    sess_order = [
        ("asia", "亚盘 (06:00–14:00 BJT)"),
        ("europe", "欧盘 (14:00–20:00 BJT)"),
        ("us_core", "美盘主力 (20:00–02:00 BJT)"),
        ("late_us", "尾盘清晨 (02:00–06:00 BJT)"),
    ]
    by_session = [
        _summarize_bucket(sk, slbl, [t for t in trades if t.session_label == slbl])
        for sk, slbl in sess_order
    ]

    # Attribution 4: By Macro Guard level at entry
    macro_order = [
        ("GREEN", "🟢 绿灯常规窗口开仓"),
        ("YELLOW", "🟡 黄灯预警窗口开仓 (数据前 1–4h)"),
        ("RED", "🔴 红灯核弹窗口开仓 (数据前后 1h)"),
    ]
    by_macro = [
        _summarize_bucket(mk, mlbl, [t for t in trades if t.macro_guard_level == mk])
        for mk, mlbl in macro_order
    ]

    # Auto-generated diagnostic takeaways
    takeaways: list[str] = []
    if ea_items and man_items:
        ea_net = sum(t.net_pnl_usd for t in ea_items)
        man_net = sum(t.net_pnl_usd for t in man_items)
        if man_net < 0 < ea_net:
            takeaways.append(
                f"核心诊断：EA 自动单净赚 ${ea_net:+,.0f}（{len(ea_items)}笔），但人工手动单拖累 ${man_net:+,.0f}（{len(man_items)}笔），停止盘中手工插手即可立刻转正/增厚利润。"
            )
        elif man_net < 0:
            takeaways.append(
                f"人工单共 {len(man_items)} 笔净亏 ${man_net:+,.0f}，建议严格改用右侧防重仓计算器控手数并挂硬止损。"
            )

    risky_macro = [t for t in trades if t.macro_guard_level in ("RED", "YELLOW")]
    if risky_macro:
        rm_net = sum(t.net_pnl_usd for t in risky_macro)
        if rm_net < 0:
            takeaways.append(
                f"宏观踩雷归因：在非农/CPI/FOMC 红黄灯窗口内开了 {len(risky_macro)} 笔单，合计亏损 ${rm_net:+,.0f}；严格避开核弹窗口可直接省下这笔回撤。"
            )
        else:
            takeaways.append(
                f"宏观窗口内共开仓 {len(risky_macro)} 笔（净盈亏 ${rm_net:+,.0f}），但高危数据滑点随机性极大，仍建议保持红灯禁开仓纪律。"
            )

    worst_sess = min((b for b in by_session if b.trades > 0), key=lambda b: b.net_pnl_usd, default=None)
    best_sess = max((b for b in by_session if b.trades > 0), key=lambda b: b.net_pnl_usd, default=None)
    if worst_sess and worst_sess.net_pnl_usd < 0:
        takeaways.append(
            f"时段漏损：{worst_sess.label}表现最弱（{worst_sess.trades}笔，胜率 {worst_sess.win_rate_pct:.0f}%，净亏 ${worst_sess.net_pnl_usd:+,.0f}），重点复盘该时段是否频繁地板追单。"
        )
    if best_sess and best_sess.net_pnl_usd > 0:
        takeaways.append(
            f"优势时段：{best_sess.label}盈利最强（{best_sess.trades}笔，胜率 {best_sess.win_rate_pct:.0f}%，净赚 ${best_sess.net_pnl_usd:+,.0f}），应把主力精力集中在此窗口。"
        )
    if abs(tot_comm + tot_swap) > 0 and net_total != 0:
        takeaways.append(
            f"摩擦成本统计：手续费 ${tot_comm:,.1f} + 隔夜息 ${tot_swap:,.1f} = ${tot_comm + tot_swap:,.1f}，平均持仓 {sum(t.holding_hours for t in trades)/n:.1f} 小时。"
        )

    return JournalAnalysisResponse(
        filename=filename,
        broker_utc_offset_hours=broker_utc_offset_hours,
        total_trades=n,
        wins=wins,
        losses=losses,
        win_rate_pct=round((wins / n) * 100.0, 1) if n > 0 else 0.0,
        net_pnl_usd=round(net_total, 2),
        gross_profit_usd=round(gross_profit, 2),
        gross_loss_usd=round(gross_loss, 2),
        total_commission_usd=round(tot_comm, 2),
        total_swap_usd=round(tot_swap, 2),
        profit_factor=pf,
        expectancy_usd=round(net_total / n, 2) if n > 0 else 0.0,
        max_drawdown_usd=round(max_dd, 2),
        max_consecutive_losses=max_consec,
        avg_holding_hours=round(sum(t.holding_hours for t in trades) / n, 1) if n > 0 else 0.0,
        ea_vs_manual=ea_vs_manual,
        by_strategy=by_strategy,
        by_session=by_session,
        by_macro_guard=by_macro,
        equity_curve=curve,
        takeaways=takeaways[:5],
        trades=list(reversed(trades)),
    )


def build_sample_journal_report(ea_metadata: dict[str, dict[str, Any]]) -> JournalAnalysisResponse:
    """Return a realistic multi-strategy + manual-intervention demo report for instant exploration."""
    sample_rows: list[dict[str, Any]] = [
        {
            "ticket": "880101", "symbol": "XAUUSD", "direction": "BUY", "volume_lots": 0.04,
            "open_time_utc": datetime(2026, 11, 18, 2, 0, tzinfo=UTC),
            "close_time_utc": datetime(2026, 11, 20, 15, 0, tzinfo=UTC),
            "open_price": 3512.4, "close_price": 3598.2, "commission_usd": -2.8, "swap_usd": -3.6,
            "profit_usd": 343.2, "magic_raw": "202641", "comment": "AuLab First2hIB 202641",
        },
        {
            "ticket": "880102", "symbol": "XAUUSD", "direction": "BUY", "volume_lots": 0.04,
            "open_time_utc": datetime(2026, 11, 19, 9, 0, tzinfo=UTC),
            "close_time_utc": datetime(2026, 11, 24, 14, 0, tzinfo=UTC),
            "open_price": 3538.0, "close_price": 3646.5, "commission_usd": -2.8, "swap_usd": -7.2,
            "profit_usd": 434.0, "magic_raw": "202607", "comment": "AuLab LdnNy 202607",
        },
        {
            "ticket": "880103", "symbol": "XAUUSD", "direction": "SELL", "volume_lots": 0.04,
            "open_time_utc": datetime(2026, 11, 25, 13, 0, tzinfo=UTC),
            "close_time_utc": datetime(2026, 11, 26, 16, 0, tzinfo=UTC),
            "open_price": 3628.0, "close_price": 3655.0, "commission_usd": -2.8, "swap_usd": -1.4,
            "profit_usd": -108.0, "magic_raw": "202631", "comment": "AuLab Qstick 202631",
        },
        {
            "ticket": "880104", "symbol": "XAUUSD", "direction": "BUY", "volume_lots": 0.04,
            "open_time_utc": datetime(2026, 11, 27, 8, 0, tzinfo=UTC),
            "close_time_utc": datetime(2026, 12, 1, 17, 0, tzinfo=UTC),
            "open_price": 3610.5, "close_price": 3688.0, "commission_usd": -2.8, "swap_usd": -5.1,
            "profit_usd": 310.0, "magic_raw": "202633", "comment": "AuLab Soldiers 202633",
        },
        {
            "ticket": "880105", "symbol": "XAUUSD", "direction": "BUY", "volume_lots": 0.04,
            "open_time_utc": datetime(2026, 12, 1, 14, 0, tzinfo=UTC),
            "close_time_utc": datetime(2026, 12, 3, 10, 0, tzinfo=UTC),
            "open_price": 3670.0, "close_price": 3648.5, "commission_usd": -2.8, "swap_usd": -2.4,
            "profit_usd": -86.0, "magic_raw": "202617", "comment": "AuLab RangeFilter 202617",
        },
        {
            "ticket": "880106", "symbol": "XAUUSD", "direction": "SELL", "volume_lots": 0.03,
            "open_time_utc": datetime(2026, 12, 4, 6, 0, tzinfo=UTC),
            "close_time_utc": datetime(2026, 12, 4, 13, 35, tzinfo=UTC),
            "open_price": 3674.0, "close_price": 3662.0, "commission_usd": -2.1, "swap_usd": 0.0,
            "profit_usd": 36.0, "magic_raw": "202641", "comment": "AuLab First2hIB 202641",
        },
        # Realistic Friday Dec 4 18:00 BJT (10:00 UTC, YELLOW NFP window!) manual short that got squeezed at 21:30 NFP
        {
            "ticket": "880107", "symbol": "XAUUSD", "direction": "SELL", "volume_lots": 0.10,
            "open_time_utc": datetime(2026, 12, 4, 10, 0, tzinfo=UTC),
            "close_time_utc": datetime(2026, 12, 4, 14, 10, tzinfo=UTC),
            "open_price": 3642.0, "close_price": 3716.0, "commission_usd": -7.0, "swap_usd": 0.0,
            "profit_usd": -740.0, "magic_raw": "0", "comment": "manual follow short before NFP",
        },
        {
            "ticket": "880108", "symbol": "XAUUSD", "direction": "BUY", "volume_lots": 0.04,
            "open_time_utc": datetime(2026, 12, 4, 15, 0, tzinfo=UTC),
            "close_time_utc": datetime(2026, 12, 4, 21, 0, tzinfo=UTC),
            "open_price": 3726.0, "close_price": 3786.0, "commission_usd": -2.8, "swap_usd": 0.0,
            "profit_usd": 240.0, "magic_raw": "202607", "comment": "AuLab LdnNy 202607",
        },
    ]
    return _build_journal_response(
        sample_rows,
        filename="示例账单_202611_12_MT5复盘演示.html",
        ea_metadata=ea_metadata,
        broker_utc_offset_hours=2,
    )
