import { useEffect, useState } from 'react';
import { api } from '../api/client';
import type {
  BacktestRunSummary,
  DataSourceMapping,
  DataSourcePreview,
  InstrumentCode,
} from '../api/types';

interface Props {
  datasources: DataSourceMapping[];
  onDatasourcesChanged: () => Promise<void>;
  onOpenReport: (runId: string) => void;
  onReloadToWorkbench: (runId: string) => void;
}

export function HistoryDataSourcesView({
  datasources,
  onDatasourcesChanged,
  onOpenReport,
  onReloadToWorkbench,
}: Props) {
  const [runs, setRuns] = useState<BacktestRunSummary[]>([]);
  const [preview, setPreview] = useState<DataSourcePreview | null>(null);
  const [previewMsg, setPreviewMsg] = useState<string>('');
  const [tables, setTables] = useState<string[]>([]);
  const [columns, setColumns] = useState<Array<{ name: string; type: string }>>([]);

  const [newDs, setNewDs] = useState<DataSourceMapping>({
    name: '',
    instrument: 'AU',
    schema_name: 'public',
    table_name: 'market_bars_1h',
    symbol_pattern: 'au%.SHFE',
    source_timeframe: '1h',
    source_timezone: 'Asia/Shanghai',
    ts_col: 'data_timestamp',
    symbol_col: 'vt_symbol',
    open_col: 'open_price',
    high_col: 'high_price',
    low_col: 'low_price',
    close_col: 'close_price',
    volume_col: 'volume',
    oi_col: '',
  });

  async function refreshRuns() {
    setRuns(await api.listBacktests());
  }

  useEffect(() => {
    void refreshRuns();
  }, []);

  async function handleInspectTables() {
    try {
      const res = await api.inspectPg({ schema_name: newDs.schema_name, table_name: newDs.table_name });
      setTables(res.tables);
      setColumns(res.columns);
      setPreviewMsg(`探测成功，发现 ${res.tables.length} 张表，当前表 ${res.columns.length} 列`);
    } catch (err) {
      setPreviewMsg(`探测失败: ${String(err)}`);
    }
  }

  async function handlePreview(id: string) {
    try {
      const res = await api.previewDatasource(id);
      setPreview(res);
      setPreviewMsg(`探测到 ${res.contracts.length} 个合约`);
    } catch (err) {
      setPreviewMsg(`预览失败: ${String(err)}`);
    }
  }

  async function handleCreateDs() {
    if (!newDs.name.trim()) return;
    try {
      await api.createDatasource({
        ...newDs,
        oi_col: newDs.oi_col?.trim() ? newDs.oi_col.trim() : null,
      });
      setNewDs({ ...newDs, name: '' });
      setPreviewMsg('数据源映射已添加');
      await onDatasourcesChanged();
    } catch (err) {
      setPreviewMsg(`新增数据源失败: ${String(err)}`);
    }
  }

  async function handleDeleteDs(id: string) {
    if (!window.confirm('确认删除该数据源配置吗？')) return;
    try {
      await api.deleteDatasource(id);
      await onDatasourcesChanged();
    } catch (err) {
      setPreviewMsg(`删除数据源失败: ${String(err)}`);
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <section className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
          <strong>回测历史记录</strong>
          <button type="button" className="btn" onClick={() => void refreshRuns()}>
            刷新
          </button>
        </div>
        <div tabIndex={0} role="region" aria-label="回测历史表" className="table-wrapper">
          <table>
            <thead>
              <tr>
                <th>时间</th>
                <th>策略</th>
                <th>标的</th>
                <th>周期</th>
                <th>状态</th>
                <th>总收益</th>
                <th>最大回撤</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id}>
                  <td>{r.created_at?.slice(0, 19).replace('T', ' ') ?? '--'}</td>
                  <td>{r.strategy_name}</td>
                  <td>{r.instrument}</td>
                  <td>{r.timeframe}</td>
                  <td>
                    <span className="badge">{r.status}</span>
                  </td>
                  <td className={(r.metrics?.total_return_pct ?? 0) >= 0 ? 'pos' : 'neg'}>
                    {r.metrics ? `${r.metrics.total_return_pct.toFixed(2)}%` : '--'}
                  </td>
                  <td>{r.metrics ? `${r.metrics.max_drawdown_pct.toFixed(2)}%` : '--'}</td>
                  <td style={{ display: 'flex', gap: 6 }}>
                    <button type="button" className="btn" onClick={() => onOpenReport(r.id)}>
                      打开报告
                    </button>
                    <button type="button" className="btn" onClick={() => onReloadToWorkbench(r.id)}>
                      加载回工作台
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
          <strong>PostgreSQL 只读数据源映射</strong>
          {previewMsg && <span className="badge">{previewMsg}</span>}
        </div>

        <div tabIndex={0} role="region" aria-label="数据源列表" className="table-wrapper" style={{ marginBottom: 12 }}>
          <table>
            <thead>
              <tr>
                <th>名称</th>
                <th>标的</th>
                <th>Schema.Table</th>
                <th>合约匹配</th>
                <th>原始周期</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {datasources.map((d) => (
                <tr key={d.id ?? d.name}>
                  <td>{d.name}</td>
                  <td>{d.instrument}</td>
                  <td>
                    {d.schema_name}.{d.table_name}
                  </td>
                  <td>{d.symbol_pattern}</td>
                  <td>{d.source_timeframe}</td>
                  <td style={{ display: 'flex', gap: 6 }}>
                    {d.id && (
                      <>
                        <button type="button" className="btn" onClick={() => void handlePreview(d.id!)}>
                          测试预览
                        </button>
                        <button
                          type="button"
                          className="btn btn-danger"
                          onClick={() => void handleDeleteDs(d.id!)}
                        >
                          删除
                        </button>
                      </>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))', gap: 8, marginBottom: 10 }}>
          <label>
            <span>数据源名称</span>
            <input
              value={newDs.name}
              onChange={(e) => setNewDs({ ...newDs, name: e.target.value })}
              placeholder="例如: 沪金小时线"
            />
          </label>
          <label>
            <span>标的</span>
            <select
              value={newDs.instrument}
              onChange={(e) => setNewDs({ ...newDs, instrument: e.target.value as InstrumentCode })}
            >
              <option value="AU">AU</option>
              <option value="GC">GC</option>
              <option value="XAU">XAU</option>
            </select>
          </label>
          <label>
            <span>Schema</span>
            <input
              value={newDs.schema_name}
              onChange={(e) => setNewDs({ ...newDs, schema_name: e.target.value })}
            />
          </label>
          <label>
            <span>表名 ({tables.length > 0 ? `${tables.length} 张` : 'public'})</span>
            <input
              list="pg-tables-list"
              value={newDs.table_name}
              onChange={(e) => setNewDs({ ...newDs, table_name: e.target.value })}
            />
            <datalist id="pg-tables-list">
              {tables.map((t) => (
                <option key={t} value={t} />
              ))}
            </datalist>
          </label>
          <label>
            <span>Symbol LIKE</span>
            <input
              value={newDs.symbol_pattern}
              onChange={(e) => setNewDs({ ...newDs, symbol_pattern: e.target.value })}
            />
          </label>
          <label>
            <span>原始周期</span>
            <select
              value={newDs.source_timeframe}
              onChange={(e) => setNewDs({ ...newDs, source_timeframe: e.target.value })}
            >
              <option value="1m">1m</option>
              <option value="5m">5m</option>
              <option value="15m">15m</option>
              <option value="1h">1h</option>
              <option value="1d">1d</option>
            </select>
          </label>
          <label>
            <span>时间列</span>
            <input
              list="pg-cols-list"
              value={newDs.ts_col}
              onChange={(e) => setNewDs({ ...newDs, ts_col: e.target.value })}
            />
          </label>
          <label>
            <span>合约列</span>
            <input
              list="pg-cols-list"
              value={newDs.symbol_col}
              onChange={(e) => setNewDs({ ...newDs, symbol_col: e.target.value })}
            />
          </label>
          <label>
            <span>持仓量列 (可选)</span>
            <input
              list="pg-cols-list"
              value={newDs.oi_col ?? ''}
              placeholder="留空则按成交量"
              onChange={(e) => setNewDs({ ...newDs, oi_col: e.target.value })}
            />
          </label>
        </div>
        <datalist id="pg-cols-list">
          {columns.map((c) => (
            <option key={c.name} value={c.name}>
              {c.type}
            </option>
          ))}
        </datalist>

        <div style={{ display: 'flex', gap: 8 }}>
          <button type="button" className="btn" onClick={() => void handleInspectTables()}>
            探测 PG 表结构
          </button>
          <button type="button" className="btn btn-primary" onClick={() => void handleCreateDs()}>
            保存新数据源映射
          </button>
        </div>

        {preview && (
          <div style={{ marginTop: 12, display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div>
              <strong>合约覆盖范围 ({preview.contracts.length} 个合约)</strong>
              <div tabIndex={0} role="region" aria-label="合约预览" className="table-wrapper" style={{ marginTop: 6 }}>
                <table>
                  <thead>
                    <tr>
                      <th>合约</th>
                      <th>起始时间 (UTC)</th>
                      <th>最新时间 (UTC)</th>
                      <th>Bar 数</th>
                    </tr>
                  </thead>
                  <tbody>
                    {preview.contracts.slice(0, 15).map((c) => (
                      <tr key={c.contract}>
                        <td>{c.contract}</td>
                        <td>{c.min_ts?.slice(0, 19).replace('T', ' ')}</td>
                        <td>{c.max_ts?.slice(0, 19).replace('T', ' ')}</td>
                        <td>{c.count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            {preview.samples.length > 0 && (
              <div>
                <strong>最新样本 Bar（已归一化为 UTC）</strong>
                <div tabIndex={0} role="region" aria-label="样本行情" className="table-wrapper" style={{ marginTop: 6 }}>
                  <table>
                    <thead>
                      <tr>
                        <th>时间 (UTC)</th>
                        <th>合约</th>
                        <th>开</th>
                        <th>高</th>
                        <th>低</th>
                        <th>收</th>
                        <th>量</th>
                      </tr>
                    </thead>
                    <tbody>
                      {preview.samples.map((s, idx) => (
                        <tr key={idx}>
                          <td>{s.timestamp?.slice(0, 19).replace('T', ' ')}</td>
                          <td>{s.contract}</td>
                          <td>{s.open}</td>
                          <td>{s.high}</td>
                          <td>{s.low}</td>
                          <td>{s.close}</td>
                          <td>{s.volume}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
        )}
      </section>
    </div>
  );
}
