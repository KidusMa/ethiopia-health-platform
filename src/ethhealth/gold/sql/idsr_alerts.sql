-- Alerts only: the weeks and woredas where a priority disease crossed its threshold.
SELECT
    *,
    cases - threshold AS cases_over_threshold
FROM idsr_weekly
WHERE alert
ORDER BY week_start DESC, idsr_disease, region, woreda
