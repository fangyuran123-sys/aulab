# AuLab Agent Guide

AuLab is a local gold (`AU`, `GC`, `XAU`) quantitative backtesting platform built with Python + Backtrader + FastAPI and a React + TypeScript + Vite frontend.

## Reference Pointers

- **Domain language**: Read [GLOSSARY.md](GLOSSARY.md) before naming domain models, API schemas, DB tables, or UI labels (`Instrument`, `Contract`, `Continuous Series`, `Trading Session`, `Bar`, `Strategy`, `Strategy Snapshot`, `Backtest Run`, `Trading Cost Model`, `Execution`, `Trade`).
- **Product scope**: Read [docs/PRD.md](docs/PRD.md) when scoping features, checking Phase 1 vs Phase 2 boundaries, or implementing metrics and views.
- **Architecture decisions**: Read [docs/adr/](docs/adr/) before changing the backtest engine, PG data access, strategy execution isolation, `BaseGoldStrategy` contract, or continuous-contract stitching.

## Design Discipline

- **Build for today's scope**: Implement Phase 1 with concrete classes, plain functions, and flat modules. Add abstraction only where two real callers already share behavior (the four shared platform layers in `docs/PRD.md`).
- **Validate at system boundaries only**: Validate external input once—HTTP requests (Pydantic), PG mapping configs, and Web-edited strategy AST/parameters before subprocess launch. Inside internal modules, trust typed objects and let bugs fail loudly instead of repeating defensive checks across layers.
- **Keep data models plain**: Prefer Pydantic models, dataclasses, and direct SQLAlchemy queries over multi-layer service/repository boilerplate when one cohesive module suffices.
- **Delegate execution to Backtrader**: Reuse Backtrader for order matching, indicators, and portfolio accounting; write custom code only for AuLab domain rules (`Trading Session` boundaries, `Continuous Series` stitching, gold cost presets).

## Domain Invariants

- **Keep market PG read-only**: Query external historical `Bar` tables strictly with `SELECT`. Store all AuLab state (`Strategy` drafts, `Strategy Snapshot`, `Backtest Run`) in the isolated `aulab` schema (or local SQLite fallback).
- **Normalize time to UTC + Trading Day**: Convert PG timestamps to UTC on read and compute `Trading Session` day boundaries per `Instrument` (e.g., `AU` night session `21:00–02:30` belongs to the next trading day; resample and trigger intraday closes on trading days, never calendar midnight).
- **Prevent look-ahead bias**: Execute signals computed on `Bar` close at the **next `Bar` open + slippage**. Advance `Continuous Series` contracts monotonically (forward-only, using prior-day open interest with volume fallback).
- **Isolate strategy execution**: Run every `Backtest Run` asynchronously in a subprocess with timeout enforcement and an immutable `Strategy Snapshot`, keeping the API responsive and past results reproducible.
- **Keep currencies separate in Phase 1**: Report `AU` results in `CNY` and `GC`/`XAU` results in `USD` without implicit FX mixing.

## Stack Conventions

### Python (Backend & Engine)
- Use Python 3.11+ managed with `uv`, Ruff for lint/format, and `pytest` for tests.
- Annotate public interfaces and boundary schemas with explicit type hints; keep `BaseGoldStrategy` and `ParamSpec` in a single well-documented SDK module so human authors and future AI generators target one clear contract.

### TypeScript / React (Frontend)
- Enable `strict: true` and keep API types aligned with backend schemas without `any`.
- Keep state local to views or lightweight hooks; introduce a global store only when cross-view state genuinely requires it.
- Use TradingView Lightweight Charts for OHLCV + `Execution` markers and ECharts for equity/drawdown charts; window or paginate large `Bar` datasets to keep the browser responsive.

## Verification

- Cover domain invariants (`Trading Session` day assignment, `Continuous Series` stitching, margin/cost checks, Next-Bar Open execution, subprocess error/timeout handling) with deterministic `pytest` fixtures that run without a live PG server.
- Run backend lint/tests and frontend typecheck/build after edits before reporting work complete.
