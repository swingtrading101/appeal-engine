"""Lead warehouse: SQLite history of every parcel, sale, valuation and lead per run."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path

from engine.models import Lead, Parcel, Sale

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, started_at TEXT, finished_at TEXT, towns TEXT,
  parcels INTEGER, sales INTEGER, leads INTEGER, killed INTEGER, api_cost_usd REAL, notes TEXT);
CREATE TABLE IF NOT EXISTS parcels (
  parcel_id TEXT PRIMARY KEY, town TEXT, address TEXT, owner TEXT, owner_mailing TEXT, use TEXT,
  vision_model TEXT, assessment REAL, bldg_sf REAL, land_acres REAL, year_built INTEGER,
  prior_assessments TEXT, card_url TEXT, first_seen TEXT, last_seen TEXT, fingerprint TEXT);
CREATE TABLE IF NOT EXISTS sales (
  parcel_id TEXT, town TEXT, sale_date TEXT, price REAL, source TEXT, nonuse_code TEXT, remarks TEXT,
  parcels_in_deal INTEGER, PRIMARY KEY (parcel_id, sale_date, price, source));
CREATE TABLE IF NOT EXISTS leads (
  run_id TEXT, parcel_id TEXT, tier TEXT, score REAL, killed INTEGER, over_assessment REAL,
  market_value REAL, agreeing_methods INTEGER, tax_gap REAL, realistic_savings REAL,
  lifetime_savings REAL, expected_fee REAL, lane TEXT, flags TEXT, kill_reasons TEXT, methods TEXT,
  PRIMARY KEY (run_id, parcel_id));
"""


def _json(o) -> str:
    return json.dumps(o, default=lambda x: x.isoformat() if isinstance(x, (date, datetime)) else str(x))


class Warehouse:
    def __init__(self, path: str | Path = "data/warehouse.sqlite"):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)

    def upsert_parcel(self, p: Parcel, today: str) -> bool:
        """Returns True if the parcel is new or changed since the last run."""
        fp = _json([p.assessment, p.owner, p.use, p.bldg_sf])
        row = self.db.execute("SELECT fingerprint FROM parcels WHERE parcel_id=?", (p.parcel_id,)).fetchone()
        self.db.execute(
            """INSERT INTO parcels VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(parcel_id) DO UPDATE SET town=excluded.town, address=excluded.address,
               owner=excluded.owner, owner_mailing=excluded.owner_mailing, use=excluded.use,
               vision_model=excluded.vision_model, assessment=excluded.assessment, bldg_sf=excluded.bldg_sf,
               land_acres=excluded.land_acres, year_built=excluded.year_built,
               prior_assessments=excluded.prior_assessments, card_url=excluded.card_url,
               last_seen=excluded.last_seen, fingerprint=excluded.fingerprint""",
            (p.parcel_id, p.town, p.address, p.owner, p.owner_mailing, p.use, p.vision_model, p.assessment,
             p.bldg_sf, p.land_acres, p.year_built, _json(p.prior_assessments), p.card_url, today, today, fp))
        return row is None or row[0] != fp

    def add_sale(self, s: Sale) -> bool:
        cur = self.db.execute("INSERT OR IGNORE INTO sales VALUES (?,?,?,?,?,?,?,?)",
                              (s.parcel_id, s.town, s.sale_date.isoformat(), s.price, s.source,
                               s.nonuse_code, s.remarks, s.parcels_in_deal))
        return cur.rowcount == 1

    def add_lead(self, run_id: str, l: Lead) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO leads VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (run_id, l.parcel.parcel_id, l.tier, l.score, int(l.killed), l.over_assessment,
             l.valuation.market_value, l.valuation.agreeing_methods, l.tax_gap, l.realistic_savings,
             l.lifetime_savings, l.expected_fee, l.lane, _json(l.flags), _json(l.kill_reasons),
             _json([asdict(m) for m in l.valuation.methods])))

    def log_run(self, **kw) -> None:
        cols = ",".join(kw)
        self.db.execute(f"INSERT OR REPLACE INTO runs ({cols}) VALUES ({','.join('?' * len(kw))})", tuple(kw.values()))

    def commit(self) -> None:
        self.db.commit()
