"""Offline tests for Telegram proactive macro group alerts & MT5 Trade Journal reconciliation."""

import base64
import json
from datetime import UTC, datetime
from pathlib import Path

from aulab.api.routes import _EA_METADATA
from aulab.config import Settings
from aulab.db.state import TelegramAlertConfigRow, init_state_store
from aulab.domain import MonitorMacroEvent
from aulab.engine.telegram_notifier import (
    check_and_notify_once,
    format_telegram_macro_alert,
)
from aulab.engine.trade_journal import analyze_mt5_statement, build_sample_journal_report


def test_proactive_macro_group_alert_fires_once_and_dedups(
    tmp_path: Path, monkeypatch
) -> None:
    db_file = tmp_path / "state.db"
    cfg = Settings(use_sqlite_state=True, sqlite_path=str(db_file))
    store = init_state_store(cfg)
    assert store.is_sqlite is True

    with store.session() as db:
        db.add(
            TelegramAlertConfigRow(
                id="default",
                enabled=True,
                bot_token="123456:FAKE_TOKEN",
                chat_id="111111",
                watches_json="[]",  # Zero strategy watches — macro group alerts still fire!
                macro_config_json=json.dumps(
                    {
                        "macro_alerts_enabled": True,
                        "macro_chat_id": "-100999888777",
                        "macro_yellow_enabled": True,
                        "macro_red_enabled": True,
                    }
                ),
            )
        )
        db.commit()

    sent_calls: list[tuple[str, str, str]] = []

    def _fake_send(token: str, chat_id: str, text: str, timeout: float = 10.0) -> None:
        sent_calls.append((token, chat_id, text))

    monkeypatch.setattr("aulab.engine.telegram_notifier.send_telegram_message", _fake_send)

    # Friday 2026-12-04 18:00 BJT (10:00 UTC) -> 3.5h before NFP -> YELLOW alert to group!
    ts_yellow = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
    assert check_and_notify_once(store, cfg, now_utc=ts_yellow) == 1
    assert len(sent_calls) == 1
    assert sent_calls[0][1] == "-100999888777"
    assert "黄金宏观黄灯" in sent_calls[0][2]
    assert "非农" in sent_calls[0][2]

    # Polling again in same YELLOW window must NOT duplicate
    assert check_and_notify_once(store, cfg, now_utc=datetime(2026, 12, 4, 10, 5, tzinfo=UTC)) == 0
    assert len(sent_calls) == 1

    # Escalating into RED window (20:45 BJT = 12:45 UTC) fires RED alert once!
    assert check_and_notify_once(store, cfg, now_utc=datetime(2026, 12, 4, 12, 45, tzinfo=UTC)) == 1
    assert len(sent_calls) == 2
    assert "黄金核弹红灯" in sent_calls[1][2]


def test_format_telegram_macro_alert_includes_forecast_and_previous() -> None:
    ev = MonitorMacroEvent(
        code="US_FOMC",
        impact="CRITICAL",
        title="美联储联邦基金利率决议",
        release_time_utc=datetime(2026, 12, 9, 19, 0, tzinfo=UTC),
        minutes_until=180,
        guard_level="YELLOW",
        guidance="距 FOMC 不足 4 小时，严禁重仓追单。",
        forecast="4.25%",
        previous="4.00%",
        source="live_sync",
    )
    txt = format_telegram_macro_alert(ev, is_test=True)
    assert "测试预览" in txt
    assert "4.25%" in txt
    assert "4.00%" in txt


def test_mt5_journal_parses_utf16_html_and_csv_with_macro_attribution() -> None:
    html_report = """
    <html><body><table>
      <tr><th colspan="12">Positions</th></tr>
      <tr>
        <th>Time</th><th>Position</th><th>Symbol</th><th>Type</th><th>Volume</th>
        <th>Price</th><th>S / L</th><th>T / P</th><th>Time</th><th>Price</th>
        <th>Commission</th><th>Swap</th><th>Profit</th><th>Comment</th>
      </tr>
      <tr>
        <td>2026.12.01 10:00:00</td><td>9001</td><td>XAUUSD</td><td>buy</td><td>0.04</td>
        <td>3610.00</td><td>3550.00</td><td>0.00</td><td>2026.12.02 15:00:00</td><td>3675.00</td>
        <td>-2.80</td><td>-2.00</td><td>260.00</td><td>AuLab First2h 202641</td>
      </tr>
      <tr>
        <td>2026.12.04 12:00:00</td><td>9002</td><td>XAUUSD</td><td>sell</td><td>0.10</td>
        <td>3642.00</td><td>0.00</td><td>0.00</td><td>2026.12.04 16:00:00</td><td>3712.00</td>
        <td>-7.00</td><td>0.00</td><td>-700.00</td><td>manual follow</td>
      </tr>
    </table></body></html>
    """
    b64_html = base64.b64encode(html_report.encode("utf-16")).decode("ascii")
    res = analyze_mt5_statement(b64_html, "ReportHistory-123.html", _EA_METADATA, broker_utc_offset_hours=2)
    assert res.total_trades == 2
    assert res.wins == 1 and res.losses == 1
    assert res.net_pnl_usd == -451.8

    ea_bucket = next(b for b in res.ea_vs_manual if b.key == "ea")
    man_bucket = next(b for b in res.ea_vs_manual if b.key == "manual")
    assert ea_bucket.trades == 1 and ea_bucket.net_pnl_usd == 255.2
    assert man_bucket.trades == 1 and man_bucket.net_pnl_usd == -707.0

    # 2026-12-04 12:00 broker (UTC+2) == 10:00 UTC == 18:00 BJT (3.5h before NFP -> YELLOW!)
    man_trade = next(t for t in res.trades if t.is_manual)
    assert man_trade.macro_guard_level == "YELLOW"
    assert any("人工手动单" in line for line in res.takeaways)
    assert any("宏观踩雷" in line for line in res.takeaways)

    # Also test CSV parsing
    csv_text = (
        "Ticket,Symbol,Type,Volume,Open Time,Close Time,Open Price,Close Price,Commission,Swap,Profit,Magic\n"
        "7001,XAUUSD,buy,0.04,2026-11-20 10:00:00,2026-11-21 15:00:00,3550,3600,-2.0,-1.0,200,202607\n"
    )
    res_csv = analyze_mt5_statement(
        base64.b64encode(csv_text.encode("utf-8")).decode("ascii"),
        "trades.csv",
        _EA_METADATA,
        broker_utc_offset_hours=2,
    )
    assert res_csv.total_trades == 1
    assert res_csv.trades[0].magic == 202607
    assert res_csv.trades[0].is_manual is False

    # Sample report sanity
    sample = build_sample_journal_report(_EA_METADATA)
    assert sample.total_trades >= 6
    assert len(sample.equity_curve) == sample.total_trades


def test_mt5_journal_prioritizes_explicit_magic_and_preserves_localized_values() -> None:
    csv_text = (
        "Ticket;Symbol;Type;Volume;Open Time;Close Time;Open Price;Close Price;Commission;Swap;Profit;Magic;Comment\n"
        "9007199254740993;XAUUSD;buy;1,25;2026-11-20 10:00:00;2026-11-20 11:00:00;"
        "1.234,56;1,234.56;(12.50);1,25;1.234,56;884422;retry 202671\n"
        "0009007199254740994;XAUUSD;sell;0,50;2026-11-20 11:00:00;2026-11-20 12:00:00;"
        "1,234.56;1.234,56;0;0;0;0;retry 202671\n"
        "9007199254740995;XAUUSD;sell;0,50;2026-11-20 12:00:00;2026-11-20 13:00:00;"
        "1,234.56;1.234,56;0;0;0;;retry 202671\n"
    )
    res = analyze_mt5_statement(base64.b64encode(csv_text.encode()).decode(), "trades.csv", _EA_METADATA)

    assert [trade.ticket for trade in res.trades] == [
        "9007199254740995", "0009007199254740994", "9007199254740993",
    ]
    first = res.trades[-1]
    assert first.magic == 884422
    assert first.volume_lots == 1.25
    assert first.open_price == first.close_price == first.profit_usd == 1234.56
    assert first.commission_usd == -12.50
    assert first.swap_usd == 1.25
    assert first.net_pnl_usd == 1223.31
    assert [trade.magic for trade in res.trades[:2]] == [202671, 202671]
