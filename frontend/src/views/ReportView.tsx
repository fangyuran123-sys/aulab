import { useEffect, useRef, useState } from 'react';
import { createChart, type SeriesMarker, type Time } from 'lightweight-charts';
import * as echarts from 'echarts';
import { api } from '../api/client';
import type { BacktestRunDetail, OhlcvBar } from '../api/types';

interface Props {
  runId: string | null;
  isDark: boolean;
}

type DetailTab = 'trades' | 'executions' | 'rollovers' | 'snapshot';

export function ReportView({ runId, isDark }: Props) {
  const [detail, setDetail] = useState<BacktestRunDetail | null>(null);
  const [bars, setBars] = useState<OhlcvBar[]>([]);
  const [activeTab, setActiveTab] = useState<DetailTab>('trades');
  const [error, setError] = useState<string>('');

  const klineRef = useRef<HTMLDivElement | null>(null);
  const equityRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!runId) return;
    setError('');
    void (async () => {
      try {
        const d = await api.getBacktest(runId);
        setDetail(d);
        if (d.status === 'succeeded') {
          const b = await api.getBacktestBars(runId, 0, 5000);
          setBars(b.bars);
        }
      } catch (err) {
        setError(String(err));
      }
    })();
  }, [runId]);

  useEffect(() => {
    const container = klineRef.current;
    if (!container || bars.length === 0 || !detail?.result) return;

    const chart = createChart(container, {
      height: 360,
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
    const series = chart.addCandlestickSeries();
    series.setData(
      bars.map((b) => ({
        time: b.time as Time,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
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

    return () => chart.remove();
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

  function exportCsv(filename: string, headers: string[], rows: Array<Array<string | number>>) {
    const csv = [headers.join(','), ...rows.map((r) => r.join(','))].join('\n');
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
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

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <div className="card" style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
        <div>
          <strong>{detail.strategy_name}</strong> · {detail.instrument} ({detail.contract_mode}
          {detail.contract ? `:${detail.contract}` : ''}) · {detail.timeframe}
        </div>
        <span className="badge">计价币种: {m.currency}</span>
      </div>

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
          <div className="kpi-value">{m.sharpe_ratio !== null && m.sharpe_ratio !== undefined ? m.sharpe_ratio.toFixed(2) : '--'}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">完整交易数 / 胜率</div>
          <div className="kpi-value">
            {m.total_trades} / {m.win_rate_pct.toFixed(1)}%
          </div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">期末权益 ({m.currency})</div>
          <div className="kpi-value">{m.final_equity.toLocaleString()}</div>
        </div>
      </div>

      <div className="card">
        <strong style={{ display: 'block', marginBottom: 8 }}>K 线与买卖点标记</strong>
        <div ref={klineRef} style={{ width: '100%' }} />
      </div>

      <div className="card">
        <strong style={{ display: 'block', marginBottom: 8 }}>权益曲线与水下回撤</strong>
        <div ref={equityRef} style={{ width: '100%', height: 280 }} />
      </div>

      <div className="card">
        <div className="tablist" role="tablist" aria-label="回测明细视图">
          {([
            ['trades', `完整交易 (${detail.result.trades.length})`],
            ['executions', `成交明细 (${detail.result.executions.length})`],
            ['rollovers', `主力换月 (${detail.result.rollovers.length})`],
            ['snapshot', '策略快照 (Strategy Snapshot)'],
          ] as const).map(([key, label]) => (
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
                    <tr key={idx}>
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
                  <tr key={idx}>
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
