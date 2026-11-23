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
    #   aisstream - live AIS from aisstream.io (needs a free AISSTREAM_API_KEY) (default)
    #   none      - serve stored data only; run ingestion elsewhere
    feed_mode: Literal["aisstream", "none"] = "aisstream"
    # Run the feed + lifecycle engine inside the API process (single-process deployments).
    embedded_worker: bool = True

    aisstream_api_key: str = ""
    # [[ [lat1, lon1], [lat2, lon2] ]] boxes (latitude first).
    # Default: the whole world ([lat, lon] corners). The free feed is light (about 15 messages/s worldwide).
    aisstream_bbox_json: str = "[[[-90.0, -180.0], [90.0, 180.0]]]"
    # Position *history* (trails, ETA training) is stored only for Colombo-bound ships and ships inside this area:
    # "lat_min,lon_min,lat_max,lon_max". Latest positions are kept for every ship, so the map stays global.
    history_bbox: str = "0,68,16,92"

    # Ingestion tuning
    position_min_interval_s: int = Field(60, ge=1, description="Persist at most one history point per vessel per N seconds")
    position_retention_days: int = Field(30, ge=1)
    stale_after_minutes: int = Field(60, ge=1, description="Positions older than this are labelled stale")
    lifecycle_interval_s: int = Field(30, ge=5)
    stationary_dwell_minutes: int = Field(10, ge=0, description="Stationary time before anchorage/berth is inferred")

    # Learned ETA model (app/ml). Retrains from completed Colombo calls; 0 disables scheduled retraining.
    model_dir: str = "./data/models"
    ml_min_calls: int = Field(30, ge=5)
    ml_retrain_hours: int = Field(24, ge=0)

    # VesselAPI (https://vesselapi.com): optional regional AIS poller (terrestrial). Off by default: it covers only a small box. The free plan allows 150 calls a month,
    # so polling is budgeted (see app/providers/vesselapi.py). Showing its data publicly needs VesselAPI's consent.
    vesselapi_key: str = ""
    vesselapi_poll_enabled: bool = False  # set true to poll vesselapi_bbox with the key above
    vesselapi_bbox: str = ""  # lonLeft,latBottom,lonRight,latTop (span limit 4 degrees). Empty = no area is polled; there is no default box
    vesselapi_poll_minutes: int = Field(310, ge=15)
    vesselapi_monthly_budget: int = Field(140, ge=1, description="Max API calls per calendar month (free plan = 150)")
    # MarineTraffic (PAID, credit-based): returns the ships in your MarineTraffic fleet. Off by default; polling is budgeted.
    # Kpler container logistics (PAID annual subscription): upcoming vessel calls at Colombo. Off by default; budgeted.
    kpler_api_key: str = ""
    kpler_poll_enabled: bool = False
    kpler_port_unlocode: str = "LKCMB"
    kpler_poll_minutes: int = Field(360, ge=30)
    kpler_monthly_budget: int = Field(300, ge=1, description="Max API calls per calendar month (pages count)")
    kpler_max_pages: int = Field(5, ge=1, le=20, description="Pages of 50 calls per poll")
    # VesselFinder Vessels API (PAID, credits): fills the mid-ocean gap for Colombo-bound ships the free feed has not heard. Off by default.
    vesselfinder_key: str = ""
    vesselfinder_poll_enabled: bool = False
    vesselfinder_poll_minutes: int = Field(1440, ge=60)
    vesselfinder_stale_minutes: int = Field(180, ge=10, description="Only ask for ships whose last position is older than this")
    vesselfinder_max_ships: int = Field(8, ge=1, le=100, description="Ships per poll; 8 daily satellite lookups use the default monthly budget")
    vesselfinder_sat_credits: int = Field(10, ge=1, description="Credits per satellite record (terrestrial records cost 1)")
    vesselfinder_monthly_budget: int = Field(2400, ge=1, description="Max credits per calendar month")
    marinetraffic_key: str = ""
    marinetraffic_poll_enabled: bool = False
    marinetraffic_endpoint: Literal["custom-area", "fleet", "vessel"] = "custom-area"
    marinetraffic_vessels: str = ""  # comma-separated IMO (7 digits) or MMSI (9 digits); used by endpoint "vessel"
    marinetraffic_poll_minutes: int = Field(1440, ge=15, le=1440)  # also the look-back window, max 24 h
    marinetraffic_monthly_budget: int = Field(30, ge=1, description="Max API calls per calendar month (pages count)")
    marinetraffic_max_pages: int = Field(1, ge=1, le=10, description="Pages of 1000 positions per poll (area/fleet)")
    vesselapi_max_pages: int = Field(1, ge=1, le=10, description="Pages of up to 50 vessels fetched per poll")

    # SLPA Berthing Programme (scheduled berth times). Either drop the exported CSV into slpa_watch_dir, or set
    # slpa_programme_url + slpa_user_agent to fetch it (robots.txt is always honoured; polling is >= 30 min).
    slpa_watch_dir: str = "./data/slpa"
    slpa_programme_url: str = ""
    slpa_user_agent: str = ""
    slpa_poll_minutes: int = Field(30, ge=30)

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
    def history_box(self) -> tuple[float, float, float, float]:
        lat0, lon0, lat1, lon1 = (float(x) for x in self.history_bbox.split(","))
        return lat0, lon0, lat1, lon1

    @property
    def aisstream_boxes(self) -> list:
        return json.loads(self.aisstream_bbox_json)


@lru_cache
def get_settings() -> Settings:
    return Settings()
