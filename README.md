# AuLab · 本地黄金量化策略回测平台

面向个人研究者的纯本地黄金（`AU` 沪金期货 / `GC` COMEX 黄金期货 / `XAU` 现货黄金）策略回测与参数寻优平台。基于 **Python + Backtrader + FastAPI** 与 **React + TypeScript + Vite** 构建，严格只读适配既有 PostgreSQL 行情库。

---

## 核心特性

- **PG 行情只读适配**：通过只读事务（`SET TRANSACTION READ ONLY`）与可配置映射读取现有 `market_bars_*` 表，支持页面探测表结构、合约时间覆盖范围与样本预览；平台自身状态写入独立 `aulab` Schema（无写权限时自动降级至本地 SQLite）。
- **黄金专业交易规则**：
  - 内置 `AU`（CNY，1000 克/手，含夜盘归属次一交易日）、`GC`（USD，100 盎司/手）与 `XAU`（USD，现货）规格与 `Trading Session` 交易日切分；
  - 对无预建主力连续表的期货数据，适配层按“前一日持仓量优先 / 成交量回退 + 单向不回跳 + 默认后复权价差平移”动态拼接连续序列，并支持选单月合约；
  - 支持“按合约比例”或“固定金额/手（如 `$20,000`/手）”保证金、Next-Bar Open + 滑点防未来函数撮合，以及可选“回测结束前自动清仓（`close_on_end`）”。
- **双模式统一策略底座（`BaseGoldStrategy` + `ParamSpec`）**：
  - **内置策略**：放在 `backend/aulab/strategies/builtin/` 下自动扫描发现，受 Git 版本控制；
  - **页面编辑策略**：Web 端集成 Monaco Editor 编辑草稿，通过 AST 白名单校验后在独立子进程异步执行，每次运行自动固化不可变 `Strategy Snapshot`。
- **交互式回测看板与参数寻优**：
  - **策略工作台**：内置 SDK 速查、动态参数表单、合约范围一键填入、实时日志流与任务取消；
  - **参数寻优（Parameter Sweep）**：基于 `ParamSpec` 展开网格/随机采样，单次加载行情后多核并行评估，支持 `min_trades` 过滤、IS/OOS 样本内外盲测与 ECharts 二维参数高原热力图；
  - **回测报告页**：拆卡展示已平仓净盈亏与期末未平浮盈、TradingView Lightweight Charts K 线/成交量/买卖点联动定位、ECharts 权益与回撤曲线、交易流水 CSV 导出与保障金拒单警告；
  - **历史与数据源页**：回测历史复现（支持一键加载回工作台）及 PG 多数据源配置探测。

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
│   ├── PRD.md                  # 一期/二期产品需求文档
│   └── adr/                    # 架构决策记录 (0001–0005)
├── backend/
│   ├── pyproject.toml
│   ├── aulab/
│   │   ├── config.py           # Settings 配置
│   │   ├── domain.py           # 核心领域模型与预设规格
│   │   ├── db/                 # 只读 PG 适配 (market_pg.py) 与状态存储 (state.py)
│   │   ├── data/               # Trading Session 重采样与主力连续拼接
│   │   ├── sdk/strategy.py     # BaseGoldStrategy 公共基类与交易/风控/时段原语
│   │   ├── strategies/builtin/ # 自动发现的内置策略库
│   │   ├── engine/             # Backtrader 执行器、参数寻优与子进程 Worker
│   │   └── api/                # FastAPI REST 与 SSE 路由
│   └── tests/                  # 确定性单元测试与集成测试（不依赖真实 PG）
└── frontend/
    └── src/
        ├── api/                # TypeScript 类型与请求封装
        └── views/              # Workbench / Sweep / Report / HistoryDataSources 视图
```

---

## 快速开始

### 1. 环境要求
- Python 3.12 / 3.13 + [`uv`](https://docs.astral.sh/uv/)
- Node.js 20+ 与 `npm`
- PostgreSQL 历史行情库（可选配置 `.env`，参考 `.env.example`）

### 2. 配置与安装

```bash
cp .env.example .env
# 按需修改 .env 中的 AULAB_MARKET_PG_DSN 等配置

make install
```

### 3. 一键启动前后端

```bash
make dev
```

- 后端 API：`http://localhost:8000`
- 前端页面：`http://localhost:5173`（Vite 已配置 `/api` 代理至 `8000`）

也可以分别启动：`make dev-backend` / `make dev-frontend`。

---

## 编写策略指南

所有内置策略和页面策略均继承自 `aulab.sdk.BaseGoldStrategy`（[strategy.py](backend/aulab/sdk/strategy.py)）：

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

- **页面直接编写**：工作台点击 **「+ 新建」** 或在现有策略上点 **「复制为页面策略」** 即可编辑、校验并运行。
- **内置代码扩展**：将 `.py` 文件放入 `backend/aulab/strategies/builtin/`，启动或重载服务时会自动扫描注册。
- **内置参考策略库（9 个）**：
  - **趋势跟踪**：`dual_ma_atr`、`dual_ma_chandelier`、`dual_ma_chandelier_reentry`、`dual_ma_ema200_trend`、`dual_ma_split_exit`
  - **均值回归**：`bollinger_reversion`
  - **日内突破**：`intraday_breakout`、`intraday_breakout_atr`、`intraday_orb`

---

## 测试与质量检查

```bash
# 后端代码规范检查
make lint

# 后端单元测试与 API/子进程集成测试（使用合成数据与 SQLite，不依赖实时 PG）
make test

# 前端严格 TypeScript 校验与生产构建
make build-frontend
```

---

## 设计文档

- [产品需求文档（PRD）](docs/PRD.md)
- [领域词汇表（GLOSSARY）](GLOSSARY.md)
- [架构决策记录（ADR）](docs/adr/)
