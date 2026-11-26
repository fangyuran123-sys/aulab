# 0001. 采用 Backtrader 作为核心回测引擎

Status: accepted

我们选择 Python + Backtrader 作为底层回测引擎，搭配 FastAPI 后端与独立 Web 前端，而不是自研撮合引擎或采用 VectorBT / NautilusTrader。

## Considered Options

- **Backtrader**：事件驱动，原生支持期货保证金、手续费、滑点及多数据源扩展，策略生命周期清晰，易于在二期平滑扩展跨市场（`AU`/`GC`/`XAU`）联动回测。
- **VectorBT**：向量化扫描极快，但复杂仓位管理、逐笔风控与期货合约规则表达不够直观。
- **Backtesting.py**：轻量简洁，但以单标的为核心，难以向多品种组合/对冲演进。
- **NautilusTrader / vn.py**：面向实盘级低延迟交易，引入本地研究平台的复杂度过高。

## Consequences

平台需在 Backtrader 之上封装一层适配层，以屏蔽其原生旧版图表输出与全局状态，并将回测结果标准化为前端可消费的结构化 JSON。
