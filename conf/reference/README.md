# Reference data

| File | What it is | Source of truth |
|---|---|---|
| `facility_registry_sample.csv` | **Illustrative** facility list in the shape of an MFR export. IDs are fake. | Replace with the national Master Facility Registry export. |
| `facility_crosswalk_sample.csv` | Source code -> MFR ID mappings confirmed by a data steward. | Grows as reviewers confirm matches. |
| `diagnosis_map.csv` | Local / free-text diagnosis terms (incl. Amharic) -> ICD-10. | Grows from the `unmapped` diagnoses Silver reports. Clinical review required. |
| `idsr_icd10_prefixes.csv` | ICD-10 prefix -> IDSR priority disease. | **Verify against the current EPHI IDSR technical guideline.** |
| `idsr_alert_rules.csv` | Alert rule per IDSR disease: `any_case` (every case alerts) or `threshold` (mean + k·SD of the previous 8 weeks, at least `min_cases`). | **Verify against the EPHI IDSR technical guideline** and tune per disease. |
| `woreda_centroids_sample.csv` | **Approximate** woreda centre points (lat/lon) for the sample facilities, used to fetch weather. Names must match the MFR's region/zone/woreda. | Replace with centroids of the official admin-3 boundaries (OCHA COD-AB for Ethiopia): `geopandas.read_file(shp).to_crs(4326).representative_point()` per woreda. |
| `snnpr_zone_remap.csv` | Legacy SNNPR zone -> current region. | **Verify against the official MoH / regional list before production**; zones have been subdivided since 2023. |
