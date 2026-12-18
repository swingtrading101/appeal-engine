"""Sale Validator: decides whether a sale is usable evidence of market value.

Deterministic rules run first and settle most sales. Only sales the rules
can't settle (ambiguous remarks, related-looking parties) go to Claude, and
Claude can only move a sale between CLEAN / WEAK / UNVERIFIED, never revive a KILL.
"""
from __future__ import annotations

from datetime import date

from engine.config import rules
from engine.models import Parcel, Sale, SaleVerdict, ValidatedSale

SKEPTIC_CHECK = "Skeptic check: "

# OPM coverage end date at the last pull; sales after it come from other sources.
OPM_COVERAGE_END = date(2025, 9, 30)


def is_exempt_owner(owner: str) -> bool:
    o = owner.lower()
    return any(k in o for k in rules()["exempt_owner_keywords"])


def is_going_concern_use(use: str) -> bool:
    u = use.lower()
    return any(k in u for k in rules()["going_concern_uses"])


def validate(sale: Sale, parcel: Parcel, as_of: date, implied_ratio: float | None = None) -> ValidatedSale:
    """Classify one sale. implied_ratio = assessment / sale price, used for sanity checks."""
    r = rules()
    kill: list[str] = []
    weak: list[str] = []
    unverified: list[str] = []

    code = (sale.nonuse_code or "").zfill(2) if sale.nonuse_code else None
    if code and code in r["kill_nonuse_codes"]:
        kill.append(f"OPM non-use {code}: {r['kill_nonuse_codes'][code]}")
    for flag in r["kill_remarks"]:
        if flag in sale.remarks.upper():
            kill.append(f"OPM remark: {flag}")
    if sale.parcels_in_deal > 1:
        kill.append(f"multi-parcel deal ({sale.parcels_in_deal} parcels); price not separable")
    if sale.built_after_sale:
        kill.append("building completed after the sale; sale was land or shell")
    if sale.new_parcel:
        kill.append("parcel created or reconfigured after the sale")
    if is_exempt_owner(parcel.owner):
        kill.append("owner looks tax-exempt")
    if sale.price < r["min_sale_price"]:
        kill.append(f"sale under ${r['min_sale_price']:,}")
    age_years = (as_of - sale.sale_date).days / 365.25
    if age_years > r["max_sale_age_years"]:
        kill.append(f"sale is {age_years:.1f} years old")

    if code and code in r["weak_nonuse_codes"]:
        weak.append(f"OPM non-use {code}: {r['weak_nonuse_codes'][code]}")
    remarks = sale.remarks.upper()
    for flag in r["weak_remarks"]:
        if flag in remarks:
            weak.append(f"OPM remark: {flag}")

    if sale.same_day_neighbors and sale.price >= 1_000_000:
        # Seen live: 680 and 750 Washington Blvd, Stamford, sold together with allocated prices.
        unverified.append(f"possible portfolio deal: {sale.same_day_neighbors} nearby sale(s) the same day; "
                          "price may be an allocation")
    if parcel.assessment and (abs(sale.price - parcel.assessment) / parcel.assessment < 0.005
                              or abs(sale.price - parcel.assessment / 0.70) / (parcel.assessment / 0.70) < 0.005):
        unverified.append("sale price equals the assessed or appraised value; likely a data copy, not a market price")
    if sale.source != "opm":
        unverified.append(f"sale from {sale.source}, not OPM-verified; pull deed")
    # An extreme gap on an otherwise clean sale is not downgraded; it is routed to the Skeptic.
    caution: list[str] = []
    if is_going_concern_use(parcel.use):
        # Business value inflates the price, so the real-estate gap is if anything larger;
        # but a board may discount the sale. Flag it, don't downgrade it.
        caution.append(SKEPTIC_CHECK + f"{parcel.use}: price may include business value; isolate real estate")
    if implied_ratio is not None and implied_ratio > 0.70 * (1 + r["implausible_over_assessment"]):
        caution.append(SKEPTIC_CHECK + "apparent over-assessment above 100%; rule out a partial or bundled deal")

    if kill:
        return ValidatedSale(sale, SaleVerdict.KILL, kill + weak + unverified + caution)
    if weak:
        return ValidatedSale(sale, SaleVerdict.WEAK, weak + unverified + caution)
    if unverified:
        return ValidatedSale(sale, SaleVerdict.UNVERIFIED, unverified + caution)
    return ValidatedSale(sale, SaleVerdict.CLEAN, ["OPM clean, no non-use code"] + caution)


def needs_llm_review(v: ValidatedSale) -> bool:
    """Sales the rules can't settle: free-text remarks the keyword list doesn't cover."""
    if v.verdict is SaleVerdict.KILL:
        return False
    return bool(v.sale.remarks.strip()) and not any(r.startswith("OPM remark") for r in v.reasons)
