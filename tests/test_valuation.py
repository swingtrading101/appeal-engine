from datetime import date

import pytest

from engine.agents.harvester import norm_address, opm_sales
from engine.agents.sale_validator import validate
from engine.agents.underwriter import underwrite
from engine.agents.valuation_analyst import CompSale, comps_method, time_adjust, town_trend, value_parcel
from engine.config import towns
from engine.models import Parcel, Sale, SaleVerdict

AS_OF = date(2026, 12, 17)


def parcel(i, sf=5000, asmt=700_000, use="Commercial", town="Bridgeport", owner="ACME LLC"):
    return Parcel(f"{town}:{i}", town, f"{i} MAIN ST", owner, "Bridgeport, CT", use, "94", asmt, bldg_sf=sf, year_built=1970)


def comp(i, psf, sf=5000, when=date(2025, 6, 1), town="Bridgeport"):
    p = parcel(i, sf=sf, asmt=0.65 * psf * sf, town=town)
    s = Sale(p.parcel_id, town, when, psf * sf, "opm")
    return CompSale(p, validate(s, p, when))


def test_unsold_parcel_valued_by_comps_and_flagged():
    comps = [comp(i, 150) for i in range(10, 16)]                 # market ~ $150/SF
    target = parcel(1, sf=5000, asmt=0.7 * 220 * 5000)            # assessed as if $220/SF
    v = value_parcel(target, None, comps)
    c = next(m for m in v.methods if m.method == "comps")
    assert c.market_value == pytest.approx(150 * 5000)
    assert c.indicated_over == pytest.approx(220 / 150 - 1)
    lead = underwrite(target, v, None)
    assert not lead.killed                                        # a lead with no sale at all


def test_comps_need_three():
    assert comps_method(parcel(1), [comp(10, 150), comp(11, 150)], towns()["Bridgeport"], 0).market_value is None


def test_trend_and_time_adjustment():
    comps = [comp(i, 100 * (1.03 ** k), when=date(2022 + k, 6, 1)) for k in range(4) for i in range(100 + 10 * k, 106 + 10 * k)]
    t = town_trend(comps, "Bridgeport")
    assert t == pytest.approx(0.03, abs=0.005)
    assert time_adjust(105_000, date(2023, 10, 1), date(2022, 10, 1), 0.05) == pytest.approx(100_000, rel=1e-3)


def test_fairly_assessed_parcel_is_not_a_lead():
    comps = [comp(i, 150) for i in range(10, 16)]
    v = value_parcel(parcel(1, asmt=0.7 * 155 * 5000), None, comps)
    assert underwrite(parcel(1, asmt=0.7 * 155 * 5000), v, None).killed


def test_exempt_owner_killed():
    p = parcel(1, owner="FIRST BAPTIST CHURCH OF BRIDGEPORT")
    s = Sale(p.parcel_id, "Bridgeport", date(2025, 1, 1), 500_000, "opm")
    assert validate(s, p, AS_OF).verdict is SaleVerdict.KILL


def test_multiple_parcel_remark_kills():
    p = parcel(1)
    s = Sale(p.parcel_id, "Stamford", date(2025, 9, 30), 950_000, "opm", "25", "MULTIPLE PARCEL SALE")
    assert validate(s, p, AS_OF).verdict is SaleVerdict.KILL


def test_opm_multi_parcel_detection_and_codes():
    rows = [
        {"town": "Stamford", "daterecorded": "2025-09-30T00:00:00.000", "address": "45 CEDAR STREET #5",
         "saleamount": "950000", "nonusecode": "25 - Other", "remarks": ""},
        {"town": "Stamford", "daterecorded": "2025-09-30T00:00:00.000", "address": "45 CEDAR STREET #6",
         "saleamount": "950000", "nonusecode": "25 - Other", "remarks": ""},
    ]
    out = opm_sales(rows)
    assert all(s.parcels_in_deal == 2 and s.nonuse_code == "25" for _, s in out)
    assert out[0][0] == "Stamford|45 CEDAR STREET #5"


def test_norm_address():
    assert norm_address("1827 Boston Avenue") == norm_address("1827 BOSTON AVE")


def test_comps_only_lead_capped_at_b():
    comps = [comp(i, 150) for i in range(10, 22)]
    target = parcel(1, sf=5000, asmt=0.7 * 400 * 5000)
    lead = underwrite(target, value_parcel(target, None, comps), None, reach=15)
    assert not lead.killed and lead.tier in ("B", "C")


def test_same_day_same_price_far_apart_is_not_a_multi_parcel_deal():
    base = {"town": "Stratford", "daterecorded": "2024-12-12T00:00:00.000", "saleamount": "362500", "remarks": ""}
    rows = [dict(base, address="1936 MAIN STREET", geo_coordinates={"type": "Point", "coordinates": [-73.13037, 41.18722]}),
            dict(base, address="119 AVON STREET", geo_coordinates={"type": "Point", "coordinates": [-73.14653, 41.18271]})]
    assert all(s.parcels_in_deal == 1 for _, s in opm_sales(rows))


def test_range_addresses_meet():
    from engine.agents.harvester import base_address
    assert base_address("453 EAST MAIN ST #457") == base_address("453-457 East Main St")


def test_portfolio_neighbors_flagged():
    base = {"town": "Stamford", "daterecorded": "2024-05-01T00:00:00.000", "remarks": ""}
    rows = [dict(base, address="680 WASHINGTON BLVD", saleamount="30000000", geo_coordinates={"coordinates": [-73.5440, 41.0510]}),
            dict(base, address="750 WASHINGTON BLVD", saleamount="45000000", geo_coordinates={"coordinates": [-73.5445, 41.0520]})]
    out = opm_sales(rows)
    assert all(s.same_day_neighbors == 1 for _, s in out)
    p = parcel(1, asmt=26_000_000, town="Stamford")
    assert validate(out[0][1], p, AS_OF).verdict is SaleVerdict.UNVERIFIED
