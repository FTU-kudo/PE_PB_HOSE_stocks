# tests/test_index_scope.py
"""Index-scope lenses: member filtering, coverage honesty, aggregate shape, API fallbacks."""
from datetime import date

import pandas as pd
import pytest

from scripts import config as C
from scripts import index_scope as ix
from scripts.store import read_json, write_if_changed, write_parquet_if_changed
from scripts.yuanta_api import YuantaAPIError

from .conftest import trading_days


def _hist():
    days = trading_days(date(2026, 11, 2), 4)
    rows = []
    for d in days:
        for t, close, pe, pb in (("AAA", 50.0, 10.0, 2.0), ("BBB", 30.0, 15.0, 3.0), ("CCC", 20.0, 5.0, 1.0)):
            rows.append({"date": d, "ticker": t, "close": close * C.PRICE_UNIT_VND, "pe": pe, "pb": pb,
                         "sector": "S", "industry": "", "group": "S", "shares": 1e6,
                         "eps_ttm": close * C.PRICE_UNIT_VND / pe, "bvps": close * C.PRICE_UNIT_VND / pb})
    df = pd.DataFrame(rows)
    write_parquet_if_changed(C.TICKER_HIST_FILE, df)
    return df


def test_compute_index_history_filters_members_and_keeps_sector_shape(data_dir):
    _hist()
    cons = {"HOSE": {"label": "HOSE", "members": ["AAA", "BBB", "CCC"]},
            "VN30": {"label": "VN30", "members": ["AAA", "BBB"]},
            "VNSI": {"label": "VNSI", "members": ["ZZZ"]}}          # no members in history -> no rows
    agg = ix.compute_index_history(pd.read_parquet(C.TICKER_HIST_FILE), cons)
    assert set(agg["group"]) == {"HOSE", "VN30"}
    from scripts.metrics import SECTOR_AGG_COLS
    assert list(agg.columns) == list(SECTOR_AGG_COLS)
    vn30 = agg[agg["group"] == "VN30"]
    assert len(vn30) == 4 and vn30["count"].tolist() == [2, 2, 2, 2]
    assert (vn30["median_pe"] == 12.5).all()                        # median(10, 15)
    # weighted P/E = sum(mcap) / sum(earnings) = (50k+30k)/(5k+2k) thousand-VND units cancel
    assert (vn30["weighted_pe"].round(4) == 11.4286).all()
    hose = agg[agg["group"] == "HOSE"]
    assert (hose["median_pe"] == 10.0).all()                        # median(5, 10, 15)


def test_recompute_writes_history_and_coverage_status(data_dir):
    _hist()
    write_if_changed(C.INDEX_FILE, {"HOSE": {"label": "HOSE", "members": ["AAA", "BBB", "CCC"]},
                                    "VNSI": {"label": "VNSI", "members": ["ZZZ"]}})
    status = ix.recompute()
    assert status["rows"] == 4                                      # only HOSE has members in history
    assert status["scopes"]["HOSE"] == {"members": 3, "in_history": 3}
    assert status["scopes"]["VNSI"] == {"members": 1, "in_history": 0}   # coverage stays honest
    assert pd.read_parquet(C.INDEX_HIST_FILE)["group"].nunique() == 1


def test_build_index_payload_shape_and_cap(data_dir):
    from scripts.build_dashboard import IDX_TREND_CAP, build_index_payload
    _hist()
    cons = {"HOSE": {"label": "HOSE", "members": ["AAA", "BBB", "CCC"]}}
    ix.recompute(cons)
    payload = ix_payload(pd.read_parquet(C.INDEX_HIST_FILE))
    assert build_index_payload(None) is None
    assert [s["code"] for s in payload["scopes"]] == ["HOSE"]
    assert payload["scopes"][0]["count"] == 3 and payload["scopes"][0]["date"] == "2026-11-05"
    assert len(payload["trend"]["HOSE"]["dates"]) <= IDX_TREND_CAP


def ix_payload(df):
    from scripts.build_dashboard import build_index_payload
    return build_index_payload(df)


def test_refresh_constituents_keeps_previous_membership_on_api_failure(data_dir):
    write_if_changed(C.INDEX_FILE, {"VNFIN": {"label": "VNFIN", "members": ["OLD"]}})

    class FakeClient:
        def list_stocks(self, exchange=None, index_code=None):
            if exchange == C.EXCHANGE:
                return [{"symbol": "AAA", "type": "ST"}, {"symbol": "BBB", "type": "ST"}]
            raise YuantaAPIError("boom")

    out = ix.refresh_constituents(FakeClient(), scopes={"HOSE": "HOSE", "VNFIN": "VNFIN"})
    assert out["HOSE"]["members"] == ["AAA", "BBB"]
    assert out["VNFIN"]["members"] == ["OLD"]                       # previous membership survives
    assert read_json(C.INDEX_FILE)["VNFIN"]["members"] == ["OLD"]
