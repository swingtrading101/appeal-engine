"""Scorecard vs the Dec 16 first run (Phase 0 gate, offline part).

The live gate (all 7 towns from raw data, new leads found, kill rate < 10%)
runs in CI once the Harvester has network access. These tests pin what can
be checked offline from the first run's own records.
"""
from datetime import date

import pytest

from engine.agents.sale_validator import validate
from engine.agents.underwriter import underwrite
from engine.agents.valuation_analyst import value_parcel
from engine.models import SaleVerdict, ValidatedSale
from tests import gen1

AS_OF = date(2026, 12, 17)
ROWS = gen1.load()


def run(rec):
    p, s = rec["parcel"], rec["sale"]
    vs = validate(s, p, AS_OF, p.assessment / s.price) if s else None
    v = value_parcel(p, vs, comps=[])
    return vs, underwrite(p, v, vs)


def by_status(status):
    return [r for r in ROWS if r["status"] == status]


def test_fixture_has_the_first_run():
    assert len(ROWS) == 78
    assert len(by_status("Qualified")) == 22
    assert len(by_status("Disqualified")) == 20


# First-run "Qualified" leads the Skeptic showed were wrong. The engine must flag these.
GEN1_ERRORS = {
    "FC-028": "OPM sale price equals the assessment to the dollar (data copy, not a market price)",
}


@pytest.mark.parametrize("rec", [r for r in by_status("Qualified") if r["row"]["Lead ID"] not in GEN1_ERRORS],
                         ids=lambda r: r["row"]["Lead ID"])
def test_keeps_every_first_run_qualified_lead(rec):
    vs, lead = run(rec)
    assert vs.verdict is SaleVerdict.CLEAN, vs.reasons
    assert not lead.killed, lead.kill_reasons


@pytest.mark.parametrize("rec", [r for r in by_status("Qualified") if r["row"]["Lead ID"] in GEN1_ERRORS],
                         ids=lambda r: r["row"]["Lead ID"])
def test_flags_first_run_errors(rec):
    vs, _ = run(rec)
    assert vs.verdict is not SaleVerdict.CLEAN


@pytest.mark.parametrize("rec", by_status("Disqualified"), ids=lambda r: r["row"]["Lead ID"])
def test_kills_every_first_run_disqualified_lead_up_front(rec):
    """First run needed a manual pass to catch these; the engine must catch them in code."""
    vs, lead = run(rec)
    assert lead.killed, (vs.verdict if vs else None, rec["row"]["Sale verification"])


@pytest.mark.parametrize("rec", by_status("Qualified"), ids=lambda r: r["row"]["Lead ID"])
def test_tax_gap_matches_first_run_math(rec):
    """With no comps the trend is flat, so the sale method reduces to the first run's formula."""
    _, lead = run(rec)
    assert lead.tax_gap == pytest.approx(rec["gen1_tax_gap"], abs=1.0)


def test_needs_verification_never_marked_clean():
    for rec in by_status("Needs verification"):
        vs, _ = run(rec)
        assert vs.verdict in (SaleVerdict.UNVERIFIED, SaleVerdict.WEAK, SaleVerdict.KILL), rec["row"]["Lead ID"]


def test_weak_evidence_never_marked_clean():
    misses = []
    for rec in by_status("Weak evidence"):
        vs, _ = run(rec)
        if vs.verdict is SaleVerdict.CLEAN:
            misses.append((rec["row"]["Lead ID"], rec["row"]["Sale verification"]))
    # Free-text cases (post-sale renovation, assessment already cut) are the Claude
    # reviewer's job, not the rules'. Rules must catch every coded/keyword case.
    coded = [m for m in misses if any(k in m[1].upper() for k in ("NONUSE", "LOW SELLING", "NO EXPOSURE", "MULTI-PARCEL"))]
    assert not coded, coded


def test_lifetime_value_uses_years_left_in_cycle():
    bpt = next(r for r in by_status("Qualified") if r["row"]["Town"] == "Bridgeport")
    _, lead = run(bpt)
    assert lead.grand_lists_remaining == 5
    assert lead.lifetime_savings == pytest.approx(lead.realistic_savings * 5)
