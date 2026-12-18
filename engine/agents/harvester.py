"""Harvester: pulls public records and turns them into Parcel and Sale records. Pure code.

Field names verified against the live endpoints on Dec 17 2026. If a source renames a
field, check_fields() fails the run loudly instead of producing silent garbage.
"""
from __future__ import annotations

import re
import time
from datetime import date, datetime
from typing import Iterator

import requests

from engine.config import rules, sources, towns
from engine.models import Parcel, Sale

UA = {"User-Agent": "appeal-engine/0.1 (public-records research)"}
CAMA_FIELDS = [
    "OBJECTID", "Town_Name", "Location", "Location_1", "Link", "CAMA_Link", "Parcel_ID", "Owner", "Co_Owner",
    "Mailing_Address", "Mailing_City", "Mailing_State", "Assessed_Total", "Pre_Yr_Assessed_Total",
    "Valuation_Year", "Land_Acres", "State_Use", "State_Use_Description", "Model",
    "Living_Area", "Effective_Area", "Sale_Price", "Sale_Date", "AYB", "CAMA_Collection_Year",
]
OPM_FIELDS = ["serialnumber", "listyear", "daterecorded", "town", "address", "assessedvalue",
              "saleamount", "propertytype", "nonusecode", "remarks", "geo_coordinates"]
OPM_TYPES = ("Commercial", "Industrial", "Apartments")


def _get(url: str, params: dict, tries: int = 4) -> dict | list:
    for i in range(tries):
        resp = requests.get(url, params=params, headers=UA, timeout=60)
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code in (429, 500, 502, 503, 504):
            time.sleep(2 ** i)
            continue
        resp.raise_for_status()
    resp.raise_for_status()
    return {}


def check_fields() -> None:
    """Fail fast if a source dropped or renamed a field the engine depends on."""
    url = sources()["cama_parcels"]["url"].rsplit("/query", 1)[0]
    meta = _get(url, {"f": "json"})
    have = {f["name"] for f in meta.get("fields", [])}
    missing = [f for f in CAMA_FIELDS if f not in have]
    if missing:
        raise RuntimeError(f"CAMA layer is missing fields: {missing}")


# ---------- address matching (OPM sales carry an address, not a parcel id) ----------

_ABBR = {"STREET": "ST", "STR": "ST", "AVENUE": "AVE", "AV": "AVE", "ROAD": "RD", "DRIVE": "DR",
         "BOULEVARD": "BLVD", "LANE": "LN", "PLACE": "PL", "COURT": "CT", "TURNPIKE": "TPKE", "TPK": "TPKE",
         "TNPK": "TPKE", "HIGHWAY": "HWY", "PARKWAY": "PKWY", "TERRACE": "TER", "CIRCLE": "CIR",
         "SQUARE": "SQ", "EXTENSION": "EXT", "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W",
         "MOUNT": "MT", "SAINT": "ST"}


def norm_address(a: str) -> str:
    """Canonical 'NUMBER STREET' key. Ranges ('453-457') keep their first number; units are dropped."""
    a = re.sub(r"[#,.]", " ", (a or "").upper())
    a = re.sub(r"\b(UNIT|STE|SUITE|APT|BLDG|FL|FLOOR)\b.*$", "", a)
    words = a.split()
    num = ""
    if words and re.match(r"^\d", words[0]):
        num = re.match(r"^\d+", words.pop(0)).group(0)
        while words and re.fullmatch(r"(-|&|\d+[A-Z]?|-\d+[A-Z]?)", words[0]) and len(words) > 1:
            words.pop(0)          # trailing parts of a range: "453 - 457"
    words = [_ABBR.get(w, w) for w in words]
    return " ".join(([num] if num else []) + words)


def base_address(a: str) -> str:
    """norm_address without trailing numbers ('453 E MAIN ST 457' -> '453 E MAIN ST').

    Some assessors write a street range as '453 EAST MAIN ST #457'; this key lets it meet
    '453-457 East Main St'. Used only as a fallback when it points at exactly one parcel.
    """
    words = norm_address(a).split()
    while len(words) > 2 and re.fullmatch(r"\d+[A-Z]?", words[-1]):
        words.pop()
    return " ".join(words)


# ---------- CAMA parcels ----------

def _f(x) -> float | None:
    try:
        return float(x) if x not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _cama_date(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return datetime.strptime(s.split()[0], "%m/%d/%Y").date()
    except ValueError:
        return None


def fetch_cama(town_names: list[str], page: int = 2000) -> Iterator[dict]:
    url = sources()["cama_parcels"]["url"]
    models = ",".join(f"'{m}.0'" for m in rules()["commercial_vision_models"])
    town_list = ",".join("'" + t.replace("'", "''") + "'" for t in town_names)
    where = f"Town_Name IN ({town_list}) AND Model IN ({models})"
    offset = 0
    while True:
        data = _get(url, {"where": where, "outFields": ",".join(CAMA_FIELDS), "returnGeometry": "false",
                          "orderByFields": "OBJECTID", "resultOffset": offset, "resultRecordCount": page, "f": "json"})
        feats = data.get("features", [])
        for ft in feats:
            yield ft["attributes"]
        if not data.get("exceededTransferLimit") and len(feats) < page:
            return
        offset += len(feats)


def to_parcel(a: dict) -> Parcel:
    town = towns().get(a["Town_Name"])
    gl = town.grand_list_year if town else int(a.get("Valuation_Year") or 0)
    prior = {}
    if _f(a.get("Pre_Yr_Assessed_Total")):
        prior[gl - 1] = _f(a["Pre_Yr_Assessed_Total"])
    pid = a.get("Link") or a.get("CAMA_Link") or str(a["OBJECTID"])
    card = None
    if town and town.vision_slug and a.get("Link") and " " not in a["Link"]:
        card = f"https://gis.vgsi.com/{town.vision_slug}ct/Parcel.aspx?pid={a['Link']}"
    owner = " & ".join(x for x in (a.get("Owner"), a.get("Co_Owner")) if x)
    return Parcel(
        parcel_id=f"{a['Town_Name']}:{pid}", town=a["Town_Name"], address=(a.get("Location_1") or a.get("Location") or "").strip(),  # some towns fill only one
        owner=owner, owner_mailing=", ".join(x for x in (a.get("Mailing_Address"), a.get("Mailing_City"),
                                                          a.get("Mailing_State")) if x),
        use=a.get("State_Use_Description") or "", vision_model=str(a.get("Model") or "").split(".")[0],
        assessment=_f(a.get("Assessed_Total")) or 0.0,
        bldg_sf=_f(a.get("Effective_Area")) or _f(a.get("Living_Area")),
        land_acres=_f(a.get("Land_Acres")), year_built=int(_f(a.get("AYB")) or 0) or None,
        prior_assessments=prior, card_url=card,
    )


def cama_sale(a: dict, parcel: Parcel) -> Sale | None:
    """The parcel layer carries each parcel's latest sale; it fills the OPM coverage gap."""
    d, p = _cama_date(a.get("Sale_Date")), _f(a.get("Sale_Price"))
    if not d or not p:
        return None
    return Sale(parcel_id=parcel.parcel_id, town=parcel.town, sale_date=d, price=p, source="cama_layer")


# ---------- OPM sales ----------

def fetch_opm(town_names: list[str], since: date, page: int = 5000) -> list[dict]:
    url = sources()["opm_sales"]["url"]
    # No propertytype filter: recent OPM rows often leave it blank, and the first live runs
    # linked only 364 of 3,900 sales. Rows are matched to commercial parcels by address.
    town_list = ",".join("'" + t.replace("'", "''") + "'" for t in town_names)
    where = f"town in ({town_list}) AND daterecorded >= '{since.isoformat()}'"
    rows, offset = [], 0
    while True:
        batch = _get(url, {"$select": ",".join(OPM_FIELDS), "$where": where, "$order": "serialnumber",
                           "$limit": page, "$offset": offset})
        rows += batch
        if len(batch) < page:
            return rows
        offset += page


def _xy(r: dict) -> tuple[float, float] | None:
    g = r.get("geo_coordinates") or {}
    c = g.get("coordinates") if isinstance(g, dict) else None
    return (float(c[0]), float(c[1])) if c and len(c) == 2 else None


def _near(a, b, km: float = 0.5) -> bool:
    if not a or not b:
        return True          # no coordinates: assume the same deal (conservative)
    dx = (a[0] - b[0]) * 83.0     # km per degree of longitude at CT's latitude
    dy = (a[1] - b[1]) * 111.0
    return (dx * dx + dy * dy) ** 0.5 <= km


def opm_sales(rows: list[dict]) -> list[tuple[str, Sale]]:
    """Returns (normalized address key, Sale).

    Multi-parcel deals = same town, date and price AND within 0.5 km. The distance check
    stops two unrelated same-day, same-price sales across town being merged (seen live:
    1936 Main St and 119 Avon St, Stratford, both $362,500 on 12/12/2024).
    """
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault((r["town"], r["daterecorded"][:10], r.get("saleamount")), []).append(r)
    by_day: dict[tuple, list[dict]] = {}
    for r in rows:
        by_day.setdefault((r["town"], r["daterecorded"][:10]), []).append(r)
    out = []
    for r in rows:
        price = _f(r.get("saleamount"))
        if not price:
            continue
        code = (r.get("nonusecode") or "").split(" ")[0] or None
        d = date.fromisoformat(r["daterecorded"][:10])
        s = Sale(parcel_id="", town=r["town"], sale_date=d, price=price, source="opm", nonuse_code=code,
                 remarks=r.get("remarks") or "",
                 parcels_in_deal=sum(1 for o in groups[(r["town"], r["daterecorded"][:10], r.get("saleamount"))]
                                     if _near(_xy(o), _xy(r))),
                 same_day_neighbors=sum(1 for o in by_day[(r["town"], r["daterecorded"][:10])]
                                        if o is not r and o.get("saleamount") != r.get("saleamount")
                                        and _xy(o) and _xy(r) and _near(_xy(o), _xy(r), 0.3)
                                        and (_f(o.get("saleamount")) or 0) >= 1_000_000))
        out.append((f"{r['town']}|{r.get('address') or ''}", s))
    return out


def attach_sales(parcels: list[Parcel], cama_rows: dict[str, dict], opm: list[tuple[str, Sale]]) -> dict[str, list[Sale]]:
    """Links sales to parcels: OPM by address, plus the parcel layer's own latest sale.

    When both sources report the same sale (same date within 45 days, same price), the OPM
    record wins because it carries the non-use code and remarks.
    """
    by_addr = {f"{p.town}|{norm_address(p.address)}": p for p in parcels}
    base_hits: dict[str, list[Parcel]] = {}
    for p in parcels:
        base_hits.setdefault(f"{p.town}|{base_address(p.address)}", []).append(p)
    by_base = {k: v[0] for k, v in base_hits.items() if len(v) == 1}
    sales: dict[str, list[Sale]] = {p.parcel_id: [] for p in parcels}
    for key, s in opm:
        town, addr = key.split("|", 1)
        p = by_addr.get(f"{town}|{norm_address(addr)}") or by_base.get(f"{town}|{base_address(addr)}")
        if p:
            s.parcel_id = p.parcel_id
            sales[p.parcel_id].append(s)
    for p in parcels:
        cs = cama_sale(cama_rows[p.parcel_id], p) if p.parcel_id in cama_rows else None
        if cs and not any(abs((o.sale_date - cs.sale_date).days) <= 45 and abs(o.price - cs.price) < 1
                          for o in sales[p.parcel_id]):
            sales[p.parcel_id].append(cs)
    for lst in sales.values():
        lst.sort(key=lambda s: s.sale_date, reverse=True)
    return sales
