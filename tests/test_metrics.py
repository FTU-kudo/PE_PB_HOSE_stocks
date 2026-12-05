# tests/test_metrics.py
from datetime import date

import numpy as np
import pandas as pd

from scripts import config as C
from scripts import metrics


def _fund(rows: dict) -> pd.DataFrame:
    df = pd.DataFrame(rows).T
    df.index.name = "ticker"
    return df


def test_attach_fundamentals_ratios_and_guardrails():
    fund = _fund({
        "AAA": {"eps_ttm": 5000.0, "bvps": 25000.0, "shares": 1e6, "sector": "Ngân hàng",
                "industry": "Ngân hàng", "group": "Ngân hàng", "published": "2026-10-30"},
        "LOS": {"eps_ttm": np.nan, "bvps": 10000.0, "shares": 1e6, "sector": "X", "industry": "",
                "group": "X", "published": "2026-10-30"},                       # loss-maker: no P/E
        "OUT": {"eps_ttm": 200.0, "bvps": 40.0, "shares": 1e6, "sector": "Y", "industry": "",
                "group": "Y", "published": "2026-10-30"},                        # pe 100 > PE_MAX? no: 10000/200=50 ok; pb 250 > PB_MAX
        "OLD": {"eps_ttm": 5000.0, "bvps": 25000.0, "shares": 1e6, "sector": "Z", "industry": "",
                "group": "Z", "published": "2024-01-01"},                        # filing older than MAX_FILING_AGE_DAYS
        "VIC": {"eps_ttm": 50.0, "bvps": 200.0, "shares": 1e9, "sector": "Bất động sản", "industry": "",
                "group": "Bất động sản", "published": "2026-10-30"},             # pe 200 -> kept for Vingroup (upper exempt)
    })
    rows = pd.DataFrame({"date": [date(2026, 11, 30)] * 5,
                         "ticker": ["AAA", "LOS", "OUT", "OLD", "VIC"],
                         "close": [50000.0, 30000.0, 10000.0, 50000.0, 10000.0]})
    out = metrics.attach_fundamentals(rows, fund)
    assert list(out.columns) == C.SNAPSHOT_COLS
    r = out.set_index("ticker")
    assert r.loc["AAA", "pe"] == 10.0 and r.loc["AAA", "pb"] == 2.0
    assert pd.isna(r.loc["LOS", "pe"]) and r.loc["LOS", "pb"] == 3.0            # loss-makers get no P/E, P/B still shown
    assert pd.isna(r.loc["OUT", "pb"]) and r.loc["OUT", "pe"] == 50.0           # pb 250 > PB_MAX blanked
    assert pd.isna(r.loc["OLD", "pe"]) and pd.isna(r.loc["OLD", "pb"])          # stale filing gate
    assert r.loc["VIC", "pe"] == 200.0 and r.loc["VIC", "group"] == C.VINGROUP_GROUP   # upper-bound exempt + group override
    assert r.loc["VIC", "pb"] == 50.0                                           # 10000/200 = 50 <= PB_MAX


def test_attach_fundamentals_unknown_sector_and_missing_ticker():
    fund = _fund({"AAA": {"eps_ttm": 100.0, "bvps": 50.0, "shares": 1.0, "sector": "S", "industry": "I", "group": "G"}})
    rows = pd.DataFrame({"date": [date(2026, 11, 30), date(2026, 11, 30)],
                         "ticker": ["AAA", "NEW"], "close": [10000.0, 10000.0]})
    out = metrics.attach_fundamentals(rows, fund).set_index("ticker")
    assert out.loc["NEW", "sector"] == C.UNCLASSIFIED and pd.isna(out.loc["NEW", "pe"])
    assert out.loc["AAA", "pe"] == 100.0


def test_missing_fundamentals_row_keeps_icb_classification(tmp_path, monkeypatch):
    """GDA/BMJ/HIO regression: a stock without a fundamentals.parquet row (new listing or missing
    statements) must still be bucketed into its real ICB sector/industry from industry.csv, not
    collapsed into 'Unknown'. Explicit non-Unknown values in fund still take precedence."""
    icb_csv = tmp_path / "industry.csv"
    icb_csv.write_text(
        "symbol,organ_name,com_type_code,icb_level,icb_code,icb_name\n"
        "GDA,Ton Dong A,CT,2,1700,Tài nguyên Cơ bản\n"
        "GDA,Ton Dong A,CT,3,1750,Kim loại\n"
        "GDA,Ton Dong A,CT,4,1757,Thép và sản phẩm thép\n"
        "VIC,Vingroup,CT,2,8600,Bất động sản\n"
        "VIC,Vingroup,CT,4,8633,Bất động sản\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(C, "ICB_FILE", icb_csv)
    monkeypatch.setattr(C, "FLAT_INDUSTRY_FILE", tmp_path / "missing_sectors.csv")

    fund = _fund({
        "AAA": {"eps_ttm": 100.0, "bvps": 50.0, "shares": 1.0,
                "sector": "Ngân hàng", "industry": "Ngân hàng", "group": "Ngân hàng"},
        "VIC": {"eps_ttm": 50.0, "bvps": 200.0, "shares": 1.0,
                "sector": "Bất động sản", "industry": "", "group": "Bất động sản"},
    })
    rows = pd.DataFrame({"date": [date(2026, 11, 30)] * 4,
                         "ticker": ["GDA", "AMY", "AAA", "VIC"],
                         "close": [10000.0, 46100.0, 10000.0, 10000.0]})
    out = metrics.attach_fundamentals(rows, fund).set_index("ticker")

    assert out.loc["GDA", "sector"] == "Tài nguyên Cơ bản"
    assert out.loc["GDA", "industry"] == "Thép và sản phẩm thép"
    assert out.loc["GDA", "group"] == "Tài nguyên Cơ bản"
    assert pd.isna(out.loc["GDA", "pe"]) and pd.isna(out.loc["GDA", "pb"])

    # Not in fund AND not in any ICB file -> genuinely Unknown (must have an EN translation too).
    for col in ("sector", "industry", "group"):
        assert out.loc["AMY", col] == C.UNCLASSIFIED

    # Explicit fund sector wins over ICB; blank fund industry is backfilled from ICB.
    assert out.loc["AAA", "sector"] == "Ngân hàng"
    assert out.loc["VIC", "industry"] == "Bất động sản"
    assert out.loc["VIC", "group"] == C.VINGROUP_GROUP


def test_aggregate_snapshot_hand_computed():
    # G1: A pe 10 (mc 1e6, ern 1e5), B pe 20 (mc 1e6, ern 5e4)  -> weighted 2e6/1.5e5 = 13.333, median 15
    # G2: C with shares 0 -> counted in median but excluded from the weighted sums
    snap = pd.DataFrame({
        "date": [date(2026, 11, 30)] * 3,
        "group": ["G1", "G1", "G2"],
        "close": [10000.0, 20000.0, 30000.0],
        "pe": [10.0, 20.0, 30.0],
        "pb": [1.0, 2.0, 3.0],
        "shares": [100.0, 50.0, 0.0],
        "eps_ttm": [1000.0, 1000.0, 1000.0],
        "bvps": [10000.0, 10000.0, 10000.0],
    })
    agg = metrics.aggregate_snapshot(snap)
    assert list(agg.columns) == metrics.SECTOR_AGG_COLS
    a = agg.set_index("group")
    g1 = a.loc["G1"]
    assert g1["count"] == 2 and g1["valid_pe"] == 2
    assert g1["median_pe"] == 15.0
    assert abs(g1["weighted_pe"] - 2e6 / 1.5e5) < 1e-9
    assert g1["sum_pe_mc"] == 2e6 and g1["sum_pe_ern"] == 1.5e5
    assert abs(g1["weighted_pb"] - (10000 * 100 + 20000 * 50) / (10000 * 100 + 10000 * 50)) < 1e-9
    g2 = a.loc["G2"]
    assert g2["median_pe"] == 30.0 and pd.isna(g2["weighted_pe"])               # shares == 0 -> no weighted value
    vn = a.loc["VN-Index"]
    assert vn["count"] == 3 and vn["median_pe"] == 20.0
    assert abs(vn["weighted_pe"] - 2e6 / 1.5e5) < 1e-9                          # C excluded (shares 0)
    assert metrics.aggregate_snapshot(snap.iloc[0:0]).empty                     # empty input -> empty output


def test_aggregate_snapshot_per_date():
    snap = pd.DataFrame({
        "date": [date(2026, 11, 30), date(2026, 12, 1)],
        "group": ["G1", "G1"], "close": [10000.0, 12000.0], "pe": [10.0, 12.0], "pb": [1.0, 1.2],
        "shares": [100.0, 100.0], "eps_ttm": [1000.0, 1000.0], "bvps": [10000.0, 10000.0]})
    agg = metrics.aggregate_snapshot(snap)
    days = agg[agg["group"] == "VN-Index"]
    assert list(days["date"]) == [pd.Timestamp(2026, 11, 30), pd.Timestamp(2026, 12, 1)]
    assert pd.api.types.is_datetime64_any_dtype(agg["date"])   # concat-safe with parquet round-trips
    assert list(days["median_pe"]) == [10.0, 12.0]
