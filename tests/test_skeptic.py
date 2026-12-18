from engine.agents import skeptic
from tests.test_valuation import comp, parcel
from engine.agents.underwriter import underwrite
from engine.agents.valuation_analyst import value_parcel


def _lead(tier="B"):
    comps = [comp(i, 150) for i in range(10, 22)]
    p = parcel(1, asmt=0.7 * 400 * 5000)
    l = underwrite(p, value_parcel(p, None, comps), None)
    l.tier = tier
    return l


def test_kill_and_downgrade_never_raise():
    l = _lead("A")
    skeptic.apply(l, skeptic.Audit("downgrade", ["SF looks wrong"], ["pull card"], True))
    assert l.tier == "B" and not l.killed
    skeptic.apply(l, skeptic.Audit("kill", ["portfolio sale"], [], True))
    assert l.killed and l.tier == "X"


def test_evidence_pack_is_json():
    import json
    assert json.loads(skeptic.evidence_pack(_lead()))["tier"] == "B"
