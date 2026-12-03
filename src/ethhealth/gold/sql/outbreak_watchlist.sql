-- Outbreak watchlist: disease x woreda x weeks that need attention, and why.
--
-- EARS C1/C2/C3 count as one family (C3 is built from C2). EARS knows nothing about
-- seasons, so for a seasonal disease every normal rainy-season rise looks like an outbreak.
-- Where there is enough history for historical limits, those decide whether a rise is unusual:
--   alert  Phase 3 rule alerted, or historical limits AND EARS both signalled
--   watch  historical limits alone signalled, or EARS signalled where there is not yet
--          enough history for historical limits (new reporting areas)
--   (none) EARS signalled but historical limits say the level is normal for the season
WITH per_week AS (
    SELECT
        idsr_disease, region, zone, woreda, week_start,
        bool_or(signal) FILTER (WHERE method LIKE 'ears_%') AS ears_signal,
        bool_or(signal) FILTER (WHERE method = 'historical_limits') AS hl_signal,
        count(*) FILTER (WHERE method = 'historical_limits') > 0 AS hl_evaluated,
        list(method ORDER BY method) FILTER (WHERE signal) AS methods_fired
    FROM outbreak_signals
    GROUP BY ALL
),
joined AS (
    SELECT
        w.idsr_disease, w.region, w.zone, w.woreda, w.week_start, w.iso_year, w.iso_week,
        w.cases, w.threshold AS phase3_threshold, w.alert AS phase3_alert,
        COALESCE(p.ears_signal, false) AS ears_signal,
        COALESCE(p.hl_signal, false) AS hl_signal,
        COALESCE(p.hl_evaluated, false) AS seasonal_history,
        COALESCE(p.methods_fired, []) AS methods_fired
    FROM idsr_weekly AS w
    LEFT JOIN per_week AS p USING (idsr_disease, region, zone, woreda, week_start)
),
levelled AS (
    SELECT
        *,
        CASE
            WHEN phase3_alert OR (hl_signal AND ears_signal) THEN 'alert'
            WHEN hl_signal OR (ears_signal AND NOT seasonal_history) THEN 'watch'
        END AS level
    FROM joined
)
SELECT * FROM levelled
WHERE level IS NOT NULL
ORDER BY week_start DESC, level, idsr_disease, region, woreda
