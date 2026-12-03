-- Facility-level HMIS values: numeric, not deleted, with the org unit's geography.
SELECT
    dv.data_set,
    dv.data_element,
    dv.category_option_combo,
    dv.attribute_option_combo,
    dv.period,
    dv.period_type,
    dv.period_start,
    dv.period_end,
    dv.ethiopian_fiscal_year AS efy,
    dv.org_unit,
    ou.name AS org_unit_name,
    ou.level AS org_unit_level,
    COALESCE(dv.mfr_id, ou.mfr_id) AS mfr_id,
    COALESCE(ou.region, dv.region, 'unknown') AS region,
    ou.zone_name AS zone,
    ou.woreda_name AS woreda,
    dv.value_numeric AS value,
    dv.last_updated
FROM data_values AS dv
LEFT JOIN org_units AS ou ON ou.org_unit_id = dv.org_unit
WHERE NOT dv.is_deleted AND dv.value_numeric IS NOT NULL
