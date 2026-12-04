# tests/test_fetch_fundamentals.py
from datetime import date

import pandas as pd

from scripts import config as C
from scripts.fetch_fundamentals import (
    PARQUET_COLS, build_quarters, latest_snapshot, looks_cumulative, main,
    merge_quarters, rebuild_symbol, sync_symbol,
)
from scripts.fundamentals_api import parse_report
from scripts.store import read_json, write_if_changed, write_parquet_if_changed
from scripts.statements import build_statements

from .conftest import FakeStatementClient


def _row(rtype, vi, value, norm_id=1, en=None):
    return {"report_type": rtype, "year": 2024, "term": 2, "period_end": date(2024, 6, 30),
            "published": None, "audited": None, "component": None, "norm_id": norm_id,
            "name_vi": vi, "name_en": en, "value": value}


# ---------------------------------------------------------------- build_quarters
def test_build_quarters_units_shares_and_assumed_publish():
    c = FakeStatementClient()
    rows = (parse_report(c.report("ANV", "KQKD", 2026, 3), "KQKD")
            + parse_report(c.report("ANV", "CDKT", 2026, 3), "CDKT"))
    qs, src = build_quarters(rows)
    q = [x for x in qs if x["period_end"].startswith("2026-09")][0]
    k = (2026 - 2018) * 4 + 3
    assert q["net_income_parent"] == 100.0 * k * C.FUND_UNIT                 # VND million -> VND
    assert q["equity_parent"] == (5000.0 + 10 * k - 200.0) * C.FUND_UNIT     # parent = total - minority
    assert q["shares"] == 1000.0 * C.FUND_UNIT / C.PAR_VALUE_VND
    assert q["published"] == "2026-10-28" and "mẹ" in src["net_income_parent"]


def test_minority_interest_outside_equity_before_2015_is_not_subtracted_twice():
    kq = _row("KQKD", "Lợi nhuận sau thuế của cổ đông của công ty mẹ", 10.0, 1,
              en="Profit after tax for shareholders of parent company")
    ta, tl = _row("CDKT", "TỔNG CỘNG TÀI SẢN", 1000.0, 2, en="TOTAL ASSETS"), _row("CDKT", "NỢ PHẢI TRẢ", 400.0, 3, en="LIABILITIES")
    mi = _row("CDKT", "Lợi ích cổ đông thiểu số", 100.0, 5, en="Minority interests")
    cc = _row("CDKT", "Vốn góp của chủ sở hữu", 200.0, 6, en="Contributed capital")
    # old layout: assets 1000 = liabilities 400 + equity 500 + minority 100 -> equity line EXCLUDES minority
    q, _ = build_quarters([kq, ta, tl, mi, cc, _row("CDKT", "VỐN CHỦ SỞ HỮU", 500.0, 4, en="Owner's equity")])
    assert q[0]["equity_parent"] == 500.0 * C.FUND_UNIT
    # new layout: assets 1000 = liabilities 400 + equity 600 (INCLUDES minority 100) -> parent 500
    q, _ = build_quarters([kq, ta, tl, mi, cc, _row("CDKT", "VỐN CHỦ SỞ HỮU", 600.0, 4, en="Owner's equity")])
    assert q[0]["equity_parent"] == 500.0 * C.FUND_UNIT
    # identity not testable (no totals) -> subtract
    q, _ = build_quarters([kq, mi, cc, _row("CDKT", "VỐN CHỦ SỞ HỮU", 600.0, 4, en="Owner's equity")])
    assert q[0]["equity_parent"] == 500.0 * C.FUND_UNIT


def test_bank_equity_derivation_and_never_inventing():
    kq = _row("KQKD", "Lợi nhuận sau thuế của cổ đông của Ngân hàng mẹ", 40.0, 1,
              en="Net profit after tax attributable to parent bank")
    ta = _row("CDKT", "TỔNG TÀI SẢN", 1000.0, 2, en="TOTAL ASSETS")
    tl = _row("CDKT", "TỔNG NỢ PHẢI TRẢ", 900.0, 3, en="TOTAL LIABILITIES")
    cc = _row("CDKT", "Vốn điều lệ", 300.0, 4, en="Charter capital")
    mi = _row("CDKT", "Lợi ích của cổ đông thiểu số", 5.0, 5, en="Minority interests")
    q, src = build_quarters([kq, ta, tl, cc, mi])            # no equity line at all -> derived
    assert q[0]["equity_parent"] == (1000.0 - 900.0 - 5.0) * C.FUND_UNIT and "derived" in src["equity"]
    q, _ = build_quarters([kq, ta, _row("CDKT", "NỢ", 1200.0, 3, en="TOTAL LIABILITIES"), cc])
    assert q[0]["equity_parent"] is None                     # liabilities > assets: never invent equity
    # a real equity line always wins over the identity
    direct = _row("CDKT", "VỐN VÀ CÁC QUỸ", 100.0, 6, en="Capital and reserves")
    q, _ = build_quarters([kq, ta, tl, cc, mi, direct])
    assert q[0]["equity_parent"] == (100.0 - 5.0) * C.FUND_UNIT


def test_merge_quarters_and_cumulative_suspect():
    old = [{"period_end": "2026-06-30", "published": "x", "net_income_parent": 1.0, "equity_parent": 2.0, "shares": 3.0}]
    new = [{"period_end": "2026-06-30", "published": "x", "net_income_parent": 9.0, "equity_parent": None, "shares": None}]
    m = merge_quarters(old, new)
    assert m[0]["net_income_parent"] == 9.0 and m[0]["equity_parent"] == 2.0    # restatement wins, nulls never erase

    def qs(vals):
        return [{"period_end": f"2024-{mm:02d}-30", "net_income_parent": v} for mm, v in zip((3, 6, 9, 12), vals)]
    assert looks_cumulative(qs([10, 25, 45, 70])) and not looks_cumulative(qs([10, 8, 12, 9]))


# ---------------------------------------------------------------- latest_snapshot (parquet row)
def _quarters(n=5, ni=100.0, equity=5000.0, shares=1e8, gap=None, start=(2025, 1)):
    out, y, q = [], start[0], start[1]
    for i in range(n):
        out.append({"period_end": f"{y}-{q * 3:02d}-28" if q * 3 < 12 else f"{y}-12-31",
                    "published": f"{y}-{min(q * 3 + 1, 12):02d}-28",
                    "net_income_parent": None if (gap is not None and i == gap) else ni,
                    "equity_parent": equity, "shares": shares})
        y, q = (y + 1, 1) if q == 4 else (y, q + 1)
    return out


def test_latest_snapshot_ttm_rules():
    today = date(2026, 12, 4)
    s = latest_snapshot("AAA", _quarters(), today)
    assert s["eps_method"] == "ttm"
    assert s["ni_ttm"] == 4 * 100.0
    assert s["eps_ttm"] == 4 * 100.0 / 1e8
    assert s["bvps"] == 5000.0 / 1e8
    assert s["period_end"].endswith("-28") or s["period_end"].endswith("-31")

    s = latest_snapshot("AAA", _quarters(gap=4), today)       # latest quarter missing -> no TTM at the latest filing
    assert s["eps_method"] == "no_ttm" and pd.isna(s["eps_ttm"])

    s = latest_snapshot("AAA", _quarters(ni=-100.0), today)
    assert s["eps_method"] == "negative_ttm" and pd.isna(s["eps_ttm"]) and s["ni_ttm"] == -400.0

    s = latest_snapshot("AAA", [{**q, "shares": None} for q in _quarters()], today)
    assert s["eps_method"] == "no_shares" and pd.isna(s["eps_ttm"])

    s = latest_snapshot("AAA", [], today)
    assert s["eps_method"] == "no_data"

    # shares from an earlier filing carry forward (ffill) so BVPS/EPS survive a missing quarter value
    qs = _quarters()
    qs[-1]["shares"] = None
    s = latest_snapshot("AAA", qs, today)
    assert s["shares"] == 1e8 and s["eps_method"] == "ttm"


# ---------------------------------------------------------------- sync_symbol (API level)
def test_sync_symbol_full_then_incremental(data_dir):
    c = FakeStatementClient(last=(2026, 3))
    r = sync_symbol(c, "ANV", date(2026, 11, 19), full=False, checked={})
    assert r.status == "updated" and r.missing == ()
    j = read_json(data_dir / "fundamentals" / "ANV.json")
    assert j["quarters"][-1]["period_end"].startswith("2026-09") and len(j["quarters"]) >= 28
    n = len(c.calls)
    assert sync_symbol(c, "ANV", date(2026, 11, 20), False, {}).status == "up_to_date" and len(c.calls) == n
    c2 = FakeStatementClient(last=(2026, 4))                        # Q4 appears later
    r = sync_symbol(c2, "ANV", date(2027, 4, 5), False, {})
    assert r.status == "updated" and len(c2.calls) == len(C.FUND_REPORTS)   # one window per report, not a re-download
    assert sync_symbol(c, "BBB", date(2026, 11, 19), False, {}).status == "updated"   # BBB gets its statements file
    assert sync_symbol(FakeStatementClient(last=(2026, 3)), "BBB", date(2027, 4, 5), False,
                       {"BBB": "2027-04-04"}).status == "skipped_recent"
    fresh = FakeStatementClient(last=(2026, 3))
    assert sync_symbol(fresh, "BBB", date(2027, 4, 5), False, {"BBB": "2027-03-01"}).status == "unchanged"


def test_rebuild_symbol_heals_corrupted_dates(data_dir):
    rows = []
    for y, q in [(2025, 3), (2025, 4), (2026, 1), (2026, 2), (2026, 3)]:
        rows += [{"report_type": "KQKD", "year": y, "term": q, "period_end": date(y, q * 3 % 12 or 12, 28),
                  "published": None, "audited": None, "component": None, "norm_id": 1,
                  "name_vi": "Lợi nhuận sau thuế của cổ đông công ty mẹ", "name_en": "Net profit after tax of parent company",
                  "value": 10.0},
                 {"report_type": "CDKT", "year": y, "term": q, "period_end": date(y, q * 3 % 12 or 12, 28),
                  "published": None, "audited": None, "component": None, "norm_id": 2,
                  "name_vi": "Vốn chủ sở hữu", "name_en": "Owners' equity", "value": 500.0},
                 {"report_type": "CDKT", "year": y, "term": q, "period_end": date(y, q * 3 % 12 or 12, 28),
                  "published": None, "audited": None, "component": None, "norm_id": 3,
                  "name_vi": "Vốn góp của chủ sở hữu", "name_en": "Contributed capital", "value": 200.0}]
    st = build_statements(rows)
    for p in st["periods"]:
        p["end"] = "1970-01-01"                                       # what the old broken parser stored
    write_if_changed(data_dir / "statements" / "AAA.json", {"symbol": "AAA", **st})
    assert rebuild_symbol("AAA") == ()
    j = read_json(data_dir / "fundamentals" / "AAA.json")
    assert [q["period_end"] for q in j["quarters"]] == ["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]
    assert all(p["end"] >= "2025" for p in read_json(data_dir / "statements" / "AAA.json")["periods"])   # healed on disk


# ---------------------------------------------------------------- rebuild-only end to end
def test_main_rebuild_only_writes_parquet(data_dir, monkeypatch):
    c = FakeStatementClient(last=(2026, 3))
    for sym, sector in (("AAA", "Ngân hàng"), ("BBB", "Bất động sản")):
        rows = (parse_report(c.report(sym, "KQKD", 2026, 3), "KQKD")
                + parse_report(c.report(sym, "CDKT", 2026, 3), "CDKT"))
        st = build_statements(rows)
        write_if_changed(data_dir / "statements" / f"{sym}.json", {"symbol": sym, "unit": "x", **st})
    icb = data_dir / "industry.csv"
    icb.write_text("symbol,organ_name,com_type_code,icb_level,icb_code,icb_name\n"
                   "AAA,co,CT,2,7110,Ngân hàng\nAAA,co,CT,4,7120,Ngân hàng\n"
                   "BBB,co,CT,2,6730,Bất động sản\nBBB,co,CT,4,6740,Bất động sản\n", encoding="utf-8")
    monkeypatch.setattr(C, "ICB_FILE", icb)
    monkeypatch.setattr(C, "FLAT_INDUSTRY_FILE", data_dir / "missing.csv")

    assert main(["--rebuild-only"]) == 0
    df = pd.read_parquet(data_dir / "fundamentals.parquet")
    assert list(df.columns) == PARQUET_COLS
    assert set(df["ticker"]) == {"AAA", "BBB"}
    row = df[df["ticker"] == "AAA"].iloc[0]
    assert row["eps_method"] == "ttm" and row["eps_ttm"] > 0 and row["bvps"] > 0
    assert row["sector"] == "Ngân hàng" and row["group"] == "Ngân hàng"
    status = read_json(data_dir / "monitor" / "fundamentals_status.json")
    assert status["mode"] == "rebuild_only" and status["valid_eps"] == 2


def test_vingroup_group_override_in_parquet(data_dir, monkeypatch):
    c = FakeStatementClient(last=(2026, 3))
    rows = (parse_report(c.report("VIC", "KQKD", 2026, 3), "KQKD")
            + parse_report(c.report("VIC", "CDKT", 2026, 3), "CDKT"))
    write_if_changed(data_dir / "statements" / "VIC.json", {"symbol": "VIC", "unit": "x", **build_statements(rows)})
    monkeypatch.setattr(C, "ICB_FILE", data_dir / "missing1.csv")
    monkeypatch.setattr(C, "FLAT_INDUSTRY_FILE", data_dir / "missing2.csv")
    assert main(["--rebuild-only"]) == 0
    df = pd.read_parquet(data_dir / "fundamentals.parquet")
    assert df.iloc[0]["group"] == C.VINGROUP_GROUP


def test_universe_spans_all_exchanges_and_stamps_exchange(data_dir, monkeypatch):
    import scripts.fetch_fundamentals as ff
    monkeypatch.setattr(ff, "FundamentalsClient", lambda: FakeStatementClient())
    assert ff.main(["--workers", "1"]) == 0
    by = pd.read_parquet(data_dir / "fundamentals.parquet").set_index("ticker")["exchange"].to_dict()
    assert by["AAA"] == "HSX" and by["BBB"] == "HSX" and by["CCC"] == "HNX" and by["DDD"] == "UPCOM"
    st = read_json(data_dir / "monitor" / "fundamentals_status.json")
    assert st["universe_per_exchange"] == {"HSX": 2, "HNX": 1, "UPCOM": 1}
    # a single-exchange run must not lose the exchange stamps stored by earlier runs
    assert ff.main(["--workers", "1", "--exchanges", "HNX"]) == 0
    by = pd.read_parquet(data_dir / "fundamentals.parquet").set_index("ticker")["exchange"].to_dict()
    assert by["CCC"] == "HNX" and by["AAA"] == "HSX"
