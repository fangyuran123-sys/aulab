# 0004. 封装 BaseGoldStrategy 基类与 ParamSpec 结构化契约

Status: accepted

平台在 Backtrader `bt.Strategy` 之上封装统一的 `BaseGoldStrategy` 基类与 `ParamSpec` 参数声明契约，所有内置策略与页面编辑策略均基于该基类编写，同时保留访问原生 `self.data` 与 `bt.indicators` 的逃生通道。

## Considered Options

- **平台封装基类 `BaseGoldStrategy`（已采纳）**：统一封装下单、仓位管理、止盈止损、交易时段过滤与绩效采集，并通过 `ParamSpec` 自动驱动前端参数表单，也为二期 AI 将自然语言转换为标准策略代码提供收敛、清晰的目标接口。
- **直接暴露原生 Backtrader `bt.Strategy`**：灵活性最高，但每个策略都要重复编写订单/成交追踪、风控模板与参数元信息，公共部分难以下沉，且 AI 生成代码出错率高。

## Consequences

策略作者需要遵循 `BaseGoldStrategy` 的生命周期与下单原语；同时平台需维护一份面向人类和未来 AI 的基类 SDK 文档与类型提示，确保 Monaco 编辑器补全体验良好。
