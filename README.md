# Ethiopia Healthcare Data Platform

A lakehouse that brings Ethiopia's fragmented health data together, organised in the
**Medallion Architecture**:

| Layer | Holds | Status |
|---|---|---|
| **Bronze** | Raw records exactly as each source sent them, plus lineage metadata | ✅ Phase 1 (this repo) |
| **Silver** | Cleaned, standardised data: Gregorian dates, MFR facility IDs, deduplicated patients, coded diagnoses, pseudonymised PII | ✅ Phase 2 |
| **Gold** | Reporting tables: IDSR surveillance with alerts, HMIS indicators, reporting completeness, data-quality scorecard. Published to Postgres for dashboards | ✅ Phase 3 |
| **Advanced** | Outbreak detection v2, malaria forecasts with a model registry, ML feature tables, partner data API | ✅ Phase 4 |

Everything is open source and runs in-country: no data has to leave Ethiopian infrastructure.
Object storage is [SeaweedFS](https://github.com/seaweedfs/seaweedfs) (S3-compatible, Apache-2.0).
MinIO was dropped because it no longer publishes community images. Any S3-compatible store
works: change `ETHHEALTH_S3_ENDPOINT`.

## What Phase 1 delivers

- **Bronze ingestion from DHIS2 (eHMIS)**: metadata snapshots and incremental aggregate data
  values. Includes a lookback window for facilities that sync late, extraction split by
  region, and retries on unstable links.
- **Bronze ingestion from an EMR database**: incremental by `updated_at`, streamed in chunks,
  against a read-only replica.
- **Idempotent, append-only Bronze** on Delta Lake. Reruns and overlapping windows never
  duplicate data, and every version of a changed record is kept.
- **Run log as the state store**: `bronze/_ops/ingestion_runs` records every run, and
  incremental watermarks are read from it.
- **Ethiopian calendar library**: exact EC ↔ GC conversion, Pagume and leap years, DHIS2
  period IDs, fiscal year (EFY), and calendar detection for sources that mix both. Ambiguous
  values are flagged rather than guessed.
- **Facility & region mapping**: MFR matching through crosswalk, exact or fuzzy name (facility
  type has to agree, unclear cases go to review), region aliases including Amharic script, and
  remapping of the former SNNPR by zone.
- **Orchestration with Apache Airflow 3**: DAGs and tasks generated from
  `conf/sources.yaml`, schedules in Africa/Addis_Ababa time, retries with backoff, and one
  writer at a time per table.
- **Engineering basics**: tests (unit + end-to-end), ruff, CI, pre-commit with private-key
  detection, a container running as non-root, and structured logs that never contain payloads.

## What Phase 2 delivers (Silver)

Silver runs automatically: each Bronze task updates an Airflow asset, and the `silver_emr` and
`silver_dhis2` DAGs are triggered by those assets.

| Silver table | From | What's done |
|---|---|---|
| `silver/<emr>/patient` | EMR patients | Pseudonymised `patient_key`, sex, birth year/month, DQ flags. **No names, phone, MRN, full DOB or kebele.** |
| `silver_restricted/<emr>/patient_identity` | EMR patients | Normalised names (with cross-script matching keys), E.164 phone, resolved DOB, kebele. Used by the MPI. |
| `silver/<emr>/encounter` | EMR encounters | Date resolved (EC/GC), Ethiopian fiscal year, facility matched to the MFR. |
| `silver/<emr>/diagnosis` | EMR diagnoses | ICD-10 code (validated, or mapped from local/Amharic terms), IDSR priority disease. |
| `silver/<dhis2>/org_units` | DHIS2 metadata | Region / zone / woreda from the hierarchy, current region (SNNPR split), facilities matched to the MFR. |
| `silver/<dhis2>/data_values` | DHIS2 data values | Ethiopian period → Gregorian start/end, fiscal year, numeric value, MFR ID, region, tokenised username. |
| `silver/mpi/person_xref` | all patient identities | `patient_key → person_id`: one person across records and spellings. |

How it works:

- **Incremental**: each run reads only Bronze rows newer than its last watermark; the newest
  version of each record wins, and a late-arriving old version never overwrites a newer one.
- **Data quality**: every model has rules. An `error` rule failure sends the record to
  `silver_restricted/_quarantine/...` with its raw payload and the failed rules. A `warn`
  rule failure keeps the record with the rule name in `_dq_warnings`. Per-rule counts for every
  run go to `silver/_ops/dq_results`.
- **Pseudonymisation**: keyed HMAC-SHA256 tokens (`ETHHEALTH_PII_HMAC_KEY`). Silver refuses to
  run without a real key and never falls back to unprotected output.
- **Dates in sources that mix calendars**: values that only fit one calendar are certain; the
  EMR go-live date separates EC from GC encounter dates; values still ambiguous use the
  field's declared `prefer` calendar and are marked `assumed`, or are quarantined.
- **Master Patient Index**: blocking on phone, sex + birth year, and sex + father's name;
  weighted scoring on given/father/grandfather names (works across Amharic script and Latin
  spellings), birth date, sex, phone and kebele. Clear matches link, borderline pairs go to
  `silver/mpi/review_queue`. It is tested against the father/son case (a son's father name
  equals the father's given name), which must not link.

### Data-steward work queues

| Queue | Where | Action |
|---|---|---|
| Quarantined records | `silver_restricted/_quarantine/<system>/<entity>` | Fix at source, or fix the rule/mapping and re-run with `full_refresh` |
| MPI review | `silver/mpi/review_queue` | Confirm or reject pairs |
| Facility matches to review | `facility_match_status = 'review'` in encounter / org_units | Add confirmed pairs to the facility crosswalk |
| Unmapped diagnoses | `coding_method = 'unmapped'` in diagnosis | Add terms to `conf/reference/diagnosis_map.csv` |

```bash
ethhealth silver list                 # models and their output tables
ethhealth silver all                  # run every model + the MPI (outside Airflow)
ethhealth silver emr_facility_a.encounter --full-refresh
ethhealth dq                          # rules failing in each model's latest run
```

In Airflow, trigger `silver_emr` or `silver_dhis2` with `{"full_refresh": true}` to rebuild.

### Access zones

Set bucket policies so that `lakehouse/bronze/` and `lakehouse/silver_restricted/` can only be
read by the platform service account and named data stewards. Analysts and Gold read
`lakehouse/silver/`. Both zones contain only what each audience needs.

### Connecting your real EMR

`src/ethhealth/silver/models/emr.py` maps the demo EMR's column names (`first_name`,
`father_name`, `date_of_birth`, ...). If your EMR uses different names, adjust the
`p.get("...")` lookups in that file. Then set `go_live_date`, `default_region` and
`date_fields` for it in `conf/sources.yaml`.

## What Phase 3 delivers (Gold)

Gold tables are SQL files in `src/ethhealth/gold/sql/` (one per table), run by DuckDB over the
Silver Delta tables and written to `lakehouse/gold/`. The `gold` DAG rebuilds them whenever
a Silver table or the MPI changes, then copies them to Postgres (database `analytics`,
schema `gold`) for dashboards.

| Table | Grain | Use |
|---|---|---|
| `dim_date` | day, 2010-2036 | Gregorian **and** Ethiopian date, EC month name, EFY and its quarter, ISO/epi week. Join on any date to report by Ethiopian month or fiscal year |
| `dim_facility` | MFR facility | Name, type, region, zone, woreda, linked DHIS2 org unit |
| `dim_person` | person (MPI) | Sex, birth year, first/last visit, visits, facilities. No identifiers |
| `fact_diagnosis` | coded diagnosis | Person, age and HMIS age band, facility, woreda, ICD-10, IDSR disease, EC/EFY dates |
| `idsr_weekly` | disease × woreda × week | Cases (distinct persons, so duplicate records count once), zero-filled weeks, 8-week baseline, threshold, alert flag |
| `idsr_alerts` | alerting woreda-weeks | The early-warning list: what crossed its threshold this week |
| `hmis_values` | DHIS2 value | Numeric, non-deleted values with geography and Gregorian period dates |
| `hmis_region_monthly` | element × region × month | Regional totals |
| `hmis_indicators` | indicator × facility/region × period | From `conf/indicators.yaml`: ratios, rates, counts, subtractions (dropout rates) |
| `reporting_completeness` | data set × region × month | Expected vs actual facility reports, % complete |
| `dq_scorecard`, `dq_trend` | rule / model-day | Data-quality pass rates and quarantine rates per source over time |

**Surveillance alerts** (`conf/reference/idsr_alert_rules.csv`): immediately reportable
diseases (cholera, measles, AFP, anthrax, rabies...) alert on **any case**. Others alert when
cases reach **mean + 2 SD of the previous 8 weeks**, with a per-disease minimum. Verify these
against the current EPHI IDSR guideline before relying on them.

**HMIS indicators**: replace the placeholder data element UIDs in `conf/indicators.yaml`
with your instance's. Until then `hmis_indicators` is empty; the other HMIS tables don't
need it.

```bash
ethhealth gold list                    # tables and what they are
ethhealth gold all                     # build + publish everything (outside Airflow)
ethhealth gold idsr_weekly idsr_alerts --no-publish
```

### Dashboards and BI tools

Any tool that speaks Postgres can read Gold: connect to `localhost:5432`, database
`analytics`, user `analyst`, password `ETHHEALTH_SERVING_ANALYST_PASSWORD`. That covers
Power BI, Excel, Tableau, R and Python. The `analyst` account is read-only at database level.

Optional **Apache Superset** (a large download, so it is not started by default):

```powershell
docker compose --profile bi up -d     # then http://localhost:8088
```

The "Ethiopia Health - Gold" database connection is created automatically. Build charts from
`gold.idsr_alerts`, `gold.idsr_weekly`, `gold.hmis_indicators` and
`gold.reporting_completeness`.

## What Phase 4 delivers (Advanced)

Scope agreed on 2026-11-29 and extended on 2026-12-01: forecasts for malaria, acute watery
diarrhoea and measles, with rainfall and temperature as inputs. The partner API hides counts
of 1-4 and serves JSON, CSV and FHIR R4.

### Outbreak detection v2: `gold/outbreak_signals`, `gold/outbreak_watchlist`

Adds statistical methods beside the Phase 3 alert rules, in the `gold` DAG's `advanced` step:

| Method | Baseline | Good for |
|---|---|---|
| EARS C1 / C2 / C3 (CDC) | previous 7 weeks (C2/C3 with a 2-week gap) | areas with short history; sudden jumps (C1, C2) and sustained rises (C3) |
| Historical limits (CDC) | 4-week totals around the same weeks in each of the last 5 years | seasonal diseases: a normal rainy-season rise doesn't signal, an unusual one does |

The watchlist combines them. **alert** means the Phase 3 rule alerted, or historical limits
*and* EARS both signalled. **watch** means historical limits alone signalled, or EARS
signalled in an area without 2 years of history. An EARS signal that historical limits
explain as seasonal is not flagged. Each row lists `methods_fired`.

On synthetic seasonal malaria (20 woredas, 3.5 years), a 4x surge was an alert in all 4 weeks.
Normal woredas with seasonal history alerted in 1.6% of weeks; EARS alone would have flagged
up to 25%.

### Weather: `gold/weather_woreda_week` (NASA POWER)

Daily rainfall (PRECTOTCORR, mm) and temperature (T2M, °C) from
[NASA POWER](https://power.larc.nasa.gov/docs/services/api/temporal/daily/), with no account
needed. The pipeline runs `bronze_weather` (daily) → `silver_weather` → Gold weekly totals per
woreda.

- **Grid cells:** POWER data is on a 0.5° grid, and NASA asks for one request per cell, so
  woreda centroids are snapped to cells and each cell is fetched once.
- **Centroids:** they come from `conf/reference/woreda_centroids_sample.csv`. Replace it with
  centroids from the official admin-3 boundaries (see that folder's README), using the same
  region/zone/woreda names as the MFR.
- **Quality:** missing days (fill value −999) and implausible values become null and are
  flagged. A weekly rainfall total needs at least 5 observed days; with 5 or 6 it is scaled to
  7, and with fewer it is null rather than an undercount.
- **Recent days:** each run re-reads the last 21 days, because POWER fills in recent days with
  a short delay.
- **Network:** the server needs outbound HTTPS to `power.larc.nasa.gov`. Without it, the ML
  step simply forecasts without weather.

### Forecasts: `gold/forecast_weekly`, `ml/model_registry`

- Diseases: malaria, acute watery diarrhoea and measles (`conf/ml.yaml`), with **one model
  per disease** (`weekly_cases_<disease>`) and a separate publish decision for each.
- Features (`ml/features/woreda_week`): lags, 4/8/12-week means, trend, same weeks last year,
  season (week-of-year), and an all-diagnoses proxy for reporting changes. They are
  point-in-time: a row for week *t* uses only data up to *t*.
- Weather features: rainfall this week, over the last 4 weeks, and 4-8 weeks ago (malaria
  follows rain with a delay); that lagged rainfall's anomaly against the same weeks in earlier
  years; and mean temperature. On synthetic rain-driven malaria they cut the 3-4-week error by
  4-8%. At 1-2 weeks, recent cases already carry the signal.
- Models: gradient boosting (scikit-learn), quantile loss for p10 / p50 / p90, 1-4 weeks
  ahead, pooled across woredas.
- Measles is sporadic, so its forecast shows the background level; outbreaks are caught by the
  detection methods above.
- **Published only if it beats the baselines** (last week, 4-week mean, same week last year)
  in a rolling-origin backtest. The registry records the errors and the reason for each
  horizon.
- The p10-p90 range is widened by conformal calibration so that about 80% of outcomes fall
  inside it (raw quantile models covered 62-70%; calibrated, 76% out of sample).
- Forecasts start from the last *complete* week. Models are reused for 7 days, then retrained
  (`conf/ml.yaml`). The `ml` DAG runs whenever Gold's weekly IDSR table changes.
- A woreda needs 52 weeks of history to be forecast; until then the table stays empty and the
  registry says why.

### Partner data API (`docker compose --profile api up -d`, docs at `/docs`)

```powershell
docker compose exec airflow-scheduler ethhealth api-key create ephi --name "EPHI"
curl -H "X-API-Key: <key>" "http://localhost:8000/v1/idsr/alerts?region=oromia&from=2026-10-01"
```

| Endpoint | Data | Suppressed |
|---|---|---|
| `/v1/idsr/alerts`, `/v1/idsr/weekly` | weekly priority-disease cases | cases, diagnoses (and values derived from them) |
| `/v1/outbreak/watchlist` | watch / alert flags with methods | cases |
| `/v1/forecasts` | 1-4 week forecasts with 80% range | - (model estimates) |
| `/v1/hmis/indicators` | indicators per facility / region | numerator, denominator, value |
| `/v1/hmis/completeness` | reporting completeness | - (facility counts) |
| `/fhir/metadata`, `/fhir/Measure`, `/fhir/MeasureReport` | FHIR R4: HMIS indicators and IDSR weekly cases as `MeasureReport`s | masked with `data-absent-reason` |

FHIR R4 (4.0.1), for partners whose systems speak FHIR:

```
GET /fhir/Measure                                   hmis-<indicator>, idsr-<disease>-weekly-cases
GET /fhir/MeasureReport?measure=idsr-malaria-weekly-cases&period=ge2026-10-01&period=le2026-11-30
GET /fhir/MeasureReport?measure=hmis-malaria-positivity-rate&subject=oromia&_count=50
```

- **Indicators** are proportion measures, with numerator and denominator populations and a
  `measureScore`.
- **IDSR cases** are a cohort measure, with an `initial-population` count per woreda-week.
- **Suppressed values** are left out and carry the standard `data-absent-reason` extension,
  code `masked`.
- **Paging** uses `_count`/`_offset`, with `Bundle.link` "next" when there is more.
- **Errors** come back as `OperationOutcome`.
- **Validation:** responses are checked against the FHIR schema in the tests.

How it's protected:

- **Access:** API key per partner (only a hash is stored), with revocation and a rate limit.
- **Requests:** every request is logged in `api.request_log`. Unknown parameters are refused.
- **Data:** aggregate tables only; patient-level tables are not reachable.
- **Database role:** `api_service` can only read Gold and append to the log.
- **Network:** put HTTPS in front of it before exposing it beyond the server.

```bash
ethhealth api-key list | create <partner> | revoke <partner>
ethhealth ml [--retrain]
```

## Public website (`web/`)

A public website in Amharic (default) and English over the partner API:

- **Pages:** overview (alert map and this week's alerts), disease surveillance (26-week
  trend, woredas, 4-week forecast), health indicators and reporting completeness.
- **Calendar:** dates are Ethiopian throughout. The converter is a port of the Python one and
  is tested on the same reference dates.
- **Speed:** pages are rendered on the server, with no chart or map libraries, so each is
  21-50 KB of HTML and usable on 3G.
- **Privacy:** aggregates only. Hidden counts show as `<5`, and totals that include them as
  "≥". The partner API key stays on the server.
- **Map:** a labelled point map from woreda centroids. Add `web/data/woredas.geojson`
  (official boundaries, simplified) to draw woreda areas.

```powershell
docker compose exec airflow-scheduler ethhealth api-key create website --name "Public website"
# put the key in .env as WEB_PARTNER_API_KEY, then:
docker compose --profile web up -d --build      # http://localhost:3001
```

The Amharic text was written by Claude. Have a native speaker and a health communications
officer review `web/lib/i18n.ts` before the site goes public.

## Quick start

```bash
cp .env.example .env          # set passwords, DHIS2 URL and token, EMR DSN
make up                       # SeaweedFS (S3) + Postgres (with a demo EMR) + Airflow
open http://localhost:8080    # Airflow UI: unpause and trigger bronze_emr
                              #   (sign in with AIRFLOW_ADMIN_USER / AIRFLOW_ADMIN_PASSWORD)
open http://localhost:8888    # SeaweedFS filer: browse /buckets/lakehouse/bronze/...
```

On Windows without `make`:

```powershell
Copy-Item .env.example .env   # then edit it
docker compose up -d --build
```

### Slow or unstable internet

Errors like `TLS handshake timeout` or `failed to copy` during `docker compose up` mean an
image download from Docker Hub was cut off. Pull the images one at a time with retries,
then start the stack (PowerShell):

```powershell
foreach ($img in "postgres:16", "chrislusf/seaweedfs:4.55", "apache/airflow:3.4.0-python3.12") {
  for ($i = 1; $i -le 5; $i++) { docker pull $img; if ($LASTEXITCODE -eq 0) { break }; Start-Sleep 10 }
}
docker compose up -d --build
```

Layers that already downloaded are kept, so each retry continues where the last one stopped.
The image build itself is retry-friendly too: pip waits up to 120 s per request, retries 10
times, and keeps a download cache across failed builds, so re-running
`docker compose up -d --build` continues rather than starting over.
If downloads keep failing, check whether a VPN or proxy is interfering, or set a registry
mirror in Docker Desktop -> Settings -> Docker Engine (`"registry-mirrors"`).

Local development without Docker:

```bash
python -m venv .venv && source .venv/bin/activate
make install-airflow           # or `make install` to skip Airflow and its DAG tests
make test
ETHHEALTH_LAKE_ROOT=./data/lake ETHHEALTH_EMR_DSN=sqlite:///emr.db ethhealth ingest emr
ethhealth runs
```

Fill in `AIRFLOW_FERNET_KEY`, `AIRFLOW_JWT_SECRET`, `ETHHEALTH_PII_HMAC_KEY` and the
`ETHHEALTH_SERVING_*_PASSWORD` values (including the API one, for Phase 4) in `.env`; the commands that generate
them are next to each variable. Before you point it at real systems, edit `conf/sources.yaml`: put in the DHIS2 root org
unit and dataSet UIDs, and the EMR tables and their watermark columns.

## Repository layout

```
conf/
  sources.yaml                 # every source system, its calendar, tables, data sets
  reference/                   # MFR sample, crosswalk, SNNPR zone remap (see its README)
src/ethhealth/
  config.py                    # env settings (ETHHEALTH_*) + source registry
  common/
    ethiopian_calendar.py      # EC <-> GC, resolve_date, DHIS2 periods, EFY
    text.py                    # normalisation, Ge'ez -> Latin transliteration, match keys
    facility_registry.py       # MFR matching
    regions.py                 # region normalisation, SNNPR split
  ingestion/
    bronze.py                  # Delta writer, envelope schema, run log, watermarks
    dhis2/client.py            # resilient DHIS2 API client
    dhis2/pipeline.py          # metadata + incremental data values
    emr/pipeline.py            # incremental SQL extract
  silver/
    engine.py                  # incremental read, quality split, MERGE, quarantine, run log
    models/emr.py, dhis2.py    # Silver transforms and rules per source
    quality.py, pii.py, terminology.py, mpi.py
  gold/
    sql/*.sql                  # one SQL file per Gold table
    engine.py, catalog.py      # DuckDB over Delta; model list and inputs
    dims.py, serving.py        # calendar/facility dimensions; publish to Postgres
  advanced/
    detection.py               # EARS C1-C3, historical limits
  ingestion/weather/           # NASA POWER client, per-grid-cell ingestion
    features.py, forecast.py   # point-in-time features; models, backtest, registry
    pipeline.py                # features -> forecast -> Gold + Postgres
  api/app.py, fhir.py          # partner data API (JSON/CSV) and FHIR R4 endpoints
  orchestration/tasks.py       # units of work (no Airflow dependency)
  cli.py                       # `ethhealth ingest …`, `ethhealth runs`
dags/
  ethhealth_bronze.py          # Airflow DAGs: bronze_dhis2_metadata, bronze_dhis2_data_values, bronze_emr
  ethhealth_silver.py          # silver_emr, silver_dhis2 (triggered by Bronze assets)
  ethhealth_gold.py            # gold (triggered by Silver assets), publishes to Postgres
  ethhealth_ml.py              # ml (triggered by gold idsr_weekly or weather): forecasts
infra/                         # demo EMR database
tests/
```

## Key design decisions

1. **Delta Lake via delta-rs (Python), not Spark.** Neither Bronze nor incremental Silver
   needs a cluster at current volumes, and there's no extra multi-gigabyte image to
   download. Delta is Spark-compatible: if volumes grow, Spark (or Polars/DuckDB) can read
   and write the same tables without a migration.
2. **Bronze stores the payload as canonical JSON.** Source schemas drift: DHIS2 upgrades and EMR
   changes happen without notice. Bronze never breaks on a schema change; Silver handles
   typing and keeps that logic in one place.
3. **The watermark is taken from the data or the extract start time, never "now" at the end.**
   The EMR uses the highest `updated_at` it saw, and a `>=` filter re-reads the boundary. DHIS2
   uses the time the extract started, minus a lookback. Neither can skip records.
4. **The ingestion logic doesn't depend on the orchestrator.** DAGs in `dags/` are thin wrappers
   around `ethhealth.orchestration.tasks`. Incremental windows come from the lake's run log,
   not Airflow's logical date, so `catchup` is off. One task per table plus
   `max_active_runs=1` per DAG guarantees a single writer per Delta table.
5. **Lake reads go through delta-rs's own query engine**, not pyarrow datasets
   (`common/lake.py`). The pyarrow path could deadlock at process exit, leaving Airflow tasks
   hanging after they had finished. The query engine also pushes filters down to the files.
6. **Gold is rebuilt in full; Postgres is a read copy.** Fixing SQL or reference data needs no
   backfill. Each table is swapped in atomically, so dashboards never see half a table.
7. **Uncertainty is never hidden.** Ambiguous dates, review-level facility matches and SNNPR
   records without a zone come back flagged. Silver routes them to quarantine tables for data
   stewards instead of guessing.

## Data protection

Bronze contains identifiable patient data. Restrict the `lakehouse/bronze` prefix to the
ingestion service account and platform administrators. Analysts work from Silver and Gold,
where PII is pseudonymised with a keyed HMAC (`ETHHEALTH_PII_HMAC_KEY`, kept in a secrets
manager). Align retention and access policy with Ethiopia's Personal Data Protection
Proclamation (2024) and Ministry of Health guidance.

## Roadmap

- **Next**: CHIRPS rainfall (0.05°, finer than POWER) behind the same weather interface;
  MCH and HIV/TB/malaria programme marts; DHIS2 data-set assignments for exact
  completeness and timeliness; population denominators (CSA projections) for incidence and
  coverage; small-cell suppression for published aggregates.
- **Phase 4**: outbreak early warning, predictive models, feature store, partner data APIs,
  FHIR (HAPI) exchange.
