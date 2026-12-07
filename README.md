# AuLab · 本地黄金量化回测、盯盘与 AI 复核工作台

面向个人研究者的纯本地黄金（`AU` 沪金期货 / `GC` COMEX 黄金期货 / `XAU` 现货黄金）全链路量化平台：覆盖**历史回测、多核参数寻优、IS/OOS 样本外盲测、多策略相关性组合、实时 K 线盯盘、Telegram 报警、MT5 EA 下载**，以及本地 **`StartLux-Decision` AI 副驾复核**。基于 **Python + Backtrader + FastAPI** 与 **React + TypeScript + Vite** 构建，严格只读适配既有 PostgreSQL 行情库。

---

## 界面预览

### 实时看盘与 StartLux AI 信号体检
![实时看盘与 StartLux AI 信号体检](docs/images/live-chart.png)

### 组合相关性与多策略净值叠加器
![组合相关性与多策略净值叠加器](docs/images/portfolio.png)

### 参数寻优与 StartLux AI 过拟合体检
![参数寻优与 StartLux AI 过拟合体检](docs/images/sweep.png)

### 全策略打擂横评排行榜
![全策略打擂横评排行榜](docs/images/leaderboard.png)

---

## 核心特性

### 1. 数据底座与防未来函数撮合
- **PG 行情只读适配**：通过只读事务（`SET TRANSACTION READ ONLY`）读取 `market_bars_*` 表，支持页面探测表结构、时间范围与样本预览；平台运行状态写入独立 `aulab` Schema（无写权限时自动降级至本地 SQLite）。
- **黄金专业交易规则**：
  - 内置 `AU`（CNY，1000 克/手，含夜盘归属次一交易日）、`GC`（USD，100 盎司/手）与 `XAU`（USD，现货）规格与 `Trading Session` 交易日切分；
  - 对无预建主力连续表的期货数据，动态按“前一日持仓量优先 / 成交量回退 + 单向不回跳 + 默认后复权价差平移”拼接连续序列，支持切换单月合约；
  - 支持按合约比例或固定金额/手保证金、Next-Bar Open + 滑点撮合，以及可选期末强平（`close_on_end`）。

### 2. 11 大交互式功能视图
1. **监控首页（`MonitorHomeView`）**：批量聚合全部 S/A/B 级策略与 15m/30m 侦察兵信号，输出加权多空共识、派系结构拆解、止损聚集区与盘中异动雷达。
2. **实时看盘（`LiveChartView`）**：XAUUSD `1m / 5m / 15m / 30m / 1h` 实时 K 线、策略叠加指标线、收盘确认信号与盘中预备提示、0.04 手风险与止损试算、桌面弹窗/提示音，以及 **`StartLux-Decision 信号体检`**。
3. **TG 信号推送（`TelegramAlertsView`）**：配置多策略/多周期独立监控，后台定时拉取新收盘信号推送至 Telegram，自动附带 `🤖 AI 复核`（AI 超时或不可用时静默降级，不阻塞正常报警）。
4. **EA 下载中心（`EaCenterView`）**：在线预览与一键下载 **40 套 MT5 `.mq5` EA**（支持锁仓版 MagicNumber 隔离与净持仓版，自动注入 UTF-8 BOM 防 MetaEditor 乱码）及 3 套 Pine Script 指标源码。
5. **策略排行榜（`LeaderboardView`）**：`Arena` 一键同台评测全部内置 + 自定义策略，汇总历史回测与多起点表现并支持对比排序。
6. **组合分析（`PortfolioView`）**：多策略交易日收益率相关性矩阵热力图、组合权重调节与合并净值/回撤曲线叠加分析，验证多策略互补降回撤效果。
7. **策略介绍（`StrategiesGuideView`）**：内置策略原理解析、适用行情、风险提示、基准表现与配套 **MT5 EA（`.mq5`）源码下载**。
8. **策略工作台（`WorkbenchView`）**：基于 Monaco Editor 在线编写/克隆策略，经 AST 白名单校验后异步子进程执行，自动固化不可变 `Strategy Snapshot`。
9. **参数寻优（`SweepView`）**：支持网格/随机采样、多核并行、`min_trades` 过滤、IS/OOS 盲测、Walk-Forward 滚动窗口验证、多起点（Multi-Start）检验、ECharts 参数高原热力图，以及 **`StartLux AI 过拟合体检`**。
10. **回测报告（`ReportView`）**：拆卡展示已平仓净盈亏与期末浮盈、Lightweight Charts K 线/买卖点联动定位、ECharts 权益与回撤曲线、交易流水 CSV 导出。
11. **历史与数据源（`HistoryDataSourcesView`）**：历史回测复现（一键应用回工作台）与 PG 多数据源管理探测。

### 3. `StartLux-Decision` 本地 AI 副驾（非阻塞）
- 对接本地 `StartLux-Decision-v1.1-4B-AutoThink` SystemOne 接口（`/v1/systemone`，内置绕过系统代理 `ProxyHandler({})` 直连，不干扰 Backtrader 回测与 MT5 EA 执行）。
- 提供三处侧边/副驾能力：**TG 推送信号 `AI 复核`**、**实时看盘按需 `信号体检`**（市场结构分类 / 可执行概率 / 1~5 分质量评估）、**参数寻优 `过拟合体检`**（过拟合概率 / 稳健评分 / 可实盘判定）。

### 4. MT5 实盘配套 EA（`ea/mt5/`）与 Pine Script（`ea/pine/`）
- 内置 **40 套** MetaTrader 5 `.mq5` EA（与平台核心策略逻辑对齐，支持锁仓版唯一 `MagicNumber` 隔离与净持仓版、`OnInit` 即时状态 HUD 面板与结构线绘制）及 **3 套** TradingView Pine Script（`ea/pine/`），可在 **「EA 下载中心」** 或 `/api/ea/download/{filename}` 直接下载。

---

## 目录结构

```text
aulab/
├── AGENTS.md                   # Agent 协作与工程规范
├── GLOSSARY.md                 # 核心领域词汇表
├── Makefile                    # 安装、开发启动、测试与构建命令
├── .env.example                # PG 连接与运行配置示例
├── scripts/dev.sh              # 一键并发启动前后端开发服务
├── docs/
│   ├── PRD.md                  # 产品需求文档
│   └── adr/                    # 架构决策记录 (0001–0005)
├── ea/
│   └── mt5/                    # MetaTrader 5 配套 EA (.mq5)
├── backend/
│   ├── pyproject.toml
│   ├── aulab/
│   │   ├── config.py           # Settings 配置（含 AULAB_DECISION_*）
│   │   ├── domain.py           # 核心领域模型与预设规格
│   │   ├── db/                 # 只读 PG 适配 (market_pg.py) 与状态存储 (state.py)
│   │   ├── data/               # Trading Session 重采样与主力连续拼接
│   │   ├── sdk/strategy.py     # BaseGoldStrategy 公共基类与交易/风控/时段原语
│   │   ├── strategies/builtin/ # 自动扫描发现的 62 个内置策略
│   │   ├── engine/             # runner / sweep / worker / arena / portfolio / live_signal / monitor_board / telegram_notifier / decision_ai
│   │   └── api/                # FastAPI REST 与 SSE 路由
│   └── tests/                  # 确定性单元测试与集成测试（不依赖真实 PG）
└── frontend/
    └── src/
        ├── api/                # TypeScript 类型与请求封装
        └── views/              # 11 个核心页面视图
```

---

## 快速开始

### 1. 环境要求
- Python 3.11+（推荐 3.12/3.13）+ [`uv`](https://docs.astral.sh/uv/)
- Node.js 20+ 与 `npm`
- PostgreSQL 历史行情库（配置 `.env`，参考 `.env.example`）

### 2. 配置与安装

```bash
cp .env.example .env
# 按需修改 .env 中的行情库与 AI 副驾参数：
# AULAB_MARKET_PG_DSN=postgresql://user:pass@host:5432/market_data
# AULAB_DECISION_ENABLED=true
# AULAB_DECISION_API_URL=http://10.10.10.254:8092/v1/systemone
# AULAB_DECISION_TIMEOUT_SEC=90.0

make install
```

### 3. 启动前后端

```bash
make dev
```

- 后端 API：`http://localhost:8000`
- 前端页面：`http://localhost:5173`（Vite 已配置 `/api` 代理至 `8000`）
- 分开启动：`make dev-backend` / `make dev-frontend`

---

## 内置策略库（73 个，自动扫描注册）

所有内置策略位于 `backend/aulab/strategies/builtin/`，均继承自 `aulab.sdk.BaseGoldStrategy`：

- **Wave-3 多周期零吊灯生产主力（11 个，全部原生 `1h` 托管运行，配套 MT5 EA `Magic 202641–202651`）**：
  - `1h` 零吊灯 & 波动率期限结构：`builtin_first2h_ib_clv_st`（W133/W168 总冠军，线性 CLV 信念仓位，加压夏普 1.438 / MDD 9.15% / OTC 2.124）、`builtin_contango_tr_drift_chand`（W108，7/7 年全正 / 4 所 3x 全赚）、`builtin_contango_tr_drift_st`（W113，零吊灯 / OTC 加压 3.35）、`builtin_calm_l1_median_st`（W159，L1 滚动中位数，全 62 内置 `max |r| = 0.353` / GC +49.9%）
  - `+0h` 交易日时钟托管 `6H / 8H / 12H / 1d` 跨周期集群（零改引擎、`99.37%` 同柱成交）：`builtin_mtf_6h_calm_qstick_st`（6H 冷静 Qstick，7/7 年全正）、`builtin_mtf_6h_stoch_lock_st`（6H 嵌入式 Stoch 锁，双样本提夏普降回撤）、`builtin_mtf_8h_ehlers_rvi_sar`（8H Ehlers RVI Slow-SAR，OTC 2.82 / GC +53.6%）、`builtin_mtf_8h_contango_qstick_st`（8H 升水 Qstick，W144 LOO #1 功勋）、`builtin_mtf_12h_dual_clv_wicksar`（12H 半日盘双 CLV Wick-SAR，MDD 9.99% / 12/12 宽度正）、`builtin_mtf_1d_wick_sar`（1d 稳压锚，MDD 3.39% / W144 LOO `-1.30pp` MDD）、`builtin_mtf_1d_dual_clv_wicksar`（1d 双 CLV，4 所 3x 全赚）
  - **机构级组合配置引擎**：`backend/aulab/engine/portfolio.py` 与前端组合页面现已支持严格因果月度 **`WF-ERC`（85/15 收缩协方差）** 及 **`3pp Deadband` 死区调仓**（降低 40% 年化换手，纯 `1h` 组合 `H1-P2-Plus` 加压夏普 `1.530` / MDD `2.46%`，`H1-Wave3-Apex` 达 `1.538` 且 `30bp RT` 极端摩擦仍 `1.002`）。

- **百赛道零寻优双通道全过新锐（Milestone-1，10 个，配套 MT5 EA `Magic 202631–202640`）**：
  - 零 Donchian 纯实体/拍卖微结构：`builtin_chande_qstick_trend`（全周期 #1 夏普 1.43 / RM 18.3x）、`builtin_clv_tr_drift`（#1 PF 2.75）、`builtin_bop_vr4_commitment`（BOP × VR(4)，PF 2.20）、`builtin_ehlers_rvi_vigor`（Ehlers RVI-10，5/5 压力全正 + 4 所全赚）、`builtin_calm_atr_qstick`（平静波动发射台，2022 压力 +12.1% + 4 所全赚）
  - 机构日历、价格行为与计量持续性：`builtin_monthly_open_week_ib`（月度首周 IB，7/7 年正 + 4 所全赚）、`builtin_soldiers_elder_power`（三兵 Elder 能量，7/7 年正 / 夏普 1.33）、`builtin_vr4_tr_drift`（VR(4) × TR 漂移，7/7 年正 + 4 所全赚）
  - 零 Chandelier 超正交出场：`builtin_tr_drift_parabolic_sar`（Parabolic SAR，MDD 7.4% / 相关 ≤0.36 / 4 所全赚）、`builtin_supertrend_iar_trend`（HL2 Supertrend(10,3) IAR，7/7 年正 / 零 Donchian + 零吊灯）

- **趋势跟踪（17 个）**：
  - 结构与过滤主力：`builtin_smc_sweep`（SMC 流动性扫荡 + FVG 评分）、`builtin_adx_regime_dual`（ADX 双腿状态切换）、`builtin_kalman_hurst_regime`（Kalman 滤波 + Hurst 切换）、`builtin_rsrs_keltner_dual`（RSRS + Keltner 净持仓双引擎）、`builtin_chan_zhongshu`（缠论中枢三买/三卖）
  - 量化滤波与择时：`builtin_llt_trend`（LLT 低延迟滤波）、`builtin_rsrs_timing`（RSRS 斜率择时）、`builtin_kama_chandelier`（KAMA 自适应均线）、`builtin_keltner_breakout`、`builtin_turtle_breakout`
  - 均线基线族：`builtin_dual_ma_ema200`、`builtin_dual_ma_chandelier_reentry`、`builtin_dual_ma_chandelier`、`builtin_dual_ma_atr`、`builtin_dual_ma_split_exit`
  - 前沿思路研究（实验性对照）：`builtin_hawkes_exhaustion`（Hawkes 自激发冲量扫损回踩）、`builtin_rough_vol_hjb`（粗糙波动率聚集 + HJB 时间衰减出场）
- **日内突破（3 个）**：`builtin_intraday_breakout_atr`、`builtin_intraday_breakout`、`builtin_intraday_orb`
- **均值回归（3 个）**：`builtin_rsi_bb_reversion`、`builtin_bollinger_reversion`、`builtin_safe_martingale`

### 编写自定义策略

在策略工作台点击 **「+ 新建」** 或 **「复制为页面策略」**，或将 `.py` 文件放入 `backend/aulab/strategies/builtin/`：

```python
import backtrader as bt
from aulab.sdk import BaseGoldStrategy, ParamSpec


class MyGoldStrategy(BaseGoldStrategy):
    strategy_id = "my_gold_strategy"
    strategy_name = "我的黄金策略"
    category = "自定义"
    default_timeframe = "1h"
    param_specs = (
        ParamSpec(name="period", label="均线周期", type="int", default=20, min=5, max=200, step=1),
        ParamSpec(name="lots", label="手数", type="int", default=1, min=1, max=20, step=1),
    )

    def on_init(self) -> None:
        self.ema = bt.indicators.EMA(self.data.close, period=int(self.param("period")))
        self.set_risk_rules(stop_loss_pct=0.015, take_profit_pct=0.03)

    def on_bar(self) -> None:
        lots = int(self.param("lots"))
        if float(self.data.close[0]) > float(self.ema[0]) and self.get_position() <= 0:
            self.open_long(size=lots)
        elif float(self.data.close[0]) < float(self.ema[0]) and self.get_position() >= 0:
            self.open_short(size=lots)
```

---

## 测试与质量检查

```bash
# 后端规范检查（Ruff）
cd backend && uv run ruff check aulab tests

# 后端全量测试（合成数据 + SQLite，不依赖实时 PG）
cd backend && uv run pytest -q

# 前端严格 TypeScript 检查与生产构建
cd frontend && npm run build
```

---

## 设计文档

- [产品需求文档（PRD）](docs/PRD.md)
- [领域词汇表（GLOSSARY）](GLOSSARY.md)
- [架构决策记录（ADR）](docs/adr/)
- [双通道 Alpha Gate 策略孵化规范](docs/ALPHA_PIPELINE.md)
- [多智能体开源策略持续挖掘 SOP](docs/STRATEGY_MINING_PLAYBOOK.md)
