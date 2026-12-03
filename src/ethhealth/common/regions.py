"""Region normalisation, including the split of the former SNNPR.

Admin boundaries changed several times:
  * 2020 - Sidama Zone became Sidama Region.
  * 2021 - South West Ethiopia Peoples' Region (SWEPR) formed from six SNNPR zones/woredas.
  * 2023 - the remaining SNNPR split into Central Ethiopia and South Ethiopia regions.

Historical records labelled "SNNPR" therefore cannot be mapped to a current region from the
region name alone. The zone is needed; ``conf/reference/snnpr_zone_remap.csv`` holds that
mapping. Analysts can then report history using today's boundaries.
"""

from __future__ import annotations

import csv
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from ethhealth.config import get_settings

LEGACY_SNNP = "snnp_legacy"

REGIONS: dict[str, str] = {
    "addis_ababa": "Addis Ababa",
    "afar": "Afar",
    "amhara": "Amhara",
    "benishangul_gumuz": "Benishangul-Gumuz",
    "central_ethiopia": "Central Ethiopia",
    "dire_dawa": "Dire Dawa",
    "gambela": "Gambela",
    "harari": "Harari",
    "oromia": "Oromia",
    "sidama": "Sidama",
    "somali": "Somali",
    "south_ethiopia": "South Ethiopia",
    "south_west_ethiopia": "South West Ethiopia Peoples'",
    "tigray": "Tigray",
    LEGACY_SNNP: "SNNPR (pre-split)",
}

# Spelling variants seen in source systems, including Amharic script. Keys are normalised.
_ALIASES: dict[str, str] = {
    "addis ababa": "addis_ababa",
    "addis abeba": "addis_ababa",
    "aa": "addis_ababa",
    "finfinne": "addis_ababa",
    "አዲስ አበባ": "addis_ababa",
    "afar": "afar",
    "አፋር": "afar",
    "amhara": "amhara",
    "አማራ": "amhara",
    "benishangul gumuz": "benishangul_gumuz",
    "beneshangul gumuz": "benishangul_gumuz",
    "benishangul": "benishangul_gumuz",
    "b gumuz": "benishangul_gumuz",
    "bgr": "benishangul_gumuz",
    "ቤኒሻንጉል ጉሙዝ": "benishangul_gumuz",
    "central ethiopia": "central_ethiopia",
    "cer": "central_ethiopia",
    "dire dawa": "dire_dawa",
    "diredawa": "dire_dawa",
    "dd": "dire_dawa",
    "ድሬ ዳዋ": "dire_dawa",
    "gambela": "gambela",
    "gambella": "gambela",
    "ጋምቤላ": "gambela",
    "harari": "harari",
    "hareri": "harari",
    "harar": "harari",
    "ሐረሪ": "harari",
    "oromia": "oromia",
    "oromiya": "oromia",
    "ኦሮሚያ": "oromia",
    "sidama": "sidama",
    "sidamo": "sidama",
    "ሲዳማ": "sidama",
    "somali": "somali",
    "ethiopian somali": "somali",
    "ሶማሌ": "somali",
    "south ethiopia": "south_ethiopia",
    "ser": "south_ethiopia",
    "south west ethiopia": "south_west_ethiopia",
    "south west ethiopia peoples": "south_west_ethiopia",
    "southwest ethiopia peoples": "south_west_ethiopia",
    "south west": "south_west_ethiopia",
    "swepr": "south_west_ethiopia",
    "swer": "south_west_ethiopia",
    "tigray": "tigray",
    "tigrai": "tigray",
    "ትግራይ": "tigray",
    "snnpr": LEGACY_SNNP,
    "snnp": LEGACY_SNNP,
    "snnpr region": LEGACY_SNNP,
    "southern nations nationalities and peoples": LEGACY_SNNP,
    "southern nations nationalities and peoples region": LEGACY_SNNP,
    "debub": LEGACY_SNNP,
    "ደቡብ": LEGACY_SNNP,
}

_SUFFIXES = re.compile(r"\b(regional state|region|national regional state|city administration)\b")


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKC", text).casefold()
    t = t.replace("'", "").replace("’", "")
    t = re.sub(r"[^\w\s]", " ", t)
    t = _SUFFIXES.sub(" ", t)
    return re.sub(r"\s+", " ", t).strip()


def normalize_region(name: str | None) -> str | None:
    """Return the canonical region code for a raw region name, or ``None`` if unknown."""
    if not name or not name.strip():
        return None
    key = _norm(name)
    if key in _ALIASES:
        return _ALIASES[key]
    code = key.replace(" ", "_")
    return code if code in REGIONS else None


def normalize_zone(name: str) -> str:
    t = _norm(name)
    return re.sub(r"\bzone\b", "", t).strip()


@lru_cache
def _zone_remap(path: str) -> dict[str, str]:
    with open(path, encoding="utf-8", newline="") as fh:
        return {normalize_zone(r["legacy_zone"]): r["new_region"] for r in csv.DictReader(fh)}


RegionMethod = Literal["alias", "zone_remap", "needs_zone", "unknown"]


@dataclass(frozen=True, slots=True)
class RegionResolution:
    region: str | None
    method: RegionMethod
    source_region: str | None = None

    @property
    def ok(self) -> bool:
        return self.region is not None and self.region != LEGACY_SNNP


def resolve_region(
    region: str | None,
    zone: str | None = None,
    *,
    remap_file: Path | None = None,
) -> RegionResolution:
    """Map a raw region (and optional zone) to a *current* region code.

    Legacy SNNPR records are remapped by zone. Without a zone they keep ``snnp_legacy``
    with ``method="needs_zone"``, so the gap stays visible in data-quality reports.
    """
    code = normalize_region(region)
    if code is None:
        return RegionResolution(None, "unknown", region)
    if code != LEGACY_SNNP:
        return RegionResolution(code, "alias", region)
    if zone:
        path = remap_file or get_settings().reference_dir / "snnpr_zone_remap.csv"
        new = _zone_remap(str(path)).get(normalize_zone(zone))
        if new:
            return RegionResolution(new, "zone_remap", region)
    return RegionResolution(LEGACY_SNNP, "needs_zone", region)
