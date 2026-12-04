# AuLab 策略孵化流水线（双通道 Alpha Gate Playbook）

本文档定义了向 AuLab 持续扩充高质量黄金（`XAUUSD`）量化策略的标准闭环：**公共底线 + 双绿色通道（王者替代 / 低相关互补）**，既不会误杀比现役冠军更强的换代趋势策略，也不会把低相关防守型拼图挤出局，并在每次验收报告中明确标记**通过了哪条通道入库**。

## 一、入库标准（`alpha_gate.py`）

统一口径：`Dukascopy XAUUSD 1h 2020-01 ~ 2026-06`，`$100,000` 本金、10 oz/手、单边 `1bp` 手续费 + `1bp` 滑点、次根开盘成交；近期样本外检验使用实盘 `XAUUSD.OTC 1h` 库。

### 1. 公共硬底线（所有候选必须同时满足）
- **沙箱合规**：通过 `validate_strategy_source()` AST 白名单检查，无未来函数。
- **样本充足**：6.5 年成交笔数 `>= 80`。
- **反单年运气**：`2020–2025`（去掉 2026 大行情）累计净收益 `> 0%`，且 `2020–2026` 正收益年份 `>= 5 / 7`。
- **样本外实盘 (OOS)**：近期 `XAUUSD.OTC 1h` 净收益 `>= 0%` 且 `OOS PF >= 1.00`。

### 2. 双绿色通道（满足任意一条即可准予入库，并打上对应通道标签）

| 通道标签 | 定位 | 达标条件（默认参数） |
|---|---|---|
| **🏆 `CHAMPION_UPGRADE`（王者替代通道）** | 拼绝对实力，换代淘汰同类旧王 | `Sharpe >= 0.60`、`Ret/MDD >= 2.50x`、`PF >= 1.20`，**且**在夏普、收益回撤比或等风险替换组合夏普上**直接击败与它最相关的现役 Top 3 基准** |
| **🧩 `LOW_CORR_COMPLEMENT`（低相关互补通道）** | 拼组合降回撤价值，接纳防守型拼图 | `Sharpe >= 0.45`、`Ret/MDD >= 1.80x`、`PF >= 1.15`，**且**满足 `max_corr < 0.60` **或**按**等风险（波动率归一化）**加入现役 Top 3 后拉高组合夏普（`ΔSharpe > 0`） |
| **🚀 `DUAL_PASS`（双通道全过）** | 稀缺 S 级核心策略 | 同时满足王者替代通道 + 低相关互补通道 |

## 二、标准 CLI 命令

所有命令在 `backend/` 目录下运行：

```bash
# 1. 对候选策略（策略 ID 或 .py 路径）跑双通道验钞，输出入库通道标记与详细指标
uv run python scripts/alpha_gate.py check builtin_vortex_vol_expansion builtin_london_ny_momentum

# 2. 自定义门槛 / 输出 JSON（供自动化流水线消费 admission_track 字段）
uv run python scripts/alpha_gate.py check ./draft_strategy.py --min-sharpe 0.65 --max-corr 0.55 --json

# 3. 验收通过并放入 backend/aulab/strategies/builtin/ 后，一键重跑全策略打擂并刷新排行榜
uv run python scripts/alpha_gate.py refresh-arena
```

## 三、标准入库 4 步闭环

1. **双通道验钞**：运行 `scripts/alpha_gate.py check`，记录每个通过策略的 `admission_track`（`🏆 王者替代` / `🧩 低相关互补` / `🚀 双通道全过`）。
2. **正式入库**：将策略写入 `backend/aulab/strategies/builtin/<name>.py`（继承 `BaseGoldStrategy` 自动发现），并在 `frontend/src/views/StrategiesGuideView.tsx` 补齐百科卡片（写明入库通道标记）。
3. **回归验收**：在 `backend/tests/test_engine_and_strategies.py` 补单测，跑通 `uv run ruff check`、`uv run pytest` 与 `npm run build`。
4. **刷新榜单**：运行 `uv run python scripts/alpha_gate.py refresh-arena` 写入最新一策略一席打擂榜。

## 四、进阶：多智能体持续策略挖掘 SOP

关于如何通过多路并行 Codex 矿机持续从 TradingView、经典 CTA 与开源量化社区批量挖掘策略、执行四维二次验毒（参数高原 / 高摩擦 / 多起点 / S 级相关性）并一键交付 1:1 MT5 EA，请参阅 [STRATEGY_MINING_PLAYBOOK.md](STRATEGY_MINING_PLAYBOOK.md)。
