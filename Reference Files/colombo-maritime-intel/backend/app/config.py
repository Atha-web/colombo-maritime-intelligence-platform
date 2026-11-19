from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+psycopg://maritime:maritime@db:5432/maritime"
    cors_origins: str = "http://localhost:3000"
    app_env: str = "development"
    demo_mode: bool = True

    aisstream_api_key: str = ""
    aisstream_bbox_json: str = '[[[4.5, 77.0], [9.5, 84.5]]]'

    marinetraffic_api_key: str = ""
    vesselfinder_api_key: str = ""
    vesselfinder_port_locode: str = "LKCMB"

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def aisstream_bounding_boxes(self) -> list:
        import json
        return json.loads(self.aisstream_bbox_json)


@lru_cache

def get_settings() -> Settings:
    return Settings()


settings = get_settings()
