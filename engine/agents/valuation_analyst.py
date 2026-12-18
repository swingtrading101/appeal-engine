"""Valuation Analyst: values a parcel four independent ways.

1. sale        - the parcel's own sale, time-adjusted to the town's valuation date
2. ratio_study - the parcel's assessment ratio vs its town's real median ratio for its use
3. comps       - median adjusted $/SF of clean sales of similar use, size and age in town
4. income      - NOI / cap rate from market rent ranges (low confidence until sourced)

All math is deterministic. Claude is used only to pick comps when the
automatic filters leave too few (see needs_llm_comp_selection).
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import date
from functools import lru_cache

from engine.agents.sale_validator import is_going_concern_use
from engine.config import Town, _load, towns
from engine.models import MethodResult, Parcel, SaleVerdict, ValidatedSale, Valuation

OVER_THRESHOLD = 0.10      # a method "says over-assessed" at 10%+ over
MIN_COMPS = 3
SALE_CONFIDENCE = {SaleVerdict.CLEAN: 0.9, SaleVerdict.UNVERIFIED: 0.6, SaleVerdict.WEAK: 0.4}


def use_group(use: str) -> str:
    u = use.lower()
    if any(k in u for k in ("apartment", "residential", "condo")) and "office" not in u and "retail" not in u:
        return "apartments"
    if any(k in u for k in ("industrial", "warehouse", "garage", "shop", "manufactur")):
        return "industrial"
    if "office" in u:
        return "office"
    if any(k in u for k in ("mixed", "/")):
        return "mixed"
    return "retail"


@dataclass
class CompSale:
    parcel: Parcel
    vsale: ValidatedSale

    @property
    def usable(self) -> bool:
        # Going-concern sales (hotels, gas marts...) carry business value and would inflate comp $/SF.
        return (self.vsale.verdict is SaleVerdict.CLEAN and bool(self.parcel.bldg_sf)
                and not is_going_concern_use(self.parcel.use))


def years_between(a: date, b: date) -> float:
    return (b - a).days / 365.25


def town_trend(comps: list[CompSale], town: str, group: str | None = None) -> float:
    """Annual % change in sale $/SF for a town (optionally one use group), clamped to +/-10%.

    Least-squares slope of log($/SF) on sale year. Returns 0 with fewer than 20 sales: small
    samples produce noise that would swamp the adjustment (the first live run saw +10%/-5%).
    """
    import math

    pts = [
        (c.vsale.sale.sale_date.year + c.vsale.sale.sale_date.timetuple().tm_yday / 365.25,
         math.log(c.vsale.sale.price / c.parcel.bldg_sf))
        for c in comps
        if c.usable and c.parcel.town == town and (group is None or use_group(c.parcel.use) == group)
    ]
    if len(pts) < 20:
        return 0.0
    xs, ys = zip(*pts)
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    if den == 0:
        return 0.0
    slope = sum((x - mx) * (y - my) for x, y in pts) / den
    return max(-0.04, min(0.04, math.exp(slope) - 1))


def time_adjust(price: float, sale_date: date, valuation_date: date, annual_trend: float) -> float:
    """Move a sale price back (or forward) to the valuation date at the town's trend."""
    return price / ((1 + annual_trend) ** years_between(valuation_date, sale_date))


def sale_method(parcel: Parcel, vsale: ValidatedSale | None, town: Town, trend: float) -> MethodResult:
    if vsale is None or vsale.verdict is SaleVerdict.KILL:
        return MethodResult("sale", None, note="no usable sale")
    s = vsale.sale
    mv = time_adjust(s.price, s.sale_date, town.valuation_date, trend)
    gap_years = abs(years_between(town.valuation_date, s.sale_date))
    conf = SALE_CONFIDENCE[vsale.verdict] * max(0.5, 1 - 0.1 * gap_years)
    over = parcel.assessment / (town.assessment_ratio * mv) - 1
    return MethodResult("sale", mv, mv, mv, conf, over,
                        f"{s.sale_date:%m/%Y} ${s.price:,.0f}, adjusted {trend:+.1%}/yr to {town.valuation_date:%m/%Y}")


def town_median_ratio(comps: list[CompSale], town: Town, group: str) -> tuple[float | None, int]:
    """Median assessment / time-adjusted sale price over clean sales of a use group in a town."""
    trend = town_trend(comps, town.name)
    ratios = [
        c.parcel.assessment / time_adjust(c.vsale.sale.price, c.vsale.sale.sale_date, town.valuation_date, trend)
        for c in comps
        if c.vsale.verdict is SaleVerdict.CLEAN and c.parcel.town == town.name and use_group(c.parcel.use) == group
    ]
    if len(ratios) < 5:
        ratios = [  # fall back to all commercial uses in town
            c.parcel.assessment / time_adjust(c.vsale.sale.price, c.vsale.sale.sale_date, town.valuation_date, trend)
            for c in comps if c.vsale.verdict is SaleVerdict.CLEAN and c.parcel.town == town.name
        ]
    if len(ratios) < 5:
        return None, len(ratios)
    return statistics.median(ratios), len(ratios)


def ratio_study_method(parcel: Parcel, mv_best: float | None, comps: list[CompSale], town: Town) -> MethodResult:
    """Uniformity test: is this parcel assessed at a higher ratio than its peers?

    Only votes when the parcel has its own sale; built on a comps value it would just
    restate the comps result and double-count it.
    """
    group = use_group(parcel.use)
    med, n = town_median_ratio(comps, town, group)
    if med is None or not mv_best:
        return MethodResult("ratio_study", None, note=f"too few clean sales ({n}) for a town ratio")
    parcel_ratio = parcel.assessment / mv_best
    over = parcel_ratio / med - 1
    return MethodResult("ratio_study", None, confidence=min(0.8, 0.4 + 0.02 * n), indicated_over=over,
                        note=f"parcel ratio {parcel_ratio:.2f} vs {town.name} median {med:.2f} ({n} sales)")


def comps_method(parcel: Parcel, comps: list[CompSale], town: Town, trend: float) -> MethodResult:
    if not parcel.bldg_sf:
        return MethodResult("comps", None, note="no building SF")
    group = use_group(parcel.use)
    pool = [
        c for c in comps
        if c.usable and c.parcel.parcel_id != parcel.parcel_id and c.parcel.town == town.name
        and use_group(c.parcel.use) == group
        and 0.5 <= c.parcel.bldg_sf / parcel.bldg_sf <= 2.0
        and (parcel.year_built is None or c.parcel.year_built is None or abs(c.parcel.year_built - parcel.year_built) <= 30)
    ]
    if len(pool) < MIN_COMPS:
        return MethodResult("comps", None, note=f"{len(pool)} comps after filters (need {MIN_COMPS})")
    psf = sorted(time_adjust(c.vsale.sale.price, c.vsale.sale.sale_date, town.valuation_date, trend) / c.parcel.bldg_sf
                 for c in pool)
    med = statistics.median(psf)
    q = statistics.quantiles(psf, n=4) if len(psf) >= 4 else [psf[0], med, psf[-1]]
    mv = med * parcel.bldg_sf
    over = parcel.assessment / (town.assessment_ratio * mv) - 1
    return MethodResult("comps", mv, q[0] * parcel.bldg_sf, q[-1] * parcel.bldg_sf,
                        min(0.8, 0.3 + 0.05 * len(pool)), over, f"{len(pool)} comps, median ${med:,.0f}/SF")


@lru_cache
def _income_cfg() -> dict:
    return _load("income.yaml")


def income_method(parcel: Parcel, town: Town) -> MethodResult:
    if not parcel.bldg_sf:
        return MethodResult("income", None, note="no building SF")
    cfg = _income_cfg()
    if not cfg.get("sourced"):
        return MethodResult("income", None, note="rent and cap-rate ranges not yet sourced; method off")
    g = cfg["groups"][use_group(parcel.use)]

    def value(rent: float, cap: float) -> float:
        return parcel.bldg_sf * rent * (1 - g["vacancy"]) * (1 - g["expense_ratio"]) / cap

    lo = value(g["rent_psf"][0], g["cap_rate"][1])
    hi = value(g["rent_psf"][1], g["cap_rate"][0])
    mv = (lo + hi) / 2
    over = parcel.assessment / (town.assessment_ratio * hi) - 1   # conservative: vs the high end
    return MethodResult("income", mv, lo, hi, 0.6, over, "sourced market rent and cap-rate ranges")


def value_parcel(parcel: Parcel, vsale: ValidatedSale | None, comps: list[CompSale]) -> Valuation:
    town = towns()[parcel.town]
    # Use-group trend when there are enough sales (office and retail moved differently
    # after 2022), else the town trend.
    trend = town_trend(comps, town.name, use_group(parcel.use)) or town_trend(comps, town.name)
    sale = sale_method(parcel, vsale, town, trend)
    comp = comps_method(parcel, comps, town, trend)
    inc = income_method(parcel, town)

    # Income stays a cross-check: it only sets value when neither sale nor comps can.
    priced = [m for m in (sale, comp) if m.market_value] or [m for m in (inc,) if m.market_value]
    if priced:
        w = sum(m.confidence for m in priced)
        mv = sum(m.market_value * m.confidence for m in priced) / w
    else:
        mv = None
    ratio = ratio_study_method(parcel, sale.market_value, comps, town)

    methods = [sale, ratio, comp, inc]
    # The ratio study is built from the parcel's own sale, so it is a benchmark, not an
    # independent vote (the Skeptic caught the double count on its first run).
    agree = sum(1 for m in (sale, comp, inc) if m.indicated_over is not None and m.indicated_over >= OVER_THRESHOLD)
    voted = [m for m in (sale, comp, inc) if m.indicated_over is not None]
    conf = max((m.confidence for m in voted), default=0.0)
    if agree >= 2:
        conf = min(0.95, conf + 0.1 * (agree - 1))
    return Valuation(parcel.parcel_id, methods, mv, agree, conf)


def needs_llm_comp_selection(v: Valuation) -> bool:
    """Parcel looks over-assessed on one method but automatic comps came up short."""
    comp = next(m for m in v.methods if m.method == "comps")
    return v.agreeing_methods == 1 and comp.market_value is None
