"""Comparison keys for separate German street and house-number fields.

Keep source values for display. These lossy keys generate match candidates,
not proof of address identity: also check municipality and spatial context.
Full address lines and lists must be parsed into separate fields first.
"""

import re
import unicodedata
from typing import Optional


_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue"})
_DASHES = str.maketrans({char: "-" for char in "‐‑‒–—−"})


def _normalize_text(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("Address fields must be strings or None")
    value = unicodedata.normalize("NFC", value).casefold().translate(_UMLAUTS).translate(_DASHES)
    return " ".join(value.split()) or None


def normalize_street_name(value: Optional[str]) -> Optional[str]:
    """Normalize case, German umlauts/ß, spaces, hyphens and terminal Str.

    For example, ``' Müller-Str. '`` becomes ``'muellerstrasse'``.
    Hyphens become spaces; terminal Straße/strasse/Str. is joined to its
    preceding word. Other punctuation and numbers are preserved. No house
    number is inferred or removed (e.g. ``'Straße des 17. Juni'``).
    None and whitespace-only inputs return None and must not be matched.
    """
    value = _normalize_text(value)
    if value is None:
        return None
    value = " ".join(value.replace("-", " ").split())
    if not value:
        return None
    value = re.sub(r"(?:strasse|str\.|(?<!\w)str)$", "strasse", value)
    return re.sub(r"\s+strasse$", "strasse", value)


def normalize_house_number(value: Optional[str]) -> Optional[str]:
    """Normalize suffix case/spacing and range or slash separator spacing.

    ``'12 A – 14 b'`` becomes ``'12a-14b'``; ``'12 / 1'`` becomes ``'12/1'``.
    Ranges, suffixes, slash notation and leading zeros retain their meaning:
    a range is not expanded and never equated with a single house number.
    Only single ASCII-letter suffixes are joined to a preceding digit.
    None and whitespace-only inputs return None and must not be matched.
    """
    value = _normalize_text(value)
    if value is None:
        return None
    value = re.sub(r"(?<=\d)\s+(?=[a-z]\b)", "", value)
    return re.sub(r"\s*([/-])\s*", r"\1", value)
