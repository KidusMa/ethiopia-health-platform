"""Shared, lazily loaded resources for Silver transforms."""

from __future__ import annotations

import json
from functools import cached_property
from typing import Any

from ethhealth.common.facility_registry import FacilityRegistry
from ethhealth.config import Settings, SourceRegistry
from ethhealth.silver.engine import SilverEngine
from ethhealth.silver.pii import Pseudonymizer
from ethhealth.silver.terminology import Terminology


class SilverContext:
    def __init__(self, settings: Settings, sources: SourceRegistry, engine: SilverEngine) -> None:
        self.settings = settings
        self.sources = sources
        self.engine = engine
        # DHIS2 org unit names/levels seen so far, for resolving region/zone/woreda from paths.
        self.dhis2_org_units: dict[str, tuple[str, int]] = {}
        self._dhis2_org_units_loaded = False

    @cached_property
    def pii(self) -> Pseudonymizer:
        key = self.settings.pii_hmac_key
        return Pseudonymizer(key.get_secret_value() if key else None)

    @cached_property
    def registry(self) -> FacilityRegistry:
        ref = self.settings.reference_dir
        return FacilityRegistry.from_csv(
            ref / self.settings.facility_registry_file, ref / self.settings.facility_crosswalk_file
        )

    @cached_property
    def terminology(self) -> Terminology:
        return Terminology.from_dir(self.settings.reference_dir)

    def load_dhis2_org_units(self) -> None:
        """Load every known org unit's name and level once, so any batch can resolve its
        ancestors (region/zone/woreda) even when parents arrive in a different batch."""
        if self._dhis2_org_units_loaded or self.sources.dhis2 is None:
            return
        self._dhis2_org_units_loaded = True
        system = self.sources.dhis2.system_id
        table = self.engine.read_output("silver", system, "org_units")
        if table is not None:
            for r in table.select(["org_unit_id", "name", "level"]).to_pylist():
                self.dhis2_org_units[r["org_unit_id"]] = (r["name"], r["level"])
        bronze = self.engine.read(
            self.engine.bronze_uri(system, "organisationUnits"),
            columns=["_payload", "_ingested_at"],
        )
        if bronze is not None:
            rows = sorted(bronze.to_pylist(), key=lambda r: r["_ingested_at"])  # newest wins
            for r in rows:
                p = json.loads(r["_payload"])
                if p.get("id"):
                    self.dhis2_org_units[p["id"]] = (p.get("name"), int(p.get("level") or 0))

    @cached_property
    def dhis2_org_unit_index(self) -> dict[str, dict[str, Any]]:
        """org_unit_id -> {mfr_id, region} from Silver org units (used by data values)."""
        if self.sources.dhis2 is None:
            return {}
        table = self.engine.read_output("silver", self.sources.dhis2.system_id, "org_units")
        if table is None:
            return {}
        return {
            r["org_unit_id"]: {"mfr_id": r["mfr_id"], "region": r["region"]}
            for r in table.select(["org_unit_id", "mfr_id", "region"]).to_pylist()
        }
