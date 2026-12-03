"""Airflow assets for lake tables. Imported only by DAG files (needs Airflow).

Bronze tasks declare their table as an outlet and Silver DAGs are scheduled on those
assets, so Silver runs as soon as new Bronze data lands: no fixed schedule and no polling.
URIs use an ``ethhealth://`` scheme so they don't depend on where the lake is stored.
"""

from __future__ import annotations

from airflow.sdk import Asset


def bronze_asset(system: str, entity: str) -> Asset:
    return Asset(name=f"bronze.{system}.{entity}", uri=f"ethhealth://bronze/{system}/{entity}")


def silver_asset(system: str, table: str) -> Asset:
    return Asset(name=f"silver.{system}.{table}", uri=f"ethhealth://silver/{system}/{table}")


MPI_ASSET = Asset(name="silver.mpi.person_xref", uri="ethhealth://silver/mpi/person_xref")


def gold_asset(name: str) -> Asset:
    return Asset(name=f"gold.{name}", uri=f"ethhealth://gold/{name}")
