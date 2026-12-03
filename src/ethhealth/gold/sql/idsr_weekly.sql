-- Weekly IDSR priority-disease cases per woreda, with an alert flag.
--
-- cases       distinct persons (MPI) with the disease in the week, so duplicate records
--             of one patient are counted once
-- diagnoses   all coded diagnoses (visits)
-- Weeks with no cases are filled in as zero so baselines are correct.
--
-- Alert rules (conf/reference/idsr_alert_rules.csv):
--   any_case    alert on every case (immediately reportable diseases)
--   threshold   alert when cases >= max(min_cases, ceil(mean + k * SD of the previous 8 weeks))
-- Diseases without a rule use threshold, k = 2, min_cases = 5.
WITH cases AS (
    SELECT
        idsr_disease,
        COALESCE(region, 'unknown') AS region,
        COALESCE(zone, 'unknown') AS zone,
        COALESCE(woreda, 'unknown') AS woreda,
        week_start,
        count(DISTINCT person_id) AS cases,
        count(*) AS diagnoses
    FROM fact_diagnosis
    WHERE idsr_disease IS NOT NULL AND week_start IS NOT NULL
    GROUP BY ALL
),
areas AS (
    SELECT DISTINCT idsr_disease, region, zone, woreda FROM cases
),
weeks AS (
    SELECT DISTINCT week_start, iso_year, iso_week
    FROM dim_date
    WHERE week_start BETWEEN (SELECT min(week_start) - INTERVAL 56 DAY FROM cases)
                         AND (SELECT max(week_start) FROM cases)
      AND day_of_week = 1
),
filled AS (
    SELECT
        a.idsr_disease, a.region, a.zone, a.woreda,
        w.week_start, w.iso_year, w.iso_week,
        COALESCE(c.cases, 0) AS cases,
        COALESCE(c.diagnoses, 0) AS diagnoses
    FROM areas AS a
    CROSS JOIN weeks AS w
    LEFT JOIN cases AS c USING (idsr_disease, region, zone, woreda, week_start)
),
scored AS (
    SELECT
        f.*,
        COALESCE(r.rule, 'threshold') AS alert_rule,
        COALESCE(r.sd_multiplier, 2.0) AS sd_multiplier,
        COALESCE(r.min_cases, 5) AS min_cases,
        avg(f.cases) OVER w AS baseline_mean,
        COALESCE(stddev_samp(f.cases) OVER w, 0) AS baseline_sd,
        count(*) OVER w AS baseline_weeks
    FROM filled AS f
    LEFT JOIN idsr_alert_rules AS r USING (idsr_disease)
    WINDOW w AS (
        PARTITION BY f.idsr_disease, f.region, f.zone, f.woreda
        ORDER BY f.week_start
        ROWS BETWEEN 8 PRECEDING AND 1 PRECEDING
    )
)
SELECT
    idsr_disease, region, zone, woreda, week_start, iso_year, iso_week, cases, diagnoses,
    alert_rule,
    round(baseline_mean, 2) AS baseline_mean,
    round(baseline_sd, 2) AS baseline_sd,
    baseline_weeks,
    CASE
        WHEN alert_rule = 'any_case' THEN 1
        ELSE greatest(min_cases, ceil(COALESCE(baseline_mean, 0) + sd_multiplier * baseline_sd))
    END::INTEGER AS threshold,
    cases > 0 AND cases >= CASE
        WHEN alert_rule = 'any_case' THEN 1
        ELSE greatest(min_cases, ceil(COALESCE(baseline_mean, 0) + sd_multiplier * baseline_sd))
    END AS alert
FROM scored
