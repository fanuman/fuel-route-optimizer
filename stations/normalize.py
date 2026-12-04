"""Turn place names into a canonical form so "St. Louis", "ST LOUIS" and
"Saint Louis" all match. Pure Python, no Django."""

import re
import unicodedata

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii",
    "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming",
}
STATE_BY_NAME = {name.upper(): code for code, name in US_STATES.items()}

# Only applied to the city part of a location; states are parsed separately,
# so "MT" (Montana) and "ST" never reach this map as states.
_TOKEN_MAP = {"ST": "SAINT", "STE": "SAINTE", "FT": "FORT", "MT": "MOUNT", "PT": "POINT"}

# Census place names end with a lowercase legal description: "Big Cabin town",
# "Indianapolis city (balance)", "Anchorage municipality", "Paradise CDP".
# Matching is case-sensitive and strips ONE suffix, so the "City" in
# "Oklahoma City city" survives.
_BALANCE = re.compile(r"\s+\(balance\)$")
_GAZ_SUFFIX = re.compile(
    r"\s+(city and borough|consolidated government|metropolitan government|"
    r"metro government|unified government|urban county|city|town|village|"
    r"borough|CDP|municipality|comunidad|zona urbana|corporation|plantation)$"
)


def normalize_place(name: str) -> str:
    # "Cañon City" -> "Canon City" (Census uses accents, the price list doesn't).
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = s.upper().replace("&", " AND ")
    s = re.sub(r"[.'`’]", "", s)
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    s = re.sub(r"\bMC\s+", "MC", s)  # "Mc Dermitt" -> "MCDERMITT"
    tokens = [_TOKEN_MAP.get(t, t) for t in s.split()]
    return " ".join(tokens)


def strip_gazetteer_suffix(name: str) -> str:
    name = _BALANCE.sub("", name.strip())
    return _GAZ_SUFFIX.sub("", name, count=1).strip()


def parse_state(text: str) -> str | None:
    """'TX', 'tx', 'Texas' -> 'TX'. Returns None when not a US state."""
    t = text.strip().upper().rstrip(".")
    if t in US_STATES:
        return t
    return STATE_BY_NAME.get(t)
