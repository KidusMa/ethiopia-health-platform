-- Indicators from conf/indicators.yaml, per facility and per region, for every period.
-- value = numerator / denominator * multiplier (NULL if the denominator is 0 or missing);
-- for indicators without a denominator, value = numerator * multiplier.
WITH parts AS (
    SELECT
        d.indicator_id, d.role,
        v.org_unit, v.mfr_id, v.region, v.period, v.period_type, v.period_start,
        v.period_end, v.efy,
        sum(v.value * d.sign) AS value
    FROM indicator_defs AS d
    JOIN hmis_values AS v
      ON v.data_element = d.data_element
     AND (d.category_option_combo IS NULL OR v.category_option_combo = d.category_option_combo)
    GROUP BY ALL
),
facility AS (
    SELECT
        indicator_id, 'facility' AS level, org_unit AS area_id, mfr_id, region,
        period, period_type, period_start, period_end, efy,
        sum(value) FILTER (WHERE role = 'numerator') AS numerator,
        sum(value) FILTER (WHERE role = 'denominator') AS denominator
    FROM parts
    GROUP BY ALL
),
regional AS (
    SELECT
        indicator_id, 'region' AS level, region AS area_id, NULL AS mfr_id, region,
        period, period_type, period_start, period_end, efy,
        sum(value) FILTER (WHERE role = 'numerator') AS numerator,
        sum(value) FILTER (WHERE role = 'denominator') AS denominator
    FROM parts
    GROUP BY ALL
),
meta AS (
    SELECT DISTINCT indicator_id, indicator_name, multiplier, unit, has_denominator
    FROM indicator_defs
)
SELECT
    r.indicator_id, m.indicator_name, r.level, r.area_id, r.mfr_id, r.region,
    r.period, r.period_type, r.period_start, r.period_end, r.efy,
    r.numerator, r.denominator,
    CASE
        WHEN NOT m.has_denominator THEN r.numerator * m.multiplier
        WHEN r.denominator IS NULL OR r.denominator = 0 THEN NULL
        ELSE round(r.numerator / r.denominator * m.multiplier, 2)
    END AS value,
    m.unit
FROM (SELECT * FROM facility UNION ALL SELECT * FROM regional) AS r
JOIN meta AS m USING (indicator_id)
