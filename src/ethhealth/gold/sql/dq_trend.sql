-- Daily Silver volume and quarantine rate per model: is a source getting better or worse?
SELECT
    split_part(model, '.', 1) AS source_system,
    model,
    CAST(started_at AS DATE) AS run_date,
    count(*) AS runs,
    sum(rows_read) AS rows_read,
    sum(rows_quarantined) AS rows_quarantined,
    CASE WHEN sum(rows_read) > 0
         THEN round(100.0 * sum(rows_quarantined) / sum(rows_read), 2) END AS quarantine_pct,
    count(*) FILTER (WHERE status = 'failed') AS failed_runs
FROM silver_runs
GROUP BY ALL
