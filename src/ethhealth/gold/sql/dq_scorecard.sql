-- Data-quality scorecard: every rule of each Silver model's latest run.
WITH latest AS (
    SELECT model, max(evaluated_at) AS evaluated_at FROM dq_results GROUP BY model
)
SELECT
    split_part(r.model, '.', 1) AS source_system,
    r.model,
    r.rule,
    r.severity,
    r.description,
    r.checked,
    r.failed,
    CASE WHEN r.checked > 0 THEN round(100.0 * (r.checked - r.failed) / r.checked, 1) END
        AS pass_rate_pct,
    r.evaluated_at
FROM dq_results AS r
JOIN latest AS l USING (model, evaluated_at)
