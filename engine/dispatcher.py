"""Dispatcher: runs the crews in order for a set of towns and writes the run's outputs.

    python -m engine.dispatcher --towns Bridgeport Fairfield ... [--llm] [--cap 25]
"""
from __future__ import annotations

import argparse
import sys
import csv
import json
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from engine import llm
from engine.agents import coach, harvester
from engine.agents.sale_validator import is_exempt_owner, needs_llm_review, validate
from engine.agents.underwriter import underwrite
from engine.agents.valuation_analyst import CompSale, value_parcel
from engine.config import rules, towns
from engine.models import Lead, Parcel, Sale, SaleVerdict, ValidatedSale
from engine.warehouse import Warehouse

OUT = Path("data/out")


def pick_sale(p: Parcel, sales: list[Sale], as_of: date, meter: llm.Meter | None) -> ValidatedSale | None:
    """Newest sale that isn't killed; otherwise the newest sale (kept for the record)."""
    first = None
    for s in sales:
        v = validate(s, p, as_of, p.assessment / s.price if s.price else None)
        if meter and needs_llm_review(v):
            rv = llm.review_sale(meter, f"Use: {p.use}\nOwner: {p.owner}\nSale: {s.sale_date} ${s.price:,.0f}"
                                        f"\nNon-use code: {s.nonuse_code}\nRemarks: {s.remarks}")
            v = ValidatedSale(s, SaleVerdict(rv.verdict), v.reasons + [f"Claude: {rv.reason}"])
        first = first or v
        if v.verdict is not SaleVerdict.KILL:
            return v
    return first


def run(town_names: list[str], as_of: date, use_llm: bool = False, cap: float = 25.0,
        use_skeptic: bool = False) -> dict:
    run_id = datetime.utcnow().strftime("%Y%m%d-%H%M") + "-" + uuid.uuid4().hex[:4]
    started = datetime.utcnow().isoformat()
    meter = llm.Meter(cap) if use_llm and llm.enabled() else None
    wh = Warehouse()
    unknown = [t for t in town_names if t not in towns()]
    if unknown:
        raise SystemExit(f"no config for towns: {unknown} (Town Scout must add them first)")

    harvester.check_fields()
    cama = list(harvester.fetch_cama(town_names))
    parcels = [harvester.to_parcel(a) for a in cama]
    cama_by_id = {p.parcel_id: a for p, a in zip(parcels, cama)}
    since = as_of - timedelta(days=365 * rules()["max_sale_age_years"])
    opm_rows = harvester.fetch_opm(town_names, since)
    opm = harvester.opm_sales(opm_rows)
    sales = harvester.attach_sales(parcels, cama_by_id, opm)

    today = as_of.isoformat()
    changed = sum(wh.upsert_parcel(p, today) for p in parcels)
    for lst in sales.values():
        for s in lst:
            wh.add_sale(s)

    chosen = {p.parcel_id: pick_sale(p, sales[p.parcel_id], as_of, meter) for p in parcels}
    comps = [CompSale(p, chosen[p.parcel_id]) for p in parcels if chosen[p.parcel_id]]

    leads: list[Lead] = []
    exempt = 0
    for p in parcels:
        if is_exempt_owner(p.owner):
            exempt += 1                   # churches, municipal, housing authority: never candidates
            continue
        vs = chosen[p.parcel_id]
        v = value_parcel(p, vs, comps)
        if v.agreeing_methods == 0:
            continue                      # nothing says over-assessed: not a candidate
        lead = underwrite(p, v, vs)
        wh.add_lead(run_id, lead)
        leads.append(lead)

    audited, skeptic_kills, skeptic_down, auth_error = 0, 0, 0, None
    if use_skeptic and llm.enabled():
        meter = meter or llm.Meter(cap)
        from engine.agents import skeptic
        for l in skeptic.pick_for_review([l for l in leads if not l.killed]):
            try:
                a = skeptic.audit(meter, l)
            except llm.BudgetExceeded as e:
                print(f"Skeptic stopped: {e}", file=sys.stderr)
                break
            except Exception as e:                      # surface auth/config problems once, loudly
                auth_error = f"{type(e).__name__}: {e}"
                print(f"Skeptic failed: {auth_error}", file=sys.stderr)
                break
            audited += 1
            skeptic_kills += a.verdict == "kill"
            skeptic_down += a.verdict == "downgrade"
            skeptic.apply(l, a)
            wh.add_lead(run_id, l)

    live = sorted((l for l in leads if not l.killed), key=lambda l: -l.score)
    write_csv(OUT / f"leads-{run_id}.csv", live)
    write_csv(OUT / f"killed-{run_id}.csv", [l for l in leads if l.killed])
    cuts = coach.mid_cycle_cuts(parcels)

    summary = {
        "run_id": run_id, "towns": town_names, "parcels": len(parcels), "parcels_changed": changed, "exempt_skipped": exempt,
        "sales_linked": sum(len(v) for v in sales.values()),
        "opm_rows": len(opm_rows), "opm_linked": sum(1 for _, s in opm if s.parcel_id),
        "sale_sources": {src: sum(1 for v in sales.values() for s in v if s.source == src) for src in ("opm", "cama_layer")}, "candidates": len(leads), "leads": len(live),
        "killed_by_rules": len(leads) - len(live) - skeptic_kills,
        "tiers": {t: sum(1 for l in live if l.tier == t) for t in "ABC"},
        "no_sale_leads": sum(1 for l in live if not l.sale or l.sale.verdict is SaleVerdict.KILL),
        "lifetime_savings_pool": round(sum(l.lifetime_savings for l in live)),
        "expected_fee_pool": round(sum(l.expected_fee for l in live)),
        "top_kill_reasons": __import__("collections").Counter(
            r.split(":")[0].split(" (")[0] for l in leads if l.killed for r in l.kill_reasons[:1]).most_common(8),
        "skeptic": {"reviewed": audited, "killed": skeptic_kills, "downgraded": skeptic_down,
                    "kill_rate": round(skeptic_kills / audited, 3) if audited else None, "error": auth_error},
        "api_cost_usd": round(meter.spent, 2) if meter else 0.0,
        "coach_mid_cycle_cuts": {f"{k[0]}/{k[1]}": v for k, v in cuts.items()},
    }
    wh.log_run(run_id=run_id, started_at=started, finished_at=datetime.utcnow().isoformat(),
               towns=",".join(town_names), parcels=len(parcels), sales=summary["sales_linked"],
               leads=len(live), killed=summary["killed_by_rules"], api_cost_usd=summary["api_cost_usd"],
               notes=json.dumps(summary["tiers"]))
    wh.commit()
    (OUT / f"summary-{run_id}.json").write_text(json.dumps(summary, indent=2))
    return summary


COLUMNS = ["Lead ID", "Property", "Town", "Use", "Owner entity", "Owner mailing", "Tier", "Score",
           "Lane", "2025 assessment", "Market value", "Methods agreeing", "% over-assessed",
           "Sale price", "Sale date", "Sale evidence", "Tax gap / yr", "Realistic savings / yr",
           "Grand lists left", "Lifetime savings", "Fee @30% (yr 1)", "Win odds", "Expected fee",
           "Filing deadline", "Assessor card", "Flags", "Kill reasons", "Method notes"]


def row(l: Lead) -> list:
    s = l.sale.sale if l.sale else None
    return [l.parcel.parcel_id, f"{l.parcel.address}, {l.parcel.town}", l.parcel.town, l.parcel.use,
            l.parcel.owner, l.parcel.owner_mailing, l.tier, l.score, l.lane, round(l.parcel.assessment),
            round(l.market_value_used or 0), l.valuation.agreeing_methods, round(l.over_assessment, 3),
            round(s.price) if s else "", s.sale_date.isoformat() if s else "",
            l.sale.verdict.value if l.sale else "none", round(l.tax_gap), round(l.realistic_savings),
            l.grand_lists_remaining, round(l.lifetime_savings), round(l.fee_year_one), l.win_odds,
            round(l.expected_fee), l.deadline.isoformat(), l.parcel.card_url or "", "; ".join(l.flags),
            "; ".join(l.kill_reasons), " | ".join(f"{m.method}: {m.note}" for m in l.valuation.methods)]


def write_csv(path: Path, leads: list[Lead]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLUMNS)
        w.writerows(row(l) for l in leads)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--towns", nargs="+", default=list(towns()))
    ap.add_argument("--as-of", default=date.today().isoformat())
    ap.add_argument("--llm", action="store_true", help="let Claude review sales the rules can't settle")
    ap.add_argument("--skeptic", action="store_true", help="Opus audit of A, sale-backed B and a 10%% sample")
    ap.add_argument("--cap", type=float, default=25.0, help="API spend cap for this run, USD")
    a = ap.parse_args()
    print(json.dumps(run(a.towns, date.fromisoformat(a.as_of), a.llm, a.cap, a.skeptic), indent=2))


if __name__ == "__main__":
    main()
