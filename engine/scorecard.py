"""Compares a run's leads with the Dec 16 first run (Phase 0 gate).

    python -m engine.scorecard data/out/leads-<run>.csv
"""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

from engine.agents.harvester import norm_address

GEN1 = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "leads.csv"


def key(prop: str, town: str) -> str:
    return f"{town}|{norm_address(prop.split(',')[0])}"


def compare(run_csv: str) -> dict:
    gen1 = list(csv.DictReader(open(GEN1)))
    new = list(csv.DictReader(open(run_csv)))
    new_keys = {key(r["Property"], r["Town"]) for r in new}
    gen1_keys = {key(r["Property"], r["Town"]) for r in gen1}
    qualified = [r for r in gen1 if r["Status"] == "Qualified"]
    missed = [r["Lead ID"] + " " + r["Property"] for r in qualified if key(r["Property"], r["Town"]) not in new_keys]
    disq_surfaced = [r["Lead ID"] for r in gen1 if r["Status"] == "Disqualified"
                     and key(r["Property"], r["Town"]) in new_keys]
    return {
        "gen1_qualified_found": f"{len(qualified) - len(missed)}/{len(qualified)}",
        "gen1_qualified_missed": missed,
        "gen1_disqualified_resurfaced": disq_surfaced,
        "new_leads_not_in_gen1": sum(1 for r in new if key(r["Property"], r["Town"]) not in gen1_keys),
        "new_A_tier_not_in_gen1": sum(1 for r in new if r["Tier"] == "A" and key(r["Property"], r["Town"]) not in gen1_keys),
        "leads_total": len(new),
    }


if __name__ == "__main__":
    print(json.dumps(compare(sys.argv[1]), indent=2))
