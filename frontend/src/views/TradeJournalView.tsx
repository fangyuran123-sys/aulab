import { useEffect, useMemo, useRef, useState } from 'react';
import { echarts } from '../lib/echarts';
import { api } from '../api/client';
import type { JournalAnalysisResponse, JournalBucketStats } from '../api/types';

interface Props {
  isDark: boolean;
}

type TradeFilter = 'ALL' | 'EA' | 'MANUAL' | 'MACRO_RISK' | 'LOSSES';

function formatBeijingShort(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(5, 16);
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

function arrayBufferToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  const chunkSize = 0x8000;
  let binary = '';
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return window.btoa(binary);
}

function BucketTable({ title, rows }: { title: string; rows: JournalBucketStats[] }) {
  return (
    <section className="card journal-card">
      <div className="side-head-row">
        <strong className="side-title">{title}</strong>
      </div>
      <div className="journal-table-wrap">
        <table className="journal-table">
          <thead>
            <tr>
              <th>归因维度</th>
              <th>笔数</th>
              <th>胜率</th>
              <th>净盈亏 ($)</th>
              <th>均笔 ($)</th>
              <th>PF</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.key}>
                <td className="j-lbl">{r.label}</td>
                <td className="mono">{r.trades}</td>
                <td className="mono">{r.trades > 0 ? `${r.win_rate_pct.toFixed(0)}%` : '--'}</td>
                <td className={`mono ${r.net_pnl_usd > 0 ? 'pos' : r.net_pnl_usd < 0 ? 'neg' : ''}`}>
                  <strong>
                    {r.net_pnl_usd >= 0 ? '+' : ''}
                    {r.net_pnl_usd.toFixed(1)}
                  </strong>
                </td>
                <td className="mono">
                  {r.trades > 0 ? `${r.avg_pnl_usd >= 0 ? '+' : ''}${r.avg_pnl_usd.toFixed(1)}` : '--'}
                </td>
                <td className="mono">
                  {r.profit_factor == null ? '--' : r.profit_factor >= 99 ? '∞' : r.profit_factor.toFixed(2)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function TradeJournalView({ isDark }: Props) {
  const [report, setReport] = useState<JournalAnalysisResponse | null>(null);
  const [brokerOffset, setBrokerOffset] = useState<number>(2);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string>('');
  const [tradeFilter, setTradeFilter] = useState<TradeFilter>('ALL');
  const [dragActive, setDragActive] = useState<boolean>(false);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const chartContainerRef = useRef<HTMLDivElement | null>(null);

  async function handleFile(file: File) {
    setLoading(true);
    setError('');
    try {
      const buf = await file.arrayBuffer();
      const b64 = arrayBufferToBase64(buf);
      const res = await api.analyzeTradeJournal({
        filename: file.name,
        content_base64: b64,
        broker_utc_offset_hours: brokerOffset,
      });
      setReport(res);
      setTradeFilter('ALL');
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }

  async function handleLoadSample() {
    setLoading(true);
    setError('');
    try {
      const res = await api.getSampleTradeJournal();
      setReport(res);
      setTradeFilter('ALL');
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }

  // Render ECharts realized PnL & drawdown curve
  useEffect(() => {
    if (!report || !chartContainerRef.current || report.equity_curve.length === 0) return;
    const chart = echarts.init(chartContainerRef.current);
    const textColor = isDark ? '#93a0b2' : '#5c6675';
    const gridColor = isDark ? '#2d3643' : '#e2e8f0';

    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'axis',
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [];
          if (arr.length === 0) return '';
          const idx = (arr[0] as { dataIndex?: number }).dataIndex ?? 0;
          const pt = report.equity_curve[idx];
          if (!pt) return '';
          return [
            `<strong>#${pt.index} · ${formatBeijingShort(pt.close_time_utc)} BJT</strong>`,
            pt.label,
            `单笔净盈亏: <b>${pt.trade_pnl_usd >= 0 ? '+' : ''}$${pt.trade_pnl_usd.toFixed(1)}</b>`,
            `累计净盈亏: <b>${pt.cumulative_pnl_usd >= 0 ? '+' : ''}$${pt.cumulative_pnl_usd.toFixed(1)}</b>`,
            `当前回撤: <b>-$${pt.drawdown_usd.toFixed(1)}</b>`,
          ].join('<br/>');
        },
      },
      legend: {
        data: ['累计净盈亏 ($)', '回撤 ($)'],
        textStyle: { color: textColor, fontSize: 12 },
        top: 0,
      },
      grid: { left: 54, right: 20, top: 34, bottom: 28 },
      xAxis: {
        type: 'category',
        data: report.equity_curve.map((p) => `#${p.index}`),
        axisLabel: { color: textColor, fontSize: 11 },
        axisLine: { lineStyle: { color: gridColor } },
      },
      yAxis: {
        type: 'value',
        axisLabel: { color: textColor, fontSize: 11, formatter: '${value}' },
        splitLine: { lineStyle: { color: gridColor, type: 'dashed' } },
      },
      series: [
        {
          name: '累计净盈亏 ($)',
          type: 'line',
          smooth: 0.2,
          data: report.equity_curve.map((p) => p.cumulative_pnl_usd),
          lineStyle: { width: 2.5, color: '#e6b84c' },
          areaStyle: { color: 'rgba(230, 184, 76, 0.14)' },
          symbolSize: 6,
        },
        {
          name: '回撤 ($)',
          type: 'bar',
          data: report.equity_curve.map((p) => -p.drawdown_usd),
          itemStyle: { color: 'rgba(248, 113, 113, 0.35)' },
          barMaxWidth: 20,
        },
      ],
    });

    const onResize = () => chart.resize();
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart.dispose();
    };
  }, [report, isDark]);

  const filteredTrades = useMemo(() => {
    if (!report) return [];
    return report.trades.filter((t) => {
      if (tradeFilter === 'EA') return !t.is_manual;
      if (tradeFilter === 'MANUAL') return t.is_manual;
      if (tradeFilter === 'MACRO_RISK') return t.macro_guard_level !== 'GREEN';
      if (tradeFilter === 'LOSSES') return t.net_pnl_usd < 0;
      return true;
    });
  }, [report, tradeFilter]);

  return (
    <div className="journal-page">
      {/* Top Import Dropzone & Controls */}
      <section className="card journal-hero">
        <div className="journal-hero-head">
          <div>
            <h2 style={{ margin: 0, fontSize: 19 }}>MT5 实盘账单复盘与亏损归因</h2>
            <p style={{ margin: '4px 0 0', fontSize: 13, color: 'var(--muted)' }}>
              拖入 MT5「账户历史 → 右键报告 → HTML」或 CSV 账单，自动拆解 EA vs 人工单、亚欧美时段胜率、以及是否踩中非农/CPI/FOMC 红黄灯。
            </p>
          </div>
          <div className="journal-controls">
            <label className="journal-offset-lbl">
              <span>券商服务器时区</span>
              <select value={brokerOffset} onChange={(e) => setBrokerOffset(Number(e.target.value))}>
                <option value={2}>UTC+2 (主流冬令时)</option>
                <option value={3}>UTC+3 (主流夏令时)</option>
                <option value={0}>UTC+0 (纯 UTC)</option>
                <option value={8}>UTC+8 (北京时间)</option>
              </select>
            </label>
            <button
              type="button"
              className="btn"
              disabled={loading}
              onClick={() => void handleLoadSample()}
            >
              加载示例账单体验
            </button>
          </div>
        </div>

        <div
          className={`journal-dropzone ${dragActive ? 'is-drag' : ''}`}
          onDragOver={(e) => {
            e.preventDefault();
            setDragActive(true);
          }}
          onDragLeave={() => setDragActive(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragActive(false);
            const f = e.dataTransfer.files?.[0];
            if (f) void handleFile(f);
          }}
          onClick={() => fileInputRef.current?.click()}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') fileInputRef.current?.click();
          }}
        >
          <input
            ref={fileInputRef}
            type="file"
            accept=".html,.htm,.csv,.tsv,.txt"
            style={{ display: 'none' }}
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void handleFile(f);
              e.target.value = '';
            }}
          />
          <strong>{loading ? '正在解析账单并匹配宏观事件日历…' : '📂 点击选择或拖拽 MT5 账单文件 (.html / .csv)'}</strong>
          <span>
            {report
              ? `当前已加载：${report.filename}（共 ${report.total_trades} 笔已平仓交易）`
              : '支持 MT5 默认 UTF-16 HTML 报表与中文/英文 CSV，按 Magic (202601–202651) 自动识别 AuLab 策略'}
          </span>
        </div>

        {error && (
          <div className="monitor-error-banner" role="alert" style={{ padding: '10px 12px', borderRadius: 8 }}>
            <strong>解析失败：</strong>
            <span>{error}</span>
          </div>
        )}
      </section>

      {report && (
        <>
          {/* KPI Summary Strip */}
          <section className="journal-kpi-grid">
            <div className="card journal-kpi">
              <span>实盘净盈亏</span>
              <strong className={`mono ${report.net_pnl_usd >= 0 ? 'pos' : 'neg'}`}>
                {report.net_pnl_usd >= 0 ? '+' : ''}${report.net_pnl_usd.toFixed(1)}
              </strong>
              <small>含手续费 ${report.total_commission_usd.toFixed(1)} · 息 ${report.total_swap_usd.toFixed(1)}</small>
            </div>
            <div className="card journal-kpi">
              <span>胜率 / 盈亏比</span>
              <strong className="mono">
                {report.win_rate_pct.toFixed(1)}% · PF{' '}
                {report.profit_factor == null
                  ? '--'
                  : report.profit_factor >= 99
                    ? '∞'
                    : report.profit_factor.toFixed(2)}
              </strong>
              <small>
                {report.wins} 盈 / {report.losses} 亏（共 {report.total_trades} 笔）
              </small>
            </div>
            <div className="card journal-kpi">
              <span>最大资金回撤</span>
              <strong className="mono neg">-${report.max_drawdown_usd.toFixed(1)}</strong>
              <small>最大连续亏损 {report.max_consecutive_losses} 笔</small>
            </div>
            <div className="card journal-kpi">
              <span>单笔期望 / 平均持仓</span>
              <strong className={`mono ${report.expectancy_usd >= 0 ? 'pos' : 'neg'}`}>
                {report.expectancy_usd >= 0 ? '+' : ''}${report.expectancy_usd.toFixed(1)}
              </strong>
              <small>平均持仓 {report.avg_holding_hours.toFixed(1)} 小时</small>
            </div>
          </section>

          {/* Auto Diagnostic Takeaways + Equity Curve */}
          <div className="journal-main-split">
            <section className="card journal-card">
              <div className="side-head-row">
                <strong className="side-title">📈 实盘逐笔净盈亏与回撤曲线</strong>
              </div>
              <div ref={chartContainerRef} style={{ width: '100%', height: 260 }} />
            </section>

            <section className="card journal-card">
              <div className="side-head-row">
                <strong className="side-title">🔍 自动复盘诊断结论</strong>
              </div>
              <ul className="takeaway-list">
                {report.takeaways.map((line, i) => (
                  <li key={i}>{line}</li>
                ))}
              </ul>
            </section>
          </div>

          {/* 4-Dimension Attribution Grid */}
          <div className="journal-attr-grid">
            <BucketTable title="🤖 EA 自动单 vs ✋ 人工手动单" rows={report.ea_vs_manual} />
            <BucketTable title="🚨 宏观红黄灯窗口踩雷归因" rows={report.by_macro_guard} />
            <BucketTable title="🕒 亚欧美交易时段拆解（北京时间）" rows={report.by_session} />
            <BucketTable title="🎯 按策略 / Magic 绩效拆解" rows={report.by_strategy} />
          </div>

          {/* Filterable Trade Ledger */}
          <section className="card journal-card">
            <div className="side-head-row" style={{ flexWrap: 'wrap', gap: 10 }}>
              <strong className="side-title">逐笔实盘明细（{filteredTrades.length} 笔）</strong>
              <div className="monitor-seg">
                {(
                  [
                    { key: 'ALL', label: '全部' },
                    { key: 'EA', label: '仅 EA 单' },
                    { key: 'MANUAL', label: '仅人工单' },
                    { key: 'MACRO_RISK', label: '宏观红黄灯单' },
                    { key: 'LOSSES', label: '仅亏损单' },
                  ] as Array<{ key: TradeFilter; label: string }>
                ).map((f) => (
                  <button
                    key={f.key}
                    type="button"
                    className={`monitor-seg-btn ${tradeFilter === f.key ? 'is-active' : ''}`}
                    onClick={() => setTradeFilter(f.key)}
                  >
                    {f.label}
                  </button>
                ))}
              </div>
            </div>

            <div className="journal-table-wrap">
              <table className="journal-table">
                <thead>
                  <tr>
                    <th>开仓时间 (BJT)</th>
                    <th>归属策略</th>
                    <th>方向 / 手数</th>
                    <th>开 / 平价</th>
                    <th>时段</th>
                    <th>宏观窗口</th>
                    <th>持仓</th>
                    <th>净盈亏 ($)</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredTrades.map((t) => (
                    <tr key={`${t.ticket}-${t.open_time_utc}`}>
                      <td className="mono">{formatBeijingShort(t.open_time_utc)}</td>
                      <td>
                        <span className={`j-src-pill ${t.is_manual ? 'is-manual' : 'is-ea'}`}>
                          {t.is_manual ? '人工' : `#${t.magic}`}
                        </span>{' '}
                        {t.strategy_name}
                      </td>
                      <td className="mono">
                        <span className={t.direction === 'BUY' ? 'pos' : 'neg'}>{t.direction}</span>{' '}
                        {t.volume_lots.toFixed(2)}
                      </td>
                      <td className="mono">
                        {t.open_price.toFixed(1)} → {t.close_price.toFixed(1)}
                      </td>
                      <td>{t.session_label.split(' ')[0]}</td>
                      <td>
                        <span className={`macro-light light-${t.macro_guard_level.toLowerCase()}`}>
                          {t.macro_guard_level === 'RED'
                            ? '红灯'
                            : t.macro_guard_level === 'YELLOW'
                              ? '黄灯'
                              : '绿灯'}
                        </span>
                        {t.macro_event_title && (
                          <div style={{ fontSize: 11, color: 'var(--muted)', marginTop: 2 }}>
                            {t.macro_event_title}
                          </div>
                        )}
                      </td>
                      <td className="mono">{t.holding_hours.toFixed(1)}h</td>
                      <td className={`mono ${t.net_pnl_usd >= 0 ? 'pos' : 'neg'}`}>
                        <strong>
                          {t.net_pnl_usd >= 0 ? '+' : ''}
                          {t.net_pnl_usd.toFixed(1)}
                        </strong>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  );
}
