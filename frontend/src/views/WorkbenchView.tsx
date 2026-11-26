import { useEffect, useState } from 'react';
import Editor from '@monaco-editor/react';
import { api } from '../api/client';
import type {
  BacktestSubmitPayload,
  DataSourceMapping,
  InstrumentCode,
  InstrumentSpec,
  RollAdjustMethod,
  RunStatus,
  StrategySummary,
  TradingCostModel,
} from '../api/types';

const STARTER_STRATEGY_CODE = `import backtrader as bt
from aulab.sdk import BaseGoldStrategy, ParamSpec


class CustomGoldStrategy(BaseGoldStrategy):
    strategy_id = "custom_gold"
    strategy_name = "自定义黄金策略"
    description = "基于 BaseGoldStrategy 编写的示例策略。"
    default_timeframe = "15m"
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
  onStrategiesChanged: () => Promise<void>;
  onOpenReport: (runId: string) => void;
}

export function WorkbenchView({
  instruments,
  datasources,
  strategies,
  isDark,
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
  const [rollAdjust, setRollAdjust] = useState<RollAdjustMethod>('backward_additive');
  const [timeframe, setTimeframe] = useState<'1m' | '5m' | '15m' | '1h' | '1d'>('15m');
  const [startDate, setStartDate] = useState('2026-09-01');
  const [endDate, setEndDate] = useState('2026-11-26');
  const [paramValues, setParamValues] = useState<Record<string, number | boolean | string>>({});
  const [costModel, setCostModel] = useState<TradingCostModel | null>(null);

  const [activeRunId, setActiveRunId] = useState<string | null>(null);
  const [runStatus, setRunStatus] = useState<RunStatus | null>(null);
  const [logs, setLogs] = useState<string>('');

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
    const defaults: Record<string, number | boolean | string> = {};
    for (const p of selectedStrategy.params) {
      defaults[p.name] = p.default;
    }
    setParamValues(defaults);
  }, [selectedStrategy?.id]);

  useEffect(() => {
    const instSpec = instruments.find((i) => i.code === instrument);
    if (instSpec) {
      setCostModel({ ...instSpec.default_cost });
    }
    const matchingDs = datasources.find((d) => d.instrument === instrument);
    if (matchingDs?.id) {
      setDatasourceId(matchingDs.id);
    }
  }, [instrument, instruments, datasources]);

  useEffect(() => {
    if (!activeRunId) return;
    const es = new EventSource(`/api/backtests/${activeRunId}/stream`);
    es.onmessage = (ev) => {
      const data = JSON.parse(ev.data) as {
        status?: RunStatus;
        logs?: string;
        error_message?: string;
      };
      if (data.status) setRunStatus(data.status);
      if (data.logs !== undefined) setLogs(data.logs);
      if (data.status && ['succeeded', 'failed', 'cancelled'].includes(data.status)) {
        es.close();
      }
    };
    es.onerror = () => {
      es.close();
    };
    return () => es.close();
  }, [activeRunId]);

  async function handleValidate() {
    const res = await api.validateStrategy(draftCode);
    setValidationMsg(res.valid ? '语法与安全白名单校验通过' : `校验失败: ${res.error ?? '未知错误'}`);
  }

  async function handleSaveDraft() {
    if (!selectedStrategy || selectedStrategy.readonly) return;
    await api.updateStrategy(selectedStrategy.id, {
      name: draftName,
      description: selectedStrategy.description,
      code: draftCode,
    });
    setValidationMsg('草稿已保存');
    await onStrategiesChanged();
  }

  async function handleCreateNew(baseCode?: string, baseName?: string) {
    const created = await api.createStrategy({
      name: baseName ? `${baseName} (副本)` : '新建黄金策略',
      description: '页面编辑策略',
      code: baseCode ?? STARTER_STRATEGY_CODE,
    });
    await onStrategiesChanged();
    setSelectedId(created.id);
  }

  async function handleDeleteDraft() {
    if (!selectedStrategy || selectedStrategy.readonly) return;
    await api.deleteStrategy(selectedStrategy.id);
    await onStrategiesChanged();
    setSelectedId(strategies[0]?.id ?? '');
  }

  async function handleRunBacktest() {
    if (!selectedStrategy || !datasourceId) return;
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
    };
    setLogs('正在提交回测任务...\n');
    const res = await api.submitBacktest(payload);
    setActiveRunId(res.run_id);
    setRunStatus('pending');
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
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          {strategies.map((s) => (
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
      </aside>

      <section style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="card">
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', marginBottom: 10 }}>
            {selectedStrategy?.readonly ? (
              <>
                <strong>{selectedStrategy.name}</strong>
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
              <option value="1m">1m</option>
              <option value="5m">5m</option>
              <option value="15m">15m</option>
              <option value="1h">1h</option>
              <option value="1d">1d</option>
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
          <label>
            <span>合约代码 (如 au2612.SHFE)</span>
            <input value={contract} onChange={(e) => setContract(e.target.value)} placeholder="au2612.SHFE" />
          </label>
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
