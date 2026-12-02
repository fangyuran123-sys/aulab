import { useEffect, useMemo, useRef, useState } from 'react';
import {
  createChart,
  LineStyle,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type SeriesMarker,
  type Time,
} from 'lightweight-charts';
import { api } from '../api/client';
import type {
  DataSourceMapping,
  LiveChartPreset,
  LiveChartResponse,
  LiveSignalEvent,
  SignalAiReviewResponse,
  StrategySummary,
} from '../api/types';

interface Props {
  datasources: DataSourceMapping[];
  strategies: StrategySummary[];
  isDark: boolean;
  preset?: LiveChartPreset | null;
  onPresetConsumed?: () => void;
  onOpenTelegram?: () => void;
}

type AudioWindow = Window & { webkitAudioContext?: typeof AudioContext };

const QUICK_PRESETS: Array<{
  label: string;
  strategyId: string;
  timeframe: '1m' | '5m' | '15m' | '1h';
  params: Record<string, number | boolean | string>;
}> = [
  {
    label: 'Keltner 通道主力 (1h)',
    strategyId: 'builtin_keltner_breakout',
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
    label: 'RSRS 多空择时 (1h)',
    strategyId: 'builtin_rsrs_timing',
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
    label: '日内突破通道 (15m)',
    strategyId: 'builtin_intraday_breakout_atr',
    timeframe: '15m',
    params: {
      lookback: 12,
      max_trades_per_day: 1,
      close_before_min: 15,
      atr_period: 14,
      atr_stop_mult: 2.5,
      breakeven_atr: 2.0,
      breakeven_offset: 1.0,
      trail_atr: 0.0,
      lots: 1,
    },
  },
  {
    label: 'EMA200 宏观趋势 (1h)',
    strategyId: 'builtin_dual_ma_ema200',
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
    label: '高胜率 RSI+布林回归 (15m)',
    strategyId: 'builtin_rsi_bb_reversion',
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
  {
    label: '缠论中枢三买/三卖 (1h)',
    strategyId: 'builtin_chan_zhongshu',
    timeframe: '1h',
    params: {
      min_bi_bars: 4,
      break_atr: 0.8,
      zs_tol_atr: 0.2,
      stop_atr: 2.0,
      trail_atr: 5.0,
      ema_filter: 0,
      atr_period: 14,
      lots: 1,
      risk_pct: 0.0,
    },
  },
  {
    label: 'SMC 流动性扫荡 (1h)',
    strategyId: 'builtin_smc_sweep',
    timeframe: '1h',
    params: {
      sweep_lb: 15,
      ema_fast: 30,
      ema_slow: 100,
      use_fvg: 0,
      min_gap_atr: 0.25,
      fvg_max_age: 24,
      stop_atr: 2.0,
      be_atr: 0.0,
      trail_atr: 5.5,
      atr_period: 14,
      lots: 1,
      risk_pct: 0.0,
    },
  },
  {
    label: 'SMC 扫荡+FVG融合 (1h)',
    strategyId: 'builtin_smc_sweep',
    timeframe: '1h',
    params: {
      sweep_lb: 10,
      ema_fast: 15,
      ema_slow: 50,
      use_fvg: 1,
      min_gap_atr: 0.25,
      fvg_max_age: 24,
      stop_atr: 2.0,
      be_atr: 0.0,
      trail_atr: 3.5,
      atr_period: 14,
      lots: 1,
      risk_pct: 0.0,
    },
  },
];

const STORAGE_TRADE_START_KEY = 'aulab:live_trade_start_time';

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

function playSignalChime(action: 'BUY' | 'SELL' | 'CLOSE'): void {
  const Ctor = window.AudioContext ?? (window as AudioWindow).webkitAudioContext;
  if (!Ctor) return;
  try {
    const ctx = new Ctor();
    const notes =
      action === 'BUY' ? [523.25, 659.25, 783.99] : action === 'SELL' ? [783.99, 659.25, 523.25] : [659.25, 587.33];
    notes.forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      const startAt = ctx.currentTime + idx * 0.14;
      osc.type = 'sine';
      osc.frequency.setValueAtTime(freq, startAt);
      gain.gain.setValueAtTime(0.001, startAt);
      gain.gain.exponentialRampToValueAtTime(0.18, startAt + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.001, startAt + 0.13);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(startAt);
      osc.stop(startAt + 0.14);
    });
    window.setTimeout(() => void ctx.close(), 800);
  } catch {
    // Ignore autoplay errors before user gesture.
  }
}

function formatBeijingTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16).replace('T', ' ');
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

function formatCountdown(msRemaining: number): string {
  if (msRemaining <= 0) return '等待新K线收盘/同步...';
  const totalSec = Math.floor(msRemaining / 1000);
  const h = Math.floor(totalSec / 3600);
  const m = Math.floor((totalSec % 3600) / 60);
  const s = totalSec % 60;
  if (h > 0) {
    return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

export function LiveChartView({
  datasources,
  strategies,
  isDark,
  preset,
  onPresetConsumed,
  onOpenTelegram,
}: Props) {
  const xauSources = useMemo(() => datasources.filter((d) => d.instrument === 'XAU'), [datasources]);
  const defaultDsId = useMemo(
    () => (xauSources.find((d) => d.source_timeframe === '1m') ?? xauSources[0])?.id ?? '',
    [xauSources],
  );

  const [datasourceId, setDatasourceId] = useState<string>('');
  const [strategyId, setStrategyId] = useState<string>(QUICK_PRESETS[0].strategyId);
  const [timeframe, setTimeframe] = useState<'1m' | '5m' | '15m' | '1h'>(QUICK_PRESETS[0].timeframe);
  const [params, setParams] = useState<Record<string, number | boolean | string>>(
    QUICK_PRESETS[0].params,
  );
  const [tradeStartTime, setTradeStartTime] = useState<string | null>(() => {
    try {
      return window.localStorage.getItem(STORAGE_TRADE_START_KEY);
    } catch {
      return null;
    }
  });
  const [manualLots, setManualLots] = useState<number>(0.04);
  const [pollSec, setPollSec] = useState<number>(15);
  const [showSlLines, setShowSlLines] = useState<boolean>(true);

  const [soundEnabled, setSoundEnabled] = useState<boolean>(true);
  const [desktopNotifyEnabled, setDesktopNotifyEnabled] = useState<boolean>(false);
  const [notifyPerm, setNotifyPerm] = useState<string>(() =>
    typeof Notification !== 'undefined' ? Notification.permission : 'unsupported',
  );

  const [snapshot, setSnapshot] = useState<LiveChartResponse | null>(null);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string>('');
  const [unreadAlert, setUnreadAlert] = useState<LiveSignalEvent | null>(null);
  const [countdownText, setCountdownText] = useState<string>('--:--');
  const [copiedLabel, setCopiedLabel] = useState<string>('');
  const [tgSummary, setTgSummary] = useState<{ enabled: boolean; count: number } | null>(null);
  const [aiReview, setAiReview] = useState<SignalAiReviewResponse | null>(null);
  const [aiLoading, setAiLoading] = useState<boolean>(false);
  const [aiError, setAiError] = useState<string>('');

  const chartWrapRef = useRef<HTMLDivElement | null>(null);
  const chartApiRef = useRef<IChartApi | null>(null);
  const candleSeriesRef = useRef<ISeriesApi<'Candlestick'> | null>(null);
  const volSeriesRef = useRef<ISeriesApi<'Histogram'> | null>(null);
  const overlaySeriesRef = useRef<Array<ISeriesApi<'Line'>>>([]);
  const priceLinesRef = useRef<IPriceLine[]>([]);
  const structureKeyRef = useRef<string>('');
  const needsFitRef = useRef<boolean>(true);

  const seenContextKeyRef = useRef<string>('');
  const seenSignalIdsRef = useRef<Set<string>>(new Set());
  const clockOffsetRef = useRef<number>(0);
  const soundEnabledRef = useRef<boolean>(soundEnabled);
  const desktopNotifyRef = useRef<boolean>(desktopNotifyEnabled);

  useEffect(() => {
    soundEnabledRef.current = soundEnabled;
  }, [soundEnabled]);

  useEffect(() => {
    desktopNotifyRef.current = desktopNotifyEnabled;
  }, [desktopNotifyEnabled]);

  const selectedStrategy = useMemo(
    () => strategies.find((s) => s.id === strategyId) ?? strategies[0],
    [strategies, strategyId],
  );

  useEffect(() => {
    if (!datasourceId && defaultDsId) {
      setDatasourceId(defaultDsId);
    }
  }, [datasourceId, defaultDsId]);

  useEffect(() => {
    if (!preset) return;
    setStrategyId(preset.strategy_id);
    setTimeframe(preset.timeframe);
    setParams(preset.params);
    onPresetConsumed?.();
  }, [preset, onPresetConsumed]);

  useEffect(() => {
    try {
      if (tradeStartTime) {
        window.localStorage.setItem(STORAGE_TRADE_START_KEY, tradeStartTime);
      } else {
        window.localStorage.removeItem(STORAGE_TRADE_START_KEY);
      }
    } catch {
      // Ignore storage access restrictions.
    }
  }, [tradeStartTime]);

  useEffect(() => {
    void (async () => {
      try {
        const cfg = await api.getTelegramConfig();
        setTgSummary({
          enabled: cfg.enabled,
          count: cfg.watches.filter((w) => w.enabled).length,
        });
        setTradeStartTime((cur) => {
          if (cur) return cur;
          const active = cfg.watches.find((w) => w.enabled && w.trade_start_time);
          return active?.trade_start_time ?? null;
        });
      } catch {
        // Ignore initial load error if backend isn't ready yet.
      }
    })();
  }, []);

  useEffect(() => {
    setAiReview(null);
    setAiError('');
  }, [strategyId, timeframe, datasourceId]);

  async function handleRunAiReview() {
    if (!datasourceId || !strategyId) return;
    setAiError('');
    setAiLoading(true);
    try {
      const res = await api.reviewLiveChartAi({
        datasource_id: datasourceId,
        instrument: 'XAU',
        contract: 'XAUUSD.OTC',
        timeframe,
        strategy_id: strategyId,
        params,
        lookback_days: timeframe === '1h' ? 20 : 12,
        manual_lots: manualLots,
        lot_oz: 100,
        trade_start_time: tradeStartTime,
      });
      setAiReview(res);
    } catch (err) {
      setAiError(String(err));
    } finally {
      setAiLoading(false);
    }
  }

  useEffect(() => {
    if (!unreadAlert) {
      document.title = 'AuLab · 黄金策略回测工作台';
      return;
    }
    const label =
      unreadAlert.action === 'BUY' ? '做多信号' : unreadAlert.action === 'SELL' ? '做空信号' : '平仓信号';
    let flip = false;
    const timer = window.setInterval(() => {
      flip = !flip;
      document.title = flip ? `【${label}】XAUUSD @ ${unreadAlert.price}` : 'AuLab · 实时盯盘';
    }, 900);
    return () => {
      window.clearInterval(timer);
      document.title = 'AuLab · 黄金策略回测工作台';
    };
  }, [unreadAlert]);

  useEffect(() => {
    if (!snapshot) return;
    const closeMs = new Date(snapshot.bar_close_time).getTime();
    const tick = () => {
      const serverNowApprox = Date.now() + clockOffsetRef.current;
      setCountdownText(formatCountdown(closeMs - serverNowApprox));
    };
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [snapshot]);

  async function refreshChart() {
    if (!datasourceId || !strategyId) return;
    setLoading(true);
    setError('');
    try {
      const data = await api.fetchLiveChart({
        datasource_id: datasourceId,
        instrument: 'XAU',
        contract: 'XAUUSD.OTC',
        timeframe,
        strategy_id: strategyId,
        params,
        lookback_days: timeframe === '1h' ? 20 : 12,
        manual_lots: manualLots,
        lot_oz: 100,
        trade_start_time: tradeStartTime,
      });
      clockOffsetRef.current = new Date(data.server_time).getTime() - Date.now();
      setSnapshot(data);

      const ctxKey = `${data.strategy_id}:${data.timeframe}`;
      if (seenContextKeyRef.current !== ctxKey) {
        seenContextKeyRef.current = ctxKey;
        seenSignalIdsRef.current = new Set(data.signals.map((s) => s.id));
        setUnreadAlert(null);
      } else if (data.latest_signal && !seenSignalIdsRef.current.has(data.latest_signal.id)) {
        seenSignalIdsRef.current.add(data.latest_signal.id);
        setUnreadAlert(data.latest_signal);
        if (soundEnabledRef.current) {
          playSignalChime(data.latest_signal.action);
        }
        if (
          desktopNotifyRef.current &&
          typeof Notification !== 'undefined' &&
          Notification.permission === 'granted'
        ) {
          const sig = data.latest_signal;
          const actLabel = sig.action === 'BUY' ? '做多信号' : sig.action === 'SELL' ? '做空信号' : '平仓提醒';
          const slNote = sig.sl_price ? ` | 参考SL: ${sig.sl_price}` : '';
          new Notification(`XAUUSD ${actLabel} (${data.timeframe})`, {
            body: `价格: ${sig.price}${slNote} | ${manualLots}手预计风险 $${data.estimated_risk_usd}`,
          });
        }
      }
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (!datasourceId || !strategyId) return;
    void refreshChart();
    if (pollSec <= 0) return;
    const timer = window.setInterval(() => {
      void refreshChart();
    }, pollSec * 1000);
    return () => window.clearInterval(timer);
  }, [datasourceId, strategyId, timeframe, params, manualLots, pollSec, tradeStartTime]);

  useEffect(() => {
    const container = chartWrapRef.current;
    if (!container || !snapshot || snapshot.bars.length === 0) return;

    const overlaySignature = snapshot.overlays.map((o) => o.name).join('|');
    const nextKey = `${snapshot.strategy_id}:${snapshot.timeframe}:${isDark ? 'dark' : 'light'}:${overlaySignature}`;

    if (structureKeyRef.current !== nextKey || !chartApiRef.current) {
      chartApiRef.current?.remove();
      overlaySeriesRef.current = [];
      priceLinesRef.current = [];

      const chart = createChart(container, {
        height: 540,
        layout: {
          background: { color: isDark ? '#161b22' : '#ffffff' },
          textColor: isDark ? '#e6edf3' : '#161c24',
        },
        grid: {
          vertLines: { color: isDark ? '#21262d' : '#eef1f5' },
          horzLines: { color: isDark ? '#21262d' : '#eef1f5' },
        },
        rightPriceScale: {
          minimumWidth: 74,
          scaleMargins: { top: 0.14, bottom: 0.22 },
        },
        crosshair: { mode: 0 },
        timeScale: { timeVisible: true, secondsVisible: false, rightOffset: 12 },
      });
      chartApiRef.current = chart;

      const candleSeries = chart.addCandlestickSeries({
        upColor: '#16a34a',
        downColor: '#dc2626',
        borderUpColor: '#16a34a',
        borderDownColor: '#dc2626',
        wickUpColor: '#16a34a',
        wickDownColor: '#dc2626',
      });
      candleSeries.priceScale().applyOptions({ scaleMargins: { top: 0.14, bottom: 0.22 } });
      candleSeriesRef.current = candleSeries;

      const volSeries = chart.addHistogramSeries({
        priceFormat: { type: 'volume' },
        priceScaleId: '',
        priceLineVisible: false,
        lastValueVisible: false,
      });
      volSeries.priceScale().applyOptions({ scaleMargins: { top: 0.84, bottom: 0 } });
      volSeriesRef.current = volSeries;

      overlaySeriesRef.current = snapshot.overlays.map((ov) =>
        chart.addLineSeries({
          color: ov.color,
          lineWidth: 2,
          lineStyle: ov.line_style === 'dashed' ? LineStyle.Dashed : LineStyle.Solid,
          priceLineVisible: false,
          lastValueVisible: false,
        }),
      );
      structureKeyRef.current = nextKey;
      needsFitRef.current = true;
    }

    const candleSeries = candleSeriesRef.current;
    const volSeries = volSeriesRef.current;
    if (!candleSeries || !volSeries) return;

    candleSeries.setData(
      snapshot.bars.map((b) => ({
        time: b.time as Time,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
      })),
    );
    volSeries.setData(
      snapshot.bars.map((b) => ({
        time: b.time as Time,
        value: b.volume,
        color: b.close >= b.open ? 'rgba(22, 163, 74, 0.35)' : 'rgba(220, 38, 38, 0.35)',
      })),
    );

    snapshot.overlays.forEach((ov, idx) => {
      const s = overlaySeriesRef.current[idx];
      if (s) {
        s.setData(ov.points.map((p) => ({ time: p.time as Time, value: p.value })));
      }
    });

    const markers: SeriesMarker<Time>[] = snapshot.signals.map((sig) => ({
      time: sig.bar_time as Time,
      position: sig.action === 'BUY' ? 'belowBar' : 'aboveBar',
      color: sig.action === 'BUY' ? '#16a34a' : sig.action === 'SELL' ? '#dc2626' : '#f59e0b',
      shape: sig.action === 'BUY' ? 'arrowUp' : sig.action === 'SELL' ? 'arrowDown' : 'circle',
      text: sig.action === 'CLOSE' ? '平' : sig.action,
    }));
    candleSeries.setMarkers(markers);

    for (const pl of priceLinesRef.current) {
      candleSeries.removePriceLine(pl);
    }
    priceLinesRef.current = [];
    if (showSlLines) {
      const activeEntry = [...snapshot.signals]
        .reverse()
        .find((s) => s.action === 'BUY' || s.action === 'SELL');
      if (snapshot.position_state !== 'FLAT' && activeEntry) {
        priceLinesRef.current.push(
          candleSeries.createPriceLine({
            price: activeEntry.price,
            color: '#3b82f6',
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            axisLabelVisible: true,
          }),
        );
        if (activeEntry.sl_price) {
          priceLinesRef.current.push(
            candleSeries.createPriceLine({
              price: activeEntry.sl_price,
              color: '#dc2626',
              lineWidth: 2,
              lineStyle: LineStyle.Dashed,
              axisLabelVisible: true,
            }),
          );
        }
      } else {
        priceLinesRef.current.push(
          candleSeries.createPriceLine({
            price: snapshot.suggested_long_sl,
            color: '#16a34a',
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            axisLabelVisible: true,
          }),
          candleSeries.createPriceLine({
            price: snapshot.suggested_short_sl,
            color: '#dc2626',
            lineWidth: 1,
            lineStyle: LineStyle.Dotted,
            axisLabelVisible: true,
          }),
        );
      }
    }

    if (needsFitRef.current && chartApiRef.current) {
      needsFitRef.current = false;
      const ts = chartApiRef.current.timeScale();
      ts.fitContent();
      const lr = ts.getVisibleLogicalRange();
      if (lr) {
        ts.setVisibleLogicalRange({ from: lr.from, to: lr.to + 12 });
      }
    }
  }, [snapshot, isDark, showSlLines]);

  useEffect(() => {
    const onResize = () => {
      const container = chartWrapRef.current;
      if (container && chartApiRef.current) {
        chartApiRef.current.applyOptions({ width: container.clientWidth });
      }
    };
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('resize', onResize);
      chartApiRef.current?.remove();
      chartApiRef.current = null;
    };
  }, []);

  function applyStrategyChoice(nextId: string) {
    setStrategyId(nextId);
    const preset = QUICK_PRESETS.find((p) => p.strategyId === nextId);
    if (preset) {
      setTimeframe(preset.timeframe);
      setParams(preset.params);
      return;
    }
    const found = strategies.find((s) => s.id === nextId);
    if (found) {
      const nextParams: Record<string, number | boolean | string> = {};
      for (const p of found.params) {
        nextParams[p.name] = p.default;
      }
      setParams(nextParams);
    }
  }

  async function enableDesktopNotifications() {
    if (typeof Notification === 'undefined') return;
    const perm = await Notification.requestPermission();
    setNotifyPerm(perm);
    if (perm === 'granted') {
      setDesktopNotifyEnabled(true);
    }
  }

  function focusSignalBar(barUnix: number) {
    if (!chartApiRef.current) return;
    const pad = timeframe === '1h' ? 3600 * 36 : timeframe === '15m' ? 900 * 48 : 300 * 60;
    chartApiRef.current.timeScale().setVisibleRange({
      from: (barUnix - pad) as Time,
      to: (barUnix + Math.floor(pad / 3)) as Time,
    });
  }

  function copyValue(label: string, val: number) {
    void navigator.clipboard?.writeText(val.toFixed(2));
    setCopiedLabel(label);
    window.setTimeout(() => setCopiedLabel(''), 1500);
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      {unreadAlert && (
        <div
          className="card"
          style={{
            borderColor: unreadAlert.action === 'BUY' ? 'var(--pos)' : 'var(--neg)',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 12,
          }}
        >
          <div>
            <strong className={unreadAlert.action === 'BUY' ? 'pos' : 'neg'}>
              新收盘确认信号：{unreadAlert.action === 'BUY' ? '做多 (BUY)' : unreadAlert.action === 'SELL' ? '做空 (SELL)' : '平仓 (CLOSE)'}
            </strong>{' '}
            · 触发价 <strong>{unreadAlert.price.toFixed(2)}</strong>
            {unreadAlert.sl_price ? ` · 参考止损 ${unreadAlert.sl_price.toFixed(2)}` : ''} ·{' '}
            <span>{unreadAlert.reason || snapshot?.strategy_name}</span>
          </div>
          <button type="button" className="btn btn-primary" onClick={() => setUnreadAlert(null)}>
            已知晓
          </button>
        </div>
      )}

      <div className="card" style={{ display: 'flex', flexWrap: 'wrap', gap: 10, alignItems: 'center', justifyContent: 'space-between' }}>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
          <strong>XAUUSD.OTC 实时盯盘</strong>
          {(['1m', '5m', '15m', '1h'] as const).map((tf) => (
            <button
              key={tf}
              type="button"
              className={timeframe === tf ? 'btn btn-primary' : 'btn'}
              onClick={() => setTimeframe(tf)}
            >
              {tf}
            </button>
          ))}
          <span style={{ color: 'var(--muted)', marginLeft: 6 }}>预设:</span>
          {QUICK_PRESETS.map((p) => (
            <button
              key={p.strategyId}
              type="button"
              className={strategyId === p.strategyId ? 'btn btn-primary' : 'btn'}
              onClick={() => {
                setStrategyId(p.strategyId);
                setTimeframe(p.timeframe);
                setParams(p.params);
              }}
            >
              {p.label}
            </button>
          ))}
        </div>

        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
          <select value={pollSec} onChange={(e) => setPollSec(Number(e.target.value))} style={{ width: 110 }}>
            <option value={10}>10秒刷新</option>
            <option value={15}>15秒刷新</option>
            <option value={30}>30秒刷新</option>
            <option value={0}>手动刷新</option>
          </select>
          <button type="button" className="btn" onClick={() => void refreshChart()} disabled={loading}>
            {loading ? '同步中...' : '立即同步'}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={aiLoading || !snapshot}
            onClick={() => void handleRunAiReview()}
          >
            {aiLoading ? 'AI 体检中...' : 'AI 信号体检'}
          </button>
          <button
            type="button"
            className={soundEnabled ? 'btn btn-primary' : 'btn'}
            onClick={() => {
              const next = !soundEnabled;
              setSoundEnabled(next);
              if (next) playSignalChime('BUY');
            }}
          >
            声音提醒: {soundEnabled ? '开' : '关'}
          </button>
          <button type="button" className="btn" onClick={() => playSignalChime('BUY')}>
            试听提示音
          </button>
          {notifyPerm === 'granted' ? (
            <button
              type="button"
              className={desktopNotifyEnabled ? 'btn btn-primary' : 'btn'}
              onClick={() => setDesktopNotifyEnabled((v) => !v)}
            >
              桌面弹窗: {desktopNotifyEnabled ? '开' : '关'}
            </button>
          ) : (
            <button type="button" className="btn" onClick={() => void enableDesktopNotifications()}>
              开启桌面弹窗
            </button>
          )}
        </div>
      </div>

      {error && <div className="card neg">实时看盘拉取失败: {error}</div>}

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 370px', gap: 14, alignItems: 'start' }}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <section className="card">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8, flexWrap: 'wrap', gap: 8 }}>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                <strong>
                  {snapshot?.contract ?? 'XAUUSD.OTC'} · {timeframe} · 最新价{' '}
                  {snapshot ? snapshot.last_price.toFixed(2) : '--'}
                </strong>
                {snapshot?.overlays.map((ov) => {
                  const lastPt = ov.points[ov.points.length - 1];
                  return (
                    <span key={ov.name} className="badge" style={{ borderColor: ov.color, color: ov.color }}>
                      {ov.name}
                      {lastPt ? `: ${lastPt.value.toFixed(2)}` : ''}
                    </span>
                  );
                })}
                {showSlLines &&
                  snapshot &&
                  (() => {
                    const activeEntry =
                      snapshot.position_state !== 'FLAT'
                        ? [...snapshot.signals]
                            .reverse()
                            .find((s) => s.action === 'BUY' || s.action === 'SELL')
                        : null;
                    if (activeEntry) {
                      return (
                        <>
                          <span className="badge" style={{ borderColor: '#3b82f6', color: '#3b82f6' }}>
                            信号价: {activeEntry.price.toFixed(2)}
                          </span>
                          {activeEntry.sl_price && (
                            <span className="badge" style={{ borderColor: '#dc2626', color: '#dc2626' }}>
                              SL: {activeEntry.sl_price.toFixed(2)}
                            </span>
                          )}
                        </>
                      );
                    }
                    return null;
                  })()}
              </div>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                <label style={{ display: 'flex', alignItems: 'center', gap: 4, fontSize: 12, cursor: 'pointer' }}>
                  <input
                    type="checkbox"
                    checked={showSlLines}
                    onChange={(e) => setShowSlLines(e.target.checked)}
                    style={{ width: 'auto' }}
                  />
                  <span>参考止损线</span>
                </label>
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    const ts = chartApiRef.current?.timeScale();
                    if (!ts) return;
                    ts.fitContent();
                    const lr = ts.getVisibleLogicalRange();
                    if (lr) ts.setVisibleLogicalRange({ from: lr.from, to: lr.to + 12 });
                  }}
                >
                  自适应全览
                </button>
              </div>
            </div>
            <div ref={chartWrapRef} style={{ width: '100%', paddingTop: 6 }} />
          </section>

          <section className="card">
            <strong style={{ display: 'block', marginBottom: 8 }}>
              近期已闭合信号流水（点击行定位 K 线 · 仅收盘确认后触发提醒）
            </strong>
            <div tabIndex={0} role="region" aria-label="实时信号流水" className="table-wrapper" style={{ maxHeight: 240 }}>
              <table>
                <thead>
                  <tr>
                    <th>K线时间 (北京时间)</th>
                    <th>信号</th>
                    <th>下单类型</th>
                    <th>可入场区间</th>
                    <th>参考止损 SL</th>
                    <th>说明</th>
                  </tr>
                </thead>
                <tbody>
                  {snapshot && snapshot.signals.length > 0 ? (
                    [...snapshot.signals].reverse().map((sig) => (
                      <tr
                        key={sig.id}
                        style={{ cursor: 'pointer' }}
                        onClick={() => focusSignalBar(sig.bar_time)}
                      >
                        <td>{formatBeijingTime(sig.timestamp)}</td>
                        <td className={sig.action === 'BUY' ? 'pos' : sig.action === 'SELL' ? 'neg' : ''}>
                          <strong>{sig.action}</strong>
                          {sig.is_latest_bar ? ' (最新)' : ''}
                        </td>
                        <td>{sig.order_type || '--'}</td>
                        <td>
                          {sig.entry_low != null && sig.entry_high != null
                            ? `${sig.entry_low.toFixed(2)} ~ ${sig.entry_high.toFixed(2)}`
                            : sig.price.toFixed(2)}
                        </td>
                        <td>{sig.sl_price ? sig.sl_price.toFixed(2) : '--'}</td>
                        <td>{sig.reason || '--'}</td>
                      </tr>
                    ))
                  ) : (
                    <tr>
                      <td colSpan={6} style={{ color: 'var(--muted)' }}>
                        近 {timeframe === '1h' ? 20 : 12} 天内暂无信号记录
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>
        </div>

        <aside style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <strong>手工下单辅助 ({manualLots} 手)</strong>
              <span className="badge">
                {snapshot?.is_forming_bar ? `收盘倒计时 ${countdownText}` : '等待新根'}
              </span>
            </div>

            {snapshot?.latest_signal ? (
              <div
                style={{
                  padding: '12px 14px',
                  borderRadius: 8,
                  border: `2px solid ${
                    snapshot.latest_signal.action === 'BUY'
                      ? 'var(--pos)'
                      : snapshot.latest_signal.action === 'SELL'
                        ? 'var(--neg)'
                        : 'var(--accent)'
                  }`,
                  background:
                    snapshot.latest_signal.action === 'BUY'
                      ? 'rgba(22, 163, 74, 0.12)'
                      : snapshot.latest_signal.action === 'SELL'
                        ? 'rgba(220, 38, 38, 0.12)'
                        : 'rgba(217, 119, 6, 0.12)',
                }}
              >
                <div
                  className={
                    snapshot.latest_signal.action === 'BUY'
                      ? 'pos'
                      : snapshot.latest_signal.action === 'SELL'
                        ? 'neg'
                        : ''
                  }
                  style={{ fontSize: 16, fontWeight: 700, marginBottom: 4 }}
                >
                  {snapshot.latest_signal.action === 'BUY'
                    ? '▶ 可以考虑做多 (刚收盘确认)'
                    : snapshot.latest_signal.action === 'SELL'
                      ? '▼ 可以考虑做空 (刚收盘确认)'
                      : '✕ 触发平仓 / 止损信号'}
                </div>
                <div style={{ fontSize: 13, display: 'flex', flexDirection: 'column', gap: 2 }}>
                  <div>
                    <strong>{snapshot.latest_signal.order_type}</strong> · 触发价{' '}
                    <strong>{snapshot.latest_signal.price.toFixed(2)}</strong>
                  </div>
                  {snapshot.latest_signal.entry_low != null &&
                    snapshot.latest_signal.entry_high != null && (
                      <div>
                        可入场区间:{' '}
                        <strong>
                          {snapshot.latest_signal.entry_low.toFixed(2)} ~{' '}
                          {snapshot.latest_signal.entry_high.toFixed(2)}
                        </strong>
                      </div>
                    )}
                  <div>
                    {snapshot.latest_signal.sl_price
                      ? `参考SL ${snapshot.latest_signal.sl_price.toFixed(2)}`
                      : ''}
                    {snapshot.latest_signal.action !== 'CLOSE'
                      ? ` · ${manualLots}手风险 $${snapshot.estimated_risk_usd.toFixed(2)}`
                      : ''}
                    {snapshot.latest_signal.valid_until
                      ? ` · 有效期至 ${formatBeijingTime(snapshot.latest_signal.valid_until).slice(-5)}`
                      : ''}
                  </div>
                </div>
              </div>
            ) : snapshot?.forming_hint ? (
              <div
                style={{
                  padding: '12px 14px',
                  borderRadius: 8,
                  border: '2px solid var(--accent)',
                  background: 'rgba(217, 119, 6, 0.10)',
                }}
              >
                <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--accent)', marginBottom: 4 }}>
                  ⏳ 盘中预备触及 · 暂勿提前开单
                </div>
                <div style={{ fontSize: 12, color: 'var(--text)' }}>
                  {snapshot.forming_hint}（等 {countdownText} 收盘确认）
                </div>
              </div>
            ) : (
              (() => {
                const lastEntry =
                  snapshot && snapshot.position_state !== 'FLAT'
                    ? [...snapshot.signals]
                        .reverse()
                        .find((s) => s.action === 'BUY' || s.action === 'SELL')
                    : null;
                return (
                  <div
                    style={{
                      padding: '12px 14px',
                      borderRadius: 8,
                      border: '1px solid var(--border)',
                      background: 'var(--surface-alt)',
                    }}
                  >
                    <div style={{ fontSize: 15, fontWeight: 700, color: 'var(--text)', marginBottom: lastEntry ? 4 : 0 }}>
                      ⏸ 观望等待 · 当前无新开仓信号
                    </div>
                    {lastEntry && (
                      <div style={{ fontSize: 12, color: 'var(--muted)' }}>
                        早先参考：{formatBeijingTime(lastEntry.timestamp)} 曾触发
                        {snapshot?.position_state === 'LONG' ? '多' : '空'}单 @ {lastEntry.price.toFixed(2)}
                        {lastEntry.sl_price ? `（SL ${lastEntry.sl_price.toFixed(2)}）` : ''}，现在勿追单
                      </div>
                    )}
                  </div>
                );
              })()
            )}

            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              <button
                type="button"
                className="btn btn-primary"
                disabled={aiLoading || !snapshot}
                onClick={() => void handleRunAiReview()}
              >
                {aiLoading ? 'StartLux AI 决策评估中...' : 'StartLux-Decision 信号体检'}
              </button>
              {aiError && <div className="neg" style={{ fontSize: 12 }}>{aiError}</div>}
              {aiReview && (
                <div
                  style={{
                    padding: '10px 12px',
                    borderRadius: 8,
                    background: 'var(--surface-alt)',
                    border: '1px solid var(--border)',
                    fontSize: 12,
                    display: 'flex',
                    flexDirection: 'column',
                    gap: 6,
                  }}
                >
                  <div style={{ fontWeight: 700, color: 'var(--text)' }}>{aiReview.summary}</div>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    {aiReview.execute_prob !== null && aiReview.execute_prob !== undefined && (
                      <span className={`badge ${aiReview.execute_prob >= 0.6 ? 'pos' : ''}`}>
                        可执行 {(aiReview.execute_prob * 100).toFixed(0)}%
                      </span>
                    )}
                    {aiReview.quality_score !== null && aiReview.quality_score !== undefined && (
                      <span className="badge">评分 {aiReview.quality_score.toFixed(1)} / 5</span>
                    )}
                    <span className="badge">{aiReview.latency_ms.toFixed(0)} ms</span>
                  </div>
                  <div style={{ color: 'var(--muted)', fontSize: 11 }}>{aiReview.model}</div>
                </div>
              )}
            </div>

            <div className="kpi-grid" style={{ gridTemplateColumns: '1fr 1fr', marginBottom: 0 }}>
              <div className="kpi-card">
                <div className="kpi-label">当前波动建议止损距</div>
                <div className="kpi-value">${snapshot ? snapshot.suggested_sl_distance.toFixed(2) : '--'}</div>
              </div>
              <div className="kpi-card">
                <div className="kpi-label">{manualLots} 手预计最大亏损</div>
                <div className="kpi-value neg">${snapshot ? snapshot.estimated_risk_usd.toFixed(2) : '--'}</div>
              </div>
            </div>

            <div style={{ fontSize: 11, color: 'var(--muted)', marginBottom: -4 }}>
              按现价试算止损位（仅用于估算距离，不代表开仓信号）：
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
              <button
                type="button"
                className="btn"
                onClick={() => snapshot && copyValue('多SL', snapshot.suggested_long_sl)}
              >
                多SL试算: {snapshot ? snapshot.suggested_long_sl.toFixed(2) : '--'}
                {copiedLabel === '多SL' ? ' ✓' : ''}
              </button>
              <button
                type="button"
                className="btn"
                onClick={() => snapshot && copyValue('空SL', snapshot.suggested_short_sl)}
              >
                空SL试算: {snapshot ? snapshot.suggested_short_sl.toFixed(2) : '--'}
                {copiedLabel === '空SL' ? ' ✓' : ''}
              </button>
            </div>

            {snapshot && snapshot.hint_details.length > 0 && (
              <div style={{ borderTop: '1px solid var(--border)', paddingTop: 8, fontSize: 12, display: 'flex', flexDirection: 'column', gap: 4 }}>
                {snapshot.hint_details.map((line, i) => (
                  <div key={i} style={{ color: 'var(--muted)' }}>
                    {line}
                  </div>
                ))}
              </div>
            )}
          </section>

          <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            <strong>叠加策略与参数设置</strong>
            <label>
              <span>数据源</span>
              <select value={datasourceId} onChange={(e) => setDatasourceId(e.target.value)}>
                {xauSources.map((d) => (
                  <option key={d.id ?? d.name} value={d.id ?? ''}>
                    {d.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <span>加载策略</span>
              <select value={strategyId} onChange={(e) => applyStrategyChoice(e.target.value)}>
                {strategies.map((s) => (
                  <option key={s.id} value={s.id}>
                    [{s.category}] {s.name}
                  </option>
                ))}
              </select>
            </label>
            <label>
              <span>手工计划手数 (1标准手=100oz)</span>
              <input
                type="number"
                step="0.01"
                min="0.01"
                max="10"
                value={manualLots}
                onChange={(e) => setManualLots(Math.max(0.01, Number(e.target.value) || 0.04))}
              />
            </label>
            <label>
              <span>实盘空仓起始时间 (北京时间，早于此时间不计旧持仓)</span>
              <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                <input
                  type="datetime-local"
                  value={isoToBeijingInput(tradeStartTime)}
                  onChange={(e) => setTradeStartTime(beijingInputToIso(e.target.value))}
                />
                <button
                  type="button"
                  className="btn"
                  onClick={() => setTradeStartTime(new Date().toISOString())}
                >
                  此刻空仓
                </button>
                {tradeStartTime && (
                  <button type="button" className="btn" onClick={() => setTradeStartTime(null)}>
                    清除
                  </button>
                )}
              </div>
            </label>

            {selectedStrategy && selectedStrategy.params.length > 0 && (
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, borderTop: '1px solid var(--border)', paddingTop: 8 }}>
                {selectedStrategy.params.map((spec) => (
                  <label key={spec.name}>
                    <span>{spec.label}</span>
                    <input
                      type={spec.type === 'int' || spec.type === 'float' ? 'number' : 'text'}
                      step={spec.step ?? undefined}
                      value={String(params[spec.name] ?? spec.default)}
                      onChange={(e) =>
                        setParams((prev) => ({
                          ...prev,
                          [spec.name]:
                            spec.type === 'int'
                              ? Number.parseInt(e.target.value, 10) || 0
                              : spec.type === 'float'
                                ? Number.parseFloat(e.target.value) || 0
                                : e.target.value,
                        }))
                      }
                    />
                  </label>
                ))}
              </div>
            )}
          </section>

          <section className="card" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
            <div>
              <strong>Telegram 推送</strong>
              <div style={{ fontSize: 12, color: 'var(--muted)' }}>
                {tgSummary?.enabled ? `已启用 · 监控 ${tgSummary.count} 条策略` : '当前未启用'}
              </div>
            </div>
            {onOpenTelegram && (
              <button type="button" className="btn" onClick={onOpenTelegram}>
                管理推送规则 →
              </button>
            )}
          </section>
        </aside>
      </div>
    </div>
  );
}
