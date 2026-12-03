"""Runtime settings (environment variables, prefixed ETHHEALTH_) and the source registry."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
CalendarKind = Literal["ethiopian", "gregorian", "mixed"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ETHHEALTH_", env_file=".env", extra="ignore")

    lake_root: str = "./data/lake"
    s3_endpoint: str | None = None
    s3_access_key: SecretStr | None = None
    s3_secret_key: SecretStr | None = None
    s3_region: str = "us-east-1"
    s3_allow_http: bool = False

    sources_file: Path = REPO_ROOT / "conf" / "sources.yaml"
    reference_dir: Path = REPO_ROOT / "conf" / "reference"
    indicators_file: Path | None = None  # default: indicators.yaml next to sources.yaml
    ml_file: Path | None = None  # default: ml.yaml next to sources.yaml

    dhis2_base_url: str = "https://play.dhis2.org/demo"
    dhis2_pat: SecretStr | None = None
    dhis2_username: str | None = None
    dhis2_password: SecretStr | None = None

    emr_dsn: SecretStr | None = None

    # Silver
    pii_hmac_key: SecretStr | None = None
    facility_registry_file: str = "facility_registry_sample.csv"
    facility_crosswalk_file: str = "facility_crosswalk_sample.csv"

    # Gold serving database (Postgres) for dashboards
    serving_dsn: SecretStr | None = None  # gold_writer connection to the analytics DB
    serving_admin_dsn: SecretStr | None = None  # admin connection, used by init-serving only
    serving_database: str = "analytics"
    serving_writer_role: str = "gold_writer"
    serving_analyst_role: str = "analyst"
    serving_writer_password: SecretStr | None = None
    serving_analyst_password: SecretStr | None = None
    serving_api_role: str = "api_service"
    serving_api_password: SecretStr | None = None  # set to enable the partner API role

    # Partner data API
    serving_api_dsn: SecretStr | None = None  # api_service connection to the analytics DB
    api_suppression_threshold: int = 5  # person counts 1..threshold-1 are hidden
    api_rate_limit_per_minute: int = 120
    api_max_rows: int = 10_000

    @property
    def is_object_store(self) -> bool:
        return self.lake_root.startswith(("s3://", "s3a://"))

    def storage_options(self) -> dict[str, str] | None:
        """Options passed to delta-rs when the lake lives on S3-compatible storage."""
        if not self.is_object_store:
            return None
        opts: dict[str, str] = {
            "AWS_REGION": self.s3_region,
            # No DynamoDB lock on self-hosted S3; one writer per table is enforced by orchestration.
            "AWS_S3_ALLOW_UNSAFE_RENAME": "true",
        }
        if self.s3_endpoint:
            opts["AWS_ENDPOINT_URL"] = self.s3_endpoint
        if self.s3_access_key:
            opts["AWS_ACCESS_KEY_ID"] = self.s3_access_key.get_secret_value()
        if self.s3_secret_key:
            opts["AWS_SECRET_ACCESS_KEY"] = self.s3_secret_key.get_secret_value()
        if self.s3_allow_http:
            opts["AWS_ALLOW_HTTP"] = "true"
        return opts


class DataSetSpec(BaseModel):
    uid: str
    name: str


class Dhis2SourceSpec(BaseModel):
    system_id: str
    calendar: CalendarKind = "ethiopian"
    page_size: int = 500
    lookback_hours: int = 48
    initial_load_from: str = "2019-01-01"
    partition_level: int | None = 2
    facility_level: int = 5  # national 1 > region 2 > zone 3 > woreda 4 > facility 5
    root_org_unit: str
    data_sets: list[DataSetSpec] = Field(default_factory=list)
    metadata: list[str] = Field(default_factory=list)


class EmrTableSpec(BaseModel):
    name: str
    primary_key: str
    watermark_column: str


class DateFieldSpec(BaseModel):
    calendar: CalendarKind
    prefer: Literal["ethiopian", "gregorian"] | None = None  # for values valid in both


class EmrSourceSpec(BaseModel):
    system_id: str
    calendar: CalendarKind = "mixed"
    chunk_size: int = 5000
    # Dates before go-live can't be encounter dates: lets Silver tell EC from GC readings.
    go_live_date: str | None = None
    default_region: str | None = None  # region of the EMR's facilities, narrows matching
    date_fields: dict[str, DateFieldSpec] = Field(default_factory=dict)  # per-field override

    def date_field(self, name: str) -> DateFieldSpec:
        return self.date_fields.get(name) or DateFieldSpec(calendar=self.calendar)

    tables: list[EmrTableSpec]


class WeatherSourceSpec(BaseModel):
    """Daily rainfall and temperature per woreda (NASA POWER, no account needed)."""

    system_id: str = "nasa_power"
    base_url: str = "https://power.larc.nasa.gov"
    parameters: list[str] = Field(default_factory=lambda: ["PRECTOTCORR", "T2M"])
    start: str = "2015-01-01"  # first load
    lookback_days: int = 21  # re-read recent days: POWER fills them in with a short delay
    centroids_file: str = "woreda_centroids_sample.csv"  # in reference_dir
    grid_degrees: float = 0.5  # POWER's native grid: one request per cell, not per woreda


class SourceRegistry(BaseModel):
    dhis2: Dhis2SourceSpec | None = None
    emr: EmrSourceSpec | None = None
    weather: WeatherSourceSpec | None = None

    @classmethod
    def load(cls, path: Path) -> SourceRegistry:
        raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls.model_validate(raw)


@lru_cache
def get_settings() -> Settings:
    return Settings()


@lru_cache
def get_sources() -> SourceRegistry:
    return SourceRegistry.load(get_settings().sources_file)
