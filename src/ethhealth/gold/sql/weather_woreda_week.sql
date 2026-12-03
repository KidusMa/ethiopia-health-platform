-- Weekly rainfall and temperature per woreda (ISO weeks, Monday start, as in idsr_weekly).
-- Each woreda takes the weather of the 0.5-degree grid cell its centroid falls in.
-- rain_mm is the week's total, scaled up from the observed days when 5 or 6 of 7 days are
-- present; with fewer than 5 days observed it is null rather than an undercount.
WITH daily AS (
    SELECT c.region, c.zone, c.woreda, w.date, w.precip_mm, w.t2m_c
    FROM centroids AS c
    JOIN weather_daily AS w ON w.cell_lat = c.cell_lat AND w.cell_lon = c.cell_lon
)
SELECT
    d.region,
    d.zone,
    d.woreda,
    dd.week_start,
    CASE WHEN count(d.precip_mm) >= 5
         THEN round(sum(d.precip_mm) * 7.0 / count(d.precip_mm), 1) END AS rain_mm,
    round(avg(d.t2m_c), 2) AS t2m_mean_c,
    count(d.precip_mm) AS rain_days_observed,
    count(d.t2m_c) AS temp_days_observed
FROM daily AS d
JOIN dim_date AS dd ON dd.date = d.date
GROUP BY ALL
ORDER BY d.region, d.zone, d.woreda, dd.week_start
