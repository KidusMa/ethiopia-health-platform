"""Which Silver models exist, built from ``conf/sources.yaml``, and how to run them."""

from __future__ import annotations

from typing import Any

from ethhealth.config import Settings, SourceRegistry
from ethhealth.silver.context import SilverContext
from ethhealth.silver.engine import SilverEngine, SilverModel, SilverRun
from ethhealth.silver.models import dhis2, emr, weather


def silver_models(sources: SourceRegistry) -> list[SilverModel]:
    """All models, in dependency order (org units before data values)."""
    models: list[SilverModel] = []
    if sources.dhis2:
        models += dhis2.models(sources.dhis2)
    if sources.emr:
        models += emr.models(sources.emr)
    if sources.weather:
        models += weather.models(sources.weather)
    return models


class Silver:
    def __init__(self, settings: Settings, sources: SourceRegistry) -> None:
        self.engine = SilverEngine(settings)
        self.sources = sources
        self.models = {m.name: m for m in silver_models(sources)}

    def context(self) -> SilverContext:
        return SilverContext(self.engine.settings, self.sources, self.engine)

    def run(self, name: str, *, full_refresh: bool = False) -> SilverRun:
        if name not in self.models:
            raise KeyError(f"unknown Silver model {name!r}; known: {sorted(self.models)}")
        return self.engine.run(self.models[name], self.context(), full_refresh=full_refresh)

    def run_mpi(self) -> dict[str, Any]:
        from ethhealth.silver.mpi import run_mpi

        systems = [self.sources.emr.system_id] if self.sources.emr else []
        r = run_mpi(self.engine, systems)
        return {
            "records": r.records,
            "pairs_scored": r.pairs_scored,
            "links": r.links,
            "reviews": r.reviews,
            "persons": r.persons,
        }
