import { useEffect, useRef, useState } from 'react';
import { createChart, type IChartApi, type SeriesMarker, type Time } from 'lightweight-charts';
import { echarts } from '../lib/echarts';
import { api } from '../api/client';
import type { BacktestRunDetail, MultiStartReport, OhlcvBar } from '../api/types';

interface Props {
  runId: string | null;
  isDark: boolean;
}

type DetailTab = 'trades' | 'executions' | 'multistart' | 'rollovers' | 'logs' | 'snapshot';

export function ReportView({ runId, isDark }: Props) {
  const [detail, setDetail] = useState<BacktestRunDetail | null>(null);
  const [bars, setBars] = useState<OhlcvBar[]>([]);
  const [activeTab, setActiveTab] = useState<DetailTab>('trades');
  const [error, setError] = useState<string>('');
  const [msStartCount, setMsStartCount] = useState<number>(8);
  const [msWarmupBars, setMsWarmupBars] = useState<number>(250);
  const [msLoading, setMsLoading] = useState<boolean>(false);
  const [msError, setMsError] = useState<string>('');

  const klineRef = useRef<HTMLDivElement | null>(null);
  const chartApiRef = useRef<IChartApi | null>(null);
  const equityRef = useRef<HTMLDivElement | null>(null);
  const msChartRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!runId) return;
    let cancelled = false;
    setError('');
    setDetail(null);
    setBars([]);
    void (async () => {
      try {
        const d = await api.getBacktest(runId);
        if (cancelled) return;
        setDetail(d);
        if (d.status === 'succeeded') {
          const allBars: OhlcvBar[] = [];
          const pageSize = 5000;
          let offset = 0;
          let total = 1;
          while (offset < total) {
            const page = await api.getBacktestBars(runId, offset, pageSize);
            if (cancelled) return;
            total = page.total;
            allBars.push(...page.bars);
            if (page.bars.length === 0) break;
            offset += page.bars.length;
          }
          if (!cancelled) setBars(allBars);
        }
      } catch (err) {
        if (!cancelled) setError(String(err));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [runId]);

  useEffect(() => {
    const container = klineRef.current;
    if (!container || bars.length === 0 || !detail?.result) return;

    const chart = createChart(container, {
      height: 380,
      layout: {
        background: { color: isDark ? '#161b22' : '#ffffff' },
        textColor: isDark ? '#e6edf3' : '#161c24',
      },
      grid: {
        vertLines: { color: isDark ? '#21262d' : '#eef1f5' },
        horzLines: { color: isDark ? '#21262d' : '#eef1f5' },
      },
      timeScale: { timeVisible: true, secondsVisible: false },
    });
    chartApiRef.current = chart;

    const series = chart.addCandlestickSeries();
    series.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.22 } });
    series.setData(
      bars.map((b) => ({
        time: b.time as Time,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
      })),
    );

    const volSeries = chart.addHistogramSeries({
      priceFormat: { type: 'volume' },
      priceScaleId: '',
    });
    volSeries.priceScale().applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    volSeries.setData(
      bars.map((b) => ({
        time: b.time as Time,
        value: b.volume,
        color: b.close >= b.open ? 'rgba(22, 163, 74, 0.35)' : 'rgba(220, 38, 38, 0.35)',
      })),
    );

    const markers: SeriesMarker<Time>[] = detail.result.executions.map((ex) => ({
      time: Math.floor(new Date(ex.timestamp).getTime() / 1000) as Time,
      position: ex.side === 'BUY' ? 'belowBar' : 'aboveBar',
      color: ex.side === 'BUY' ? '#16a34a' : '#dc2626',
      shape: ex.side === 'BUY' ? 'arrowUp' : 'arrowDown',
      text: `${ex.side} ${ex.size}`,
    }));
    series.setMarkers(markers);
    chart.timeScale().fitContent();

    const ro = new ResizeObserver(() => {
      if (container.clientWidth > 0) {
        chart.applyOptions({ width: container.clientWidth });
      }
    });
    ro.observe(container);

    return () => {
      ro.disconnect();
      chartApiRef.current = null;
      chart.remove();
    };
  }, [bars, detail, isDark]);

  useEffect(() => {
    const container = equityRef.current;
    const curve = detail?.result?.equity_curve;
    if (!container || !curve || curve.length === 0) return;

    const chart = echarts.init(container, isDark ? 'dark' : undefined);
    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: { trigger: 'axis' },
      legend: { data: ['权益曲线', '回撤 (%)'] },
      grid: { left: 60, right: 55, top: 36, bottom: 30 },
      xAxis: { type: 'category', data: curve.map((p) => p.timestamp.slice(0, 16).replace('T', ' ')) },
      yAxis: [
        { type: 'value', name: detail.result?.metrics.currency ?? 'CNY', scale: true },
        { type: 'value', name: '回撤%', inverse: true },
      ],
      series: [
        { name: '权益曲线', type: 'line', showSymbol: false, data: curve.map((p) => p.equity) },
        {
          name: '回撤 (%)',
          type: 'line',
          yAxisIndex: 1,
          showSymbol: false,
          areaStyle: { opacity: 0.2 },
          data: curve.map((p) => p.drawdown_pct),
        },
      ],
    });
    const onResize = () => chart.resize();
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart.dispose();
    };
  }, [detail, isDark]);

  useEffect(() => {
    const container = msChartRef.current;
    const ms: MultiStartReport | null | undefined = detail?.result?.multi_start;
    if (activeTab !== 'multistart' || !container || !ms || ms.runs.length === 0) return;

    const chart = echarts.init(container, isDark ? 'dark' : undefined);
    chart.setOption({
      backgroundColor: 'transparent',
      tooltip: { trigger: 'axis' },
      legend: { data: ['收益率 (%)', '最大回撤 (%)'] },
      grid: { left: 55, right: 45, top: 36, bottom: 48 },
      xAxis: {
        type: 'category',
        data: ms.runs.map((r) => r.start_time.slice(0, 10)),
        axisLabel: { rotate: 20 },
      },
      yAxis: { type: 'value', name: '%' },
      series: [
        {
          name: '收益率 (%)',
          type: 'bar',
          data: ms.runs.map((r) => ({
            value: Number(r.total_return_pct.toFixed(2)),
            itemStyle: { color: r.total_return_pct >= 0 ? '#16a34a' : '#dc2626' },
          })),
        },
        {
          name: '最大回撤 (%)',
          type: 'line',
          data: ms.runs.map((r) => -Number(r.max_drawdown_pct.toFixed(2))),
          itemStyle: { color: '#f59e0b' },
        },
      ],
    });
    const onResize = () => chart.resize();
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chart.dispose();
    };
  }, [activeTab, detail, isDark]);

  async function handleRunMultiStart() {
    if (!detail) return;
    setMsLoading(true);
    setMsError('');
    try {
      const report = await api.runBacktestMultiStart(detail.id, {
        start_count: msStartCount,
        warmup_bars: msWarmupBars,
        close_on_end: true,
      });
      setDetail((prev) =>
        prev?.result
          ? { ...prev, result: { ...prev.result, multi_start: report } }
          : prev,
      );
    } catch (err) {
      setMsError(String(err));
    } finally {
      setMsLoading(false);
    }
  }

  function focusChartAt(startIso: string, endIso?: string) {
    if (!chartApiRef.current || bars.length === 0) return;
    const tStart = Math.floor(new Date(startIso).getTime() / 1000);
    const tEnd = endIso ? Math.floor(new Date(endIso).getTime() / 1000) : tStart;
    const pad = Math.max(3600 * 12, Math.floor((tEnd - tStart) * 0.5));
    chartApiRef.current.timeScale().setVisibleRange({
      from: (tStart - pad) as Time,
      to: (tEnd + pad) as Time,
    });
    klineRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  }

  function exportCsv(filename: string, headers: string[], rows: Array<Array<string | number>>) {
    const esc = (v: string | number) => {
      const s = String(v);
      return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };
    const csv = ['\uFEFF' + headers.map(esc).join(','), ...rows.map((r) => r.map(esc).join(','))].join('\n');
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  if (!runId) {
    return <div className="card">请先在“策略工作台”运行回测，或从“历史与数据源”选择一条历史回测记录。</div>;
  }
  if (error) {
    return <div className="card neg">加载报告失败: {error}</div>;
  }
  if (!detail) {
    return <div className="card">正在加载回测报告...</div>;
  }
  if (detail.status !== 'succeeded' || !detail.result) {
    return (
      <div className="card">
        <strong>状态: {detail.status}</strong>
        {detail.error_message && <p className="neg">{detail.error_message}</p>}
        <div className="log-box">{detail.logs}</div>
      </div>
    );
  }

  const m = detail.result.metrics;
  const marginRejectCount = (detail.logs.match(/Order Margin/g) ?? []).length;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div className="card" style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
        <div>
          <strong>{detail.strategy_name}</strong> · {detail.instrument} ({detail.contract_mode}
          {detail.contract ? `:${detail.contract}` : ''}) · {detail.timeframe} · {bars.length} 根 K 线
        </div>
        <span className="badge">计价币种: {m.currency}</span>
      </div>

      {marginRejectCount > 0 && (
        <div className="card" style={{ borderColor: 'var(--neg)' }}>
          <strong className="neg">
            注意：回测期间共有 {marginRejectCount} 次信号因可用保证金不足被拒单（Order Margin）
          </strong>
          <span style={{ marginLeft: 8, color: 'var(--muted)' }}>
            可在工作台调整初始资金或改用「固定金额/手」保证金，或在下方「运行日志」查看具体时间点。
          </span>
        </div>
      )}

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">总收益率</div>
          <div className={`kpi-value ${m.total_return_pct >= 0 ? 'pos' : 'neg'}`}>
            {m.total_return_pct.toFixed(2)}%
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">年化收益率</div>
          <div className="kpi-value">{m.annualized_return_pct.toFixed(2)}%</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">最大回撤</div>
          <div className="kpi-value neg">{m.max_drawdown_pct.toFixed(2)}%</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">夏普比率</div>
          <div className="kpi-value">
            {m.sharpe_ratio !== null && m.sharpe_ratio !== undefined ? m.sharpe_ratio.toFixed(2) : '--'}
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">完整交易数 / 胜率</div>
          <div className="kpi-value">
            {m.total_trades} / {m.win_rate_pct.toFixed(1)}%
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">盈亏比 / 手续费</div>
          <div className="kpi-value">
            {m.profit_factor !== null && m.profit_factor !== undefined ? m.profit_factor.toFixed(2) : '--'} /{' '}
            {m.total_commission.toFixed(1)}
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">期末权益 ({m.currency})</div>
          <div className="kpi-value">{m.final_equity.toLocaleString()}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">已平仓净盈亏 ({m.currency})</div>
          <div className={`kpi-value ${(m.realized_pnl ?? 0) >= 0 ? 'pos' : 'neg'}`}>
            {(m.realized_pnl ?? 0).toLocaleString()}
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">期末未平浮盈 ({m.currency})</div>
          <div className={`kpi-value ${(m.unrealized_pnl ?? 0) >= 0 ? 'pos' : 'neg'}`}>
            {(m.unrealized_pnl ?? 0).toLocaleString()}
          </div>
        </div>
      </div>

      <div className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 8 }}>
          <strong>K 线、成交量与买卖点标记（点击下方交易或成交行可定位）</strong>
          <button
            type="button"
            className="btn"
            onClick={() => chartApiRef.current?.timeScale().fitContent()}
          >
            重置缩放
          </button>
        </div>
        <div ref={klineRef} style={{ width: '100%' }} />
      </div>

      <div className="card">
        <strong style={{ display: 'block', marginBottom: 8 }}>权益曲线与水下回撤</strong>
        <div ref={equityRef} style={{ width: '100%', height: 280 }} />
      </div>

      <div className="card">
        <div className="tablist" role="tablist" aria-label="回测明细视图">
          {(
            [
              ['trades', `完整交易 (${detail.result.trades.length})`],
              ['executions', `成交明细 (${detail.result.executions.length})`],
              [
                'multistart',
                detail.result.multi_start
                  ? `多起点检验 (${detail.result.multi_start.positive_count}/${detail.result.multi_start.start_count} 正收益)`
                  : '多起点稳定性检验',
              ],
              ['rollovers', `主力换月 (${detail.result.rollovers.length})`],
              ['logs', '运行日志'],
              ['snapshot', '策略快照 (Strategy Snapshot)'],
            ] as const
          ).map(([key, label]) => (
            <button
              key={key}
              type="button"
              role="tab"
              aria-selected={activeTab === key}
              className="tab-btn"
              onClick={() => setActiveTab(key)}
            >
              {label}
            </button>
          ))}
        </div>

        {activeTab === 'trades' && (
          <div>
            <button
              type="button"
              className="btn"
              style={{ marginBottom: 8 }}
              onClick={() =>
                exportCsv(
                  `trades_${detail.id}.csv`,
                  ['direction', 'size', 'entry_time', 'entry_price', 'exit_time', 'exit_price', 'net_pnl', 'bars_held'],
                  detail.result!.trades.map((t) => [
                    t.direction,
                    t.size,
                    t.entry_time,
                    t.entry_price,
                    t.exit_time,
                    t.exit_price,
                    t.net_pnl,
                    t.bars_held,
                  ]),
                )
              }
            >
              导出 CSV
            </button>
            <div tabIndex={0} role="region" aria-label="完整交易表" className="table-wrapper">
              <table>
                <thead>
                  <tr>
                    <th>方向</th>
                    <th>手数</th>
                    <th>开仓时间</th>
                    <th>开仓价</th>
                    <th>平仓时间</th>
                    <th>平仓价</th>
                    <th>净盈亏</th>
                    <th>持仓柱数</th>
                  </tr>
                </thead>
                <tbody>
                  {detail.result.trades.map((t, idx) => (
                    <tr
                      key={idx}
                      style={{ cursor: 'pointer' }}
                      onClick={() => focusChartAt(t.entry_time, t.exit_time)}
                    >
                      <td>{t.direction}</td>
                      <td>{t.size}</td>
                      <td>{t.entry_time.slice(0, 19).replace('T', ' ')}</td>
                      <td>{t.entry_price.toFixed(2)}</td>
                      <td>{t.exit_time.slice(0, 19).replace('T', ' ')}</td>
                      <td>{t.exit_price.toFixed(2)}</td>
                      <td className={t.net_pnl >= 0 ? 'pos' : 'neg'}>{t.net_pnl.toFixed(2)}</td>
                      <td>{t.bars_held}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {activeTab === 'executions' && (
          <div tabIndex={0} role="region" aria-label="成交明细表" className="table-wrapper">
            <table>
              <thead>
                <tr>
                  <th>时间 (UTC)</th>
                  <th>方向</th>
                  <th>成交价</th>
                  <th>数量</th>
                  <th>手续费</th>
                </tr>
              </thead>
              <tbody>
                {detail.result.executions.map((ex, idx) => (
                  <tr
                    key={idx}
                    style={{ cursor: 'pointer' }}
                    onClick={() => focusChartAt(ex.timestamp)}
                  >
                    <td>{ex.timestamp.slice(0, 19).replace('T', ' ')}</td>
                    <td>{ex.side}</td>
                    <td>{ex.price.toFixed(2)}</td>
                    <td>{ex.size}</td>
                    <td>{ex.commission.toFixed(2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {activeTab === 'multistart' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'flex-end' }}>
              <label style={{ width: 150 }}>
                <span>采样起点个数</span>
                <select value={msStartCount} onChange={(e) => setMsStartCount(Number(e.target.value))}>
                  <option value={5}>5 个不同起点</option>
                  <option value={8}>8 个不同起点</option>
                  <option value={12}>12 个不同起点</option>
                  <option value={16}>16 个不同起点</option>
                </select>
              </label>
              <label style={{ width: 170 }}>
                <span>预热缓冲 K 线</span>
                <select value={msWarmupBars} onChange={(e) => setMsWarmupBars(Number(e.target.value))}>
                  <option value={0}>0（不预热，冷启动）</option>
                  <option value={250}>250 根（推荐）</option>
                  <option value={500}>500 根</option>
                </select>
              </label>
              <button
                type="button"
                className="btn btn-primary"
                disabled={msLoading}
                onClick={() => void handleRunMultiStart()}
              >
                {msLoading ? '正在评估不同起点...' : '运行多起点检验'}
              </button>
            </div>
            {msError && <div className="neg">{msError}</div>}

            {detail.result.multi_start ? (
              <>
                <div className="kpi-grid">
                  <div className="kpi-card">
                    <div className="kpi-label">正收益起点占比</div>
                    <div
                      className={`kpi-value ${detail.result.multi_start.positive_rate_pct >= 70 ? 'pos' : 'neg'}`}
                    >
                      {detail.result.multi_start.positive_count} / {detail.result.multi_start.start_count} (
                      {detail.result.multi_start.positive_rate_pct.toFixed(1)}%)
                    </div>
                  </div>
                  <div className="kpi-card">
                    <div className="kpi-label">平均 / 中位数收益</div>
                    <div className="kpi-value">
                      {detail.result.multi_start.mean_return_pct.toFixed(2)}% /{' '}
                      {detail.result.multi_start.median_return_pct.toFixed(2)}%
                    </div>
                  </div>
                  <div className="kpi-card">
                    <div className="kpi-label">最差起点 / 最佳起点</div>
                    <div className="kpi-value">
                      <span className={detail.result.multi_start.min_return_pct >= 0 ? 'pos' : 'neg'}>
                        {detail.result.multi_start.min_return_pct.toFixed(2)}%
                      </span>{' '}
                      /{' '}
                      <span className="pos">{detail.result.multi_start.max_return_pct.toFixed(2)}%</span>
                    </div>
                  </div>
                  <div className="kpi-card">
                    <div className="kpi-label">最差回撤 / 收益标准差</div>
                    <div className="kpi-value neg">
                      {detail.result.multi_start.worst_drawdown_pct.toFixed(2)}% /{' '}
                      {detail.result.multi_start.std_return_pct.toFixed(2)}%
                    </div>
                  </div>
                </div>
                <div ref={msChartRef} style={{ width: '100%', height: 260 }} />
                <div tabIndex={0} role="region" aria-label="多起点检验明细表" className="table-wrapper">
                  <table>
                    <thead>
                      <tr>
                        <th>起点时间 (UTC)</th>
                        <th>评估 K 线</th>
                        <th>总收益率</th>
                        <th>最大回撤</th>
                        <th>夏普比率</th>
                        <th>交易笔数 / 胜率</th>
                        <th>已平仓盈亏</th>
                      </tr>
                    </thead>
                    <tbody>
                      {detail.result.multi_start.runs.map((r, idx) => (
                        <tr key={idx}>
                          <td>{r.start_time.slice(0, 16).replace('T', ' ')}</td>
                          <td>{r.bars_count}</td>
                          <td className={r.total_return_pct >= 0 ? 'pos' : 'neg'}>
                            {r.total_return_pct.toFixed(2)}%
                          </td>
                          <td className="neg">{r.max_drawdown_pct.toFixed(2)}%</td>
                          <td>{r.sharpe_ratio?.toFixed(2) ?? '--'}</td>
                          <td>
                            {r.total_trades} / {r.win_rate_pct.toFixed(1)}%
                          </td>
                          <td className={r.realized_pnl >= 0 ? 'pos' : 'neg'}>
                            {r.realized_pnl.toFixed(2)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            ) : (
              <div style={{ color: 'var(--muted)', fontSize: 13 }}>
                点击上方“运行多起点检验”，将在同一时间区间内沿交易日切片出多个不同起点并保持指标预热，检查策略是否依赖单一幸运起点（Start-Date Bias）。
              </div>
            )}
          </div>
        )}

        {activeTab === 'rollovers' && (
          <div tabIndex={0} role="region" aria-label="主力换月表" className="table-wrapper">
            <table>
              <thead>
                <tr>
                  <th>交易日</th>
                  <th>旧合约</th>
                  <th>新主力合约</th>
                  <th>价差偏移</th>
                  <th>比例因子</th>
                </tr>
              </thead>
              <tbody>
                {detail.result.rollovers.map((r, idx) => (
                  <tr key={idx}>
                    <td>{r.trading_day}</td>
                    <td>{r.from_contract ?? '--'}</td>
                    <td>{r.to_contract}</td>
                    <td>{r.price_offset}</td>
                    <td>{r.ratio_factor}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}

        {activeTab === 'logs' && (
          <div>
            <pre className="log-box" style={{ maxHeight: 360 }}>
              {detail.logs || '暂无日志'}
            </pre>
          </div>
        )}

        {activeTab === 'snapshot' && (
          <div>
            <pre className="log-box" style={{ maxHeight: 360 }}>
              {detail.strategy_code_snapshot}
            </pre>
          </div>
        )}
      </div>
    </div>
  );
}
