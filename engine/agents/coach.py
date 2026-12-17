"""Coach: learns from history. Phase 1 starts with mid-cycle assessment cuts.

In a town that did not revalue this year, a parcel whose assessment fell more than 3%
from the prior grand list was usually cut on appeal (or corrected after a demolition or
data fix). The size of those cuts calibrates the savings haircut by town and use.
Phase 3 adds Cam's own BAA outcomes.
"""
from __future__ import annotations

import statistics
from collections import defaultdict

from engine.agents.valuation_analyst import use_group
from engine.config import towns
from engine.models import Parcel

CUT_THRESHOLD = 0.03


def mid_cycle_cuts(parcels: list[Parcel]) -> dict[tuple[str, str], dict]:
    stats: dict[tuple[str, str], list[float]] = defaultdict(list)
    seen: dict[tuple[str, str], int] = defaultdict(int)
    for p in parcels:
        t = towns().get(p.town)
        if not t or t.last_reval == t.grand_list_year:     # reval year: changes aren't appeals
            continue
        prev = p.prior_assessments.get(t.grand_list_year - 1)
        if not prev or prev <= 0:
            continue
        key = (p.town, use_group(p.use))
        seen[key] += 1
        change = p.assessment / prev - 1
        if change <= -CUT_THRESHOLD:
            stats[key].append(-change)
    return {
        k: {"parcels": seen[k], "cut": len(v), "cut_rate": len(v) / seen[k],
            "median_cut": statistics.median(v) if v else 0.0}
        for k, v in ((k, stats.get(k, [])) for k in seen)
    }
