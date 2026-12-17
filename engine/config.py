"""Loads town, source and rule config. Every agent reads config through here."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path

import yaml

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


def _load(name: str) -> dict:
    with open(CONFIG_DIR / name) as f:
        return yaml.safe_load(f)


@dataclass(frozen=True)
class Town:
    name: str
    mill_rate: float
    last_reval: int
    next_reval: int
    vision_slug: str
    assessment_ratio: float
    grand_list_year: int
    baa_deadline: date
    court_only_threshold: float

    @property
    def valuation_date(self) -> date:
        """Assessments are legally pegged to Oct 1 of the last revaluation year."""
        return date(self.last_reval, 10, 1)

    @property
    def grand_lists_remaining(self) -> int:
        """Grand lists a won reduction covers: this one through the year before the next reval."""
        return max(1, self.next_reval - self.grand_list_year)


@lru_cache
def towns() -> dict[str, Town]:
    raw = _load("towns.yaml")
    d = raw["defaults"]
    out = {}
    for name, t in raw["towns"].items():
        out[name] = Town(
            name=name,
            mill_rate=float(t["mill_rate"]),
            last_reval=int(t["last_reval"]),
            next_reval=int(t["next_reval"]),
            vision_slug=t.get("vision_slug", name.lower()),
            assessment_ratio=float(t.get("assessment_ratio", d["assessment_ratio"])),
            grand_list_year=int(t.get("grand_list_year", d["grand_list_year"])),
            baa_deadline=date.fromisoformat(str(t.get("baa_deadline", d["baa_deadline"]))),
            court_only_threshold=float(t.get("court_only_threshold", d["court_only_threshold"])),
        )
    return out


@lru_cache
def rules() -> dict:
    return _load("rules.yaml")


@lru_cache
def sources() -> dict:
    return _load("sources.yaml")
