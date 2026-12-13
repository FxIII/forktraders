"""Application settings (infrastructure, protocol, and simulation provider selectors)."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class AppSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ST_", env_file=".env", extra="ignore")

    # SurrealDB
    surreal_url: str = "ws://localhost:8000/rpc"
    surreal_user: str = "root"
    surreal_pass: str = "root"
    surreal_ns: str = "forktraders"
    surreal_db: str = "main"

    # Auth & Security
    jwt_secret: str = "dev-jwt-secret-change-in-prod-0123456789"
    survey_hmac_secret: str = "dev-survey-hmac-secret-change-in-prod-0123456789"

    # Rate Limiting
    rate_limit_burst: int = 30
    rate_limit_per_second: float = 10.0

    # Optional background market/shipyard evolution worker
    market_worker_enabled: bool = False
    market_worker_interval_seconds: float = 60.0

    # Simulation provider selection (profile + optional per-subsystem overrides)
    sim_profile: str = "default"
    sim_universe: str | None = None
    sim_onboarding: str | None = None
    sim_navigation: str | None = None
    sim_exploration: str | None = None
    sim_extraction: str | None = None
    sim_market: str | None = None
    sim_shipyard: str | None = None
    sim_contracts: str | None = None
