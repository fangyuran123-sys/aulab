# AuLab 多智能体开源策略持续挖掘 SOP（Strategy Mining Playbook）

本文档沉淀 AuLab 从全球开源量化社区（TradingView Pine Script、经典 CTA 规则、MQL5 CodeBase、Quantpedia / QuantConnect 等）持续发掘高夏普、低相关黄金（`XAUUSD`）策略的标准化流水线。

> 本流程已在实盘口径（6.5 年 Dukascopy 1h + 无成交量 `XAUUSD.OTC` 实盘 OOS）上验证产出两套核心 **S 级** 策略：
> - **`builtin_range_filter_pullback`（Range Filter 阶梯回踩趋势）**：综合 **94.8 分 · S 级 #1**，收益回撤比 **12.44x** 全库第 1（由民间「小科比7合1」剥壳重构）。
> - **`builtin_weekly_twap_retest`（周度 TWAP 价值回踩趋势）**：**零参数寻优默认参数裸跑**，综合 **83.2 分 · S 级 #5**，夏普 **1.020**，与 Top 3 最大相关性仅 **0.58**，组合 `ΔSharpe +0.048`。

---

## 一、核心思想：剥壳抽核 × 统一骨架 × 零寻优裸考

大多数开源指标之所以直接回测表现差，并非底层结构无效，而是因为：① 堆叠冗余视觉信号导致滞后追高；② 依赖成交量导致现货/OTC 黄金失效；③ 缺乏统一波动率定仓与宽幅跟踪止盈。

AuLab 挖掘法将其提纯为 4 条铁律：

1. **剥壳抽核（只留纯 OHLC 结构内核）**
   - 丢弃花哨 UI、重复确认条件和主观形态，只提取该开源思想的**核心动态支撑/阻力脊线、机构锚定价或波动压缩结构**；
   - 优先改造为「**主趋势方向确立 → 等回踩结构位企稳 → 右侧确认入场**」，主动放弃滞后追高，换取高盈亏比与低回撤。
2. **零成交量安全（100% Pure OHLC）**
   - 实盘 `XAUUSD.OTC` 报价源成交量恒为 `0`，**严禁**任何依赖 `volume` 的信号（例如将 `Weekly VWAP` 改造为纯时间加权 `Weekly TWAP` 后立刻跨源一致有效）。
3. **统一公平风控骨架（Apples-to-Apples）**
   - 所有候选统一挂载同一套风控外壳，只比拼信号结构本身，杜绝靠调杠杆/调止损作弊：
     - 继承 `aulab.sdk.BaseGoldStrategy`，默认周期 `1h`；
     - `atr_period = 14`，`risk_pct = 0.25`（通过 `self.atr_unit_size(atr, risk_pct=0.25, max_lots=20, min_lots=1)` 统一跨年度波动敞口）；
     - 收盘确认式 Chandelier 吊灯追踪止盈（默认 `trail_atr = 5.0`），避开盘中插针假扫损；
     - 严格 Next-Bar Open 撮合、零未来函数（分形/波段高低点必须严格因果延迟 `right` 根后确认）；
     - 涉及日/周/月重置的指标必须调用 `assign_trading_day(dt, self._instrument)` 按交易日切分，禁止按自然日零点切分。
4. **零参数寻优防过拟合（反多重检验假阳性）**
   - 首轮海选**严禁网格寻优**，只允许原作者/教科书默认参数裸跑官方 `Alpha Gate`；
   - 宁可淘汰 90% 的平庸候选，也绝不把靠扫参数拼出来的孤峰策略放进实盘库。

---

## 二、双 Agent 制衡协作流水线（并行矿机 + 独立验毒）

为兼顾**高吞吐探索**与**严苛风控审毒**，采用「**主控协调者（审计/交付） + 多路 Codex 矿机（并行研发/初筛）**」分工：

```mermaid
flowchart LR
    A[主控协调者<br/>划分非重叠派系 Track A/B/C] --> B1[Codex 矿机 A<br/>机构锚定价与结构]
    A --> B2[Codex 矿机 B<br/>波动压缩与价格行为]
    A --> B3[Codex 矿机 C<br/>低延迟自适应滤波]
    B1 & B2 & B3 --> C[沙盒隔离运行<br/>alpha_gate.py check]
    C --> D{PASS / DUAL_PASS?}
    D -- 否 --> E[记录失败归因至账本<br/>续派下一波题材]
    D -- 是 --> F[主控二次独立验毒<br/>高原 / 高摩擦 / 多起点 / 相关性]
    F --> G[人类拍板入库]
    G --> H[全链路交付<br/>builtin + Live叠加 + 1:1 MT5 EA + Arena刷新]
```

### 1. Codex 矿机侧（执行层）
- **多路并行 + 常驻续派**：通过 Orca Orchestration 并发启动 3 路独立 Codex worker（`--environment local --worktree current --agent codex --keep-open`）；每路跑完自动回报并保持打开，主控可立即用 `orca orchestration send --to dispatch:<id>` 续派下一波题材。
- **沙盒目录物理隔离**：每路矿机只允许在各自的临时目录下写实验脚本与报告，**严禁触碰任何生产代码**（`backend/aulab/`、`ea/`、`frontend/`、`backend/tests/`）：
  - `backend/scripts/tv_mining/track_a_*/`
  - `backend/scripts/tv_mining/track_b_*/`
  - `backend/scripts/tv_mining/track_c_*/`
- **统一验收命令**：
  ```bash
  cd backend
  uv run python scripts/alpha_gate.py check scripts/tv_mining/<track>/tv_*.py \
    --json-out scripts/tv_mining/<track>/alpha_gate.json
  ```

### 2. 主控协调者侧（独立验毒层）
任何被矿机报出的 `PASS` / `DUAL_PASS` 候选，入库前必须由主控独立复核 **4 项防伪体检**（全程不改默认参数）：

| 体检项 | 合格参考标准 | 目的 |
| --- | --- | --- |
| **① 参数高原体检** | `trail_atr ∈ [3.5, 4.0, 4.5, 5.0, 5.5, 6.0]` 邻域在 6.5Y 与 OTC OOS 均呈宽阔正收益高原 | 排除单点过拟合孤峰 |
| **② 高摩擦压力测试** | 手续费翻倍至 `2bp comm + 3bp slip`（约 45pt/边）仍保持正夏普（建议 `Sh > 0.70`）与 `PF > 1.25` | 确保不被实盘点差/滑点吃死 |
| **③ 12 起点 Multi-Start** | 不同历史起始日跑出的胜率 `>= 10/12`（理想 `12/12`），最差起点不崩盘 | 排除依赖特定起步点或单边年份运气 |
| **④ S 级相关性与组合增益** | 与现役 S 级主力 `max_corr < 0.60`，且等风险加入组合后 `ΔSharpe > 0` | 拒绝高相关孪生体，只收真正降回撤的新拼图 |

### 3. 人类拍板后的标准工程交付清单
确认入库后，一次性完成 7 项落地并清理沙盒：
1. 正式策略入库：`backend/aulab/strategies/builtin/<name>.py`（推广至 `AU`/`GC`/`XAU` 通用，补齐 `lots` 回退与 `reentry_bars`）。
2. 实时看盘叠加线：`backend/aulab/engine/live_signal.py`（主图指标线 + 盘中预备回踩提示）。
3. 监控首页派系归类：`backend/aulab/engine/monitor_board.py`（`_STRATEGY_ARCHETYPE_MAP`）。
4. **1:1 MT5 EA 移植**：`ea/mt5/AuLab_<Name>_XAU_1h.mq5`（分配递增唯一 `hedging_magic`，如 `202618`、`202619`…，内置暗色中文 HUD + 结构线 + `MatchesEaPosition()`，同步注册至 `backend/aulab/api/routes.py` 的 `_EA_METADATA`）。
5. 前端百科与文案：`frontend/src/views/StrategiesGuideView.tsx`、`EaCenterView.tsx`、`README.md`。
6. 测试与构建回归：`alpha_gate.py check <strategy_id>` + `ruff check` + `pytest` + `npm run build`。
7. 刷新线上排行：`uv run python scripts/alpha_gate.py refresh-arena`，写入最新 PG Arena 榜单（监控首页 S 级自动生效），删除对应沙盒目录并 `git push`。

---

## 三、矿脉路线图与历史避坑账本

### 1. 已验证规律（黄金 1h 有效 vs 失效）
- **高胜率金矿**：日历/周期锚定机构价值线（Weekly TWAP 等）、波动率自适应阶梯回踩（Range Filter 等）、欧美主力时段流动性突破。
- **已证伪/高淘汰陷阱（Wave 1 教训）**：
  - 依赖 `volume` 的指标（如 `Weekly VWAP`）→ 在零成交量 OTC 源直接零交易作废；
  - 裸 ATR 追踪翻转 / 噪声带（`UT Bot`、`Noise Bands`）→ 换手偏高且与既有均线/Supertrend 高度同质（`corr > 0.70`）；
  - 纯震荡/挤压抄底类（`TTM Squeeze`、`Williams VIX Fix`、`Ehlers Roofing`）→ 黄金单边主升/主跌行情中逆势磨损严重或信号过稀。

### 2. 多波次矿脉规划
- **Wave 1（已完成）**：6 个 TV 开源概念 → 1 个 `DUAL_PASS`（`Weekly TWAP` 空降 S 级 #5）。
- **Wave 2（TradingView 深度三轨并行，23 个概念）**：
  - Track A（机构锚定价 & 市场结构）：Weekly/Daily CPR、ICT PWH/PWL 翻转、Monthly TWAP、LuxAlgo Swing BOS、Weekly Camarilla、周开盘区间(Weekly ORB)、前交易日中轴(PDM)。
  - Track B（波动率压缩 & 价格行为）：NR7、Inside Bar、Fakey 假突破、Williams Fractals、Smoothed Heikin-Ashi、EMA50 Pin Bar、Darvas Box、大阳/大阴冲量中轴(Order Block)。
  - Track C（低延迟自适应滤波）：SSL Hybrid、Chande Kroll Stop、McGinley Dynamic、Ehlers SuperSmoother、Ehlers Laguerre Filter、Chande VIDYA、LazyBear Coral Trend (T3)。
- **Wave 3+（TV 后续 & 外部机构开源渠道）**：
  - **经典 CTA 实战规则**：Larry Williams 波动突破、Linda Raschke Holy Grail / Turtle Soup、Toby Crabel Stretch；
  - **MQL5 CodeBase**：亚盘箱体欧盘突破、分形通道突破等纯 OHLC 黄金实盘模板；
  - **QuantConnect / Quantpedia / 学术论文**：伦敦定盘价（10:30 / 15:00 UTC）时段漂移、TSMOM 波动目标动量、交割/月末日历效应。

---

## 四、快速复用：并行启动命令模板

将各 Track 的任务说明书分别写为独立 `.md` 文件（避免 heredoc 挂起），再用单条 shell 命令并发启动最多 3~4 路 Codex 矿机：

```bash
d=$(mktemp -d)
ORCA="${ORCA_CLI_COMMAND:-orca-ide}"

"$ORCA" orchestration worker-start --environment local --spec-file spec_track_a.md --worktree current --agent codex --keep-open >"$d/a.out" 2>"$d/a.err" & p1=$!
"$ORCA" orchestration worker-start --environment local --spec-file spec_track_b.md --worktree current --agent codex --keep-open >"$d/b.out" 2>"$d/b.err" & p2=$!
"$ORCA" orchestration worker-start --environment local --spec-file spec_track_c.md --worktree current --agent codex --keep-open >"$d/c.out" 2>"$d/c.err" & p3=$!

wait "$p1"; wait "$p2"; wait "$p3"
for f in "$d"/*; do echo "== $f"; cat "$f"; done
```

任一矿机完成后，直接续派下一波题材：

```bash
"$ORCA" orchestration send --to dispatch:<dispatch_id> --subject "Wave 3 Mining" --body-file spec_wave3.md
```
