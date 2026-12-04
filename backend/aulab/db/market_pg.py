"""Read-only PostgreSQL adapter for external historical Bar tables."""

from __future__ import annotations

import re
import threading
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from aulab.data.session import ensure_utc
from aulab.domain import DataSourceMapping

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ENGINE_CACHE: dict[str, Engine] = {}
_ENGINE_CACHE_LOCK = threading.Lock()


def _quote_ident(name: str) -> str:
    if not _IDENT_RE.match(name):
        raise ValueError(f"Invalid SQL identifier: {name!r}")
    return f'"{name}"'


def _make_readonly_engine(dsn: str) -> Engine:
    return create_engine(dsn, pool_pre_ping=True, future=True)


def _get_pooled_readonly_engine(dsn: str) -> Engine:
    """Return a cached pooled Engine per DSN to avoid TCP/auth churn on every query."""
    with _ENGINE_CACHE_LOCK:
        engine = _ENGINE_CACHE.get(dsn)
        if engine is None:
            engine = create_engine(
                dsn,
                pool_pre_ping=True,
                pool_size=4,
                max_overflow=6,
                pool_recycle=1800,
                future=True,
            )
            _ENGINE_CACHE[dsn] = engine
        return engine


def dispose_readonly_engines() -> None:
    """Dispose all cached read-only PG engines (useful on app shutdown or tests)."""
    with _ENGINE_CACHE_LOCK:
        engines = list(_ENGINE_CACHE.values())
        _ENGINE_CACHE.clear()
    for eng in engines:
        eng.dispose()


def _normalize_dt_to_utc(dt: datetime | None, source_timezone: str) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=ZoneInfo(source_timezone)).astimezone(UTC)
    return dt.astimezone(UTC)


def _normalize_timestamps_to_utc(series: pd.Series, source_timezone: str) -> pd.Series:
    """Normalize a timestamp Series to UTC, honoring source_timezone for naive timestamps."""
    if series.empty:
        return pd.Series(dtype="datetime64[ns, UTC]")
    ts = pd.to_datetime(series, errors="coerce")
    if isinstance(ts.dtype, pd.DatetimeTZDtype):
        return ts.dt.tz_convert(UTC)
    if pd.api.types.is_datetime64_any_dtype(ts.dtype):
        tz = ZoneInfo(source_timezone)
        return ts.dt.tz_localize(tz, ambiguous="NaT", nonexistent="shift_forward").dt.tz_convert(UTC)
    # Mixed timezone-aware Python objects (e.g., spanning DST offsets) fall back to object dtype.
    return pd.to_datetime(series, utc=True, errors="coerce")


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

    engine = _get_pooled_readonly_engine(dsn)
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
        contracts = []
        for row in conn.execute(summary_sql, {"pattern": mapping.symbol_pattern}).fetchall():
            min_utc = _normalize_dt_to_utc(row[1], mapping.source_timezone)
            max_utc = _normalize_dt_to_utc(row[2], mapping.source_timezone)
            contracts.append(
                {
                    "contract": row[0],
                    "min_ts": min_utc.isoformat() if min_utc else None,
                    "max_ts": max_utc.isoformat() if max_utc else None,
                    "count": int(row[3]),
                    "total_volume": float(row[4] or 0.0),
                }
            )
        sample_sql = text(
            f"""
            SELECT {ts_q}, {sym_q}, {o_q}, {h_q}, {l_q}, {c_q}, {v_q}
            FROM {schema_q}.{table_q}
            WHERE {sym_q} LIKE :pattern
            ORDER BY {ts_q} DESC
            LIMIT :limit
            """
        )
        samples = []
        for r in conn.execute(
            sample_sql, {"pattern": mapping.symbol_pattern, "limit": limit}
        ).fetchall():
            ts_utc = _normalize_dt_to_utc(r[0], mapping.source_timezone)
            samples.append(
                {
                    "timestamp": ts_utc.isoformat() if ts_utc else None,
                    "contract": r[1],
                    "open": float(r[2]),
                    "high": float(r[3]),
                    "low": float(r[4]),
                    "close": float(r[5]),
                    "volume": float(r[6] or 0.0),
                }
            )
        return {"contracts": contracts, "samples": samples}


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
        "start_ts": ensure_utc(start_time),
        "end_ts": ensure_utc(end_time),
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

    engine = _get_pooled_readonly_engine(dsn)
    with engine.connect() as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        df = pd.read_sql(sql, conn, params=params)

    if df.empty:
        cols = ["timestamp", "contract", "open", "high", "low", "close", "volume", "open_interest"]
        return pd.DataFrame(columns=cols)

    df["timestamp"] = _normalize_timestamps_to_utc(df["timestamp"], mapping.source_timezone)
    if "open_interest" not in df.columns:
        df["open_interest"] = float("nan")
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = df[col].astype(float)
    df["volume"] = df["volume"].fillna(0.0)
    df = df.dropna(subset=["timestamp", "open", "high", "low", "close"])
    df = df.drop_duplicates(subset=["timestamp", "contract"], keep="last")
    return df.reset_index(drop=True)
