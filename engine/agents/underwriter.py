"""Underwriter: turns a valuation into money, a lane, a deadline and a tier. Pure code."""
from __future__ import annotations

import math

from engine.agents.sale_validator import SKEPTIC_CHECK, is_exempt_owner
from engine.config import rules, towns
from engine.models import Lead, Parcel, SaleVerdict, ValidatedSale, Valuation

MIN_OVER = 0.10
NO_SALE_MIN_OVER = 0.20   # comps-only leads need a wider margin


def evidence_strength(v: Valuation, vsale: ValidatedSale | None) -> str:
    sale_v = vsale.verdict if vsale else None
    if sale_v is SaleVerdict.CLEAN:
        level = "strong"
    elif sale_v is SaleVerdict.UNVERIFIED or v.agreeing_methods >= 2:
        level = "moderate"
    else:
        level = "weak"
    if v.agreeing_methods >= 3 and level != "strong":   # three methods agreeing earns a step up
        level = "moderate" if level == "weak" else "strong"
    return level


def underwrite(parcel: Parcel, v: Valuation, vsale: ValidatedSale | None, reach: float = 10.0) -> Lead:
    """reach: 0-15 owner reachability from Owner Intel (default mid until Phase 2)."""
    town = towns()[parcel.town]
    uw = rules()["underwriting"]

    # Money is computed against the strongest single value, not the blend, so a clean
    # sale is never diluted by weaker methods.
    sale_m = next(m for m in v.methods if m.method == "sale")
    mv = sale_m.market_value if (vsale and vsale.verdict is SaleVerdict.CLEAN) else v.market_value

    kill: list[str] = []
    if is_exempt_owner(parcel.owner):
        kill.append("owner looks tax-exempt")
    if vsale and vsale.verdict is SaleVerdict.KILL and v.agreeing_methods < 2:
        kill.append("only evidence is a non-arm's-length sale: " + "; ".join(vsale.reasons[:2]))
    if mv is None:
        kill.append("no method could value the parcel")

    over = parcel.assessment / (town.assessment_ratio * mv) - 1 if mv else 0.0
    if mv and over < MIN_OVER:
        kill.append(f"over-assessment {over:.0%} is under the {MIN_OVER:.0%} floor")
    has_sale = vsale is not None and vsale.verdict is not SaleVerdict.KILL
    if not has_sale and mv and over < NO_SALE_MIN_OVER:
        kill.append(f"no usable sale and comps show only {over:.0%} over (need {NO_SALE_MIN_OVER:.0%})")

    gap = max(0.0, parcel.assessment - town.assessment_ratio * (mv or parcel.assessment)) * town.mill_rate / 1000
    realistic = gap * uw["savings_haircut"]
    gls = town.grand_lists_remaining
    lifetime = realistic * gls
    fee1 = realistic * uw["fee_rate"]
    strength = evidence_strength(v, vsale)
    odds = uw["win_odds"][strength]
    expected = fee1 * odds
    baa = parcel.assessment <= town.court_only_threshold
    lane = "BAA must hear (<= $1M)" if baa else "Court likely (> $1M, attorney)"

    flags: list[str] = []
    score = (
        (25 if baa else 10)
        + {"strong": 25, "moderate": 15, "weak": 8}[strength]
        + min(25.0, 25 * math.log10(1 + lifetime / 1000) / math.log10(51))   # $50k lifetime = full marks
        + min(10, 5 * max(0, v.agreeing_methods - 1))
        + max(0.0, min(15.0, reach))
    )
    tiers = uw["tiers"]
    tier = "A" if score >= tiers["A"] else "B" if score >= tiers["B"] else "C"
    if tier == "A" and v.agreeing_methods < 2:
        tier = "B"                                   # A needs a sale and comps that agree
        flags.append("one method only: capped at B")
    if not has_sale and tier == "A":
        tier = "B"                                   # comps-only leads need the Skeptic before A
        flags.append("comps-only lead: capped at B until the Skeptic reviews it")
    if vsale and vsale.verdict is SaleVerdict.WEAK and tier == "A":
        tier = "B"
        flags.append("weak sale evidence: capped at B")

    if vsale and vsale.verdict is not SaleVerdict.CLEAN:
        flags += vsale.reasons
    elif vsale:
        flags += [x for x in vsale.reasons if x.startswith(SKEPTIC_CHECK)]
    if town.valuation_date.year < 2025:
        flags.append(f"{town.name} reval {town.last_reval}: sale evidence is time-adjusted, weaker")

    return Lead(
        parcel=parcel, valuation=v, sale=vsale, market_value_used=mv, over_assessment=over, tax_gap=gap,
        realistic_savings=realistic, grand_lists_remaining=gls, lifetime_savings=lifetime,
        fee_year_one=fee1, win_odds=odds, expected_fee=expected, lane=lane,
        deadline=town.baa_deadline, score=round(score, 1), tier=tier if not kill else "X",
        flags=flags, killed=bool(kill), kill_reasons=kill,
    )
