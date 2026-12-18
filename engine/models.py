"""Typed records passed between agents. Each agent reads one and writes the next."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum


@dataclass
class Parcel:
    parcel_id: str            # town + CAMA link id, stable key across runs
    town: str
    address: str
    owner: str
    owner_mailing: str
    use: str                  # land-use description
    vision_model: str         # 94/95/96 = commercial / comm. condo / industrial
    assessment: float         # total assessment, current grand list
    bldg_sf: float | None = None
    land_acres: float | None = None
    year_built: int | None = None
    prior_assessments: dict[int, float] = field(default_factory=dict)  # grand list year -> total
    card_url: str | None = None


@dataclass
class Sale:
    parcel_id: str
    town: str
    sale_date: date
    price: float
    source: str                # "opm" | "vision_card" | "deed"
    nonuse_code: str | None = None
    remarks: str = ""
    grantor: str = ""
    grantee: str = ""
    parcels_in_deal: int = 1   # >1 means the price covers several parcels
    same_day_neighbors: int = 0  # other sales same town+day within 0.5 km at a different price
    built_after_sale: bool = False
    new_parcel: bool = False


class SaleVerdict(str, Enum):
    CLEAN = "clean"           # arm's-length, usable as direct evidence
    WEAK = "weak"             # usable only with supporting comps
    UNVERIFIED = "unverified" # plausible but needs a deed pull
    KILL = "kill"             # not usable as evidence


@dataclass
class ValidatedSale:
    sale: Sale
    verdict: SaleVerdict
    reasons: list[str]


@dataclass
class MethodResult:
    method: str               # "sale" | "ratio_study" | "comps" | "income"
    market_value: float | None
    low: float | None = None
    high: float | None = None
    confidence: float = 0.0   # 0-1
    indicated_over: float | None = None  # over-assessment this method alone implies
    note: str = ""


@dataclass
class Valuation:
    parcel_id: str
    methods: list[MethodResult]
    market_value: float | None      # blended point estimate from agreeing methods
    agreeing_methods: int           # methods that say over-assessed by >= threshold
    confidence: float


@dataclass
class Lead:
    parcel: Parcel
    valuation: Valuation
    sale: ValidatedSale | None
    market_value_used: float | None  # the value the money is computed on
    over_assessment: float          # assessment / (ratio * MV) - 1
    tax_gap: float                  # per year, full reduction
    realistic_savings: float        # per year after haircut
    grand_lists_remaining: int
    lifetime_savings: float         # realistic savings x grand lists remaining
    fee_year_one: float
    win_odds: float
    expected_fee: float
    lane: str                       # "BAA" | "Court (attorney)"
    deadline: date
    score: float
    tier: str
    flags: list[str] = field(default_factory=list)
    killed: bool = False
    kill_reasons: list[str] = field(default_factory=list)
