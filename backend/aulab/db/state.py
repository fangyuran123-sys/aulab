"""AuLab platform state persistence (isolated `aulab` PG schema with SQLite fallback)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Text,
    cast,
    create_engine,
    event,
    func,
    inspect,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from aulab.config import Settings
from aulab.db.market_pg import _quote_ident

logger = logging.getLogger(__name__)
BAR_CHUNK_SIZE = 1000
RUN_LEASE_DURATION = timedelta(seconds=30)


class Base(DeclarativeBase):
    metadata = MetaData(schema="aulab")


class DataSourceConfigRow(Base):
    __tablename__ = "datasources"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: uuid4().hex)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    instrument: Mapped[str] = mapped_column(String(16), nullable=False)
    dsn: Mapped[str | None] = mapped_column(Text, nullable=True)
    schema_name: Mapped[str] = mapped_column(String(64), nullable=False, default="public")
    table_name: Mapped[str] = mapped_column(String(128), nullable=False)
    symbol_pattern: Mapped[str] = mapped_column(String(128), nullable=False, default="%")
    source_timeframe: Mapped[str] = mapped_column(String(16), nullable=False, default="1m")
    source_timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Asia/Shanghai")
    ts_col: Mapped[str] = mapped_column(String(64), nullable=False, default="data_timestamp")
    symbol_col: Mapped[str] = mapped_column(String(64), nullable=False, default="vt_symbol")
    open_col: Mapped[str] = mapped_column(String(64), nullable=False, default="open_price")
    high_col: Mapped[str] = mapped_column(String(64), nullable=False, default="high_price")
    low_col: Mapped[str] = mapped_column(String(64), nullable=False, default="low_price")
    close_col: Mapped[str] = mapped_column(String(64), nullable=False, default="close_price")
    volume_col: Mapped[str] = mapped_column(String(64), nullable=False, default="volume")
    oi_col: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC)
    )


class StrategyDraftRow(Base):
    __tablename__ = "strategies"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: uuid4().hex)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    supported_instruments_json: Mapped[str] = mapped_column(Text, nullable=False, default='["AU","GC","XAU"]')
    default_timeframe: Mapped[str] = mapped_column(String(16), nullable=False, default="15m")
    code: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC)
    )


class BacktestRunRow(Base):
    __tablename__ = "backtest_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: uuid4().hex)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    strategy_id: Mapped[str] = mapped_column(String(128), nullable=False)
    strategy_name: Mapped[str] = mapped_column(String(128), nullable=False)
    strategy_source: Mapped[str] = mapped_column(String(16), nullable=False)
    strategy_code_snapshot: Mapped[str] = mapped_column(Text, nullable=False)
    snapshot_metadata_json: Mapped[str | None] = mapped_column(Text)
    params_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    instrument: Mapped[str] = mapped_column(String(16), nullable=False)
    datasource_id: Mapped[str] = mapped_column(String(64), nullable=False)
    contract_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="continuous")
    contract: Mapped[str | None] = mapped_column(String(64), nullable=True)
    roll_adjust: Mapped[str] = mapped_column(String(32), nullable=False, default="backward_additive")
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cost_json: Mapped[str] = mapped_column(Text, nullable=False)
    logs: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    summary_json: Mapped[str | None] = mapped_column(Text)
    multi_start_json: Mapped[str | None] = mapped_column(Text)
    bars_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    bars_count: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BacktestBarChunkRow(Base):
    __tablename__ = "backtest_bar_chunks"

    run_id: Mapped[str] = mapped_column(ForeignKey("aulab.backtest_runs.id", ondelete="CASCADE"), primary_key=True)
    chunk_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    bars_json: Mapped[str] = mapped_column(Text, nullable=False)


class SweepRunRow(Base):
    __tablename__ = "sweep_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: uuid4().hex)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    strategy_id: Mapped[str] = mapped_column(String(128), nullable=False)
    strategy_name: Mapped[str] = mapped_column(String(128), nullable=False)
    strategy_code_snapshot: Mapped[str] = mapped_column(Text, nullable=False)
    instrument: Mapped[str] = mapped_column(String(16), nullable=False)
    datasource_id: Mapped[str] = mapped_column(String(64), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False)
    config_json: Mapped[str] = mapped_column(Text, nullable=False)
    progress_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    progress_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    results_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TelegramAlertConfigRow(Base):
    __tablename__ = "telegram_alert_config"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default="default")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    bot_token: Mapped[str] = mapped_column(Text, nullable=False, default="")
    chat_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    datasource_id: Mapped[str] = mapped_column(String(64), nullable=False, default="xau-market-1m")
    contract: Mapped[str] = mapped_column(String(64), nullable=False, default="XAUUSD.OTC")
    manual_lots: Mapped[float] = mapped_column(Float, nullable=False, default=0.04)
    lot_oz: Mapped[float] = mapped_column(Float, nullable=False, default=100.0)
    poll_interval_sec: Mapped[int] = mapped_column(Integer, nullable=False, default=20)
    watches_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    sent_signal_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    macro_config_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), onupdate=lambda: datetime.now(UTC)
    )


class TelegramDeliveryRow(Base):
    __tablename__ = "telegram_deliveries"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    bot_key: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ArenaRunRow(Base):
    __tablename__ = "arena_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: uuid4().hex)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    instrument: Mapped[str] = mapped_column(String(16), nullable=False)
    datasource_id: Mapped[str] = mapped_column(String(64), nullable=False)
    config_json: Mapped[str] = mapped_column(Text, nullable=False)
    progress_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    progress_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    results_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StateStore:
    """Thin wrapper managing the state SQLAlchemy engine and session factory."""

    def __init__(self, engine: Engine, is_sqlite: bool) -> None:
        self.engine = engine
        self.is_sqlite = is_sqlite
        self._session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    def session(self) -> Session:
        return self._session_factory()

    @contextmanager
    def edit_telegram_config(self) -> Iterator[tuple[Session, TelegramAlertConfigRow | None]]:
        with self.session() as db:
            if self.is_sqlite:
                db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            row = db.get(TelegramAlertConfigRow, "default", with_for_update=True)
            yield db, row


def recover_interrupted_runs(store: StateStore) -> None:
    """Fail interrupted jobs whose owner no longer renews their lease."""
    now = datetime.now(UTC)
    with store.session() as db:
        for model in (BacktestRunRow, SweepRunRow, ArenaRunRow):
            db.execute(update(model).where(
                model.status.in_(("pending", "running")),
                model.lease_expires_at.is_(None) | (model.lease_expires_at <= now),
            ).values(
                status="failed",
                error_message=func.coalesce(model.error_message, "Interrupted by server restart"),
                finished_at=now,
                lease_expires_at=None,
            ))
        db.commit()


def _ensure_additive_columns(conn: Connection, schema: str | None) -> None:
    """Idempotently add newly introduced nullable/defaulted columns on existing DB tables."""
    timestamp_type = "TIMESTAMP WITH TIME ZONE" if schema else "DATETIME"
    columns = {
        "telegram_alert_config": {"macro_config_json": "TEXT NOT NULL DEFAULT '{}'"},
        "backtest_runs": {
            "snapshot_metadata_json": "TEXT",
            "summary_json": "TEXT",
            "multi_start_json": "TEXT",
            "bars_count": "INTEGER",
            "lease_expires_at": timestamp_type,
        },
        "sweep_runs": {"lease_expires_at": timestamp_type},
        "arena_runs": {"lease_expires_at": timestamp_type},
    }
    inspector = inspect(conn)
    for table, additions in columns.items():
        existing = {c["name"] for c in inspector.get_columns(table, schema=schema)}
        qualified = f"{_quote_ident(schema)}.{table}" if schema else table
        clause = "IF NOT EXISTS " if schema else ""
        for name, sql_type in additions.items():
            if name not in existing:
                conn.exec_driver_sql(f"ALTER TABLE {qualified} ADD COLUMN {clause}{name} {sql_type}")


def _backfill_backtest_summaries(store: StateStore) -> None:
    row = BacktestRunRow
    if store.is_sqlite:
        metrics = func.json_extract(row.result_json, "$.metrics")
        multi_start = func.json_extract(row.result_json, "$.multi_start")
    else:
        metrics = cast(func.json_extract_path(cast(row.result_json, JSON), "metrics"), Text)
        multi_start = cast(func.json_extract_path(cast(row.result_json, JSON), "multi_start"), Text)
    try:
        with store.engine.begin() as conn:
            conn.execute(update(row).where(
                row.summary_json.is_(None), row.result_json.is_not(None),
            ).values(summary_json=func.coalesce(metrics, "null"), multi_start_json=multi_start))
    except Exception as exc:
        # Legacy nonstandard JSON remains readable through the compatibility path.
        logger.warning("Backtest summary backfill skipped: %s", type(exc).__name__)


def init_state_store(settings: Settings) -> StateStore:
    """Initialize state tables in PG `aulab` schema, falling back to SQLite if PG write is unavailable."""
    dsn = settings.effective_state_dsn
    if not dsn.startswith("sqlite"):
        if settings.state_schema.lower() == "public":
            raise ValueError("PostgreSQL state_schema cannot be public")
        pg_engine: Engine | None = None
        try:
            pg_engine = create_engine(dsn, pool_pre_ping=True, hide_parameters=True, future=True)
            if settings.state_schema != "aulab":
                pg_engine = pg_engine.execution_options(
                    schema_translate_map={"aulab": settings.state_schema}
                )
            schema_q = _quote_ident(settings.state_schema)
            with pg_engine.begin() as conn:
                conn.execute(
                    select(func.pg_advisory_xact_lock(func.hashtext(f"aulab-state:{settings.state_schema}")))
                )
                conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema_q}"))
                Base.metadata.create_all(conn)
                _ensure_additive_columns(conn, settings.state_schema)
            store = StateStore(pg_engine, is_sqlite=False)
            _seed_default_datasources(store)
            recover_interrupted_runs(store)
            _backfill_backtest_summaries(store)
            return store
        except Exception as exc:  # pragma: no cover - fallback path exercised when PG unavailable
            if pg_engine is not None:
                pg_engine.dispose()
            logger.warning(
                "PG state init failed (%s), falling back to SQLite %s",
                type(exc).__name__, settings.sqlite_path,
            )

    sqlite_dsn = dsn if dsn.startswith("sqlite") else f"sqlite:///{settings.sqlite_path}"
    sqlite_engine = create_engine(
        sqlite_dsn,
        connect_args={"check_same_thread": False, "timeout": 15.0},
        execution_options={"schema_translate_map": {"aulab": None}},
        hide_parameters=True,
        future=True,
    )

    @event.listens_for(sqlite_engine, "connect")
    def _configure_sqlite_pragmas(dbapi_conn: object, _conn_record: object) -> None:
        cursor = dbapi_conn.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

    with sqlite_engine.begin() as conn:
        # SQLite has no ADD COLUMN IF NOT EXISTS. Lock before inspecting the schema.
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        Base.metadata.create_all(conn)
        _ensure_additive_columns(conn, None)
    store = StateStore(sqlite_engine, is_sqlite=True)
    _seed_default_datasources(store)
    recover_interrupted_runs(store)
    _backfill_backtest_summaries(store)
    return store


def _seed_default_datasources(store: StateStore) -> None:
    defaults = [
        dict(
            id="au-market-1m",
            name="沪金 AU 1m (market_bars_1m)",
            instrument="AU",
            schema_name="public",
            table_name="market_bars_1m",
            symbol_pattern="au%.SHFE",
            source_timeframe="1m",
            source_timezone="Asia/Shanghai",
        ),
        dict(
            id="au-market-1h",
            name="沪金 AU 1h (market_bars_1h)",
            instrument="AU",
            schema_name="public",
            table_name="market_bars_1h",
            symbol_pattern="au%.SHFE",
            source_timeframe="1h",
            source_timezone="Asia/Shanghai",
        ),
        dict(
            id="au-market-1d",
            name="沪金 AU 日线 (market_bars_1d)",
            instrument="AU",
            schema_name="public",
            table_name="market_bars_1d",
            symbol_pattern="au%.SHFE",
            source_timeframe="1d",
            source_timezone="Asia/Shanghai",
        ),
        dict(
            id="gc-market-1h",
            name="COMEX GC 1h (market_bars_1h)",
            instrument="GC",
            schema_name="public",
            table_name="market_bars_1h",
            symbol_pattern="GC%.COMEX",
            source_timeframe="1h",
            source_timezone="Asia/Shanghai",
        ),
        dict(
            id="gc-market-1d",
            name="COMEX GC 日线 (market_bars_1d)",
            instrument="GC",
            schema_name="public",
            table_name="market_bars_1d",
            symbol_pattern="GC%.COMEX",
            source_timeframe="1d",
            source_timezone="Asia/Shanghai",
        ),
        dict(
            id="gc-market-1m",
            name="COMEX GC 1m (market_bars_1m)",
            instrument="GC",
            schema_name="public",
            table_name="market_bars_1m",
            symbol_pattern="GC%.COMEX",
            source_timeframe="1m",
            source_timezone="Asia/Shanghai",
        ),
        dict(
            id="xau-market-1h",
            name="现货 XAUUSD 1h (market_bars_1h)",
            instrument="XAU",
            schema_name="public",
            table_name="market_bars_1h",
            symbol_pattern="XAUUSD%",
            source_timeframe="1h",
            source_timezone="Asia/Shanghai",
        ),
        dict(
            id="xau-market-1d",
            name="现货 XAUUSD 日线 (market_bars_1d)",
            instrument="XAU",
            schema_name="public",
            table_name="market_bars_1d",
            symbol_pattern="XAUUSD%",
            source_timeframe="1d",
            source_timezone="Asia/Shanghai",
        ),
        dict(
            id="xau-market-1m",
            name="现货 XAUUSD 1m (market_bars_1m)",
            instrument="XAU",
            schema_name="public",
            table_name="market_bars_1m",
            symbol_pattern="XAUUSD%",
            source_timeframe="1m",
            source_timezone="Asia/Shanghai",
        ),
    ]
    with store.session() as db:
        insert = sqlite_insert if store.is_sqlite else pg_insert
        db.execute(insert(DataSourceConfigRow).values(defaults).on_conflict_do_nothing())
        db.commit()
