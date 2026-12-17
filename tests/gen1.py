"""Adapter: turns the Dec 16 first-run lead list into engine records.

The first run stored sale-quality findings as free text ("Sale verification").
This parses that text back into the structured fields the Harvester will read
straight from OPM data, so the engine can be scored against the first run.
"""
from __future__ import annotations

import csv
import re
from datetime import date, datetime
from pathlib import Path

from engine.models import Parcel, Sale

FIXTURE = Path(__file__).parent / "fixtures" / "leads.csv"


def _num(x: str) -> float | None:
    x = (x or "").replace(",", "").replace("$", "").strip()
    try:
        return float(x)
    except ValueError:
        return None


def _date(x: str) -> date | None:
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(x.strip(), fmt).date()
        except ValueError:
            pass
    return None


def load() -> list[dict]:
    out = []
    for r in csv.DictReader(open(FIXTURE)):
        v = r["Sale verification"]
        vl = v.lower()
        m = re.search(r"nonuse (\d{2})", v)
        parcel = Parcel(
            parcel_id=r["Lead ID"], town=r["Town"], address=r["Property"],
            owner=r["Owner entity"], owner_mailing=r["Owner mailing"], use=r["Use"],
            vision_model="94", assessment=_num(r["2025 assessment"]) or 0.0,
            bldg_sf=_num(r["Bldg SF"]), year_built=int(_num(r["Year built"]) or 0) or None,
            card_url=r["Assessor card"] or None,
        )
        sd = _date(r["Sale date"])
        sale = None
        if sd and _num(r["Sale price"]):
            sale = Sale(
                parcel_id=parcel.parcel_id, town=parcel.town, sale_date=sd, price=_num(r["Sale price"]),
                source="vision_card" if ("after opm coverage" in vl or "not found in opm" in vl) else "opm",
                nonuse_code=m.group(1) if m else None,
                remarks=" ".join(k for k in ("LOW SELLING PRICE", "NO EXPOSURE", "DISTRESS") if k.lower() in vl),
                parcels_in_deal=2 if ("multi-parcel" in vl or "plottage" in vl) else 1,
                built_after_sale=any(k in vl for k in ("new construction", "new building", "predates building")),
                new_parcel="new parcel" in vl,
            )
        out.append({
            "row": r, "parcel": parcel, "sale": sale, "status": r["Status"],
            "gen1_tax_gap": _num(r["Tax gap / yr"]), "gen1_expected_fee": _num(r["Expected fee"]),
        })
    return out
