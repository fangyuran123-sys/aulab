import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';
import { api } from '../api/client';
import type { MacroCalendarResponse, MacroTimelineEvent } from '../api/types';

type ImpactFilter = 'ALL' | 'CRITICAL' | 'HIGH_PLUS';
type RangeFilter = 'ALL' | 'UPCOMING' | 'WEEK';

const WEEKDAYS_ZH = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

function toBeijingDateKey(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(d);
  return parts;
}

function formatBeijingDayHeading(dateKey: string, nowKey: string, tomorrowKey: string): string {
  const d = new Date(`${dateKey}T12:00:00+08:00`);
  const wd = Number.isNaN(d.getTime()) ? '' : WEEKDAYS_ZH[d.getDay()];
  const md = `${dateKey.slice(5, 7)}月${dateKey.slice(8, 10)}日`;
  if (dateKey === nowKey) return `今天 · ${md} ${wd}`;
  if (dateKey === tomorrowKey) return `明天 · ${md} ${wd}`;
  return `${md} ${wd}`;
}

function formatTimeTz(iso: string, timeZone: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '--:--';
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone,
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  }).format(d);
}

function formatBeijingFull(iso?: string | null): string {
  if (!iso) return '--';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
    .format(d)
    .replace(/\//g, '-');
}

function formatExactCountdown(targetMs: number, nowMs: number): string {
  const diffSec = Math.floor((targetMs - nowMs) / 1000);
  if (diffSec <= 0) {
    const agoMin = Math.floor(Math.abs(diffSec) / 60);
    if (agoMin < 60) return `已公布 ${agoMin} 分钟`;
    const agoH = Math.floor(agoMin / 60);
    if (agoH < 24) return `已公布 ${agoH} 小时`;
    return `已公布 ${Math.floor(agoH / 24)} 天`;
  }
  const days = Math.floor(diffSec / 86400);
  const hours = Math.floor((diffSec % 86400) / 3600);
  const mins = Math.floor((diffSec % 3600) / 60);
  const secs = diffSec % 60;
  const pad = (n: number) => String(n).padStart(2, '0');
  if (days > 0) return `${days}天 ${pad(hours)}:${pad(mins)}:${pad(secs)}`;
  return `${pad(hours)}:${pad(mins)}:${pad(secs)}`;
}

function formatRelativeShort(minutesUntil: number): string {
  if (minutesUntil < -30) {
    const ago = Math.abs(minutesUntil);
    if (ago < 1440) return `${Math.floor(ago / 60)} 小时前`;
    return `${Math.floor(ago / 1440)} 天前`;
  }
  if (minutesUntil <= 0) return '正在发布冲击中';
  if (minutesUntil < 60) return `${minutesUntil} 分钟后`;
  const days = Math.floor(minutesUntil / 1440);
  const rem = minutesUntil % 1440;
  const hours = Math.floor(rem / 60);
  const mins = rem % 60;
  if (days > 0) return hours > 0 ? `${days} 天 ${hours} 小时后` : `${days} 天后`;
  return mins > 0 ? `${hours} 小时 ${mins} 分后` : `${hours} 小时后`;
}

export function MacroCalendarView() {
  const [data, setData] = useState<MacroCalendarResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [syncing, setSyncing] = useState<boolean>(false);
  const [error, setError] = useState<string>('');
  const [impactFilter, setImpactFilter] = useState<ImpactFilter>('ALL');
  const [rangeFilter, setRangeFilter] = useState<RangeFilter>('ALL');
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  const loadCalendar = useCallback(async () => {
    setError('');
    try {
      const res = await api.getMacroCalendar({ days_past: 7, days_ahead: 45, instrument: 'XAU' });
      setData(res);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadCalendar();
  }, [loadCalendar]);

  // 1s clock tick for live hero countdown
  useEffect(() => {
    const id = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, []);

  async function handleManualSync() {
    setSyncing(true);
    setError('');
    try {
      const res = await api.syncMacroCalendar({ days_past: 7, days_ahead: 45, instrument: 'XAU' });
      setData(res);
    } catch (err) {
      setError(String(err));
    } finally {
      setSyncing(false);
    }
  }

  const nextCriticalEvent = useMemo(() => {
    if (!data) return null;
    return (
      data.events.find((e) => e.status !== 'PAST' && e.impact === 'CRITICAL') ??
      data.events.find((e) => e.status !== 'PAST') ??
      null
    );
  }, [data]);

  const filteredEvents = useMemo(() => {
    if (!data) return [];
    return data.events.filter((ev) => {
      if (impactFilter === 'CRITICAL' && ev.impact !== 'CRITICAL') return false;
      if (impactFilter === 'HIGH_PLUS' && ev.impact === 'MEDIUM') return false;
      if (rangeFilter === 'UPCOMING' && ev.status === 'PAST') return false;
      if (rangeFilter === 'WEEK' && (ev.status === 'PAST' || ev.minutes_until > 7 * 1440)) {
        return false;
      }
      return true;
    });
  }, [data, impactFilter, rangeFilter]);

  const nowKey = toBeijingDateKey(new Date(nowMs).toISOString());
  const tomorrowKey = toBeijingDateKey(new Date(nowMs + 86400_000).toISOString());

  // Group events by Beijing day while preserving chronological order and tracking NOW divider
  const groupedDays = useMemo(() => {
    const groups: Array<{
      dateKey: string;
      heading: string;
      isPastDay: boolean;
      events: MacroTimelineEvent[];
    }> = [];
    const byKey = new Map<string, (typeof groups)[number]>();
    for (const ev of filteredEvents) {
      const dk = toBeijingDateKey(ev.release_time_utc);
      let grp = byKey.get(dk);
      if (!grp) {
        grp = {
          dateKey: dk,
          heading: formatBeijingDayHeading(dk, nowKey, tomorrowKey),
          isPastDay: dk < nowKey,
          events: [],
        };
        byKey.set(dk, grp);
        groups.push(grp);
      }
      grp.events.push(ev);
    }
    return groups;
  }, [filteredEvents, nowKey, tomorrowKey]);

  const guardLevel = data?.guard_level ?? 'GREEN';
  const hasPastInList = filteredEvents.some((e) => e.status === 'PAST');
  const hasFutureInList = filteredEvents.some((e) => e.status !== 'PAST');
  let nowDividerInserted = false;

  return (
    <div className="macro-page">
      {/* Top Guard & Live Countdown Command Hero */}
      <section className={`card macro-hero guard-${guardLevel.toLowerCase()}`}>
        <div className="macro-hero-top">
          <div className="macro-hero-left">
            <span className={`macro-light light-${guardLevel.toLowerCase()}`}>
              {guardLevel === 'RED'
                ? '🔴 红灯 · 禁开新仓'
                : guardLevel === 'YELLOW'
                  ? '🟡 黄灯 · 严禁追单/减半仓'
                  : '🟢 绿灯 · 常规执行'}
            </span>
            <h2 className="macro-hero-title">{data?.guard_title ?? '黄金高危宏观事件时间轴'}</h2>
            <p className="macro-hero-sub">
              {data?.guard_detail ??
                '自动追踪非农 NFP、美联储 FOMC、美国 CPI、核心 PCE、PPI/零售与美联储官员讲话。'}
            </p>
          </div>

          {nextCriticalEvent && (
            <div className="macro-next-box">
              <span className="macro-next-lbl">下一颗黄金核弹倒计时</span>
              <strong className="macro-next-title">{nextCriticalEvent.title}</strong>
              <div className="macro-next-clock mono">
                {formatExactCountdown(Date.parse(nextCriticalEvent.release_time_utc), nowMs)}
              </div>
              <span className="macro-next-meta mono">
                北京时间 {formatBeijingFull(nextCriticalEvent.release_time_utc)} · 美东{' '}
                {formatTimeTz(nextCriticalEvent.release_time_utc, 'America/New_York')}
              </span>
            </div>
          )}
        </div>

        {/* Sync Status & Filters */}
        <div className="macro-toolbar">
          <div className="macro-filter-row">
            <div className="monitor-seg" role="group" aria-label="按时间范围筛选">
              {(
                [
                  { key: 'ALL', label: '近7天 + 未来45天' },
                  { key: 'UPCOMING', label: '仅看未来' },
                  { key: 'WEEK', label: '未来 7 天' },
                ] as Array<{ key: RangeFilter; label: string }>
              ).map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  className={`monitor-seg-btn ${rangeFilter === opt.key ? 'is-active' : ''}`}
                  onClick={() => setRangeFilter(opt.key)}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            <div className="monitor-seg" role="group" aria-label="按冲击等级筛选">
              {(
                [
                  { key: 'ALL', label: '全部级别' },
                  { key: 'CRITICAL', label: '仅核弹 (NFP/CPI/FOMC)' },
                  { key: 'HIGH_PLUS', label: '高危以上' },
                ] as Array<{ key: ImpactFilter; label: string }>
              ).map((opt) => (
                <button
                  key={opt.key}
                  type="button"
                  className={`monitor-seg-btn ${impactFilter === opt.key ? 'is-active' : ''}`}
                  onClick={() => setImpactFilter(opt.key)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          <div className="macro-sync-box">
            <span className="macro-sync-pill" title="后台每 6 小时自动拉取 ForexFactory USD 财经日历，断网自动回退本地 2025-2027 排期">
              {data?.sync_source === 'forexfactory_live'
                ? `🌐 在线已同步 (${data.live_event_count} 条 USD · ${formatBeijingFull(data.last_synced_at)})`
                : '📅 本地内置排期兜底（每 6h 尝试在线同步）'}
            </span>
            <button
              type="button"
              className="btn macro-sync-btn"
              disabled={syncing || loading}
              onClick={() => void handleManualSync()}
            >
              {syncing ? '同步中…' : '↻ 立即同步在线日历'}
            </button>
          </div>
        </div>

        {data?.sync_error && (
          <div className="macro-sync-warn">
            在线拉取提示：{data.sync_error}（已自动使用本地 2025–2027 确定性核弹排期兜底，不影响红黄灯风控）。
          </div>
        )}
      </section>

      {error && (
        <div className="card monitor-error-banner" role="alert">
          <strong>宏观日历加载失败：</strong>
          <span>{error}</span>
          <button type="button" className="btn" onClick={() => void loadCalendar()}>
            重试
          </button>
        </div>
      )}

      {/* Rules Legend Strip */}
      <section className="card macro-rules-strip">
        <div className="macro-rule-item">
          <span className="macro-light light-yellow">🟡 黄灯警戒（前 1–4 小时）</span>
          <span>非农 / CPI / FOMC 前 4 小时自动亮黄灯：严禁地板追空追多，手动风控手数自动折半。</span>
        </div>
        <div className="macro-rule-item">
          <span className="macro-light light-red">🔴 红灯熔断（前 60 分至后 30–45 分）</span>
          <span>核弹数据落地前后自动禁追新仓，Telegram 信号顶置红灯预警，防单小时 $50–$90 双向反杀。</span>
        </div>
      </section>

      {/* Chronological Vertical Timeline */}
      {loading && !data ? (
        <div className="card" style={{ padding: 24 }}>
          正在加载黄金宏观事件时间轴…
        </div>
      ) : groupedDays.length === 0 ? (
        <div className="card" style={{ padding: 24 }}>
          当前筛选条件下暂无事件。
        </div>
      ) : (
        <div className="macro-timeline">
          {groupedDays.map((grp) => {
            const elements: ReactNode[] = [];

            // Insert glowing NOW divider right before the first non-past day group
            if (
              !nowDividerInserted &&
              hasPastInList &&
              hasFutureInList &&
              !grp.isPastDay &&
              grp.events.some((e) => e.status !== 'PAST')
            ) {
              nowDividerInserted = true;
              elements.push(
                <div key="now-marker" className="timeline-now-divider" role="separator">
                  <span className="timeline-now-pill mono">
                    📍 当前时间 · 北京 {formatBeijingFull(new Date(nowMs).toISOString())}
                  </span>
                </div>,
              );
            }

            elements.push(
              <section
                key={grp.dateKey}
                className={`timeline-day-group ${grp.isPastDay ? 'is-past-day' : ''}`}
              >
                <div className="timeline-day-header">
                  <span className="timeline-day-badge">{grp.heading}</span>
                  <span className="timeline-day-count">{grp.events.length} 个事件</span>
                </div>

                <div className="timeline-rail">
                  {grp.events.map((ev) => {
                    const isPast = ev.status === 'PAST';
                    const isActive = ev.status === 'ACTIVE';
                    const dotCls =
                      ev.guard_level === 'RED'
                        ? 'dot-red'
                        : ev.guard_level === 'YELLOW'
                          ? 'dot-yellow'
                          : ev.impact === 'CRITICAL'
                            ? 'dot-critical'
                            : ev.impact === 'HIGH'
                              ? 'dot-high'
                              : 'dot-medium';

                    return (
                      <article
                        key={ev.id}
                        className={`timeline-item ${isPast ? 'is-past' : ''} ${isActive ? `is-active guard-${ev.guard_level.toLowerCase()}` : ''}`}
                      >
                        <div className="timeline-left">
                          <strong className="timeline-bjt mono">
                            {formatTimeTz(ev.release_time_utc, 'Asia/Shanghai')}
                          </strong>
                          <span className="timeline-tz-sub mono">
                            美东 {formatTimeTz(ev.release_time_utc, 'America/New_York')}
                          </span>
                        </div>

                        <div className="timeline-axis" aria-hidden="true">
                          <span className={`timeline-dot ${dotCls}`} />
                        </div>

                        <div className="card timeline-card">
                          <header className="timeline-card-head">
                            <div className="timeline-card-title-row">
                              <span className={`ev-impact impact-${ev.impact.toLowerCase()}`}>
                                {ev.impact === 'CRITICAL'
                                  ? '核弹级'
                                  : ev.impact === 'HIGH'
                                    ? '高危'
                                    : '中危'}
                              </span>
                              <h3 className="timeline-card-title">{ev.title}</h3>
                              {ev.raw_title && (
                                <span className="timeline-raw-title">{ev.raw_title}</span>
                              )}
                            </div>

                            <div className="timeline-card-badges">
                              <span className={`timeline-src-tag src-${ev.source}`}>
                                {ev.source === 'live_sync' ? '🌐 在线同步' : '📅 内置排期'}
                              </span>
                              <span
                                className={`timeline-rel-tag mono ${
                                  isActive
                                    ? `guard-${ev.guard_level.toLowerCase()}`
                                    : isPast
                                      ? 'is-past'
                                      : ''
                                }`}
                              >
                                {formatRelativeShort(ev.minutes_until)}
                              </span>
                            </div>
                          </header>

                          {/* Forecast / Previous & Guard Windows */}
                          <div className="timeline-meta-row">
                            {(ev.forecast || ev.previous) && (
                              <div className="timeline-fp-box mono">
                                {ev.forecast && (
                                  <span>
                                    预期 <strong>{ev.forecast}</strong>
                                  </span>
                                )}
                                {ev.previous && (
                                  <span>
                                    前值 <strong>{ev.previous}</strong>
                                  </span>
                                )}
                              </div>
                            )}

                            {ev.yellow_window_start_utc && (
                              <span className="timeline-win-chip win-yellow mono">
                                🟡 黄灯 {formatTimeTz(ev.yellow_window_start_utc, 'Asia/Shanghai')}–
                                {formatTimeTz(
                                  ev.red_window_start_utc ?? ev.release_time_utc,
                                  'Asia/Shanghai',
                                )}{' '}
                                BJT
                              </span>
                            )}
                            {ev.red_window_start_utc && ev.red_window_end_utc && (
                              <span className="timeline-win-chip win-red mono">
                                🔴 红灯禁开 {formatTimeTz(ev.red_window_start_utc, 'Asia/Shanghai')}–
                                {formatTimeTz(ev.red_window_end_utc, 'Asia/Shanghai')} BJT
                              </span>
                            )}
                          </div>

                          <p className="timeline-impact-note">{ev.gold_impact_note}</p>
                          <div className="timeline-guidance">{ev.guidance}</div>
                        </div>
                      </article>
                    );
                  })}
                </div>
              </section>,
            );

            return elements;
          })}
        </div>
      )}
    </div>
  );
}
