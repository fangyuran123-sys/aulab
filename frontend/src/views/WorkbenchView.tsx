import { useEffect, useRef, useState } from 'react';
import Editor from '@monaco-editor/react';
import { api } from '../api/client';
import type {
  BacktestSubmitPayload,
  DataSourceMapping,
  DataSourcePreview,
  InstrumentCode,
  InstrumentSpec,
  RollAdjustMethod,
  RunStatus,
  StrategySummary,
  TradingCostModel,
} from '../api/types';
import type { WorkbenchPreset } from './SweepView';

const TIMEFRAME_ORDER: Record<BacktestSubmitPayload['timeframe'], number> = {
  '1m': 1,
  '5m': 5,
  '15m': 15,
  '1h': 60,
  '1d': 1440,
};

const STARTER_STRATEGY_CODE = `import backtrader as bt
from aulab.sdk import BaseGoldStrategy, ParamSpec


class CustomGoldStrategy(BaseGoldStrategy):
    strategy_id = "custom_gold"
    strategy_name = "自定义黄金策略"
    category = "自定义"
    description = "基于 BaseGoldStrategy 编写的示例策略。"
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="period", label="均线周期", type="int", default=20, min=5, max=200, step=1),
        ParamSpec(name="lots", label="手数", type="int", default=1, min=1, max=20, step=1),
    )

    def on_init(self) -> None:
        self.sma = bt.indicators.SMA(self.data.close, period=int(self.param("period")))
        self.set_risk_rules(stop_loss_pct=0.015, take_profit_pct=0.03)

    def on_bar(self) -> None:
        lots = int(self.param("lots"))
        if float(self.data.close[0]) > float(self.sma[0]) and self.get_position() <= 0:
            self.open_long(size=lots)
        elif float(self.data.close[0]) < float(self.sma[0]) and self.get_position() >= 0:
            self.open_short(size=lots)
`;

interface Props {
  instruments: InstrumentSpec[];
  datasources: DataSourceMapping[];
  strategies: StrategySummary[];
  isDark: boolean;
  preset: WorkbenchPreset | null;
  onPresetConsumed: () => void;
  onStrategiesChanged: () => Promise<void>;
  onOpenReport: (runId: string) => void;
}

export function WorkbenchView({
  instruments,
  datasources,
  strategies,
  isDark,
  preset,
  onPresetConsumed,
  onStrategiesChanged,
  onOpenReport,
}: Props) {
  const [selectedId, setSelectedId] = useState<string>(strategies[0]?.id ?? '');
  const selectedStrategy = strategies.find((s) => s.id === selectedId) ?? strategies[0];

  const [draftName, setDraftName] = useState('');
  const [draftCode, setDraftCode] = useState('');
  const [validationMsg, setValidationMsg] = useState<string>('');

  const [instrument, setInstrument] = useState<InstrumentCode>('AU');
  const [datasourceId, setDatasourceId] = useState<string>('');
  const [contractMode, setContractMode] = useState<'continuous' | 'single'>('continuous');
  const [contract, setContract] = useState<string>('');
  const [contractInfos, setContractInfos] = useState<DataSourcePreview['contracts']>([]);
  const [rollAdjust, setRollAdjust] = useState<RollAdjustMethod>('backward_additive');
  const [closeOnEnd, setCloseOnEnd] = useState<boolean>(false);
  const [warmupBars, setWarmupBars] = useState<number>(250);
  const [timeframe, setTimeframe] = useState<BacktestSubmitPayload['timeframe']>('1h');
  const [startDate, setStartDate] = useState('2026-09-02');
  const [endDate, setEndDate] = useState('2026-11-26');
  const [paramValues, setParamValues] = useState<Record<string, number | boolean | string>>({});
  const [costModel, setCostModel] = useState<TradingCostModel | null>(null);

  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [runStatus, setRunStatus] = useState<RunStatus | null>(null);
  const [runError, setRunError] = useState<string>('');
  const [logs, setLogs] = useState<string>('');

  // Guards so cross-view preset application is never overwritten by strategy/instrument default effects.
  const skipStrategyDefaultsRef = useRef(false);
  const skipInstrumentDefaultsRef = useRef(false);

  useEffect(() => {
    if (!selectedId && strategies.length > 0) {
      setSelectedId(strategies[0].id);
    }
  }, [strategies, selectedId]);

  useEffect(() => {
    if (!selectedStrategy) return;
    setDraftName(selectedStrategy.name);
    setDraftCode(selectedStrategy.code);
    setValidationMsg('');
    if (skipStrategyDefaultsRef.current) {
      skipStrategyDefaultsRef.current = false;
      return;
    }
    const defaults: Record<string, number | boolean | string> = {};
    for (const p of selectedStrategy.params) {
      defaults[p.name] = p.default;
    }
    setParamValues(defaults);
  }, [selectedStrategy?.id]);

  useEffect(() => {
    if (preset) {
      skipStrategyDefaultsRef.current = preset.strategy_id !== selectedId;
      skipInstrumentDefaultsRef.current = true;
      setSelectedId(preset.strategy_id);
      setInstrument(preset.instrument);
      setDatasourceId(preset.datasource_id);
      setContractMode(preset.contract_mode);
      setContract(preset.contract ?? '');
      setRollAdjust(preset.roll_adjust);
      setTimeframe(preset.timeframe);
      setStartDate(preset.start_date);
      setEndDate(preset.end_date);
      setParamValues({ ...preset.params });
      setCostModel({ ...preset.cost });
      onPresetConsumed();
      return;
    }

    if (skipInstrumentDefaultsRef.current) {
      skipInstrumentDefaultsRef.current = false;
      return;
    }

    const instSpec = instruments.find((i) => i.code === instrument);
    if (instSpec) {
      setCostModel({ ...instSpec.default_cost });
    }
    const instSources = datasources.filter((d) => d.instrument === instrument);
    const preferred =
      instSources.find((d) => d.source_timeframe === '1h') ?? instSources[0];
    if (preferred?.id) {
      setDatasourceId(preferred.id);
    }
  }, [instrument, instruments, datasources, preset]);

  const currentDs = datasources.find((d) => d.id === datasourceId);
  const sourceMinMinutes =
    TIMEFRAME_ORDER[(currentDs?.source_timeframe as BacktestSubmitPayload['timeframe']) ?? '1m'] ?? 1;

  useEffect(() => {
    if (TIMEFRAME_ORDER[timeframe] < sourceMinMinutes) {
      const validTf = (Object.keys(TIMEFRAME_ORDER) as Array<BacktestSubmitPayload['timeframe']>).find(
        (tf) => TIMEFRAME_ORDER[tf] >= sourceMinMinutes,
      );
      if (validTf) setTimeframe(validTf);
    }
  }, [sourceMinMinutes, timeframe]);

  useEffect(() => {
    if (!datasourceId) return;
    let cancelled = false;
    void (async () => {
      try {
        const prev = await api.previewDatasource(datasourceId);
        if (cancelled) return;
        setContractInfos(prev.contracts);
        const list = prev.contracts.map((c) => c.contract);
        if (list.length > 0) {
          setContract((prevContract) => (list.includes(prevContract) ? prevContract : list[0]));
        }
      } catch {
        if (!cancelled) setContractInfos([]);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [datasourceId]);

  useEffect(() => {
    if (!activeRunId) return;
    let stopped = false;

    const syncDetail = async () => {
      try {
        const d = await api.getBacktest(activeRunId);
        if (stopped) return;
        setRunStatus(d.status);
        setLogs(d.logs);
        setRunError(d.error_message ?? '');
        if (['succeeded', 'failed', 'cancelled'].includes(d.status)) {
          stopped = true;
        }
      } catch {
        // Ignore transient poll errors while task initializes.
      }
    };

    const es = new EventSource(`/api/backtests/${activeRunId}/stream`);
    es.onmessage = (ev) => {
      try {
        const data = JSON.parse(ev.data) as {
          status?: RunStatus;
          logs?: string;
          error_message?: string;
          error?: string;
        };
        if (data.error) {
          stopped = true;
          setRunError(data.error);
          es.close();
          return;
        }
        if (data.status) setRunStatus(data.status);
        if (data.logs !== undefined) setLogs(data.logs);
        if (data.error_message) setRunError(data.error_message);
        if (data.status && ['succeeded', 'failed', 'cancelled'].includes(data.status)) {
          stopped = true;
          es.close();
        }
      } catch {
        // Ignore malformed SSE chunks
      }
    };
    es.onerror = () => es.close();

    const timer = window.setInterval(() => {
      if (!stopped) void syncDetail();
    }, 1500);

    return () => {
      stopped = true;
      es.close();
      window.clearInterval(timer);
    };
  }, [activeRunId]);

  async function handleValidate() {
    try {
      const res = await api.validateStrategy(draftCode);
      setValidationMsg(res.valid ? '语法与安全白名单校验通过' : `校验失败: ${res.error ?? '未知错误'}`);
    } catch (err) {
      setValidationMsg(`校验请求失败: ${String(err)}`);
    }
  }

  async function handleSaveDraft() {
    if (!selectedStrategy || selectedStrategy.readonly) return;
    try {
      await api.updateStrategy(selectedStrategy.id, {
        name: draftName,
        description: selectedStrategy.description,
        code: draftCode,
        supported_instruments: selectedStrategy.supported_instruments,
        default_timeframe: selectedStrategy.default_timeframe,
      });
      setValidationMsg('草稿已保存');
      await onStrategiesChanged();
    } catch (err) {
      setValidationMsg(`保存失败: ${String(err)}`);
      throw err;
    }
  }

  async function handleCreateNew(baseCode?: string, baseName?: string) {
    try {
      const created = await api.createStrategy({
        name: baseName ? `${baseName} (副本)` : '新建黄金策略',
        description: '页面编辑策略',
        code: baseCode ?? STARTER_STRATEGY_CODE,
      });
      await onStrategiesChanged();
      setSelectedId(created.id);
    } catch (err) {
      setValidationMsg(`创建策略失败: ${String(err)}`);
    }
  }

  async function handleDeleteDraft() {
    if (!selectedStrategy || selectedStrategy.readonly) return;
    if (!window.confirm(`确认删除策略「${selectedStrategy.name}」吗？此操作不可撤销。`)) return;
    const deletedId = selectedStrategy.id;
    try {
      await api.deleteStrategy(deletedId);
      await onStrategiesChanged();
      const fallback = strategies.find((s) => s.id !== deletedId);
      setSelectedId(fallback?.id ?? '');
    } catch (err) {
      setValidationMsg(`删除失败: ${String(err)}`);
    }
  }

  async function handleRunBacktest() {
    if (!selectedStrategy || !datasourceId) return;
    setRunError('');
    try {
      if (!selectedStrategy.readonly) {
        await handleSaveDraft();
      }
      const payload: BacktestSubmitPayload = {
        strategy_id: selectedStrategy.id,
        instrument,
        datasource_id: datasourceId,
        contract_mode: contractMode,
        contract: contractMode === 'single' && contract ? contract : null,
        roll_adjust: rollAdjust,
        timeframe,
        start_time: `${startDate}T00:00:00Z`,
        end_time: `${endDate}T23:59:59Z`,
        params: paramValues,
        cost_override: costModel,
        close_on_end: closeOnEnd,
        warmup_bars: warmupBars,
      };
      setLogs('正在提交回测任务...\n');
      const res = await api.submitBacktest(payload);
      setActiveRunId(res.run_id);
      setRunStatus('pending');
    } catch (err) {
      setRunError(String(err));
    }
  }

  async function handleCancel() {
    if (!activeRunId) return;
    await api.cancelBacktest(activeRunId);
  }

  const instDatasources = datasources.filter((d) => d.instrument === instrument);
  const activeCurrency = instruments.find((i) => i.code === instrument)?.currency ?? 'CNY';

  return (
    <div className="workbench-grid">
      <aside className="card">
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
          <strong>策略列表</strong>
          <button type="button" className="btn" onClick={() => void handleCreateNew()}>
            + 新建
          </button>
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {Array.from(
            strategies.reduce<Map<string, StrategySummary[]>>((groups, item) => {
              const cat = item.category || '自定义';
              const list = groups.get(cat) ?? [];
              list.push(item);
              groups.set(cat, list);
              return groups;
            }, new Map()),
          ).map(([category, items]) => (
            <div key={category} style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, color: 'var(--muted)', paddingTop: 4 }}>
                <strong>{category}</strong>
                <span>{items.length}</span>
              </div>
              {items.map((s) => (
                <button
                  key={s.id}
                  type="button"
                  onClick={() => setSelectedId(s.id)}
                  className="btn"
                  style={{
                    justifyContent: 'space-between',
                    borderColor: s.id === selectedStrategy?.id ? 'var(--accent)' : undefined,
                    textAlign: 'left',
                  }}
                >
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{s.name}</span>
                  <span className="badge">{s.readonly ? '内置' : '自编'}</span>
                </button>
              ))}
            </div>
          ))}
        </div>
      </aside>

      <section style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="card">
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', marginBottom: 10 }}>
            {selectedStrategy?.readonly ? (
              <>
                <strong>{selectedStrategy.name}</strong>
                <span className="badge">{selectedStrategy.category}</span>
                <span className="badge">内置只读源码</span>
                <button
                  type="button"
                  className="btn"
                  onClick={() => void handleCreateNew(selectedStrategy.code, selectedStrategy.name)}
                >
                  复制为页面策略
                </button>
              </>
            ) : (
              <>
                <input
                  aria-label="策略名称"
                  value={draftName}
                  onChange={(e) => setDraftName(e.target.value)}
                  style={{ maxWidth: 240 }}
                />
                <button type="button" className="btn" onClick={() => void handleValidate()}>
                  校验代码
                </button>
                <button type="button" className="btn btn-primary" onClick={() => void handleSaveDraft()}>
                  保存草稿
                </button>
                <button type="button" className="btn btn-danger" onClick={() => void handleDeleteDraft()}>
                  删除
                </button>
              </>
            )}
            {validationMsg && <span className="badge">{validationMsg}</span>}
          </div>

          <details style={{ marginBottom: 10 }}>
            <summary style={{ cursor: 'pointer', color: 'var(--muted)', fontSize: 13 }}>
              BaseGoldStrategy SDK 速查（生命周期 / 下单 / 风控 / 时段原语）
            </summary>
            <div className="log-box" style={{ marginTop: 6, maxHeight: 160 }}>
              {`生命周期: on_init(self) 初始化 bt.indicators.* | on_bar(self) 每根Bar收盘执行信号
参数声明: param_specs = (ParamSpec(name, label, type, default, min, max, step), ...) | self.param("name")
下单原语: open_long(size=1 | pct=0.3) | open_short(size=1 | pct=0.3) | close_position(reason="")
状态查询: get_position() -> float | get_equity() -> float | bar_datetime() -> UTC datetime | log(msg)
风控模板: set_risk_rules(stop_loss_pct=0.015, take_profit_pct=0.03, trailing_stop_pct=None, atr_stop_mult=None)
时段原语: in_session() -> bool | is_session_close_bar(minutes_before=15) -> bool`}
            </div>
          </details>

          <div style={{ height: 460, border: '1px solid var(--border)', borderRadius: 6, overflow: 'hidden' }}>
            <Editor
              height="100%"
              defaultLanguage="python"
              theme={isDark ? 'vs-dark' : 'light'}
              value={draftCode}
              onChange={(val) => setDraftCode(val ?? '')}
              options={{
                readOnly: selectedStrategy?.readonly ?? true,
                minimap: { enabled: false },
                fontSize: 13,
                scrollBeyondLastLine: false,
              }}
            />
          </div>
        </div>

        <div className="card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
            <strong>执行状态与日志 {runStatus ? `(${runStatus})` : ''}</strong>
            {runStatus === 'succeeded' && activeRunId && (
              <button type="button" className="btn btn-primary" onClick={() => onOpenReport(activeRunId)}>
                查看回测报告 →
              </button>
            )}
          </div>
          {runError && <p className="neg" style={{ margin: '0 0 8px' }}>{runError}</p>}
          <div className="log-box">{logs || '等待运行回测...'}</div>
        </div>
      </section>

      <aside className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <strong>回测参数与成本配置</strong>

        <label>
          <span>标的 (Instrument · {activeCurrency})</span>
          <select value={instrument} onChange={(e) => setInstrument(e.target.value as InstrumentCode)}>
            {instruments.map((i) => (
              <option key={i.code} value={i.code}>
                {i.name}
              </option>
            ))}
          </select>
        </label>

        <label>
          <span>PG 数据源</span>
          <select value={datasourceId} onChange={(e) => setDatasourceId(e.target.value)}>
            {instDatasources.map((d) => (
              <option key={d.id ?? d.name} value={d.id ?? ''}>
                {d.name}
              </option>
            ))}
          </select>
        </label>

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
          <label>
            <span>合约模式</span>
            <select
              value={contractMode}
              onChange={(e) => setContractMode(e.target.value as 'continuous' | 'single')}
            >
              <option value="continuous">动态主力连续</option>
              <option value="single">指定单合约</option>
            </select>
          </label>
          <label>
            <span>K 线周期</span>
            <select
              value={timeframe}
              onChange={(e) => setTimeframe(e.target.value as BacktestSubmitPayload['timeframe'])}
            >
              {(Object.keys(TIMEFRAME_ORDER) as Array<BacktestSubmitPayload['timeframe']>).map((tf) => (
                <option key={tf} value={tf} disabled={TIMEFRAME_ORDER[tf] < sourceMinMinutes}>
                  {tf}
                </option>
              ))}
            </select>
          </label>
        </div>

        {contractMode === 'continuous' ? (
          <label>
            <span>换月复权方式</span>
            <select value={rollAdjust} onChange={(e) => setRollAdjust(e.target.value as RollAdjustMethod)}>
              <option value="backward_additive">后复权价差平移</option>
              <option value="ratio">比例复权</option>
              <option value="raw">不复权</option>
            </select>
          </label>
        ) : (
          <div>
            <label>
              <span>指定合约（按成交量降序）</span>
              {contractInfos.length > 0 ? (
                <select value={contract} onChange={(e) => setContract(e.target.value)}>
                  {contractInfos.map((c) => (
                    <option key={c.contract} value={c.contract}>
                      {c.contract} ({c.min_ts?.slice(5, 10) ?? ''}~{c.max_ts?.slice(5, 10) ?? ''} · 量
                      {Math.round(c.total_volume ?? 0).toLocaleString()})
                    </option>
                  ))}
                </select>
              ) : (
                <input value={contract} onChange={(e) => setContract(e.target.value)} placeholder="GC2612.COMEX" />
              )}
            </label>
            {(() => {
              const info = contractInfos.find((c) => c.contract === contract);
              if (!info?.min_ts || !info?.max_ts) return null;
              const minD = info.min_ts.slice(0, 10);
              const maxD = info.max_ts.slice(0, 10);
              return (
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: 4, fontSize: 12, color: 'var(--muted)' }}>
                  <span>数据覆盖: {minD} ~ {maxD}</span>
                  <button
                    type="button"
                    className="btn"
                    style={{ padding: '2px 8px', fontSize: 11 }}
                    onClick={() => {
                      setStartDate(minD);
                      setEndDate(maxD);
                    }}
                  >
                    填入该区间
                  </button>
                </div>
              );
            })()}
          </div>
        )}

        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
          <label>
            <span>开始日期</span>
            <input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
          </label>
          <label>
            <span>结束日期</span>
            <input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
          </label>
        </div>

        {selectedStrategy && selectedStrategy.params.length > 0 && (
          <div style={{ borderTop: '1px solid var(--border)', paddingTop: 8 }}>
            <strong style={{ display: 'block', marginBottom: 6 }}>策略参数</strong>
            {selectedStrategy.params.map((p) => (
              <label key={p.name} style={{ display: 'block', marginBottom: 6 }}>
                <span>{p.label}</span>
                <input
                  type={p.type === 'int' || p.type === 'float' ? 'number' : 'text'}
                  step={p.step ?? undefined}
                  value={String(paramValues[p.name] ?? p.default)}
                  onChange={(e) =>
                    setParamValues((prev) => ({
                      ...prev,
                      [p.name]:
                        p.type === 'int'
                          ? Number.parseInt(e.target.value, 10) || 0
                          : p.type === 'float'
                            ? Number.parseFloat(e.target.value) || 0
                            : e.target.value,
                    }))
                  }
                />
              </label>
            ))}
          </div>
        )}

        {costModel && (
          <div style={{ borderTop: '1px solid var(--border)', paddingTop: 8 }}>
            <strong style={{ display: 'block', marginBottom: 6 }}>交易成本模型 ({activeCurrency})</strong>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
              <label>
                <span>初始资金</span>
                <input
                  type="number"
                  value={costModel.initial_capital}
                  onChange={(e) =>
                    setCostModel({ ...costModel, initial_capital: Number(e.target.value) || 100000 })
                  }
                />
              </label>
              <label>
                <span>保证金方式</span>
                <select
                  value={costModel.margin_mode ?? 'rate'}
                  onChange={(e) => {
                    const mode = e.target.value as 'rate' | 'fixed_per_lot';
                    setCostModel({
                      ...costModel,
                      margin_mode: mode,
                      fixed_margin: mode === 'fixed_per_lot' && !costModel.fixed_margin ? 20000 : costModel.fixed_margin,
                    });
                  }}
                >
                  <option value="rate">按合约比例</option>
                  <option value="fixed_per_lot">固定金额/手</option>
                </select>
              </label>
              {costModel.margin_mode === 'fixed_per_lot' ? (
                <label>
                  <span>每手保证金 ({activeCurrency})</span>
                  <input
                    type="number"
                    step="500"
                    value={costModel.fixed_margin}
                    onChange={(e) =>
                      setCostModel({ ...costModel, fixed_margin: Number(e.target.value) || 0 })
                    }
                  />
                </label>
              ) : (
                <label>
                  <span>保证金率</span>
                  <input
                    type="number"
                    step="0.01"
                    value={costModel.margin_rate}
                    onChange={(e) =>
                      setCostModel({ ...costModel, margin_rate: Number(e.target.value) || 0.1 })
                    }
                  />
                </label>
              )}
              <label>
                <span>手续费</span>
                <input
                  type="number"
                  step="0.1"
                  value={costModel.commission_value}
                  onChange={(e) =>
                    setCostModel({ ...costModel, commission_value: Number(e.target.value) || 0 })
                  }
                />
              </label>
              <label>
                <span>滑点</span>
                <input
                  type="number"
                  step="0.5"
                  value={costModel.slippage_value}
                  onChange={(e) =>
                    setCostModel({ ...costModel, slippage_value: Number(e.target.value) || 0 })
                  }
                />
              </label>
            </div>
          </div>
        )}

        <label style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, fontSize: 13 }}>
          <span>指标预热 K 线 (防冷启动偏差)</span>
          <select
            value={warmupBars}
            onChange={(e) => setWarmupBars(Number(e.target.value))}
            style={{ width: 130 }}
          >
            <option value={0}>0（无预热）</option>
            <option value={250}>250 根</option>
            <option value={500}>500 根</option>
          </select>
        </label>

        <label style={{ display: 'flex', alignItems: 'center', gap: 8, fontSize: 13, cursor: 'pointer' }}>
          <input
            type="checkbox"
            checked={closeOnEnd}
            onChange={(e) => setCloseOnEnd(e.target.checked)}
            style={{ width: 'auto' }}
          />
          <span>回测结束前自动清仓（不留未平仓浮盈）</span>
        </label>

        <div style={{ display: 'flex', gap: 8, marginTop: 6 }}>
          <button
            type="button"
            className="btn btn-primary"
            style={{ flex: 1 }}
            disabled={runStatus === 'running' || runStatus === 'pending'}
            onClick={() => void handleRunBacktest()}
          >
            运行回测
          </button>
          {(runStatus === 'running' || runStatus === 'pending') && (
            <button type="button" className="btn btn-danger" onClick={() => void handleCancel()}>
              取消
            </button>
          )}
        </div>
      </aside>
    </div>
  );
}
