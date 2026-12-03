"""Pseudonymisation and normalisation of personal data.

Tokens are keyed HMAC-SHA256: the same input always gives the same token (so analysts can
count and join), but without the key the input can't be recovered or brute-forced from
a list of names or phone numbers. Every token has a *domain* (e.g. ``patient``, ``mrn``,
``user``), so the same raw value never produces the same token in two different contexts.

Rotating the key changes every token. Keep the key in a secrets manager, never in the repo.
"""

from __future__ import annotations

import hashlib
import hmac
import re

from ethhealth.common.text import normalize
from ethhealth.silver.engine import SilverConfigError

_TOKEN_LEN = 32  # hex chars = 128 bits


class MissingKeyError(SilverConfigError):
    pass


class Pseudonymizer:
    def __init__(self, key: str | bytes | None) -> None:
        if not key:
            raise MissingKeyError(
                "ETHHEALTH_PII_HMAC_KEY is not set; Silver will not process personal data "
                "without it (generate one with: openssl rand -hex 32)"
            )
        self._key = key.encode("utf-8") if isinstance(key, str) else key
        if len(self._key) < 16:
            raise MissingKeyError("ETHHEALTH_PII_HMAC_KEY must be at least 16 characters")
        lowered = self._key.lower()
        if any(p in lowered for p in (b"generate", b"change-me", b"changeme", b"example")):
            raise MissingKeyError(
                "ETHHEALTH_PII_HMAC_KEY is still a placeholder; set a real secret "
                "(openssl rand -hex 32)"
            )

    def token(self, domain: str, *parts: object) -> str | None:
        """Token for the given parts, or ``None`` if every part is empty."""
        values = ["" if p is None else str(p).strip() for p in parts]
        if not any(values):
            return None
        msg = "\x1f".join([domain, *values]).encode("utf-8")
        return hmac.new(self._key, msg, hashlib.sha256).hexdigest()[:_TOKEN_LEN]


_SEX = {
    "m": "M",
    "male": "M",
    "man": "M",
    "ወንድ": "M",
    "wend": "M",
    "f": "F",
    "female": "F",
    "woman": "F",
    "ሴት": "F",
    "set": "F",
}


def normalize_sex(value: object) -> str | None:
    if value is None:
        return None
    return _SEX.get(str(value).strip().casefold())


# Ethiopian numbers: +251 then 9 digits. Mobile start with 9 (Ethio Telecom) or 7 (Safaricom);
# fixed lines start with an area code (11 Addis Ababa, 22, 25, 33, 34, 46, 47, 57, 58).
_VALID_FIRST = set("1234579")


def normalize_phone(value: object) -> str | None:
    """Return E.164 (``+2519XXXXXXXX``) for an Ethiopian number, else ``None``."""
    if value is None:
        return None
    digits = re.sub(r"\D", "", str(value))
    if digits.startswith("00251"):
        digits = digits[5:]
    elif digits.startswith("251"):
        digits = digits[3:]
    elif digits.startswith("0"):
        digits = digits[1:]
    if len(digits) != 9 or digits[0] not in _VALID_FIRST:
        return None
    return f"+251{digits}"


def normalize_kebele(value: object) -> str | None:
    """'Kebele 03', 'kebele-3', 'Keb. 3' -> 'kebele 3'. Other names are just normalised."""
    t = normalize(None if value is None else str(value))
    if t is None:
        return None
    t = re.sub(r"\bkeb(ele)?\b", "kebele", t)
    return re.sub(r"\b0+(\d)", r"\1", t)
