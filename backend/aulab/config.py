"""Application configuration loaded from environment variables or .env."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for AuLab API, market PG reader, and state persistence."""

    model_config = SettingsConfigDict(env_prefix="AULAB_", env_file=".env", extra="ignore")

    market_pg_dsn: str = "postgresql://market_data:cloud123@test:5432/market_data"
    state_db_dsn: str | None = None
    state_schema: str = "aulab"
    use_sqlite_state: bool = False
    sqlite_path: str = "./aulab_state.db"
    backtest_timeout_sec: int = 120
    decision_enabled: bool = True
    decision_api_url: str = "http://10.10.10.254:8092/v1/systemone"
    decision_timeout_sec: float = 90.0
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]

    @property
    def effective_state_dsn(self) -> str:
        if self.use_sqlite_state:
            return f"sqlite:///{self.sqlite_path}"
        return self.state_db_dsn or self.market_pg_dsn


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
