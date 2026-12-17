"""Thin Claude wrapper. Every agent call goes through here so spend is metered and capped.

Credentials: ANTHROPIC_API_KEY (a GitHub Actions secret in production).
"""
from __future__ import annotations

import os
from typing import Literal

from pydantic import BaseModel

# $ per million tokens (input, output), Dec 2026 list prices.
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-opus-5-5": (4.00, 20.00)}


class BudgetExceeded(RuntimeError):
    pass


class Meter:
    def __init__(self, cap_usd: float):
        self.cap, self.spent = cap_usd, 0.0

    def charge(self, model: str, usage) -> None:
        pin, pout = PRICES[model]
        self.spent += (usage.input_tokens * pin + usage.output_tokens * pout) / 1e6
        if self.spent > self.cap:
            raise BudgetExceeded(f"run spend ${self.spent:.2f} passed cap ${self.cap:.2f}")


def enabled() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


class SaleReview(BaseModel):
    verdict: Literal["clean", "weak", "unverified"]
    reason: str


SALE_REVIEW_SYSTEM = (
    "You review Connecticut commercial real-estate sales for use as evidence in a property-tax "
    "appeal. Decide whether the sale is arm's-length market evidence. 'clean' = open-market sale "
    "between unrelated parties; 'weak' = distress, no exposure, partial, or price likely includes "
    "non-real-estate value; 'unverified' = can't tell from the record, needs the deed. Judge only "
    "from the record given; never assume facts. One-sentence reason."
)


def review_sale(meter: Meter, record: str) -> SaleReview:
    """Haiku screen of a sale the rules couldn't settle. Can't revive a killed sale (caller enforces)."""
    import anthropic

    client = anthropic.Anthropic()
    model = "claude-haiku-5-5"
    resp = client.messages.parse(
        model=model, max_tokens=1024, system=SALE_REVIEW_SYSTEM,
        output_config={"effort": "low"},
        messages=[{"role": "user", "content": record}],
        output_format=SaleReview,
    )
    meter.charge(model, resp.usage)
    if resp.stop_reason == "refusal" or resp.parsed_output is None:
        return SaleReview(verdict="unverified", reason="model declined to judge; needs a person")
    return resp.parsed_output
