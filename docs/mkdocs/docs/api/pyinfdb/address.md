# Address comparison keys

Use these helpers for **separate German street and house-number fields**:

```python
from pyinfdb.address import normalize_street_name, normalize_house_number

assert normalize_street_name(" Müller-Str. ") == "muellerstrasse"
assert normalize_house_number("12 A – 14 b") == "12a-14b"
assert normalize_house_number("12 / 1") == "12/1"
```

`normalize_street_name()` normalizes Unicode composition, case, German umlauts
and ß, whitespace, hyphens and terminal `Str.`/`Straße` variants. Other punctuation
and numbers remain. It does not remove a house number from a street field.

`normalize_house_number()` normalizes case, single-letter suffix spacing and
range/slash separator spacing. Ranges are preserved rather than expanded:
`12`, `12a`, `12-14`, `12/14` and `0012` remain different keys.

Both helpers accept strings or `None`; other types raise `TypeError`. Missing
and whitespace-only fields return `None`. A street consisting only of hyphens
also returns `None`. Exclude missing keys before comparing them:

```python
left = normalize_street_name("Müllerstr.")
right = normalize_street_name("Muellerstraße")
assert left is not None and right is not None and left == right
assert normalize_street_name(None) is None
```

Keep original values for display. Equal keys generate candidates and do not
prove address identity: umlauts, ß and hyphens can cause collisions, such as
`Maßeweg` and `Masseweg`. Check municipality, spatial context and ambiguity
before assigning a match. Parse full address lines and multiple addresses into
separate fields first; the helpers do not parse, geocode or perform fuzzy matching.

The `infdb-basedata-ways` tool uses street keys after exact matches. Its fallback
requires one non-null street key across a building's prepared addresses and one
distinct road name for that key in the municipality input. Multiple segments of
the same road name are allowed; conflicting names or addresses prevent fallback.
Run the tool through `main.py`, which generates the temporary key map between
SQL preparation and matching.
