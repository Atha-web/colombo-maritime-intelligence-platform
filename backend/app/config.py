"""Application settings, read from environment variables (see .env.example)."""
from __future__ import annotations

import json
from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["development", "production", "test"] = "development"
    log_level: str = "INFO"

    # SQLite for local/dev; use a PostgreSQL URL (postgresql+psycopg://...) in production.
    database_url: str = "sqlite:///./data/maritime.db"
    cors_origins: str = "http://localhost:3000"

    # Where vessel data comes from:
    #   simulator - clearly-labelled synthetic traffic (default, needs no credentials)
    #   aisstream - live AIS from aisstream.io (needs AISSTREAM_API_KEY)
    #   none      - serve stored data only; run ingestion elsewhere
    feed_mode: Literal["simulator", "aisstream", "none"] = "simulator"
    # Run the feed + lifecycle engine inside the API process (single-process deployments).
    embedded_worker: bool = True

    aisstream_api_key: str = ""
    # [[ [lat1, lon1], [lat2, lon2] ]] boxes. Default: Arabian Sea / Bay of Bengal approaches to Colombo.
    aisstream_bbox_json: str = "[[[0.0, 68.0], [16.0, 92.0]]]"

    # Ingestion tuning
    position_min_interval_s: int = Field(60, ge=1, description="Persist at most one history point per vessel per N seconds")
    position_retention_days: int = Field(30, ge=1)
    stale_after_minutes: int = Field(60, ge=1, description="Positions older than this are labelled stale")
    lifecycle_interval_s: int = Field(30, ge=5)
    stationary_dwell_minutes: int = Field(10, ge=0, description="Stationary time before anchorage/berth is inferred")

    # Simulator tuning
    sim_vessel_count: int = Field(24, ge=1, le=200)
    sim_tick_s: int = Field(10, ge=1)
    sim_dwell_scale: float = Field(1.0, gt=0, description="Multiplier for simulated anchorage wait and berth stay")
    sim_seed: int | None = None

    # Public API protection (per client IP). Put a CDN/reverse-proxy limit in front for production.
    rate_limit_per_minute: int = Field(240, ge=1)
    search_rate_limit_per_minute: int = Field(40, ge=1)
    trust_proxy_headers: bool = False

    @field_validator("log_level")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.upper()

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def aisstream_boxes(self) -> list:
        return json.loads(self.aisstream_bbox_json)

    @property
    def show_simulated(self) -> bool:
        """Simulated records are only exposed when the simulator is the active feed."""
        return self.feed_mode == "simulator"


@lru_cache
def get_settings() -> Settings:
    return Settings()
