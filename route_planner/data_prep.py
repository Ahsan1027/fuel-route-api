"""Read and clean the fuel price CSV supplied with the assessment.

Cleaning rules (all verified against the real file):
  * Only US states are kept - the file also contains Canadian provinces (AB, ON, BC, ...).
  * City names are trimmed (1,256 rows have trailing spaces).
  * The same OPIS Truckstop ID can appear several times with different prices
    (597 stations). We keep ONE row per station: its cheapest price, because the
    driver can buy at the best price that station offers.
"""

import csv
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from route_planner.geo_names import US_STATES


@dataclass
class RawStation:
    opis_id: int
    name: str
    address: str
    city: str
    state: str
    rack_id: int | None
    price: Decimal
    price_rows: int = 1  # how many CSV rows this station had


def read_us_stations(csv_path: Path) -> tuple[list[RawStation], dict]:
    """Return (stations, stats). Stations are unique by OPIS ID, US only, cheapest price."""
    stations: dict[int, RawStation] = {}
    stats = {"rows": 0, "non_us_rows": 0, "bad_rows": 0}
    with Path(csv_path).open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            stats["rows"] += 1
            state = (row.get("State") or "").strip().upper()
            if state not in US_STATES:
                stats["non_us_rows"] += 1
                continue
            try:
                opis_id = int(row["OPIS Truckstop ID"].strip())
                price = Decimal(row["Retail Price"].strip())
            except (KeyError, ValueError, ArithmeticError):
                stats["bad_rows"] += 1
                continue
            if price <= 0:
                stats["bad_rows"] += 1
                continue
            rack = (row.get("Rack ID") or "").strip()
            candidate = RawStation(
                opis_id=opis_id,
                name=" ".join((row.get("Truckstop Name") or "").split()),
                address=" ".join((row.get("Address") or "").split()),
                city=" ".join((row.get("City") or "").split()),
                state=state,
                rack_id=int(rack) if rack.isdigit() else None,
                price=price,
            )
            existing = stations.get(opis_id)
            if existing is None:
                stations[opis_id] = candidate
            else:
                candidate.price_rows = existing.price_rows + 1
                if candidate.price < existing.price:
                    stations[opis_id] = candidate
                else:
                    existing.price_rows = candidate.price_rows
    stats["unique_us_stations"] = len(stations)
    return list(stations.values()), stats
