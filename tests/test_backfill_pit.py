# tests/test_backfill_pit.py
"""End-to-end tests for the history rebuild and the offline point-in-time recompute."""
from datetime import date, timedelta

import numpy as np
import pandas as pd

from scripts import backfill_5y_history as bf
from scripts import config as C
from scripts import recompute_point_in_time_history as pit
from scripts.store import read_json, write_if_changed, write_parquet_if_changed
from scripts.statements import build_statements

from .conftest import FakeHistoryClient, trading_days


def _fund(path, rows):
    write_parquet_if_changed(path, pd.DataFrame(rows))


def test_backfill_end_to_end(data_dir, monkeypatch):
    _fund(data_dir / "fundamentals.parquet", [
        {"ticker": "AAA", "eps_ttm": 5000.0, "bvps": 25000.0, "shares": 1e6, "eps_method": "ttm",
         "fetched_date": "2026-11-30", "sector": "Ngân hàng", "industry": "Ngân hàng", "group": "Ngân hàng",
         "published": "2026-10-30"},
        {"ticker": "BBB", "eps_ttm": np.nan, "bvps": 10000.0, "shares": 2e6, "eps_method": "negative_ttm",
         "fetched_date": "2026-11-30", "sector": "Bất động sản", "industry": "", "group": "Bất động sản",
         "published": "2026-10-30"},
    ])
    days = trading_days(date(2026, 11, 2), 10)
    bars = lambda c: [{"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 100} for d in days]
    fake = FakeHistoryClient({"AAA": bars(50.0), "BBB": bars(30.0)})
    monkeypatch.setattr(bf, "YuantaClient", lambda *a, **k: fake)

    assert bf.main([]) == 0
    hist = pd.read_parquet(data_dir / "ticker_history.parquet")
    assert len(hist) == 20 and hist["date"].min() == pd.Timestamp(days[0])
    aaa = hist[hist["ticker"] == "AAA"].set_index("date")
    assert (aaa["close"] == 50000.0).all()                     # thousand VND -> VND
    assert (aaa["pe"] == 10.0).all() and (aaa["pb"] == 2.0).all()
    bbb = hist[hist["ticker"] == "BBB"]
    assert bbb["pe"].isna().all() and (bbb["pb"] == 3.0).all()  # loss-maker: no P/E
    sect = pd.read_parquet(data_dir / "sector_history.parquet")
    assert set(sect["group"]) == {"VN-Index", "Ngân hàng", "Bất động sản"}
    st = read_json(data_dir / "monitor" / "backfill_status.json")
    assert st["tickers_with_data"] == 2 and st["rows"] == 20


def test_pit_recompute_no_lookahead_and_age_gate(data_dir):
    today = date(2026, 12, 4)
    days = [today - timedelta(days=k) for k in (180, 120, 60, 30, 10, 3)]
    days.sort()
    # AAA: five quarters of 1.25e9 net profit, shares 1e6 -> TTM EPS 5000 from the 4th filing on
    quarters = []
    y, q = 2025, 2
    pubs = []
    for i in range(5):
        end = date(y, q * 3 % 12 or 12, 28)
        pub = end + timedelta(days=30)
        pubs.append(pub)
        quarters.append({"period_end": end.isoformat(), "published": pub.isoformat(),
                         "net_income_parent": 1.25e9, "equity_parent": 2.5e10, "shares": 1e6})
        y, q = (y + 1, 1) if q == 4 else (y, q + 1)
    write_if_changed(data_dir / "fundamentals" / "AAA.json", {"symbol": "AAA", "quarters": quarters})
    # BBB has no derived fundamentals at all -> must keep its stored ratios
    rows = []
    for d in days:
        rows.append({"date": d, "ticker": "AAA", "close": 50000.0, "pe": np.nan, "pb": np.nan,
                     "sector": "Ngân hàng", "industry": "", "group": "Ngân hàng",
                     "shares": 1e6, "eps_ttm": np.nan, "bvps": np.nan})
        rows.append({"date": d, "ticker": "BBB", "close": 20000.0, "pe": 99.0, "pb": 2.0,
                     "sector": "X", "industry": "", "group": "X",
                     "shares": 1e6, "eps_ttm": 200.0, "bvps": 10000.0})
    write_parquet_if_changed(data_dir / "ticker_history.parquet", pd.DataFrame(rows))

    assert pit.main([]) == 0
    hist = pd.read_parquet(data_dir / "ticker_history.parquet").set_index(["ticker", "date"])
    aaa = hist.loc["AAA"]
    # the 4th filing (TTM first available) is published 30 days after its quarter end;
    # every day from that publication on gets EPS 5000 -> P/E 10; days before get nothing
    first_ok = min(p for p in pubs[3:] if any(d >= p for d in days))
    before = aaa[aaa.index < pd.Timestamp(first_ok)]
    after = aaa[aaa.index >= pd.Timestamp(first_ok)]
    assert before["pe"].isna().all()
    assert (after["pe"] == 10.0).all() and (after["eps_ttm"] == 5000.0).all()
    assert (after["pb"] == 2.0).all()                          # equity 2.5e10 / 1e6 shares
    bbb = hist.loc["BBB"]
    assert (bbb["pe"] == 99.0).all() and (bbb["pb"] == 2.0).all()   # untouched: no statements stored
    st = read_json(data_dir / "monitor" / "point_in_time_status.json")
    assert st["no_statements"] == ["BBB"]


def test_pit_recompute_age_gate_blanks_old_filings(data_dir):
    today = date(2026, 12, 4)
    day = today - timedelta(days=5)
    old_pub = today - timedelta(days=500)          # older than MAX_FILING_AGE_DAYS on the row date
    quarters = [{"period_end": (old_pub - timedelta(days=30)).isoformat(), "published": old_pub.isoformat(),
                 "net_income_parent": 1e9, "equity_parent": 1e10, "shares": 1e6}] * 4
    quarters = [{"period_end": f"2025-{m:02d}-28", "published": old_pub.isoformat(),
                 "net_income_parent": 1e9, "equity_parent": 1e10, "shares": 1e6} for m in (3, 6, 9, 12)]
    write_if_changed(data_dir / "fundamentals" / "AAA.json", {"symbol": "AAA", "quarters": quarters})
    rows = [{"date": day, "ticker": "AAA", "close": 50000.0, "pe": 7.0, "pb": 1.0,
             "sector": "S", "industry": "", "group": "S", "shares": 1e6, "eps_ttm": 7000.0, "bvps": 5000.0}]
    write_parquet_if_changed(data_dir / "ticker_history.parquet", pd.DataFrame(rows))
    assert pit.main([]) == 0
    hist = pd.read_parquet(data_dir / "ticker_history.parquet")
    assert pd.isna(hist.iloc[0]["pe"]) and pd.isna(hist.iloc[0]["pb"])   # filing too old -> blanked
    st = read_json(data_dir / "monitor" / "point_in_time_status.json")
    assert st["stale_filings"] == ["AAA"]


def test_backfill_skips_non_hose_exchanges(data_dir, monkeypatch):
    """Statements cover all markets; price history (and the dashboard) stays HOSE-only."""
    _fund(data_dir / "fundamentals.parquet", [
        {"ticker": "AAA", "eps_ttm": 5000.0, "bvps": 25000.0, "shares": 1e6, "eps_method": "ttm",
         "fetched_date": "2026-11-30", "sector": "S", "industry": "", "group": "S",
         "published": "2026-10-30", "exchange": "HSX"},
        {"ticker": "CCC", "eps_ttm": 4000.0, "bvps": 20000.0, "shares": 2e6, "eps_method": "ttm",
         "fetched_date": "2026-11-30", "sector": "S", "industry": "", "group": "S",
         "published": "2026-10-30", "exchange": "HNX"},
    ])
    days = trading_days(date(2026, 11, 2), 5)
    bars = lambda c: [{"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 100} for d in days]
    fake = FakeHistoryClient({"AAA": bars(50.0), "CCC": bars(30.0)})
    monkeypatch.setattr(bf, "YuantaClient", lambda *a, **k: fake)
    assert bf.main([]) == 0
    hist = pd.read_parquet(data_dir / "ticker_history.parquet")
    assert set(hist["ticker"]) == {"AAA"}          # HNX stored in fundamentals, absent from history
    st = read_json(data_dir / "monitor" / "backfill_status.json")
    assert st["tickers_with_data"] == 1
