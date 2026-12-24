"""All settings come from the environment (or a local .env file)."""
import secrets
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", str_strip_whitespace=True)

    database_url: str = "sqlite:///twiggy.db"
    jwt_secret: str = ""
    token_days: int = 30
    public_url: str = ""
    render_external_url: str = ""  # Render sets this one by itself
    eval_tokens_enabled: bool = True

    # Money and consent rules
    confirmation_ttl_seconds: int = 600
    high_value_limit: int = 2000

    # Delivery model: ETA = prep time + travel time
    max_delivery_km: float = 25
    travel_kmph: float = 25
    road_factor: float = 1.3  # roads are longer than the straight line

    # Order simulator: seconds after placing at which each status starts
    sim_accepted_s: int = 10
    sim_preparing_s: int = 60
    sim_out_for_delivery_s: int = 110
    sim_delivered_s: int = 170

    # Genie
    openai_api_key: str = ""
    openai_base_url: str = ""
    openai_model: str = "gpt-6-luna"
    openai_reasoning_effort: str = "low"
    price_input: float = 0.10  # US dollars per million tokens, for the eval report
    price_cached: float = 0.01
    price_output: float = 0.50
    mcp_url: str = ""  # empty = call our own /mcp in-process

    @property
    def base_url(self) -> str:
        return (self.public_url or self.render_external_url or "http://127.0.0.1:8000").rstrip("/")

    @property
    def sqlalchemy_url(self) -> str:
        """Hosted Postgres gives postgres:// or postgresql://; SQLAlchemy needs the driver name."""
        for prefix in ("postgres://", "postgresql://"):
            if self.database_url.startswith(prefix):
                return "postgresql+psycopg://" + self.database_url[len(prefix):]
        return self.database_url


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    if not settings.jwt_secret:
        # Safe default: tokens stop working on restart, instead of being signed with a known key.
        settings.jwt_secret = secrets.token_hex(32)
    return settings
