import { useEffect, useState } from 'react';
import { api } from '../api/client';
import type {
  DataSourceMapping,
  StrategySummary,
  TelegramConfigView,
  TelegramWatchTarget,
} from '../api/types';

interface Props {
  datasources: DataSourceMapping[];
  strategies: StrategySummary[];
}

const PRESET_TEMPLATES: Array<{
  name: string;
  strategy_id: string;
  timeframe: '1m' | '5m' | '15m' | '1h';
  params: Record<string, number | boolean | string>;
}> = [
  {
    name: 'Keltner 通道主力 (1h)',
    strategy_id: 'builtin_keltner_breakout',
    timeframe: '1h',
    params: {
      period: 20,
      atr_period: 15,
      channel_mult: 2.75,
      stop_mult: 5.5,
      reentry_bars: 10,
      lots: 1,
      risk_pct: 0.0,
    },
  },
  {
    name: 'RSRS 多空择时 (1h)',
    strategy_id: 'builtin_rsrs_timing',
    timeframe: '1h',
    params: {
      period: 18,
      history: 200,
      threshold: 0.55,
      atr_period: 14,
      atr_stop_mult: 4.5,
      lots: 1,
      risk_pct: 0.0,
    },
  },
  {
    name: '日内突破 + ATR风控 (15m)',
    strategy_id: 'builtin_intraday_breakout_atr',
    timeframe: '15m',
    params: {
      lookback: 12,
      max_trades_per_day: 1,
      close_before_min: 15,
      atr_period: 14,
      atr_stop_mult: 2.5,
      breakeven_atr: 0.0,
      trail_atr: 0.0,
      lots: 1,
    },
  },
  {
    name: '双均线 + EMA200趋势过滤 (1h)',
    strategy_id: 'builtin_dual_ma_ema200',
    timeframe: '1h',
    params: {
      fast_period: 10,
      slow_period: 40,
      ema_filter_period: 200,
      reentry_lookback: 10,
      cooldown_bars: 2,
      atr_period: 14,
      chandelier_mult: 3.5,
      breakeven_atr: 1.5,
      lots: 1,
    },
  },
  {
    name: '高胜率 RSI + 布林带回归 (15m)',
    strategy_id: 'builtin_rsi_bb_reversion',
    timeframe: '15m',
    params: {
      bb_period: 20,
      bb_dev: 1.5,
      rsi_period: 14,
      rsi_oversold: 40,
      rsi_overbought: 60,
      trend_ema_period: 120,
      atr_period: 14,
      tp_atr_mult: 1.2,
      stop_atr_mult: 2.0,
      lots: 1,
    },
  },
];

function isoToBeijingInput(iso?: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const bj = new Date(d.getTime() + 8 * 3600 * 1000);
  return bj.toISOString().slice(0, 16);
}

function beijingInputToIso(val: string): string | null {
  if (!val) return null;
  const d = new Date(`${val}:00+08:00`);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

function makeRuleId(): string {
  return Math.random().toString(36).slice(2, 10);
}

function formatBeijing(iso?: string | null): string {
  if (!iso) return '--';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).format(d);
}

export function TelegramAlertsView({ datasources, strategies }: Props) {
  const [cfg, setCfg] = useState<TelegramConfigView | null>(null);
  const [enabled, setEnabled] = useState<boolean>(false);
  const [botTokenInput, setBotTokenInput] = useState<string>('');
  const [showTokenEditor, setShowTokenEditor] = useState<boolean>(false);
  const [defaultChatId, setDefaultChatId] = useState<string>('');
  const [pollSec, setPollSec] = useState<number>(20);
  const [macroAlertsEnabled, setMacroAlertsEnabled] = useState<boolean>(true);
  const [macroChatId, setMacroChatId] = useState<string>('');
  const [macroYellowEnabled, setMacroYellowEnabled] = useState<boolean>(true);
  const [macroRedEnabled, setMacroRedEnabled] = useState<boolean>(true);
  const [watches, setWatches] = useState<TelegramWatchTarget[]>([]);
  const [expandedRuleId, setExpandedRuleId] = useState<string | null>(null);

  const [busy, setBusy] = useState<boolean>(false);
  const [statusMsg, setStatusMsg] = useState<string>('');
  const [errorMsg, setErrorMsg] = useState<string>('');

  const xauSources = datasources.filter((d) => d.instrument === 'XAU');
  const defaultDsId = (xauSources.find((d) => d.source_timeframe === '1m') ?? xauSources[0])?.id ?? 'xau-market-1m';

  async function loadConfig() {
    try {
      const data = await api.getTelegramConfig();
      setCfg(data);
      setEnabled(data.enabled);
      setDefaultChatId(data.chat_id);
      setPollSec(data.poll_interval_sec);
      setMacroAlertsEnabled(data.macro_alerts_enabled ?? true);
      setMacroChatId(data.macro_chat_id ?? '');
      setMacroYellowEnabled(data.macro_yellow_enabled ?? true);
      setMacroRedEnabled(data.macro_red_enabled ?? true);
      setWatches(data.watches);
      setShowTokenEditor(!data.has_bot_token);
    } catch (err) {
      setErrorMsg(String(err));
    }
  }

  useEffect(() => {
    void loadConfig();
  }, []);

  async function handleSaveAll(clearToken = false) {
    if (clearToken && !window.confirm('确认清除已保存的 Telegram Bot Token 吗？清除后将无法推送信号。')) {
      return;
    }
    setBusy(true);
    setStatusMsg('');
    setErrorMsg('');
    try {
      const saved = await api.updateTelegramConfig({
        enabled,
        bot_token: !clearToken && botTokenInput.trim() ? botTokenInput.trim() : null,
        clear_bot_token: clearToken,
        chat_id: defaultChatId.trim(),
        datasource_id: cfg?.datasource_id || defaultDsId,
        contract: cfg?.contract || 'XAUUSD.OTC',
        manual_lots: cfg?.manual_lots ?? 0.04,
        lot_oz: cfg?.lot_oz ?? 100,
        poll_interval_sec: pollSec,
        watches,
        macro_alerts_enabled: macroAlertsEnabled,
        macro_chat_id: macroChatId.trim(),
        macro_yellow_enabled: macroYellowEnabled,
        macro_red_enabled: macroRedEnabled,
      });
      setCfg(saved);
      setBotTokenInput('');
      setShowTokenEditor(!saved.has_bot_token);
      setStatusMsg(
        clearToken
          ? '已清除已保存的 Bot Token'
          : saved.enabled
            ? `已保存！后台正在监控 ${saved.watches.filter((w) => w.enabled).length} 条活跃策略规则（Bot Token 已持久化）`
            : '配置已保存（后台推送当前为关闭状态）',
      );
    } catch (err) {
      setErrorMsg(String(err));
    } finally {
      setBusy(false);
    }
  }

  async function handleTestChat(chatId: string, label: string, macroTest = false) {
    setBusy(true);
    setStatusMsg('');
    setErrorMsg('');
    try {
      await api.testTelegramPush({
        bot_token: botTokenInput.trim() ? botTokenInput.trim() : null,
        chat_id: chatId.trim() || defaultChatId.trim(),
        label,
        macro_test: macroTest,
      });
      setStatusMsg(
        `已向 ${chatId.trim() || defaultChatId.trim()} 发送${macroTest ? '宏观群组预警预览' : '测试消息'}，请查收 Telegram`,
      );
    } catch (err) {
      setErrorMsg(`测试发送失败: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  }

  function addPresetRule(tpl?: (typeof PRESET_TEMPLATES)[number]) {
    const firstStrat = strategies[0];
    const stratId = tpl?.strategy_id ?? firstStrat?.id ?? 'builtin_intraday_breakout_atr';
    const strat = strategies.find((s) => s.id === stratId);
    const defaultParams: Record<string, number | boolean | string> = {};
    if (strat) {
      for (const p of strat.params) {
        defaultParams[p.name] = p.default;
      }
    }
    const newRule: TelegramWatchTarget = {
      id: makeRuleId(),
      name: tpl?.name ?? (strat?.name || '自定义推送规则'),
      enabled: true,
      strategy_id: stratId,
      datasource_id: defaultDsId,
      contract: 'XAUUSD.OTC',
      timeframe: tpl?.timeframe ?? '15m',
      chat_id: '',
      manual_lots: 0.04,
      lot_oz: 100,
      params: tpl?.params ? { ...tpl.params } : defaultParams,
    };
    setWatches((prev) => [...prev, newRule]);
    setExpandedRuleId(newRule.id);
  }

  function updateRule(id: string, patch: Partial<TelegramWatchTarget>) {
    setWatches((prev) => prev.map((w) => (w.id === id ? { ...w, ...patch } : w)));
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
          <div>
            <strong style={{ fontSize: 16 }}>Telegram Bot 全局配置</strong>
            <span style={{ marginLeft: 10, fontSize: 12, color: 'var(--muted)' }}>
              Token 保存一次后长期有效，新增或修改各策略 Chat ID 时无需重复填写
            </span>
          </div>
          <span
            className="badge"
            style={{
              borderColor: cfg?.enabled ? 'var(--pos)' : 'var(--border)',
              color: cfg?.enabled ? 'var(--pos)' : 'var(--muted)',
            }}
          >
            {cfg?.enabled ? '后台巡检运行中' : '后台推送已暂停'}
          </span>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: '1.2fr 1fr 0.7fr', gap: 12, alignItems: 'end' }}>
          <div>
            <div style={{ fontSize: 12, color: 'var(--muted)', marginBottom: 4 }}>
              Bot Token（来自 @BotFather）
            </div>
            {cfg?.has_bot_token && !showTokenEditor ? (
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span className="badge pos" style={{ borderColor: 'var(--pos)', fontSize: 12, padding: '6px 10px' }}>
                  ✓ 已保存: {cfg.bot_token_masked}
                </span>
                <button type="button" className="btn" onClick={() => setShowTokenEditor(true)}>
                  更换 Token
                </button>
                <button type="button" className="btn btn-danger" disabled={busy} onClick={() => void handleSaveAll(true)}>
                  清除
                </button>
              </div>
            ) : (
              <div style={{ display: 'flex', gap: 8 }}>
                <input
                  type="password"
                  placeholder={cfg?.has_bot_token ? `当前已保存 ${cfg.bot_token_masked}，输入新Token覆盖` : '输入 123456:ABC-DEF...'}
                  value={botTokenInput}
                  onChange={(e) => setBotTokenInput(e.target.value)}
                />
                {cfg?.has_bot_token && (
                  <button
                    type="button"
                    className="btn"
                    onClick={() => {
                      setBotTokenInput('');
                      setShowTokenEditor(false);
                    }}
                  >
                    取消
                  </button>
                )}
              </div>
            )}
          </div>

          <label>
            <span>全局兜底 Chat ID（规则留空时默认发到这里）</span>
            <div style={{ display: 'flex', gap: 6 }}>
              <input
                type="text"
                placeholder="例如 123456789 或群ID -100..."
                value={defaultChatId}
                onChange={(e) => setDefaultChatId(e.target.value)}
              />
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() => void handleTestChat(defaultChatId, '全局默认 Chat')}
              >
                测试
              </button>
            </div>
          </label>

          <label>
            <span>后台巡检间隔</span>
            <select value={pollSec} onChange={(e) => setPollSec(Number(e.target.value))}>
              <option value={10}>每 10 秒</option>
              <option value={15}>每 15 秒</option>
              <option value={20}>每 20 秒</option>
              <option value={30}>每 30 秒</option>
              <option value={60}>每 60 秒</option>
            </select>
          </label>
        </div>

        {/* Proactive Macro Group Alert Settings */}
        <div className="tg-macro-panel">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
            <div>
              <strong style={{ fontSize: 14 }}>🚨 黄金宏观核弹群组主动预警（NFP / CPI / FOMC / PCE）</strong>
              <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 2 }}>
                即使不配置策略监控，也会在重大数据前自动推送到你的 Telegram 群组，防踩雷追单。
              </div>
            </div>
            <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer', fontSize: 13 }}>
              <input
                type="checkbox"
                checked={macroAlertsEnabled}
                onChange={(e) => setMacroAlertsEnabled(e.target.checked)}
              />
              <strong>开启宏观主动预警</strong>
            </label>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1.3fr 1fr', gap: 12, alignItems: 'end', marginTop: 10 }}>
            <label>
              <span>专属群组 Chat ID（推荐填群 ID 如 -100xxxxxxxxxx；留空则发往全局默认）</span>
              <div style={{ display: 'flex', gap: 6 }}>
                <input
                  type="text"
                  placeholder="例如 -1001234567890（把 Bot 拉进群即可接收）"
                  value={macroChatId}
                  onChange={(e) => setMacroChatId(e.target.value)}
                />
                <button
                  type="button"
                  className="btn"
                  disabled={busy}
                  onClick={() => void handleTestChat(macroChatId, '宏观核弹群组', true)}
                >
                  测试群推送
                </button>
              </div>
            </label>

            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 14, paddingBottom: 6, fontSize: 12.5 }}>
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={macroYellowEnabled}
                  onChange={(e) => setMacroYellowEnabled(e.target.checked)}
                />
                <span>🟡 数据前 4 小时黄灯提醒</span>
              </label>
              <label style={{ display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer' }}>
                <input
                  type="checkbox"
                  checked={macroRedEnabled}
                  onChange={(e) => setMacroRedEnabled(e.target.checked)}
                />
                <span>🔴 数据前 1 小时红灯禁开预警</span>
              </label>
            </div>
          </div>
        </div>

        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
          <label style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer' }}>
            <input
              type="checkbox"
              checked={enabled}
              onChange={(e) => setEnabled(e.target.checked)}
              style={{ width: 'auto' }}
            />
            <strong>启用后台自动盯盘与 TG 推送（关闭浏览器页面也会继续运行）</strong>
          </label>

          <div style={{ display: 'flex', gap: 12, fontSize: 12, color: 'var(--muted)' }}>
            <span>最近巡检: {formatBeijing(cfg?.last_checked_at)}</span>
            <span>最近推送: {formatBeijing(cfg?.last_sent_at)}</span>
          </div>
        </div>

        {cfg?.last_error && (
          <div className="neg" style={{ fontSize: 12 }}>
            最近一次巡检异常: {cfg.last_error}
          </div>
        )}
      </section>

      <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8 }}>
          <div>
            <strong style={{ fontSize: 16 }}>分策略推送规则（一个策略可独立配置一个 Chat ID）</strong>
            <span style={{ marginLeft: 10, fontSize: 12, color: 'var(--muted)' }}>
              可以为不同策略绑定不同的 TG 群组/频道/私聊，单独调整周期与 0.04 手数风控
            </span>
          </div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
            {PRESET_TEMPLATES.map((tpl) => (
              <button key={tpl.name} type="button" className="btn" onClick={() => addPresetRule(tpl)}>
                + {tpl.name}
              </button>
            ))}
            <button type="button" className="btn btn-primary" onClick={() => addPresetRule()}>
              + 新增空白规则
            </button>
          </div>
        </div>

        {watches.length === 0 ? (
          <div style={{ color: 'var(--muted)', padding: '16px 0' }}>
            暂无推送规则，请点击右上角按钮添加策略规则。
          </div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            {watches.map((rule, idx) => {
              const strat = strategies.find((s) => s.id === rule.strategy_id);
              const isExpanded = expandedRuleId === rule.id;
              const effectiveChat = rule.chat_id.trim() || defaultChatId.trim();
              return (
                <div
                  key={rule.id}
                  style={{
                    border: '1px solid var(--border)',
                    borderRadius: 8,
                    padding: 12,
                    background: 'var(--bg)',
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 10,
                  }}
                >
                  <div
                    style={{
                      display: 'grid',
                      gridTemplateColumns: '64px 1.2fr 1.4fr 0.7fr 1.1fr 0.6fr auto',
                      gap: 8,
                      alignItems: 'end',
                    }}
                  >
                    <label style={{ display: 'flex', alignItems: 'center', gap: 6, cursor: 'pointer', paddingBottom: 6 }}>
                      <input
                        type="checkbox"
                        checked={rule.enabled}
                        onChange={(e) => updateRule(rule.id, { enabled: e.target.checked })}
                        style={{ width: 'auto' }}
                      />
                      <span>#{idx + 1}</span>
                    </label>

                    <label>
                      <span>规则备注名</span>
                      <input
                        type="text"
                        value={rule.name}
                        placeholder="如: 日内突破主号"
                        onChange={(e) => updateRule(rule.id, { name: e.target.value })}
                      />
                    </label>

                    <label>
                      <span>策略</span>
                      <select
                        value={rule.strategy_id}
                        onChange={(e) => {
                          const nextId = e.target.value;
                          const nextStrat = strategies.find((s) => s.id === nextId);
                          const nextParams: Record<string, number | boolean | string> = {};
                          if (nextStrat) {
                            for (const p of nextStrat.params) {
                              nextParams[p.name] = p.default;
                            }
                          }
                          updateRule(rule.id, {
                            strategy_id: nextId,
                            name: rule.name || nextStrat?.name || '',
                            params: nextParams,
                          });
                        }}
                      >
                        {strategies.map((s) => (
                          <option key={s.id} value={s.id}>
                            [{s.category}] {s.name}
                          </option>
                        ))}
                      </select>
                    </label>

                    <label>
                      <span>周期</span>
                      <select
                        value={rule.timeframe}
                        onChange={(e) =>
                          updateRule(rule.id, {
                            timeframe: e.target.value as TelegramWatchTarget['timeframe'],
                          })
                        }
                      >
                        <option value="1m">1m</option>
                        <option value="5m">5m</option>
                        <option value="15m">15m</option>
                        <option value="30m">30m</option>
                        <option value="1h">1h</option>
                      </select>
                    </label>

                    <label>
                      <span>专属 Chat ID（留空用全局默认）</span>
                      <input
                        type="text"
                        placeholder={defaultChatId ? `默认: ${defaultChatId}` : '填写该策略目标 Chat ID'}
                        value={rule.chat_id}
                        onChange={(e) => updateRule(rule.id, { chat_id: e.target.value })}
                      />
                    </label>

                    <label>
                      <span>手数</span>
                      <input
                        type="number"
                        step="0.01"
                        min="0.01"
                        value={rule.manual_lots}
                        onChange={(e) =>
                          updateRule(rule.id, {
                            manual_lots: Math.max(0.01, Number(e.target.value) || 0.04),
                          })
                        }
                      />
                    </label>

                    <div style={{ display: 'flex', gap: 6 }}>
                      <button
                        type="button"
                        className="btn"
                        disabled={busy || !effectiveChat}
                        onClick={() =>
                          void handleTestChat(effectiveChat, rule.name || strat?.name || rule.strategy_id)
                        }
                      >
                        测试发送
                      </button>
                      <button
                        type="button"
                        className="btn"
                        onClick={() => setExpandedRuleId((cur) => (cur === rule.id ? null : rule.id))}
                      >
                        {isExpanded ? '收起参数' : '参数'}
                      </button>
                      <button
                        type="button"
                        className="btn btn-danger"
                        onClick={() => setWatches((prev) => prev.filter((w) => w.id !== rule.id))}
                      >
                        删除
                      </button>
                    </div>
                  </div>

                  {isExpanded && strat && (
                    <div
                      style={{
                        borderTop: '1px solid var(--border)',
                        paddingTop: 10,
                        display: 'grid',
                        gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))',
                        gap: 8,
                      }}
                    >
                      <label>
                        <span>数据源</span>
                        <select
                          value={rule.datasource_id}
                          onChange={(e) => updateRule(rule.id, { datasource_id: e.target.value })}
                        >
                          {datasources.map((d) => (
                            <option key={d.id ?? d.name} value={d.id ?? ''}>
                              {d.name}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label>
                        <span>合约</span>
                        <input
                          type="text"
                          value={rule.contract}
                          onChange={(e) => updateRule(rule.id, { contract: e.target.value })}
                        />
                      </label>
                      <label>
                        <span>空仓起始时间 (北京时间，无旧仓)</span>
                        <div style={{ display: 'flex', gap: 4 }}>
                          <input
                            type="datetime-local"
                            value={isoToBeijingInput(rule.trade_start_time)}
                            onChange={(e) =>
                              updateRule(rule.id, {
                                trade_start_time: beijingInputToIso(e.target.value),
                              })
                            }
                          />
                          <button
                            type="button"
                            className="btn"
                            onClick={() =>
                              updateRule(rule.id, { trade_start_time: new Date().toISOString() })
                            }
                          >
                            此刻
                          </button>
                          {rule.trade_start_time && (
                            <button
                              type="button"
                              className="btn"
                              onClick={() => updateRule(rule.id, { trade_start_time: null })}
                            >
                              清除
                            </button>
                          )}
                        </div>
                      </label>
                      {strat.params.map((spec) => (
                        <label key={spec.name}>
                          <span>{spec.label}</span>
                          <input
                            type={spec.type === 'int' || spec.type === 'float' ? 'number' : 'text'}
                            step={spec.step ?? undefined}
                            value={String(rule.params[spec.name] ?? spec.default)}
                            onChange={(e) =>
                              updateRule(rule.id, {
                                params: {
                                  ...rule.params,
                                  [spec.name]:
                                    spec.type === 'int'
                                      ? Number.parseInt(e.target.value, 10) || 0
                                      : spec.type === 'float'
                                        ? Number.parseFloat(e.target.value) || 0
                                        : e.target.value,
                                },
                              })
                            }
                          />
                        </label>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}

        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginTop: 4 }}>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy}
            onClick={() => void handleSaveAll(false)}
          >
            保存全部 TG 推送配置
          </button>
          {statusMsg && <span className="pos">{statusMsg}</span>}
          {errorMsg && <span className="neg">{errorMsg}</span>}
        </div>
      </section>
    </div>
  );
}
