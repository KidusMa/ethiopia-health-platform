-- One row per person (MPI cluster). No identifying data: sex, birth year, activity.
WITH people AS (
    SELECT
        COALESCE(x.person_id, 'K' || p.patient_key) AS person_id,
        p.patient_key,
        p.sex,
        p.birth_year
    FROM patient AS p
    LEFT JOIN person_xref AS x ON x.patient_key = p.patient_key
),
visits AS (
    SELECT
        pe.person_id,
        min(e.encounter_date) AS first_encounter_date,
        max(e.encounter_date) AS last_encounter_date,
        count(*) AS encounters,
        count(DISTINCT e.mfr_id) AS facilities_visited
    FROM encounter AS e
    JOIN people AS pe ON pe.patient_key = e.patient_key
    GROUP BY pe.person_id
)
SELECT
    pe.person_id,
    -- a person's records can disagree; the most common non-null value wins
    mode(pe.sex) AS sex,
    mode(pe.birth_year) AS birth_year,
    count(DISTINCT pe.patient_key) AS source_records,
    v.first_encounter_date,
    v.last_encounter_date,
    COALESCE(v.encounters, 0) AS encounters,
    COALESCE(v.facilities_visited, 0) AS facilities_visited
FROM people AS pe
LEFT JOIN visits AS v ON v.person_id = pe.person_id
GROUP BY pe.person_id, v.first_encounter_date, v.last_encounter_date, v.encounters,
    v.facilities_visited
