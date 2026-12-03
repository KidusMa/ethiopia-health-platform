"""Diagnosis coding: raw codes and free text -> ICD-10, plus the IDSR priority disease.

Resolution order:
  1. The raw code is a well-formed ICD-10 code (``B54``, ``b54.0``, ``B540``) -> ``icd10``.
  2. The raw code or description matches a local term in ``diagnosis_map.csv`` -> ``local_term``.
  3. Otherwise ``unmapped``: the row is kept, flagged, and counted in data-quality results
     so the mapping table grows from what is actually seen.

IDSR priority diseases come from ICD-10 prefixes in ``idsr_icd10_prefixes.csv``, longest
prefix first.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from ethhealth.common.text import normalize

_ICD10 = re.compile(r"^([A-TV-Z][0-9]{2}|U0[0-9])(?:\.?([0-9A-Z]{1,4}))?$")


def normalize_icd10(value: object) -> str | None:
    """Canonical ICD-10 code (``B54.0``) or ``None`` if the value is not one."""
    if value is None:
        return None
    raw = re.sub(r"\s", "", str(value)).upper()
    m = _ICD10.match(raw)
    if not m:
        return None
    return f"{m[1]}.{m[2]}" if m[2] else m[1]


MappingMethod = Literal["icd10", "local_term", "unmapped"]


@dataclass(frozen=True, slots=True)
class DiagnosisCoding:
    icd10_code: str | None
    method: MappingMethod
    idsr_disease: str | None


class Terminology:
    def __init__(self, local_terms: dict[str, str], idsr_prefixes: dict[str, str]) -> None:
        self.local_terms = local_terms  # normalised term -> ICD-10
        self._idsr = sorted(idsr_prefixes.items(), key=lambda kv: -len(kv[0]))

    @classmethod
    def from_dir(cls, reference_dir: Path) -> Terminology:
        return _load(str(reference_dir))

    def idsr_disease(self, icd10: str | None) -> str | None:
        if not icd10:
            return None
        code = icd10.replace(".", "")
        for prefix, disease in self._idsr:
            if code.startswith(prefix.replace(".", "")):
                return disease
        return None

    def code(self, raw_code: object, description: object = None) -> DiagnosisCoding:
        icd = normalize_icd10(raw_code)
        if icd:
            return DiagnosisCoding(icd, "icd10", self.idsr_disease(icd))
        for candidate in (raw_code, description):
            key = normalize(None if candidate is None else str(candidate))
            if key and key in self.local_terms:
                icd = self.local_terms[key]
                return DiagnosisCoding(icd, "local_term", self.idsr_disease(icd))
        return DiagnosisCoding(None, "unmapped", None)


@lru_cache
def _load(reference_dir: str) -> Terminology:
    base = Path(reference_dir)
    with (base / "diagnosis_map.csv").open(encoding="utf-8", newline="") as fh:
        local = {}
        for r in csv.DictReader(fh):
            key, icd = normalize(r["local_term"]), normalize_icd10(r["icd10"])
            if key and icd:
                local[key] = icd
    with (base / "idsr_icd10_prefixes.csv").open(encoding="utf-8", newline="") as fh:
        idsr = {r["icd10_prefix"].strip().upper(): r["idsr_disease"] for r in csv.DictReader(fh)}
    return Terminology(local, idsr)
