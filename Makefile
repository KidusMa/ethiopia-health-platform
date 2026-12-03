AIRFLOW_VERSION ?= 3.4.0
PYTHON_VERSION  ?= $(shell python -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')
CONSTRAINTS     := https://raw.githubusercontent.com/apache/airflow/constraints-$(AIRFLOW_VERSION)/constraints-$(PYTHON_VERSION).txt

.PHONY: install install-airflow lint test up up-api up-bi down logs ingest-emr ingest-dhis2 silver gold dq

install:            ## dev install (no Airflow)
	pip install -e ".[dev]"
	pre-commit install

install-airflow:    ## add Airflow, pinned to its official constraints
	pip install "apache-airflow==$(AIRFLOW_VERSION)" -e ".[dev]" --constraint "$(CONSTRAINTS)"

lint:
	ruff check src tests dags
	ruff format --check src tests dags

test:               ## DAG tests run only when Airflow is installed
	pytest --cov=ethhealth --cov-report=term-missing

up:                 ## start SeaweedFS (S3), Postgres, Airflow
	test -f .env || cp .env.example .env
	docker compose up -d --build

up-api:             ## also start the partner data API
	docker compose --profile api up -d --build

up-bi:              ## also start Superset dashboards
	docker compose --profile bi up -d --build

down:
	docker compose down

logs:
	docker compose logs -f airflow-scheduler

ingest-emr:         ## one-off EMR -> Bronze run from your shell, outside Airflow
	ethhealth ingest emr

ingest-dhis2:
	ethhealth ingest dhis2

silver:             ## run all Silver models + MPI from your shell, outside Airflow
	ethhealth silver all

dq:                 ## data-quality report
	ethhealth dq

gold:               ## build and publish all Gold tables from your shell
	ethhealth gold all

ml:                 ## features, backtest, forecast, publish
	ethhealth ml
