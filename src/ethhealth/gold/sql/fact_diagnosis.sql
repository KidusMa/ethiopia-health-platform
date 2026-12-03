-- One row per coded diagnosis, with the encounter's date, facility and the person.
-- person_id comes from the MPI; before the MPI has run, each patient record is its own person.
WITH base AS (
    SELECT
        d.diagnosis_id,
        d.encounter_id,
        e.encounter_date,
        dd.iso_year,
        dd.iso_week,
        dd.week_start,
        dd.ec_year,
        dd.ec_month,
        dd.ec_month_name,
        dd.ec_year_month,
        dd.efy,
        e.patient_key,
        COALESCE(x.person_id, 'K' || e.patient_key) AS person_id,
        p.sex,
        CASE
            WHEN p.birth_year IS NULL THEN NULL
            ELSE year(e.encounter_date) - p.birth_year
                - CASE WHEN p.birth_month IS NOT NULL
                            AND month(e.encounter_date) < p.birth_month THEN 1 ELSE 0 END
        END AS age_years,
        e.mfr_id,
        f.facility_name,
        f.facility_type,
        f.region,
        f.zone,
        f.woreda,
        e.facility_match_status,
        d.icd10_code,
        d.coding_method,
        d.idsr_disease
    FROM diagnosis AS d
    JOIN encounter AS e ON e.encounter_id = d.encounter_id
    LEFT JOIN patient AS p ON p.patient_key = e.patient_key
    LEFT JOIN person_xref AS x ON x.patient_key = e.patient_key
    LEFT JOIN dim_facility AS f ON f.mfr_id = e.mfr_id
    LEFT JOIN dim_date AS dd ON dd.date = e.encounter_date
)
SELECT
    * REPLACE (CASE WHEN age_years BETWEEN 0 AND 120 THEN age_years END AS age_years),
    -- HMIS age groups
    CASE
        WHEN age_years IS NULL OR age_years < 0 OR age_years > 120 THEN 'unknown'
        WHEN age_years < 1 THEN '<1'
        WHEN age_years < 5 THEN '1-4'
        WHEN age_years < 15 THEN '5-14'
        WHEN age_years < 30 THEN '15-29'
        WHEN age_years < 65 THEN '30-64'
        ELSE '65+'
    END AS age_band
FROM base
