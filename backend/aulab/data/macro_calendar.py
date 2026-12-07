"""Deterministic + live-synced DST-aware Gold macro event calendar & Red/Yellow guard.

Combines two complementary layers so the system works both online and offline:
1. Deterministic built-in schedule (2025-2027 FOMC/CPI + monthly NFP/PCE + weekly Claims):
   guarantees zero blank screens and accurate 60-day forward visibility even offline.
2. Periodic live sync from ForexFactory's free public weekly JSON feed (every 6 hours +
   manual refresh button), persisted locally to disk so unscheduled Fed speeches, PPI,
   Retail Sales, ADP, holiday reschedules, and Forecast/Previous numbers enrich the
   near-term timeline and live guard windows.
"""

from __future__ import annotations

import asyncio
import calendar
import json
import logging
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from aulab.domain import (
    InstrumentCode,
    MacroCalendarResponse,
    MacroEventCode,
    MacroGuardLevel,
    MacroTimelineEvent,
    MonitorMacroEvent,
    MonitorRiskAlert,
)

logger = logging.getLogger(__name__)
_NY_TZ = ZoneInfo("America/New_York")
_SH_TZ = ZoneInfo("Asia/Shanghai")

AUTO_SYNC_INTERVAL_HOURS = 6
_FF_URLS: tuple[str, ...] = (
    "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
    "https://nfs.faireconomy.media/ff_calendar_nextweek.json",
)
_CACHE_LOCK = threading.Lock()
_CACHE_FILE = Path(__file__).resolve().parents[2] / ".aulab_macro_calendar_cache.json"
_LIVE_CACHE_LOADED = False
_LIVE_SYNCED_AT: datetime | None = None
_LIVE_SYNC_ERROR: str | None = None
_LIVE_EVENTS: list[dict[str, Any]] = []

# Official Federal Reserve scheduled FOMC statement dates (14:00 America/New_York).
_FOMC_DATES: tuple[date, ...] = (
    # 2025
    date(2025, 1, 29),
    date(2025, 3, 19),
    date(2025, 5, 7),
    date(2025, 6, 18),
    date(2025, 7, 30),
    date(2025, 9, 17),
    date(2025, 10, 29),
    date(2025, 12, 10),
    # 2026
    date(2026, 1, 28),
    date(2026, 3, 18),
    date(2026, 4, 29),
    date(2026, 6, 17),
    date(2026, 7, 29),
    date(2026, 9, 16),
    date(2026, 10, 28),
    date(2026, 12, 9),
    # 2027
    date(2027, 1, 27),
    date(2027, 3, 17),
    date(2027, 4, 28),
    date(2027, 6, 16),
    date(2027, 7, 28),
    date(2027, 9, 22),
    date(2027, 11, 3),
    date(2027, 12, 15),
)

# Official BLS US CPI release dates (08:30 America/New_York).
_CPI_DATES: tuple[date, ...] = (
    # 2025
    date(2025, 1, 15),
    date(2025, 2, 12),
    date(2025, 3, 12),
    date(2025, 4, 10),
    date(2025, 5, 13),
    date(2025, 6, 11),
    date(2025, 7, 15),
    date(2025, 8, 12),
    date(2025, 9, 11),
    date(2025, 10, 15),
    date(2025, 11, 13),
    date(2025, 12, 10),
    # 2026
    date(2026, 1, 13),
    date(2026, 2, 11),
    date(2026, 3, 11),
    date(2026, 4, 10),
    date(2026, 5, 12),
    date(2026, 6, 10),
    date(2026, 7, 14),
    date(2026, 8, 12),
    date(2026, 9, 11),
    date(2026, 10, 14),
    date(2026, 11, 12),
    date(2026, 12, 10),
    # 2027
    date(2027, 1, 13),
    date(2027, 2, 10),
    date(2027, 3, 10),
    date(2027, 4, 13),
    date(2027, 5, 12),
    date(2027, 6, 10),
    date(2027, 7, 14),
    date(2027, 8, 11),
    date(2027, 9, 14),
    date(2027, 10, 13),
    date(2027, 11, 10),
    date(2027, 12, 10),
)


@dataclass(frozen=True)
class _ScheduledEvent:
    code: MacroEventCode
    impact: str  # "CRITICAL" | "HIGH" | "MEDIUM"
    title: str
    raw_title: str
    release_utc: datetime
    red_before_min: int
    red_after_min: int
    yellow_before_min: int
    guidance_red: str
    guidance_yellow: str
    guidance_green: str
    gold_impact_note: str
    forecast: str = ""
    previous: str = ""
    source: str = "builtin"  # "live_sync" | "builtin"


def _ny_to_utc(d: date, hour: int, minute: int) -> datetime:
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=_NY_TZ).astimezone(UTC)


def _first_friday(year: int, month: int) -> date:
    first_wd, _ = calendar.monthrange(year, month)
    offset = (4 - first_wd) % 7
    return date(year, month, 1 + offset)


def _last_friday(year: int, month: int) -> date:
    _, last_day = calendar.monthrange(year, month)
    d = date(year, month, last_day)
    offset = (d.weekday() - 4) % 7
    return d - timedelta(days=offset)


def _format_minutes_zh(minutes: int) -> str:
    if minutes <= 0:
        return "正在发布冲击中"
    if minutes < 60:
        return f"{minutes} 分钟"
    days, rem_m = divmod(minutes, 1440)
    hours, mins = divmod(rem_m, 60)
    if days > 0:
        return f"{days} 天 {hours} 小时" if hours > 0 else f"{days} 天"
    return f"{hours} 小时 {mins} 分" if mins > 0 else f"{hours} 小时"


def _classify_live_usd_event(raw_title: str, ff_impact: str) -> tuple[MacroEventCode, str, str, str]:
    """Map a ForexFactory USD event title to (code, impact, zh_title, gold_impact_note)."""
    low = raw_title.lower()
    if "non-farm employment" in low or ("nonfarm" in low and "adp" not in low):
        return (
            "US_NFP",
            "CRITICAL",
            "美国非农就业人口 (NFP)",
            "黄金头号核弹：单小时振幅常达 $50–$90，极易先反向扫损再单边爆拉。",
        )
    if "federal funds rate" in low:
        return (
            "US_FOMC",
            "CRITICAL",
            "美联储联邦基金利率决议",
            "直接重定价美债实际利率与美元，声明瞬间常引发 $40–$80 双向扫盘。",
        )
    if "fomc press conference" in low:
        return (
            "US_FOMC",
            "CRITICAL",
            "美联储 FOMC 主席发布会",
            "鲍威尔措辞常反转利率决议首波方向，发布会 45 分钟内切忌追单。",
        )
    if "fomc statement" in low or "fomc economic projections" in low or "fomc meeting minutes" in low:
        zh = (
            "美联储 FOMC 会议纪要"
            if "minutes" in low
            else ("美联储点阵图与经济预测" if "projections" in low else "美联储 FOMC 政策声明")
        )
        return (
            "US_FOMC",
            "CRITICAL",
            zh,
            "点阵图与声明措辞直接决定年内降息路径，黄金反应剧烈。",
        )
    if "core cpi m/m" in low:
        return (
            "US_CPI",
            "CRITICAL",
            "美国核心 CPI 月率",
            "美联储最盯紧的通胀分项，超预期 0.1% 即可触发黄金 $30–$60 闪动。",
        )
    if "core cpi y/y" in low:
        return (
            "US_CPI",
            "CRITICAL",
            "美国核心 CPI 年率",
            "决定通胀粘性预期，与核心月率同步决定黄金日内大方向。",
        )
    if "cpi m/m" in low:
        return (
            "US_CPI",
            "CRITICAL",
            "美国 CPI 月率",
            "整体通胀边际变化，公布瞬间易造成双向影线洗盘。",
        )
    if "cpi y/y" in low:
        return (
            "US_CPI",
            "CRITICAL",
            "美国 CPI 年率",
            "市场关注度最高的headline通胀数字，公布前后 1 小时严禁追单。",
        )
    if "core pce" in low or "pce price" in low:
        return (
            "US_PCE",
            "HIGH",
            "美国核心 PCE 物价指数",
            "美联储官方锚定通胀指标，易引发 $20–$45 快速重定价。",
        )
    if "unemployment claims" in low or "jobless claims" in low:
        return (
            "US_CLAIMS",
            "HIGH",
            "美国初请失业金人数",
            "周度高频就业风向标，美盘 20:30/21:30 常带来 $10–$25 瞬间插针。",
        )
    if "ppi" in low:
        zh = "美国核心 PPI" if "core" in low else "美国 PPI 生产者物价"
        return (
            "US_PPI",
            "HIGH",
            zh,
            "CPI 领先指标，若与 CPI 方向共振会放大黄金次日单边走势。",
        )
    if "retail sales" in low:
        zh = "美国核心零售销售" if "core" in low else "美国零售销售"
        return (
            "US_RETAIL",
            "HIGH",
            zh,
            "恐怖数据：直接冲击美债收益率，常触发美盘时段急速拉锯。",
        )
    if "adp" in low:
        return (
            "US_ADP",
            "HIGH",
            "美国 ADP 小非农就业",
            "非农前瞻指标，易提前剧透就业强弱并引发短线假突破。",
        )
    if "gdp" in low:
        return (
            "US_GDP",
            "HIGH",
            f"美国 GDP 数据（{raw_title}）",
            "反映美国经济韧性与衰退风险，影响避险与利率双主线。",
        )
    if "speaks" in low or "testifies" in low or "powell" in low:
        imp = "HIGH" if ("powell" in low or ff_impact == "High") else "MEDIUM"
        return (
            "US_FED_SPEAK",
            imp,
            f"美联储官员讲话（{raw_title}）",
            "鹰鸽表态可能突然扭转日内走势，留意盘中突发波动。",
        )
    imp = "HIGH" if ff_impact == "High" else "MEDIUM"
    return (
        "US_MACRO_DATA",
        imp,
        f"美国重要数据：{raw_title}",
        "美元与美债收益率短线催化剂，数据公布前后注意控仓。",
    )


def _live_row_to_scheduled(row: dict[str, Any]) -> _ScheduledEvent | None:
    try:
        release_utc = datetime.fromisoformat(str(row["release_time_utc"])).astimezone(UTC)
    except Exception:
        return None
    raw_title = str(row.get("raw_title") or row.get("title") or "").strip()
    ff_impact = str(row.get("ff_impact") or "High")
    code, impact, zh_title, gold_note = _classify_live_usd_event(raw_title, ff_impact)
    bj_str = release_utc.astimezone(_SH_TZ).strftime("%m-%d %H:%M")

    if impact == "CRITICAL":
        red_before, red_after, yellow_before = 60, (45 if code == "US_FOMC" else 30), 240
        g_red = f"{zh_title}（北京时间 {bj_str}）核弹红灯窗，禁开新仓，严防双向反杀。"
        g_yel = f"距{zh_title}（北京时间 {bj_str}）不足 4 小时，严禁追单或重仓硬扛。"
        g_grn = f"{zh_title} 将于北京时间 {bj_str} 公布，数据前 4 小时自动切换黄灯。"
    elif impact == "HIGH":
        red_before = 30 if code in ("US_PCE", "US_PPI", "US_RETAIL") else 0
        red_after = 20 if red_before > 0 else 0
        yellow_before = 120 if red_before > 0 else 30
        g_red = f"{zh_title}（北京时间 {bj_str}）冲击窗内禁追新仓，防范瞬间滑点。"
        g_yel = f"临近{zh_title}（北京时间 {bj_str}），建议轻仓并避开数据瞬间追突破。"
        g_grn = f"{zh_title} 将于北京时间 {bj_str} 公布。"
    else:
        red_before, red_after, yellow_before = 0, 0, 20
        g_red = ""
        g_yel = f"临近{zh_title}（北京时间 {bj_str}），留意盘中突发波动。"
        g_grn = f"{zh_title} 将于北京时间 {bj_str} 进行。"

    return _ScheduledEvent(
        code=code,
        impact=impact,
        title=zh_title,
        raw_title=raw_title,
        release_utc=release_utc,
        red_before_min=red_before,
        red_after_min=red_after,
        yellow_before_min=yellow_before,
        guidance_red=g_red,
        guidance_yellow=g_yel,
        guidance_green=g_grn,
        gold_impact_note=gold_note,
        forecast=str(row.get("forecast") or "").strip(),
        previous=str(row.get("previous") or "").strip(),
        source="live_sync",
    )


def _load_disk_cache_locked() -> None:
    global _LIVE_CACHE_LOADED, _LIVE_SYNCED_AT, _LIVE_EVENTS
    if _LIVE_CACHE_LOADED:
        return
    _LIVE_CACHE_LOADED = True
    if not _CACHE_FILE.exists():
        return
    try:
        payload = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
        synced_raw = payload.get("synced_at")
        if synced_raw:
            _LIVE_SYNCED_AT = datetime.fromisoformat(synced_raw).astimezone(UTC)
        ev_list = payload.get("events", [])
        if isinstance(ev_list, list):
            _LIVE_EVENTS = [e for e in ev_list if isinstance(e, dict)]
    except Exception as exc:
        logger.warning("Failed to load macro calendar cache: %s", exc)


def _save_disk_cache_locked() -> None:
    try:
        payload = {
            "synced_at": _LIVE_SYNCED_AT.isoformat() if _LIVE_SYNCED_AT else None,
            "events": _LIVE_EVENTS,
        }
        _CACHE_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.warning("Failed to persist macro calendar cache: %s", exc)


def sync_live_macro_calendar(timeout: float = 8.0) -> tuple[int, str | None]:
    """Fetch public USD High/Medium macro events from ForexFactory JSON and persist locally."""
    global _LIVE_CACHE_LOADED, _LIVE_SYNCED_AT, _LIVE_SYNC_ERROR, _LIVE_EVENTS

    fetched: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    errors: list[str] = []

    for url in _FF_URLS:
        req = urllib.request.Request(url, headers={"User-Agent": "AuLab/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw_items = json.loads(resp.read().decode("utf-8"))
            if not isinstance(raw_items, list):
                continue
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                if item.get("country") != "USD":
                    continue
                impact = str(item.get("impact") or "")
                if impact not in ("High", "Medium"):
                    continue
                date_str = str(item.get("date") or "").strip()
                title = str(item.get("title") or "").strip()
                if not date_str or not title:
                    continue
                try:
                    dt_utc = datetime.fromisoformat(date_str).astimezone(UTC)
                except Exception:
                    continue
                key = (title, dt_utc.isoformat())
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                fetched.append(
                    {
                        "raw_title": title,
                        "ff_impact": impact,
                        "release_time_utc": dt_utc.isoformat(),
                        "forecast": str(item.get("forecast") or "").strip(),
                        "previous": str(item.get("previous") or "").strip(),
                    }
                )
        except urllib.error.HTTPError as exc:
            # nextweek.json legitimately returns 404 until late in the week
            if exc.code != 404 or "thisweek" in url:
                errors.append(f"HTTP {exc.code} ({url.rsplit('/', 1)[-1]})")
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")

    now_utc = datetime.now(UTC)
    with _CACHE_LOCK:
        _LIVE_CACHE_LOADED = True
        if fetched:
            # Keep recent past events (up to 14 days) from prior cache + fresh upcoming events
            cutoff = now_utc - timedelta(days=14)
            merged: dict[tuple[str, str], dict[str, Any]] = {}
            for old in _LIVE_EVENTS:
                try:
                    if datetime.fromisoformat(old["release_time_utc"]).astimezone(UTC) >= cutoff:
                        merged[(old["raw_title"], old["release_time_utc"])] = old
                except Exception:
                    continue
            for row in fetched:
                merged[(row["raw_title"], row["release_time_utc"])] = row
            _LIVE_EVENTS = sorted(merged.values(), key=lambda x: x["release_time_utc"])
            _LIVE_SYNCED_AT = now_utc
            _LIVE_SYNC_ERROR = None
            _save_disk_cache_locked()
            return len(_LIVE_EVENTS), None

        err_msg = "; ".join(errors) if errors else "未获取到有效 USD 财经日历事件"
        _LIVE_SYNC_ERROR = err_msg
        return len(_LIVE_EVENTS), err_msg


def get_live_sync_status() -> tuple[datetime | None, int, str | None]:
    with _CACHE_LOCK:
        _load_disk_cache_locked()
        return _LIVE_SYNCED_AT, len(_LIVE_EVENTS), _LIVE_SYNC_ERROR


async def macro_calendar_sync_loop(interval_hours: int = AUTO_SYNC_INTERVAL_HOURS) -> None:
    """Background task: keep live USD macro calendar fresh every 6 hours without blocking startup."""
    await asyncio.sleep(3.0)
    while True:
        try:
            synced_at, _, _ = get_live_sync_status()
            stale = (
                synced_at is None
                or (datetime.now(UTC) - synced_at) >= timedelta(hours=interval_hours)
            )
            if stale:
                count, err = await asyncio.to_thread(sync_live_macro_calendar)
                if err:
                    logger.info("Macro calendar live sync fallback to builtin schedule: %s", err)
                else:
                    logger.info("Macro calendar live sync updated %d USD events.", count)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Macro calendar sync loop error: %s", exc)
        await asyncio.sleep(max(300, interval_hours * 3600))


def _collect_builtin_events(start_utc: datetime, end_utc: datetime) -> list[_ScheduledEvent]:
    """Generate deterministic high-impact US macro events in [start_utc, end_utc]."""
    ny_start = start_utc.astimezone(_NY_TZ).date() - timedelta(days=1)
    ny_end = end_utc.astimezone(_NY_TZ).date() + timedelta(days=1)

    events: list[_ScheduledEvent] = []
    seen_keys: set[tuple[str, datetime]] = set()

    def _add(ev: _ScheduledEvent) -> None:
        key = (ev.code, ev.release_utc)
        if start_utc <= ev.release_utc <= end_utc and key not in seen_keys:
            seen_keys.add(key)
            events.append(ev)

    cur_ym = (ny_start.year, ny_start.month)
    end_ym = (ny_end.year, ny_end.month)
    while cur_ym <= end_ym:
        y, m = cur_ym
        nfp_d = _first_friday(y, m)
        nfp_utc = _ny_to_utc(nfp_d, 8, 30)
        bj_str = nfp_utc.astimezone(_SH_TZ).strftime("%H:%M")
        _add(
            _ScheduledEvent(
                code="US_NFP",
                impact="CRITICAL",
                title="美国非农就业（NFP）",
                raw_title="Non-Farm Employment Change",
                release_utc=nfp_utc,
                red_before_min=60,
                red_after_min=30,
                yellow_before_min=240,
                guidance_red=f"非农（北京时间 {bj_str}）前后红灯禁开新仓，单小时振幅常达 $50–$90，严防双向反杀。",
                guidance_yellow=f"距非农（北京时间 {bj_str}）不足 4 小时，严禁地板追空/追多或重仓硬扛，已有浮盈宜收紧保护。",
                guidance_green=f"本月非农将于北京时间 {bj_str} 公布，数据前 4 小时自动切换黄灯提醒。",
                gold_impact_note="黄金头号核弹：单小时振幅常达 $50–$90，极易先扫损再爆拉（如 12/04 21:00 单小时拉升 $83.5）。",
            )
        )

        pce_d = _last_friday(y, m)
        if pce_d != nfp_d:
            pce_utc = _ny_to_utc(pce_d, 8, 30)
            bj_pce = pce_utc.astimezone(_SH_TZ).strftime("%H:%M")
            _add(
                _ScheduledEvent(
                    code="US_PCE",
                    impact="HIGH",
                    title="美国核心 PCE 通胀",
                    raw_title="Core PCE Price Index m/m",
                    release_utc=pce_utc,
                    red_before_min=30,
                    red_after_min=20,
                    yellow_before_min=120,
                    guidance_red=f"核心 PCE（北京时间 {bj_pce}）冲击窗内禁追新仓，防范瞬间跳空滑点。",
                    guidance_yellow=f"距核心 PCE（北京时间 {bj_pce}）不足 2 小时，建议轻仓或等待数据落地。",
                    guidance_green=f"核心 PCE 将于北京时间 {bj_pce} 公布。",
                    gold_impact_note="美联储最看重的官方通胀锚，易触发 $20–$45 瞬间跳动。",
                )
            )
        cur_ym = (y + 1, 1) if m == 12 else (y, m + 1)

    for d in _FOMC_DATES:
        if ny_start <= d <= ny_end:
            fomc_utc = _ny_to_utc(d, 14, 0)
            bj_fomc = fomc_utc.astimezone(_SH_TZ).strftime("%m-%d %H:%M")
            _add(
                _ScheduledEvent(
                    code="US_FOMC",
                    impact="CRITICAL",
                    title="美联储 FOMC 利率决议",
                    raw_title="Federal Funds Rate & FOMC Statement",
                    release_utc=fomc_utc,
                    red_before_min=60,
                    red_after_min=45,
                    yellow_before_min=240,
                    guidance_red=f"FOMC 决议及鲍威尔发布会（北京时间 {bj_fomc}）红灯禁开新仓，点差与剧烈扫盘风险极高。",
                    guidance_yellow=f"距 FOMC 利率决议（北京时间 {bj_fomc}）不足 4 小时，严禁新开重仓赌方向。",
                    guidance_green=f"美联储利率决议将于北京时间 {bj_fomc} 公布。",
                    gold_impact_note="决议声明与 30 分钟后的鲍威尔发布会常出现两段相反急杀，单晚波幅可达 $50–$100。",
                )
            )

    for d in _CPI_DATES:
        if ny_start <= d <= ny_end:
            cpi_utc = _ny_to_utc(d, 8, 30)
            bj_cpi = cpi_utc.astimezone(_SH_TZ).strftime("%H:%M")
            _add(
                _ScheduledEvent(
                    code="US_CPI",
                    impact="CRITICAL",
                    title="美国 CPI 通胀数据",
                    raw_title="US Consumer Price Index (CPI)",
                    release_utc=cpi_utc,
                    red_before_min=60,
                    red_after_min=30,
                    yellow_before_min=240,
                    guidance_red=f"美国 CPI（北京时间 {bj_cpi}）核弹数据红灯窗口，禁开新仓，谨防 $40–$80 瞬间反杀。",
                    guidance_yellow=f"距美国 CPI（北京时间 {bj_cpi}）不足 4 小时，严禁盲目追单，建议降仓等待落地。",
                    guidance_green=f"美国 CPI 将于北京时间 {bj_cpi} 公布。",
                    gold_impact_note="仅次于非农的通胀核弹，数据公布 1 分钟内点差放大且易引发 $40–$80 剧烈重定价。",
                )
            )

    cpi_set = set(_CPI_DATES)
    d_cursor = ny_start
    while d_cursor <= ny_end:
        if d_cursor.weekday() == 3 and d_cursor not in cpi_set:
            cl_utc = _ny_to_utc(d_cursor, 8, 30)
            bj_cl = cl_utc.astimezone(_SH_TZ).strftime("%H:%M")
            _add(
                _ScheduledEvent(
                    code="US_CLAIMS",
                    impact="HIGH",
                    title="美国初请失业金人数",
                    raw_title="Unemployment Claims",
                    release_utc=cl_utc,
                    red_before_min=0,
                    red_after_min=0,
                    yellow_before_min=30,
                    guidance_red="",
                    guidance_yellow=f"临近每周四初请失业金数据（北京时间 {bj_cl}），谨防美盘开盘瞬间插针扫损。",
                    guidance_green=f"常规周度初请数据将于北京时间 {bj_cl} 公布。",
                    gold_impact_note="周度高频就业脉冲，美盘开盘前易引发 $10–$25 短线插针。",
                )
            )
        d_cursor += timedelta(days=1)

    events.sort(key=lambda e: e.release_utc)
    return events


def _collect_merged_events(
    start_utc: datetime,
    end_utc: datetime,
    include_live_cache: bool = True,
) -> list[_ScheduledEvent]:
    """Merge cached live-synced ForexFactory events with deterministic built-in schedule."""
    builtin_events = _collect_builtin_events(start_utc, end_utc)
    if not include_live_cache:
        return builtin_events

    with _CACHE_LOCK:
        _load_disk_cache_locked()
        raw_live = list(_LIVE_EVENTS)

    live_events: list[_ScheduledEvent] = []
    for row in raw_live:
        ev = _live_row_to_scheduled(row)
        if ev is not None and start_utc <= ev.release_utc <= end_utc:
            live_events.append(ev)

    if not live_events:
        return builtin_events

    # Group live events that share exact same (code, release_utc) — e.g. Core CPI m/m + CPI y/y —
    # keeping the primary headline or combining forecast/previous cleanly so the timeline stays crisp.
    grouped_live: dict[tuple[str, datetime], _ScheduledEvent] = {}
    for ev in live_events:
        key = (ev.code, ev.release_utc)
        existing = grouped_live.get(key)
        if existing is None:
            grouped_live[key] = ev
        else:
            # Prefer row that carries forecast/previous values, or append concise note
            if not existing.forecast and ev.forecast:
                grouped_live[key] = ev
            elif ev.forecast and ev.title != existing.title:
                combo_f = f"{existing.forecast} | {ev.title.replace('美国', '')} {ev.forecast}"
                combo_p = f"{existing.previous} | {ev.previous}" if ev.previous else existing.previous
                grouped_live[key] = _ScheduledEvent(
                    code=existing.code,
                    impact=existing.impact,
                    title=existing.title,
                    raw_title=f"{existing.raw_title}; {ev.raw_title}",
                    release_utc=existing.release_utc,
                    red_before_min=existing.red_before_min,
                    red_after_min=existing.red_after_min,
                    yellow_before_min=existing.yellow_before_min,
                    guidance_red=existing.guidance_red,
                    guidance_yellow=existing.guidance_yellow,
                    guidance_green=existing.guidance_green,
                    gold_impact_note=existing.gold_impact_note,
                    forecast=combo_f[:80],
                    previous=combo_p[:60],
                    source="live_sync",
                )

    merged: list[_ScheduledEvent] = list(grouped_live.values())
    # Keep builtin events that do NOT collide (same code within 20 min) with a live synced event
    for bev in builtin_events:
        collides = any(
            lev.code == bev.code and abs((lev.release_utc - bev.release_utc).total_seconds()) <= 1200
            for lev in merged
        )
        if not collides:
            merged.append(bev)

    merged.sort(key=lambda e: (e.release_utc, 0 if e.impact == "CRITICAL" else 1))
    return merged


def evaluate_macro_guard(
    ts_utc: datetime,
    instrument: InstrumentCode,
    monday_open_active: bool = False,
    include_live_cache: bool = True,
) -> tuple[
    MacroGuardLevel,
    str,
    str,
    list[MonitorMacroEvent],
    list[MonitorRiskAlert],
]:
    """Evaluate real-time Red/Yellow/Green macro guard, upcoming countdowns, and risk alerts."""
    utc_dt = ts_utc.astimezone(UTC) if ts_utc.tzinfo is not None else ts_utc.replace(tzinfo=UTC)
    ny_dt = utc_dt.astimezone(_NY_TZ)
    bj_dt = utc_dt.astimezone(_SH_TZ)

    alerts: list[MonitorRiskAlert] = []
    upcoming: list[MonitorMacroEvent] = []
    guard_level: MacroGuardLevel = "GREEN"
    guard_title = "宏观窗口正常 · 可按风控执行"
    guard_detail = "未来 4 小时内无非农/CPI/FOMC 级核弹数据，按策略新鲜度与 ATR 手数规则执行。"

    def _promote(level: MacroGuardLevel, title: str, detail: str) -> None:
        nonlocal guard_level, guard_title, guard_detail
        rank = {"GREEN": 0, "YELLOW": 1, "RED": 2}
        if rank[level] > rank[guard_level]:
            guard_level = level
            guard_title = title
            guard_detail = detail

    if monday_open_active:
        win_txt = "周一 09:00–10:00" if instrument == "AU" else (
            "周一 06:00–07:00（夏令时）" if bool(ny_dt.dst()) else "周一 07:00–08:00（冬令时）"
        )
        detail = (
            f"当前处于 {win_txt} 周初跳空与薄流动性时段，点差放大且假突破频发，"
            "建议暂缓追多/追空突破，等待首小时消化企稳。"
        )
        alerts.append(
            MonitorRiskAlert(
                code="MONDAY_OPEN",
                severity="warning",
                title="周一开盘薄流动性窗口",
                detail=detail,
            )
        )
        _promote("YELLOW", "黄灯 · 周一开盘薄流动性窗口", detail)

    scheduled = _collect_merged_events(
        utc_dt - timedelta(hours=2),
        utc_dt + timedelta(days=8),
        include_live_cache=include_live_cache,
    )
    has_specific_830_alert = False

    for ev in scheduled:
        delta_min = int(round((ev.release_utc - utc_dt).total_seconds() / 60.0))
        ev_guard: MacroGuardLevel = "GREEN"
        guidance = ev.guidance_green

        if ev.red_before_min > 0 and (-ev.red_after_min <= delta_min <= ev.red_before_min):
            ev_guard = "RED"
            guidance = ev.guidance_red
            alerts.append(
                MonitorRiskAlert(
                    code=ev.code,
                    severity="danger",
                    title=f"红灯禁开仓 · {ev.title}",
                    detail=ev.guidance_red,
                )
            )
            _promote(
                "RED",
                f"红灯禁开新仓 · {ev.title}（{_format_minutes_zh(delta_min)}）",
                ev.guidance_red,
            )
            if ev.release_utc.astimezone(_NY_TZ).time() == time(8, 30):
                has_specific_830_alert = True
        elif 0 <= delta_min <= ev.yellow_before_min or (
            ev.code == "US_CLAIMS" and -15 <= delta_min <= 10
        ):
            ev_guard = "YELLOW"
            guidance = ev.guidance_yellow
            countdown_str = _format_minutes_zh(delta_min)
            alerts.append(
                MonitorRiskAlert(
                    code=ev.code,
                    severity="warning",
                    title=f"黄灯预警 · 距{ev.title}还有 {countdown_str}",
                    detail=ev.guidance_yellow,
                )
            )
            _promote(
                "YELLOW",
                f"黄灯戒备 · 距{ev.title}还有 {countdown_str}",
                ev.guidance_yellow,
            )
            if ev.release_utc.astimezone(_NY_TZ).time() == time(8, 30):
                has_specific_830_alert = True

        if delta_min >= -30:
            upcoming.append(
                MonitorMacroEvent(
                    code=ev.code,
                    impact=ev.impact,  # type: ignore[arg-type]
                    title=ev.title,
                    release_time_utc=ev.release_utc,
                    minutes_until=delta_min,
                    guard_level=ev_guard,
                    guidance=guidance,
                    forecast=ev.forecast,
                    previous=ev.previous,
                    source=ev.source,  # type: ignore[arg-type]
                )
            )

    ny_t = ny_dt.time()
    if (
        not has_specific_830_alert
        and ny_dt.weekday() in (1, 2, 3, 4)
        and time(8, 20) <= ny_t < time(8, 45)
    ):
        bj_slot = bj_dt.strftime("%H:%M")
        bj_release = "20:30" if bool(ny_dt.dst()) else "21:30"
        detail = (
            f"当前（北京时间 {bj_slot}）临近美东 08:30 核心经济数据时段（零售 / PPI / 耐用品等），"
            "谨防数据瞬间双向插针扫损。"
        )
        alerts.append(
            MonitorRiskAlert(
                code="US_MACRO_DATA",
                severity="warning",
                title=f"美盘 {bj_release} 宏观数据发布窗口",
                detail=detail,
            )
        )
        _promote("YELLOW", f"黄灯 · 美盘 {bj_release} 数据发布窗", detail)

    upcoming.sort(key=lambda e: (e.minutes_until, 0 if e.impact == "CRITICAL" else 1))
    if guard_level == "GREEN" and upcoming:
        nxt = upcoming[0]
        bj_nxt = nxt.release_time_utc.astimezone(_SH_TZ).strftime("%m-%d %H:%M")
        guard_detail = (
            f"下一重要事件：{nxt.title}（北京时间 {bj_nxt}，距今 {_format_minutes_zh(nxt.minutes_until)}）。"
        )

    return guard_level, guard_title, guard_detail, upcoming[:4], alerts


def build_macro_calendar_timeline(
    now_utc: datetime | None = None,
    instrument: InstrumentCode = "XAU",
    days_past: int = 7,
    days_ahead: int = 45,
    monday_open_active: bool = False,
) -> MacroCalendarResponse:
    """Build the full chronological macro event timeline for the dedicated Calendar page."""
    utc_dt = (now_utc or datetime.now(UTC)).astimezone(UTC)
    guard_level, guard_title, guard_detail, _upcoming, _alerts = evaluate_macro_guard(
        utc_dt, instrument, monday_open_active=monday_open_active, include_live_cache=True
    )
    synced_at, live_count, sync_err = get_live_sync_status()

    start_utc = utc_dt - timedelta(days=max(0, days_past))
    end_utc = utc_dt + timedelta(days=max(1, days_ahead))
    merged = _collect_merged_events(start_utc, end_utc, include_live_cache=True)

    timeline: list[MacroTimelineEvent] = []
    for idx, ev in enumerate(merged):
        delta_min = int(round((ev.release_utc - utc_dt).total_seconds() / 60.0))
        red_start = (
            ev.release_utc - timedelta(minutes=ev.red_before_min)
            if ev.red_before_min > 0
            else None
        )
        red_end = (
            ev.release_utc + timedelta(minutes=ev.red_after_min)
            if ev.red_after_min > 0
            else None
        )
        yellow_start = (
            ev.release_utc - timedelta(minutes=ev.yellow_before_min)
            if ev.yellow_before_min > 0
            else None
        )

        if ev.red_before_min > 0 and (-ev.red_after_min <= delta_min <= ev.red_before_min):
            status = "ACTIVE"
            ev_guard: MacroGuardLevel = "RED"
            guidance = ev.guidance_red
        elif 0 <= delta_min <= ev.yellow_before_min:
            status = "ACTIVE"
            ev_guard = "YELLOW"
            guidance = ev.guidance_yellow
        elif delta_min < -max(30, ev.red_after_min):
            status = "PAST"
            ev_guard = "GREEN"
            guidance = ev.guidance_green
        elif delta_min < 0:
            status = "ACTIVE"
            ev_guard = "YELLOW"
            guidance = ev.guidance_yellow or ev.guidance_green
        else:
            status = "UPCOMING"
            ev_guard = "GREEN"
            guidance = ev.guidance_green

        timeline.append(
            MacroTimelineEvent(
                id=f"{ev.code}-{int(ev.release_utc.timestamp())}-{idx}",
                code=ev.code,
                impact=ev.impact,  # type: ignore[arg-type]
                title=ev.title,
                raw_title=ev.raw_title,
                release_time_utc=ev.release_utc,
                minutes_until=delta_min,
                status=status,  # type: ignore[arg-type]
                guard_level=ev_guard,
                yellow_window_start_utc=yellow_start,
                red_window_start_utc=red_start,
                red_window_end_utc=red_end,
                forecast=ev.forecast,
                previous=ev.previous,
                source=ev.source,  # type: ignore[arg-type]
                guidance=guidance,
                gold_impact_note=ev.gold_impact_note,
            )
        )

    return MacroCalendarResponse(
        server_time=utc_dt,
        instrument=instrument,
        guard_level=guard_level,
        guard_title=guard_title,
        guard_detail=guard_detail,
        sync_source="forexfactory_live" if synced_at is not None and live_count > 0 else "builtin_schedule",
        last_synced_at=synced_at,
        auto_sync_interval_hours=AUTO_SYNC_INTERVAL_HOURS,
        live_event_count=live_count,
        sync_error=sync_err,
        events=timeline,
    )
