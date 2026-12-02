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

### 2. 9 大交互式功能视图
1. **实时看盘（`LiveChartView`）**：XAUUSD `1m / 5m / 15m / 1h` 实时 K 线、策略叠加指标线、收盘确认信号与盘中预备提示、0.04 手风险与止损试算、桌面弹窗/提示音，以及 **`StartLux-Decision 信号体检`**。
2. **TG 信号推送（`TelegramAlertsView`）**：配置多策略/多周期独立监控，后台定时拉取新收盘信号推送至 Telegram，自动附带 `🤖 AI 复核`（AI 超时或不可用时静默降级，不阻塞正常报警）。
3. **策略排行榜（`LeaderboardView`）**：`Arena` 一键同台评测全部内置 + 自定义策略，汇总历史回测与多起点表现并支持对比排序。
4. **组合分析（`PortfolioView`）**：多策略日度收益率相关性矩阵热力图、组合权重调节与合并净值/回撤曲线叠加分析，验证多策略互补降回撤效果。
5. **策略介绍（`StrategiesGuideView`）**：内置策略原理解析、适用行情、风险提示、基准表现与配套 **MT5 EA（`.mq5`）源码下载**。
6. **策略工作台（`WorkbenchView`）**：基于 Monaco Editor 在线编写/克隆策略，经 AST 白名单校验后异步子进程执行，自动固化不可变 `Strategy Snapshot`。
7. **参数寻优（`SweepView`）**：支持网格/随机采样、多核并行、`min_trades` 过滤、IS/OOS 盲测、Walk-Forward 滚动窗口验证、多起点（Multi-Start）检验、ECharts 参数高原热力图，以及 **`StartLux AI 过拟合体检`**。
8. **回测报告（`ReportView`）**：拆卡展示已平仓净盈亏与期末浮盈、Lightweight Charts K 线/买卖点联动定位、ECharts 权益与回撤曲线、交易流水 CSV 导出。
9. **历史与数据源（`HistoryDataSourcesView`）**：历史回测复现（一键应用回工作台）与 PG 多数据源管理探测。

### 3. `StartLux-Decision` 本地 AI 副驾（非阻塞）
- 对接本地 `StartLux-Decision-v1.1-4B-AutoThink` SystemOne 接口（`/v1/systemone`，内置绕过系统代理 `ProxyHandler({})` 直连，不干扰 Backtrader 回测与 MT5 EA 执行）。
- 提供三处侧边/副驾能力：**TG 推送信号 `AI 复核`**、**实时看盘按需 `信号体检`**（市场结构分类 / 可执行概率 / 1~5 分质量评估）、**参数寻优 `过拟合体检`**（过拟合概率 / 稳健评分 / 可实盘判定）。

### 4. MT5 实盘配套 EA（`ea/mt5/`）
- 内置 8 套与平台核心策略逻辑对齐的 MetaTrader 5 `.mq5` EA，支持 Netting 固定手数、`OnInit` 即时状态 HUD 面板与关键结构线绘制，可在 **「策略介绍」** 页面或 `/api/ea/download/{filename}` 直接下载：
  - `AuLab_SmcSweep_XAU_1h.mq5`（主力推荐，含 SMC 结构线与仪表盘）
  - `AuLab_KalmanHurst_XAU_1h.mq5`
  - `AuLab_AdxRegimeDual_XAU_1h.mq5`
  - `AuLab_RSRS_Keltner_Dual_XAU_1h.mq5`
  - `AuLab_IntradayBreakout_XAU_15m.mq5`
  - `AuLab_DualMa_EMA200_XAU_1h.mq5`
  - `AuLab_Keltner_XAU_1h.mq5`
  - `AuLab_RSRS_XAU_1h.mq5`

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
│   │   ├── strategies/builtin/ # 自动扫描发现的 23 个内置策略
│   │   ├── engine/             # runner / sweep / worker / arena / portfolio / live_signal / telegram_notifier / decision_ai
│   │   └── api/                # FastAPI REST 与 SSE 路由
│   └── tests/                  # 确定性单元测试与集成测试（不依赖真实 PG）
└── frontend/
    └── src/
        ├── api/                # TypeScript 类型与请求封装
        └── views/              # 9 个核心页面视图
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

## 内置策略库（23 个，自动扫描注册）

所有内置策略位于 `backend/aulab/strategies/builtin/`，均继承自 `aulab.sdk.BaseGoldStrategy`：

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
