"""Gold models, in dependency order, built from the configured sources."""

from __future__ import annotations

from typing import Any

from ethhealth.advanced import detection
from ethhealth.config import Settings, SourceRegistry
from ethhealth.gold import dims
from ethhealth.gold.engine import GoldEngine, GoldModel, GoldRun, TableRef
from ethhealth.silver.mpi import XREF_SCHEMA


def gold_models(settings: Settings, sources: SourceRegistry) -> list[GoldModel]:
    ref = settings.reference_dir
    indicators_file = settings.indicators_file or settings.sources_file.parent / "indicators.yaml"
    emr = sources.emr.system_id if sources.emr else None
    dhis2 = sources.dhis2.system_id if sources.dhis2 else None

    def gold(name: str) -> TableRef:
        return TableRef(path=f"gold/{name}")

    models: list[GoldModel] = [
        GoldModel(
            name="dim_date",
            inputs={},
            build=lambda _: dims.build_dim_date(),
            description="Calendar 2010-2036: Gregorian, Ethiopian (EC), fiscal year, ISO week",
        ),
        GoldModel(
            name="dim_facility",
            inputs=(
                {"org_units": TableRef(path=f"silver/{dhis2}/org_units", optional=True)}
                if dhis2
                else {}
            ),
            build=lambda t: dims.build_dim_facility(
                ref / settings.facility_registry_file, t.get("org_units")
            ),
            description="MFR facilities with region and their DHIS2 org unit",
        ),
    ]

    if emr:
        emr_inputs = {
            "diagnosis": TableRef(path=f"silver/{emr}/diagnosis"),
            "encounter": TableRef(path=f"silver/{emr}/encounter"),
            "patient": TableRef(path=f"silver/{emr}/patient"),
            "person_xref": TableRef(
                path="silver/mpi/person_xref", optional=True, empty_schema=XREF_SCHEMA
            ),
            "dim_facility": gold("dim_facility"),
            "dim_date": gold("dim_date"),
        }
        models += [
            GoldModel(
                "fact_diagnosis",
                emr_inputs,
                sql="fact_diagnosis.sql",
                group="emr",
                description="Coded diagnoses with person, age band, facility and dates",
            ),
            GoldModel(
                "dim_person",
                {k: emr_inputs[k] for k in ("patient", "encounter", "person_xref")},
                sql="dim_person.sql",
                group="emr",
                description="One row per person (MPI): sex, birth year, activity",
            ),
            GoldModel(
                "idsr_weekly",
                {
                    "fact_diagnosis": gold("fact_diagnosis"),
                    "dim_date": gold("dim_date"),
                    "idsr_alert_rules": TableRef(
                        loader=lambda: dims.load_alert_rules(ref / "idsr_alert_rules.csv")
                    ),
                },
                sql="idsr_weekly.sql",
                group="emr",
                description="Weekly priority-disease cases per woreda with alert flags",
            ),
            GoldModel(
                "idsr_alerts",
                {"idsr_weekly": gold("idsr_weekly")},
                sql="idsr_alerts.sql",
                group="emr",
                description="Woreda-weeks over the alert threshold",
            ),
            GoldModel(
                "outbreak_signals",
                {"idsr_weekly": gold("idsr_weekly")},
                build=detection.build_outbreak_signals,
                group="advanced",
                description="EARS C1/C2/C3 and seasonal historical limits per series-week",
            ),
            GoldModel(
                "outbreak_watchlist",
                {"outbreak_signals": gold("outbreak_signals"), "idsr_weekly": gold("idsr_weekly")},
                sql="outbreak_watchlist.sql",
                group="advanced",
                description="Woreda-weeks flagged watch or alert, with the methods that fired",
            ),
        ]

    if dhis2:
        dv = {
            "data_values": TableRef(path=f"silver/{dhis2}/data_values"),
            "org_units": TableRef(path=f"silver/{dhis2}/org_units"),
        }
        models += [
            GoldModel(
                "hmis_values",
                dv,
                sql="hmis_values.sql",
                group="dhis2",
                description="Facility-level numeric HMIS values with geography",
            ),
            GoldModel(
                "hmis_region_monthly",
                {"hmis_values": gold("hmis_values")},
                sql="hmis_region_monthly.sql",
                group="dhis2",
                description="Monthly totals per region, data element and disaggregation",
            ),
            GoldModel(
                "hmis_indicators",
                {
                    "hmis_values": gold("hmis_values"),
                    "indicator_defs": TableRef(
                        loader=lambda: dims.load_indicators(indicators_file)
                    ),
                },
                sql="hmis_indicators.sql",
                group="dhis2",
                description="Indicators from conf/indicators.yaml per facility and region",
            ),
            GoldModel(
                "reporting_completeness",
                dv,
                sql="reporting_completeness.sql",
                group="dhis2",
                description="Monthly reporting completeness per region",
            ),
        ]

    if sources.weather:
        wx = sources.weather
        models.append(
            GoldModel(
                "weather_woreda_week",
                {
                    "weather_daily": TableRef(path=f"silver/{wx.system_id}/weather_daily"),
                    "centroids": TableRef(
                        loader=lambda: dims.load_centroids(ref / wx.centroids_file, wx.grid_degrees)
                    ),
                    "dim_date": gold("dim_date"),
                },
                sql="weather_woreda_week.sql",
                group="weather",
                publish=True,
                description="Weekly rainfall and mean temperature per woreda (NASA POWER)",
            )
        )

    models += [
        GoldModel(
            "dq_scorecard",
            {"dq_results": TableRef(path="silver/_ops/dq_results")},
            sql="dq_scorecard.sql",
            group="quality",
            description="Every rule of each Silver model's latest run",
        ),
        GoldModel(
            "dq_trend",
            {"silver_runs": TableRef(path="silver/_ops/silver_runs")},
            sql="dq_trend.sql",
            group="quality",
            description="Daily volume and quarantine rate per Silver model",
        ),
    ]
    return models


class Gold:
    def __init__(self, settings: Settings, sources: SourceRegistry) -> None:
        self.settings = settings
        self.engine = GoldEngine(settings)
        self.models = {m.name: m for m in gold_models(settings, sources)}

    def publisher(self):
        if not self.settings.serving_dsn:
            return None
        from ethhealth.gold.serving import Publisher

        return Publisher(self.settings)

    def run(
        self,
        names: list[str] | None = None,
        *,
        groups: list[str] | None = None,
        publish: bool = True,
    ) -> list[GoldRun]:
        selected = [
            m
            for m in self.models.values()
            if (names is None or m.name in names) and (groups is None or m.group in groups)
        ]
        unknown = set(names or []) - set(self.models)
        if unknown:
            raise KeyError(f"unknown Gold models {sorted(unknown)}; known: {sorted(self.models)}")
        publisher = self.publisher() if publish else None
        try:
            return [self.engine.run(m, publisher) for m in selected]
        finally:
            if publisher is not None:
                publisher.close()

    @staticmethod
    def summary(runs: list[GoldRun]) -> list[dict[str, Any]]:
        return [
            {
                "model": r.model,
                "status": r.status,
                "rows": r.rows,
                "published": r.published,
                "seconds": r.seconds,
                "detail": r.detail,
            }
            for r in runs
        ]


__all__ = ["Gold", "gold_models"]
