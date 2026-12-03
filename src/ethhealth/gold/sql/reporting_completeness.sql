-- Monthly reporting completeness per data set and region:
--   expected  facilities open during the month (from DHIS2 org units)
--   actual    those that reported at least one value for the data set
-- Expected counts use every open facility; ingest DHIS2 dataSet org-unit assignments to
-- narrow this to the facilities assigned to each data set.
WITH periods AS (
    SELECT DISTINCT data_set, period, period_start, period_end, ethiopian_fiscal_year AS efy
    FROM data_values
    WHERE period_type = 'monthly'
),
expected AS (
    SELECT p.*, ou.org_unit_id, COALESCE(ou.region, 'unknown') AS region
    FROM periods AS p
    JOIN org_units AS ou
      ON ou.is_facility
     AND (ou.opening_date IS NULL OR ou.opening_date <= p.period_end)
     AND (ou.closed_date IS NULL OR ou.closed_date >= p.period_start)
),
reported AS (
    SELECT DISTINCT data_set, period, org_unit FROM data_values WHERE NOT is_deleted
)
SELECT
    e.data_set, e.period, e.period_start, e.period_end, e.efy, e.region,
    count(*) AS expected_reports,
    count(r.org_unit) AS actual_reports,
    round(100.0 * count(r.org_unit) / count(*), 1) AS completeness_pct
FROM expected AS e
LEFT JOIN reported AS r
  ON r.data_set = e.data_set AND r.period = e.period AND r.org_unit = e.org_unit_id
GROUP BY ALL
