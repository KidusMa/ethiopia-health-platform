-- Monthly totals per region for every data element and disaggregation.
SELECT
    data_set,
    data_element,
    category_option_combo,
    period,
    period_start,
    period_end,
    efy,
    region,
    sum(value) AS value,
    count(DISTINCT org_unit) AS reporting_org_units
FROM hmis_values
WHERE period_type = 'monthly'
GROUP BY ALL
