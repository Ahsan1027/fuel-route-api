"""Helpers for matching US place names written in different ways.

The fuel CSV writes "Saint Johns", "Mc Calla", "Mount Vernon"; the US Census writes
"St. Johns", "McCalla", "Mount Vernon city". `normalize_place_name` turns all of
these into the same comparison key.
"""

import re

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}
STATE_NAME_TO_CODE = {name.lower(): code for code, name in US_STATES.items()}

# Census "legal/statistical area" words at the end of a place name ("Tomah city").
# CASE-SENSITIVE on purpose: the Census writes these in lower case ("Webster city"),
# while a capital "City" is part of the real name ("Webster City city" = Webster City, IA).
_CENSUS_SUFFIX = re.compile(
    r"\s+(city and borough|charter township|township|city|town|village|borough|"
    r"municipality|plantation|corporation|gore|grant|location|purchase|precinct|district|"
    r"subarea|CDP|CCD|UT)$"
)
# Consolidated city-county names, e.g. "Nashville-Davidson metropolitan government (balance)".
_BALANCE = re.compile(r"\s*\(balance\)$", re.IGNORECASE)
_GOVERNMENT = re.compile(
    r"\s+(consolidated|metropolitan|unified|metro) government$|\s+urban county$", re.IGNORECASE
)


def normalize_place_name(name: str) -> str:
    """Comparison key: lower case, no punctuation/spaces, common abbreviations unified."""
    s = name.lower().strip()
    s = s.replace(".", "").replace("'", "").replace("-", " ")
    s = re.sub(r"^s\s", "south ", s)          # "S Coffeyville" -> "South Coffeyville"
    s = re.sub(r"\bsainte\b", "ste", s)
    s = re.sub(r"\bsaint\b", "st", s)
    s = re.sub(r"\bmount\b", "mt", s)
    s = re.sub(r"\bfort\b", "ft", s)
    return re.sub(r"\s+", "", s)


def display_name(census_name: str) -> str:
    """Human-friendly name: "Kansas City city" -> "Kansas City" (strips ONE suffix only)."""
    short = _GOVERNMENT.sub("", _BALANCE.sub("", census_name.strip()))
    return _CENSUS_SUFFIX.sub("", short).strip()


def census_name_variants(census_name: str) -> list[tuple[str, int]]:
    """Names a Census place can be called by, as (name, strength).

    strength 0 = the real name, 1 = looser aliases (used only if nothing better exists).
    "Boise City city" -> [("Boise City",0), ("Boise",1)]
    "Nashville-Davidson metropolitan government (balance)" -> [("Nashville-Davidson",0), ("Nashville",1)]
    The raw Census string is NOT a variant: "Webster city" must never match "Webster City".
    """
    clean = display_name(census_name)
    variants = [(clean, 0)]
    if census_name.strip().endswith("township"):     # people write "Monroe Township, NJ"
        variants.append((f"{clean} Township", 0))
    if "-" in clean:                                 # "Athens-Clarke County" -> "Athens"
        variants.append((clean.split("-", 1)[0], 1))
    if clean.lower().endswith(" city"):              # "Boise City" is usually called "Boise"
        variants.append((clean[: -len(" city")], 1))
    seen, out = set(), []
    for name, strength in variants:
        name = name.strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            out.append((name, strength))
    return out
