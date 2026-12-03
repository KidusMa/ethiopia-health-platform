"""Text normalisation for Ethiopian names and places.

* :func:`normalize` -- Unicode NFKC, case-fold, punctuation removed, whitespace collapsed.
  Keeps the original script.
* :func:`transliterate_ethiopic` -- rule-based Ge'ez (Fidel) -> Latin. Approximate, but
  consistent, so "ተስፋዬ" and "Tesfaye" end up comparable.
* :func:`match_key` -- what matching compares: transliterated, normalised, spelling variants
  folded ("Tesfaye"/"Tesfay", "Kality"/"Kaliti", "Bekele"/"Beqele").

Used by facility matching and the Master Patient Index. Never used for display.
"""

from __future__ import annotations

import re
import unicodedata

# Fidel is laid out in rows of 8 code points per consonant. Columns are the vowel "orders":
# ä, u, i, a, e, ə (no vowel), o, wa. Rows with irregular labialised forms are mapped by
# their consonant; the extra positions are close enough for matching.
_ORDERS = ("e", "u", "i", "a", "e", "", "o", "wa")
_ROWS: dict[int, str] = {
    0x1200: "h",
    0x1208: "l",
    0x1210: "h",
    0x1218: "m",
    0x1220: "s",
    0x1228: "r",
    0x1230: "s",
    0x1238: "sh",
    0x1240: "q",
    0x1248: "qw",
    0x1250: "q",
    0x1258: "qw",
    0x1260: "b",
    0x1268: "v",
    0x1270: "t",
    0x1278: "ch",
    0x1280: "h",
    0x1288: "hw",
    0x1290: "n",
    0x1298: "ny",
    0x12A0: "",
    0x12A8: "k",
    0x12B0: "kw",
    0x12B8: "h",
    0x12C0: "hw",
    0x12C8: "w",
    0x12D0: "",
    0x12D8: "z",
    0x12E0: "zh",
    0x12E8: "y",
    0x12F0: "d",
    0x12F8: "d",
    0x1300: "j",
    0x1308: "g",
    0x1310: "gw",
    0x1318: "g",
    0x1320: "t",
    0x1328: "ch",
    0x1330: "p",
    0x1338: "ts",
    0x1340: "ts",
    0x1348: "f",
    0x1350: "p",
}
# Vowel-only rows (glottal/pharyngeal): first order is written "a" in Latin (አበበ -> Abebe).
_VOWEL_ROWS = {0x12A0, 0x12D0}
_ETHIOPIC = re.compile(r"[ሀ-፿]")
_ETHIOPIC_PUNCT = str.maketrans({"፡": " ", "።": " ", "፣": " ", "፤": " ", "፥": " ", "፦": " "})


def has_ethiopic(text: str) -> bool:
    return bool(_ETHIOPIC.search(text))


def transliterate_ethiopic(text: str) -> str:
    out: list[str] = []
    for ch in text.translate(_ETHIOPIC_PUNCT):
        cp = ord(ch)
        row = cp & ~0x7
        if 0x1200 <= cp <= 0x1357 and row in _ROWS:
            order = cp - row
            if row in _VOWEL_ROWS:
                out.append("a" if order == 0 else _ORDERS[order] or "e")
            else:
                out.append(_ROWS[row] + _ORDERS[order])
        else:
            out.append(ch)
    return "".join(out)


def normalize(text: str | None) -> str | None:
    """Clean text in its own script. ``None`` for empty input."""
    if text is None:
        return None
    t = unicodedata.normalize("NFKC", str(text)).casefold()
    t = t.translate(_ETHIOPIC_PUNCT)
    t = re.sub(r"[^\w\s]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t or None


def fold(word: str) -> str:
    """Fold common Latin transliteration variants of Amharic/Oromo words."""
    w = word.replace("q", "k").replace("ph", "f").replace("ou", "u").replace("x", "ch")
    w = w.replace("ay", "ai").replace("iy", "i")  # Hayle -> Haile, Mariyam -> Mariam
    w = re.sub(r"(?<=[^aeiou])y(?=[aeiou])", "i", w)  # Maryam -> Mariam
    w = re.sub(r"(.)\1+", r"\1", w)  # doubled letters: Gellan -> Gelan, Abebbe -> Abebe
    w = re.sub(r"e$", "", w) if len(w) > 4 else w  # Tesfaye ~ Tesfay
    w = re.sub(r"y$", "i", w)  # Kality -> Kaliti
    return w


def match_key(text: str | None) -> str | None:
    """Comparable key across scripts and spellings; ``None`` for empty input."""
    t = normalize(text)
    if t is None:
        return None
    if has_ethiopic(t):
        t = normalize(transliterate_ethiopic(t)) or ""
    key = " ".join(fold(w) for w in t.split())
    return key or None


def compact_key(text: str | None) -> str | None:
    """Like ``match_key`` but with spaces removed *before* folding, so compound names match
    however they are split: "Haile Mariam" == "Hailemariam" == "ሃይለ ማርያም"."""
    t = normalize(text)
    if t is None:
        return None
    if has_ethiopic(t):
        t = normalize(transliterate_ethiopic(t)) or ""
    return fold(t.replace(" ", "")) or None
