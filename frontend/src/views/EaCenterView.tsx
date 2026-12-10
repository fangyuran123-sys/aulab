import { useEffect, useMemo, useState } from 'react';
import { api } from '../api/client';
import type { EaCatalogItem, EaPreviewResponse } from '../api/types';

const CATEGORIES = ['全部', '实盘核心组合', 'Wave-3 跨周期核心', '趋势跟踪', '日内突破'] as const;

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  return `${(bytes / 1024).toFixed(1)} KB`;
}

export function EaCenterView() {
  const [items, setItems] = useState<EaCatalogItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string>('');
  const [category, setCategory] = useState<(typeof CATEGORIES)[number]>('全部');
  const [search, setSearch] = useState<string>('');
  const [onlyHud, setOnlyHud] = useState<boolean>(false);

  const [previewItem, setPreviewItem] = useState<EaCatalogItem | null>(null);
  const [previewMode, setPreviewMode] = useState<'hedging' | 'netting'>('hedging');
  const [previewData, setPreviewData] = useState<EaPreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState<boolean>(false);
  const [copied, setCopied] = useState<boolean>(false);

  async function loadCatalog() {
    setLoading(true);
    setError('');
    try {
      setItems(await api.getEaCatalog());
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadCatalog();
  }, []);

  async function openPreview(item: EaCatalogItem, mode: 'hedging' | 'netting') {
    setPreviewItem(item);
    setPreviewMode(mode);
    setPreviewData(null);
    setPreviewLoading(true);
    setCopied(false);
    try {
      setPreviewData(await api.previewEa(item.filename, mode));
    } catch (err) {
      setError(String(err));
    } finally {
      setPreviewLoading(false);
    }
  }

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return items.filter((item) => {
      if (category !== '全部' && item.category !== category) return false;
      if (onlyHud && !item.has_dark_hud) return false;
      if (q) {
        const hay = `${item.title} ${item.filename} ${item.summary} ${item.strategy_id}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [items, category, onlyHud, search]);

  const dualReadyCount = items.filter((i) => i.supports_hedging).length;
  const hudCount = items.filter((i) => i.has_dark_hud).length;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
      {/* Header & Account Mode Deployment Guide */}
      <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
        <div className="lb-header-bar">
          <div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <strong style={{ fontSize: 17 }}>MT5 EA 下载与版本管理中心</strong>
              <span className="badge">共 {items.length} 套 EA · {dualReadyCount} 套双模式 · {hudCount} 套暗色 HUD</span>
            </div>
            <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 3 }}>
              每个核心策略一键导出「锁仓版 (Hedging · 预设独立 Magic)」与「净持仓版 (Netting · Magic=0)」，UTF-8 BOM 编码确保 MT5 中文面板零乱码
            </div>
          </div>
          <button type="button" className="btn" onClick={() => void loadCatalog()}>
            刷新目录
          </button>
        </div>

        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 10 }}>
          <div
            style={{
              padding: '10px 12px',
              borderRadius: 10,
              background: 'var(--surface-alt)',
              border: '1px solid var(--border)',
            }}
          >
            <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 4 }}>
              🛡️ 锁仓模式账号（Hedging 实盘推荐 · 绝不碰手工单）
            </div>
            <div style={{ fontSize: 12, color: 'var(--muted)', lineHeight: 1.6 }}>
              推荐直接挂 <strong>实盘核心组合</strong> 中的 <strong>A 组主力 (Magic 202660 → 61/62/63)</strong>、{' '}
              <strong>B 组 S4 互补 (Magic 202670 → 71/72/73)</strong> 与{' '}
              <strong>C 组跨周期 (Magic 202680 → 81/82/83)</strong>：单图三腿独立 Magic 持仓、完全不碰手工单 (Magic=0)，导出账单自动按腿拆账复盘。
            </div>
          </div>
          <div
            style={{
              padding: '10px 12px',
              borderRadius: 10,
              background: 'var(--surface-alt)',
              border: '1px solid var(--border)',
            }}
          >
            <div style={{ fontWeight: 700, fontSize: 13, marginBottom: 4 }}>
              🏦 净持仓模式账号（Netting 实盘单 EA / 组合 EA）
            </div>
            <div style={{ fontSize: 12, color: 'var(--muted)', lineHeight: 1.6 }}>
              下载 <strong>净持仓版 (Netting)</strong>：自动预填 <code>Magic=0</code> 管理全品种净仓。
              注意：净持仓账号同一品种只能挂 <strong>1 个 EA</strong>（若要同时跑多策略，请使用合并后的多引擎净持仓组合 EA，内部先轧差再下单，省 30%+ 点差）。
            </div>
          </div>
        </div>

        {/* Filter Toolbar */}
        <div className="lb-header-bar">
          <div className="lb-tabs" role="tablist" aria-label="EA 分类">
            {CATEGORIES.map((cat) => (
              <button
                key={cat}
                type="button"
                role="tab"
                aria-selected={category === cat}
                className={`lb-tab ${category === cat ? 'active' : ''}`}
                onClick={() => setCategory(cat)}
              >
                {cat}
              </button>
            ))}
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索 EA 名称 / 文件名..."
              style={{ width: 200 }}
            />
            <label
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                gap: 5,
                fontSize: 12,
                cursor: 'pointer',
                flexDirection: 'row',
              }}
            >
              <input
                type="checkbox"
                checked={onlyHud}
                onChange={(e) => setOnlyHud(e.target.checked)}
                style={{ width: 'auto' }}
              />
              <span>仅看暗色 HUD</span>
            </label>
          </div>
        </div>
        {error && <div className="neg">{error}</div>}
      </section>

      {/* EA Cards Grid */}
      {loading ? (
        <section className="card" style={{ color: 'var(--muted)', textAlign: 'center', padding: 28 }}>
          正在加载 EA 目录与最新打擂成绩...
        </section>
      ) : (
        <section
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fill, minmax(340px, 1fr))',
            gap: 12,
          }}
        >
          {filtered.map((item) => (
            <article
              key={item.filename}
              className="card"
              style={{
                display: 'flex',
                flexDirection: 'column',
                justifyContent: 'space-between',
                gap: 10,
                borderColor: item.recommended ? 'color-mix(in srgb, var(--accent) 42%, var(--border))' : undefined,
              }}
            >
              <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
                  <div style={{ minWidth: 0 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', marginBottom: 4 }}>
                      {item.arena_rank != null && (
                        <span className={`lb-tier ${item.arena_rank <= 5 ? 'lb-tier-S' : item.arena_rank <= 10 ? 'lb-tier-A' : 'lb-tier-B'}`}>
                          #{item.arena_rank}/{item.arena_total ?? '--'}
                        </span>
                      )}
                      <span className="badge">{item.timeframe}</span>
                      {item.has_dark_hud && <span className="badge">暗色 HUD</span>}
                      {item.supports_hedging && (
                        <span className="badge" title="锁仓版预设独立 Magic 号">
                          Magic {item.hedging_magic}
                        </span>
                      )}
                    </div>
                    <strong style={{ fontSize: 15, display: 'block' }}>{item.title}</strong>
                    <div style={{ fontSize: 11, color: 'var(--muted)', fontFamily: 'ui-monospace, monospace' }}>
                      {item.filename} · {formatBytes(item.size_bytes)}
                    </div>
                  </div>
                </div>

                <p style={{ margin: 0, fontSize: 12.5, color: 'var(--muted)', lineHeight: 1.55 }}>
                  {item.summary}
                </p>

                {item.sharpe != null && (
                  <div
                    style={{
                      display: 'grid',
                      gridTemplateColumns: 'repeat(4, minmax(0, 1fr))',
                      gap: 6,
                      padding: '8px 10px',
                      borderRadius: 8,
                      background: 'var(--surface-alt)',
                      fontSize: 12,
                      fontVariantNumeric: 'tabular-nums',
                    }}
                  >
                    <div>
                      <span className="lb-podium-stat-label">夏普</span>
                      <strong>{item.sharpe.toFixed(3)}</strong>
                    </div>
                    <div>
                      <span className="lb-podium-stat-label">收益/回撤</span>
                      <strong>{item.ret_mdd?.toFixed(2) ?? '--'}x</strong>
                    </div>
                    <div>
                      <span className="lb-podium-stat-label">6.5年收益</span>
                      <strong className={(item.total_return_pct ?? 0) >= 0 ? 'pos' : 'neg'}>
                        {(item.total_return_pct ?? 0) >= 0 ? '+' : ''}
                        {item.total_return_pct?.toFixed(1) ?? '--'}%
                      </strong>
                    </div>
                    <div>
                      <span className="lb-podium-stat-label">最大回撤</span>
                      <strong className="neg">{item.max_drawdown_pct?.toFixed(1) ?? '--'}%</strong>
                    </div>
                  </div>
                )}
              </div>

              <div style={{ display: 'flex', flexDirection: 'column', gap: 6, paddingTop: 6, borderTop: '1px solid var(--border)' }}>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                  {item.supports_hedging ? (
                    <a
                      href={item.hedging_download_url}
                      download
                      className="btn btn-primary"
                      style={{ textAlign: 'center', textDecoration: 'none', fontSize: 12, padding: '6px 8px' }}
                    >
                      ⬇ 锁仓版 (模拟盘)
                    </a>
                  ) : (
                    <span
                      className="btn"
                      style={{ textAlign: 'center', fontSize: 12, padding: '6px 8px', opacity: 0.45, cursor: 'not-allowed' }}
                      title="单引擎旧版未内置 Magic 隔离，请改用双引擎版或净持仓版"
                    >
                      仅支持净持仓
                    </span>
                  )}
                  <a
                    href={item.netting_download_url}
                    download
                    className="btn"
                    style={{ textAlign: 'center', textDecoration: 'none', fontSize: 12, padding: '6px 8px' }}
                  >
                    ⬇ 净持仓版 (实盘)
                  </a>
                </div>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span style={{ fontSize: 11, color: 'var(--muted)' }}>
                    {item.profit_factor != null ? `PF ${item.profit_factor.toFixed(2)} · 胜率 ${item.win_rate_pct?.toFixed(1) ?? '--'}%` : 'MT5 MQL5 源码'}
                  </span>
                  <button
                    type="button"
                    className="lb-param-toggle"
                    onClick={() => void openPreview(item, item.supports_hedging ? 'hedging' : 'netting')}
                  >
                    预览源码与默认参数 →
                  </button>
                </div>
              </div>
            </article>
          ))}
        </section>
      )}

      {/* Source Preview Drawer / Card */}
      {previewItem && (
        <section className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div className="lb-header-bar">
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <strong>源码预览：{previewData?.filename ?? previewItem.filename}</strong>
              {previewData && (
                <span className="badge">
                  {previewData.mode === 'hedging'
                    ? `锁仓版 · Magic=${previewData.magic}`
                    : '净持仓版 · Magic=0'}
                </span>
              )}
            </div>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              {previewItem.supports_hedging && (
                <button
                  type="button"
                  className={`btn ${previewMode === 'hedging' ? 'btn-primary' : ''}`}
                  onClick={() => void openPreview(previewItem, 'hedging')}
                >
                  切到锁仓版
                </button>
              )}
              <button
                type="button"
                className={`btn ${previewMode === 'netting' ? 'btn-primary' : ''}`}
                onClick={() => void openPreview(previewItem, 'netting')}
              >
                切到净持仓版
              </button>
              {previewData && (
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    void navigator.clipboard.writeText(previewData.source);
                    setCopied(true);
                  }}
                >
                  {copied ? '已复制' : '复制源码'}
                </button>
              )}
              <button type="button" className="btn" onClick={() => setPreviewItem(null)}>
                关闭
              </button>
            </div>
          </div>

          {previewLoading ? (
            <div style={{ color: 'var(--muted)', padding: 16 }}>正在加载源码...</div>
          ) : (
            <pre
              style={{
                margin: 0,
                maxHeight: 420,
                overflow: 'auto',
                padding: 12,
                borderRadius: 8,
                background: 'var(--bg)',
                border: '1px solid var(--border)',
                fontSize: 12,
                lineHeight: 1.5,
              }}
            >
              <code>{previewData?.source ?? ''}</code>
            </pre>
          )}
        </section>
      )}
    </div>
  );
}
