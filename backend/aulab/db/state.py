"""AuLab platform state persistence (isolated `aulab` PG schema with SQLite fallback)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    Integer,
    MetaData,
    String,
    Text,
    create_engine,
    event,
    text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from aulab.config import Settings
from aulab.db.market_pg import _quote_ident

logger = logging.getLogger(__name__)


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
    bars_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(UTC))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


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


class StateStore:
    """Thin wrapper managing the state SQLAlchemy engine and session factory."""

    def __init__(self, engine: Engine, is_sqlite: bool) -> None:
        self.engine = engine
        self.is_sqlite = is_sqlite
        self._session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    def session(self) -> Session:
        return self._session_factory()


def _recover_interrupted_runs(store: StateStore) -> None:
    """Mark stale pending/running jobs from a previous server crash as failed on startup."""
    now = datetime.now(UTC)
    with store.session() as db:
        changed = False
        for model in (BacktestRunRow, SweepRunRow, ArenaRunRow):
            stale = db.query(model).filter(model.status.in_(("pending", "running"))).all()
            for row in stale:
                row.status = "failed"
                row.error_message = row.error_message or "Interrupted by server restart"
                row.finished_at = now
                changed = True
        if changed:
            db.commit()


def _ensure_additive_columns(engine: Engine, is_sqlite: bool, schema: str | None) -> None:
    """Idempotently add newly introduced nullable/defaulted columns on existing DB tables."""
    from sqlalchemy import inspect as sa_inspect

    try:
        insp = sa_inspect(engine)
        tbl_schema = None if is_sqlite else schema
        cols = {c["name"] for c in insp.get_columns("telegram_alert_config", schema=tbl_schema)}
        if "macro_config_json" not in cols:
            tbl = (
                "telegram_alert_config"
                if is_sqlite or not schema
                else f"{_quote_ident(schema)}.telegram_alert_config"
            )
            with engine.begin() as conn:
                conn.execute(
                    text(
                        f"ALTER TABLE {tbl} ADD COLUMN macro_config_json TEXT NOT NULL DEFAULT '{{}}'"
                    )
                )
    except Exception as exc:
        logger.warning("Additive schema check skipped: %s", exc)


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
                conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {schema_q}"))
            Base.metadata.create_all(pg_engine)
            _ensure_additive_columns(pg_engine, is_sqlite=False, schema=settings.state_schema)
            store = StateStore(pg_engine, is_sqlite=False)
            _seed_default_datasources(store)
            _recover_interrupted_runs(store)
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

    Base.metadata.create_all(sqlite_engine)
    _ensure_additive_columns(sqlite_engine, is_sqlite=True, schema=None)
    store = StateStore(sqlite_engine, is_sqlite=True)
    _seed_default_datasources(store)
    _recover_interrupted_runs(store)
    return store


def _seed_default_datasources(store: StateStore) -> None:
    defaults = [
        DataSourceConfigRow(
            id="au-market-1m",
            name="沪金 AU 1m (market_bars_1m)",
            instrument="AU",
            schema_name="public",
            table_name="market_bars_1m",
            symbol_pattern="au%.SHFE",
            source_timeframe="1m",
            source_timezone="Asia/Shanghai",
        ),
        DataSourceConfigRow(
            id="au-market-1h",
            name="沪金 AU 1h (market_bars_1h)",
            instrument="AU",
            schema_name="public",
            table_name="market_bars_1h",
            symbol_pattern="au%.SHFE",
            source_timeframe="1h",
            source_timezone="Asia/Shanghai",
        ),
        DataSourceConfigRow(
            id="au-market-1d",
            name="沪金 AU 日线 (market_bars_1d)",
            instrument="AU",
            schema_name="public",
            table_name="market_bars_1d",
            symbol_pattern="au%.SHFE",
            source_timeframe="1d",
            source_timezone="Asia/Shanghai",
        ),
        DataSourceConfigRow(
            id="gc-market-1h",
            name="COMEX GC 1h (market_bars_1h)",
            instrument="GC",
            schema_name="public",
            table_name="market_bars_1h",
            symbol_pattern="GC%.COMEX",
            source_timeframe="1h",
            source_timezone="Asia/Shanghai",
        ),
        DataSourceConfigRow(
            id="gc-market-1d",
            name="COMEX GC 日线 (market_bars_1d)",
            instrument="GC",
            schema_name="public",
            table_name="market_bars_1d",
            symbol_pattern="GC%.COMEX",
            source_timeframe="1d",
            source_timezone="Asia/Shanghai",
        ),
        DataSourceConfigRow(
            id="gc-market-1m",
            name="COMEX GC 1m (market_bars_1m)",
            instrument="GC",
            schema_name="public",
            table_name="market_bars_1m",
            symbol_pattern="GC%.COMEX",
            source_timeframe="1m",
            source_timezone="Asia/Shanghai",
        ),
        DataSourceConfigRow(
            id="xau-market-1h",
            name="现货 XAUUSD 1h (market_bars_1h)",
            instrument="XAU",
            schema_name="public",
            table_name="market_bars_1h",
            symbol_pattern="XAUUSD%",
            source_timeframe="1h",
            source_timezone="Asia/Shanghai",
        ),
        DataSourceConfigRow(
            id="xau-market-1d",
            name="现货 XAUUSD 日线 (market_bars_1d)",
            instrument="XAU",
            schema_name="public",
            table_name="market_bars_1d",
            symbol_pattern="XAUUSD%",
            source_timeframe="1d",
            source_timezone="Asia/Shanghai",
        ),
        DataSourceConfigRow(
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
        existing_ids = {row.id for row in db.query(DataSourceConfigRow.id).all()}
        missing = [item for item in defaults if item.id not in existing_ids]
        if missing:
            db.add_all(missing)
            db.commit()
