"""Central configuration for the Open-Meteo historical weather provider."""
from __future__ import annotations

from dataclasses import dataclass
import os


@dataclass(frozen=True)
class OpenMeteoConfig:
    api_base_url: str = "https://archive-api.open-meteo.com/v1/archive"
    timezone: str = "Asia/Kolkata"
    precipitation_model: str = "era5"
    temperature_model: str = "era5_land"
    precipitation_grid_spacing_degrees: float = 0.25
    temperature_grid_spacing_degrees: float = 0.1
    timeout_seconds: int = 60
    max_locations_per_request: int = 20
    api_key: str | None = None
    daily_retention_months: int = 0   # 0 keeps every daily row; N keeps the latest N months (monthly summaries stay)

    @classmethod
    def from_settings(cls, settings: dict) -> "OpenMeteoConfig":
        return cls(
            api_base_url=os.getenv("OPEN_METEO_API_BASE_URL", settings.get(
                "api_base_url", "https://archive-api.open-meteo.com/v1/archive")),
            timezone=settings.get("timezone", "Asia/Kolkata"),
            precipitation_model=settings.get("precipitation_model", "era5"),
            temperature_model=settings.get("temperature_model", "era5_land"),
            precipitation_grid_spacing_degrees=max(0.05, min(1.0, float(settings.get("precipitation_grid_spacing_degrees", 0.25)))),
            temperature_grid_spacing_degrees=max(0.05, min(1.0, float(settings.get("temperature_grid_spacing_degrees", 0.1)))),
            timeout_seconds=int(settings.get("request_timeout_seconds", 60)),
            max_locations_per_request=max(1, min(50, int(settings.get("max_locations_per_request", 20)))),
            api_key=os.getenv("OPEN_METEO_API_KEY") or None,
            daily_retention_months=max(0, int(settings.get("daily_retention_months", 0))),
        )
