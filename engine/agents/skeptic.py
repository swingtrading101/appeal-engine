"""Skeptic: an adversarial audit of each lead before anyone sees it (Opus 5.5).

It gets the lead's full evidence pack, may open the public assessor card, and must
return keep / downgrade / kill with reasons. It can lower a tier or kill a lead; it can
never raise one or change a number (numbers stay in code). Its kill rate on reviewed
leads is the Phase 0 false-positive measure.
"""
from __future__ import annotations

import json
import random
from dataclasses import dataclass

from engine import llm
from engine.models import Lead

MODEL = "claude-opus-5-5"

SYSTEM = """You are the Skeptic on a Connecticut commercial property-tax appeal team. Code has
flagged a property as over-assessed. Your job is to find reasons the lead is wrong before
an owner is ever contacted. Assume nothing is right until the evidence supports it.

Connecticut assesses at 70% of market value as of the town's last revaluation date. An
over-assessment claim needs a market value, as of that date, well below assessment / 0.70.

Look for, at minimum:
- a sale that is not arm's-length or covers more than this parcel (portfolio, partial interest,
  bundled business value, related parties, distress), or whose price is an allocation
- a sale far from the valuation date in a moving market
- a building changed after the sale (renovation, addition, new construction, demolition)
- data errors: building SF, use code or assessment that don't fit the property
- comps that aren't comparable (different use, size, location, condition)
- an owner that is likely tax-exempt, or an assessment already cut
If an assessor card URL is given you may open it once to check SF, year built, use,
sales history and recent assessment changes.

Verdicts: keep = evidence holds up; downgrade = real lead but weaker than its tier says;
kill = not a real lead. Be specific and short. Use only facts in the pack or on the card;
when something can't be checked, say what a person should verify. Finish by calling
record_verdict exactly once."""

VERDICT_TOOL = {
    "name": "record_verdict",
    "description": "Record the audit verdict for this lead. Call exactly once, at the end.",
    "strict": True,
    "input_schema": {
        "type": "object",
        "properties": {
            "verdict": {"type": "string", "enum": ["keep", "downgrade", "kill"]},
            "reasons": {"type": "array", "items": {"type": "string"}},
            "verify_before_outreach": {"type": "array", "items": {"type": "string"}},
            "card_checked": {"type": "boolean"},
        },
        "required": ["verdict", "reasons", "verify_before_outreach", "card_checked"],
        "additionalProperties": False,
    },
}


@dataclass
class Audit:
    verdict: str
    reasons: list[str]
    verify: list[str]
    card_checked: bool


def evidence_pack(l: Lead) -> str:
    p, s = l.parcel, (l.sale.sale if l.sale else None)
    return json.dumps({
        "property": f"{p.address}, {p.town}, CT", "use": p.use, "owner": p.owner, "owner_mailing": p.owner_mailing,
        "assessment_2025": p.assessment, "building_sf": p.bldg_sf, "year_built": p.year_built,
        "assessor_card_url": p.card_url,
        "sale": None if not s else {"date": s.sale_date.isoformat(), "price": s.price, "source": s.source,
                                    "opm_nonuse_code": s.nonuse_code, "opm_remarks": s.remarks,
                                    "validator_verdict": l.sale.verdict.value, "validator_notes": l.sale.reasons},
        "valuation_methods": [{"method": m.method, "value": m.market_value, "indicated_over": m.indicated_over,
                               "note": m.note} for m in l.valuation.methods],
        "value_used": l.market_value_used, "over_assessment": round(l.over_assessment, 3),
        "tax_gap_per_year": round(l.tax_gap), "tier": l.tier, "lane": l.lane, "flags": l.flags,
    }, indent=1, default=str)


def audit(meter: llm.Meter, lead: Lead) -> Audit:
    import anthropic

    client = anthropic.Anthropic()
    tools = [{"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": 1,
              "allowed_domains": ["gis.vgsi.com"]}, VERDICT_TOOL]
    messages = [{"role": "user", "content": "Audit this lead.\n\n" + evidence_pack(lead)}]
    for _ in range(4):                       # resumes after pause_turn
        resp = client.messages.create(model=MODEL, max_tokens=16000, system=SYSTEM, tools=tools,
                                      output_config={"effort": "medium"}, messages=messages)
        meter.charge(MODEL, resp.usage)
        call = next((b for b in resp.content if b.type == "tool_use" and b.name == "record_verdict"), None)
        if call:
            i = call.input
            return Audit(i["verdict"], i["reasons"], i["verify_before_outreach"], i["card_checked"])
        if resp.stop_reason == "refusal":
            break
        if resp.stop_reason != "pause_turn":
            # The model answered without the tool: ask once more, appending its reply unchanged.
            messages.append({"role": "assistant", "content": resp.content})
            messages.append({"role": "user", "content": "Call record_verdict now."})
            continue
        messages.append({"role": "assistant", "content": resp.content})
    return Audit("downgrade", ["Skeptic could not finish; needs a person"], ["full manual review"], False)


def pick_for_review(leads: list[Lead], sample_rate: float = 0.10, max_n: int = 120, seed: int = 7) -> list[Lead]:
    """Every A and sale-backed B, plus a random sample of the rest."""
    must = [l for l in leads if l.tier == "A" or (l.tier == "B" and l.sale is not None)]
    rest = [l for l in leads if l not in must]
    rng = random.Random(seed)
    sample = rng.sample(rest, min(len(rest), max(1, int(len(rest) * sample_rate))))
    return (must + sample)[:max_n]


def apply(lead: Lead, a: Audit) -> None:
    order = ["A", "B", "C"]
    lead.flags.append(f"Skeptic: {a.verdict}: " + "; ".join(a.reasons))
    lead.flags += [f"Verify: {v}" for v in a.verify]
    if a.verdict == "kill":
        lead.killed, lead.tier = True, "X"
        lead.kill_reasons.append("Skeptic: " + "; ".join(a.reasons))
    elif a.verdict == "downgrade" and lead.tier in order[:2]:
        lead.tier = order[order.index(lead.tier) + 1]
