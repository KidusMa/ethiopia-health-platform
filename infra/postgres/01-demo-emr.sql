-- Demo EMR database so the EMR -> Bronze path can be exercised locally.
-- In production the EMR is an external system; point ETHHEALTH_EMR_DSN at a read-only replica.
CREATE DATABASE emr;
\connect emr

CREATE ROLE emr_reader LOGIN PASSWORD 'change-me';

CREATE TABLE patient (
  patient_id     BIGSERIAL PRIMARY KEY,
  mrn            TEXT NOT NULL,
  first_name     TEXT,
  father_name    TEXT,
  grandfather_name TEXT,
  sex            CHAR(1),
  date_of_birth  TEXT,          -- legacy imports stored EC dates as text, e.g. '1985-13-03'
  kebele         TEXT,
  phone          TEXT,
  updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE encounter (
  encounter_id   BIGSERIAL PRIMARY KEY,
  patient_id     BIGINT REFERENCES patient(patient_id),
  facility_name  TEXT,
  encounter_date TEXT,
  updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE diagnosis (
  diagnosis_id   BIGSERIAL PRIMARY KEY,
  encounter_id   BIGINT REFERENCES encounter(encounter_id),
  code           TEXT,
  description    TEXT,
  updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO patient (mrn, first_name, father_name, grandfather_name, sex, date_of_birth, kebele, phone) VALUES
 ('MRN-0001', 'Tesfaye', 'Alemu', 'Bekele', 'M', '1980-05-14', 'Kebele 03', '+251911000001'),
 ('MRN-0002', 'Almaz',   'Haile Mariam', 'Desta', 'F', '1985-13-03', 'Kebele 07', '0912000002'),
 ('MRN-0003', 'Tesfay',  'Alemu', 'Bekele', 'M', '14/05/1980', 'Kebele 3', '911000001');

INSERT INTO encounter (patient_id, facility_name, encounter_date) VALUES
 (1, 'Kality Health Center', '2017-02-10'),
 (2, 'Kality H/C',           '2024-10-20'),
 (3, 'kaliti health centre', '2024-10-20');

INSERT INTO diagnosis (encounter_id, code, description) VALUES
 (1, 'B54', 'Malaria, unspecified'),
 (2, 'malaria', 'Malaria (free text)'),
 (3, 'A09', 'Diarrhoea and gastroenteritis');

GRANT SELECT ON ALL TABLES IN SCHEMA public TO emr_reader;
