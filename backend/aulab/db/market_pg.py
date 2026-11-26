"""Read-only PostgreSQL adapter for external historical Bar tables."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from aulab.domain import DataSourceMapping

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _quote_ident(name: str) -> str:
    if not _IDENT_RE.match(name):
        raise ValueError(f"Invalid SQL identifier: {name!r}")
    return f'"{name}"'


def _make_readonly_engine(dsn: str) -> Engine:
    return create_engine(dsn, pool_pre_ping=True, future=True)


def inspect_tables(dsn: str, schema_name: str = "public") -> list[str]:
    """List readable tables/views in the target PostgreSQL schema."""
    engine = _make_readonly_engine(dsn)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            rows = conn.execute(
                text(
                    """
                    SELECT table_name
                    FROM information_schema.tables
                    WHERE table_schema = :schema_name
                    ORDER BY table_name
                    """
                ),
                {"schema_name": schema_name},
            ).fetchall()
            return [r[0] for r in rows]
    finally:
        engine.dispose()


def inspect_columns(dsn: str, schema_name: str, table_name: str) -> list[dict[str, str]]:
    """Return column names and data types for a target PG table."""
    engine = _make_readonly_engine(dsn)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            rows = conn.execute(
                text(
                    """
                    SELECT column_name, data_type
                    FROM information_schema.columns
                    WHERE table_schema = :schema_name AND table_name = :table_name
                    ORDER BY ordinal_position
                    """
                ),
                {"schema_name": schema_name, "table_name": table_name},
            ).fetchall()
            return [{"name": r[0], "type": r[1]} for r in rows]
    finally:
        engine.dispose()


def preview_datasource(mapping: DataSourceMapping, default_dsn: str, limit: int = 10) -> dict[str, Any]:
    """Probe available contracts, date coverage, and normalized sample rows."""
    dsn = mapping.dsn or default_dsn
    schema_q = _quote_ident(mapping.schema_name)
    table_q = _quote_ident(mapping.table_name)
    ts_q = _quote_ident(mapping.ts_col)
    sym_q = _quote_ident(mapping.symbol_col)
    o_q = _quote_ident(mapping.open_col)
    h_q = _quote_ident(mapping.high_col)
    l_q = _quote_ident(mapping.low_col)
    c_q = _quote_ident(mapping.close_col)
    v_q = _quote_ident(mapping.volume_col)

    engine = _make_readonly_engine(dsn)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            summary_sql = text(
                f"""
                SELECT {sym_q} AS contract, MIN({ts_q}) AS min_ts, MAX({ts_q}) AS max_ts,
                       COUNT(*) AS cnt, COALESCE(SUM({v_q}), 0) AS total_vol
                FROM {schema_q}.{table_q}
                WHERE {sym_q} LIKE :pattern
                GROUP BY {sym_q}
                ORDER BY total_vol DESC, {sym_q} ASC
                """
            )
            contracts = [
                {
                    "contract": row[0],
                    "min_ts": row[1].astimezone(UTC).isoformat() if row[1] else None,
                    "max_ts": row[2].astimezone(UTC).isoformat() if row[2] else None,
                    "count": int(row[3]),
                    "total_volume": float(row[4] or 0.0),
                }
                for row in conn.execute(summary_sql, {"pattern": mapping.symbol_pattern}).fetchall()
            ]
            sample_sql = text(
                f"""
                SELECT {ts_q}, {sym_q}, {o_q}, {h_q}, {l_q}, {c_q}, {v_q}
                FROM {schema_q}.{table_q}
                WHERE {sym_q} LIKE :pattern
                ORDER BY {ts_q} DESC
                LIMIT :limit
                """
            )
            samples = [
                {
                    "timestamp": r[0].astimezone(UTC).isoformat() if r[0] else None,
                    "contract": r[1],
                    "open": float(r[2]),
                    "high": float(r[3]),
                    "low": float(r[4]),
                    "close": float(r[5]),
                    "volume": float(r[6] or 0.0),
                }
                for r in conn.execute(
                    sample_sql, {"pattern": mapping.symbol_pattern, "limit": limit}
                ).fetchall()
            ]
            return {"contracts": contracts, "samples": samples}
    finally:
        engine.dispose()


def load_bars_df(
    mapping: DataSourceMapping,
    default_dsn: str,
    start_time: datetime,
    end_time: datetime,
    contract: str | None = None,
) -> pd.DataFrame:
    """Query historical OHLCV bars read-only and normalize timestamps to UTC."""
    dsn = mapping.dsn or default_dsn
    schema_q = _quote_ident(mapping.schema_name)
    table_q = _quote_ident(mapping.table_name)
    ts_q = _quote_ident(mapping.ts_col)
    sym_q = _quote_ident(mapping.symbol_col)
    o_q = _quote_ident(mapping.open_col)
    h_q = _quote_ident(mapping.high_col)
    l_q = _quote_ident(mapping.low_col)
    c_q = _quote_ident(mapping.close_col)
    v_q = _quote_ident(mapping.volume_col)
    oi_select = f", {_quote_ident(mapping.oi_col)} AS open_interest" if mapping.oi_col else ""

    where_parts = [f"{ts_q} >= :start_ts", f"{ts_q} <= :end_ts"]
    params: dict[str, Any] = {
        "start_ts": start_time.astimezone(UTC),
        "end_ts": end_time.astimezone(UTC),
    }
    if contract:
        where_parts.append(f"{sym_q} = :contract")
        params["contract"] = contract
    else:
        where_parts.append(f"{sym_q} LIKE :pattern")
        params["pattern"] = mapping.symbol_pattern

    sql = text(
        f"""
        SELECT {ts_q} AS timestamp, {sym_q} AS contract,
               {o_q} AS open, {h_q} AS high, {l_q} AS low, {c_q} AS close,
               {v_q} AS volume {oi_select}
        FROM {schema_q}.{table_q}
        WHERE {' AND '.join(where_parts)}
        ORDER BY {ts_q} ASC, {sym_q} ASC
        """
    )

    engine = _make_readonly_engine(dsn)
    try:
        with engine.connect() as conn:
            conn.execute(text("SET TRANSACTION READ ONLY"))
            df = pd.read_sql(sql, conn, params=params)
    finally:
        engine.dispose()

    if df.empty:
        cols = ["timestamp", "contract", "open", "high", "low", "close", "volume", "open_interest"]
        return pd.DataFrame(columns=cols)

    ts = pd.to_datetime(df["timestamp"], utc=True, errors="coerce")
    if ts.dt.tz is None:
        ts = ts.dt.tz_localize(mapping.source_timezone).dt.tz_convert(UTC)
    df["timestamp"] = ts
    if "open_interest" not in df.columns:
        df["open_interest"] = float("nan")
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = df[col].astype(float)
    df["volume"] = df["volume"].fillna(0.0)
    return df.dropna(subset=["timestamp", "open", "high", "low", "close"]).reset_index(drop=True)
