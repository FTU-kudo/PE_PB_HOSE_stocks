# tests/test_daily_compute.py
import json
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from scripts import config as C
from scripts import daily_compute as dc
from scripts import metrics
from scripts.store import write_parquet_if_changed
from scripts.yuanta_api import YuantaAPIError

from .conftest import FakeHistoryClient, trading_days


# ---------------------------------------------------------------- helpers
def test_bars_to_close_frame_scales_thousand_vnd():
    days = trading_days(date(2026, 11, 2), 3)
    bars = [{"date": d, "o": 50.0, "h": 51.0, "l": 49.0, "c": 50.5, "v": 100} for d in days]
    bars.append({"date": days[1], "o": 1, "h": 1, "l": 1, "c": 60.0, "v": 1})          # duplicate: last wins
    bars.append({"date": days[2], "o": None, "h": None, "l": None, "c": None, "v": 1})  # dropped
    f = dc.bars_to_close_frame(bars)
    assert len(f) == 3                                                                 # 3 distinct dates survive
    assert f.loc[pd.Timestamp(days[0]), "close"] == 50500.0                            # x PRICE_UNIT_VND
    assert f.loc[pd.Timestamp(days[1]), "close"] == 60000.0                            # duplicate: last wins
    assert f.loc[pd.Timestamp(days[2]), "close"] == 50500.0                            # None bar dropped, original kept


def test_latest_session_respects_session_final_cutoff():
    days = trading_days(date(2026, 11, 30), 5)          # Mon 30.11 .. Fri 4.12
    bars = [{"date": d, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1} for d in days]
    fake = FakeHistoryClient({"VNINDEX": bars})
    morning = datetime(2026, 12, 4, 10, 0, tzinfo=C.TZ)   # mid-session: today's bar must be dropped
    assert dc.latest_session(fake, morning) == date(2026, 12, 3)
    afternoon = datetime(2026, 12, 4, 16, 0, tzinfo=C.TZ)
    assert dc.latest_session(fake, afternoon) == date(2026, 12, 4)
    with pytest.raises(YuantaAPIError):
        dc.latest_session(FakeHistoryClient({"VNINDEX": []}), afternoon)


# ---------------------------------------------------------------- sync_symbol
def _stored(closes: dict):
    idx = pd.to_datetime(list(closes))
    return pd.DataFrame({"close": list(closes.values())}, index=idx)


def test_sync_symbol_updated_appends_only_new_dates():
    days = trading_days(date(2026, 11, 23), 6)           # Mon..Mon
    stored = _stored({d: 50000.0 for d in days[:3]})
    bars = [{"date": d, "o": 50.0, "h": 51, "l": 49, "c": 50.0, "v": 1} for d in days]
    fake = FakeHistoryClient({"XXX": bars})
    r = dc.sync_symbol(fake, "XXX", stored, datetime(2026, 12, 1, 16, 0, tzinfo=C.TZ),
                       days[-1], True, days[0] - timedelta(days=400))
    assert r.status == "updated" and len(r.rows) == 3     # only the dates not stored yet
    assert list(r.rows.index.date) == days[3:]
    assert (r.rows["close"] == 50000.0).all()


def test_sync_symbol_detects_adjustment_and_refetches_everything():
    days = trading_days(date(2026, 11, 23), 4)
    stored = _stored({d: 50000.0 for d in days})
    scaled = [{"date": d, "o": 45.0, "h": 46, "l": 44, "c": 45.0, "v": 1} for d in days]   # 10% off
    fake = FakeHistoryClient({"XXX": scaled})
    r = dc.sync_symbol(fake, "XXX", stored, datetime(2026, 12, 1, 16, 0, tzinfo=C.TZ),
                       days[-1], True, days[0] - timedelta(days=400))
    assert r.status == "adjusted" and len(r.rows) == 4     # full series replaces the stored one
    assert len(fake.history_calls) == 2                    # overlap fetch + full re-download


def test_sync_symbol_states():
    days = trading_days(date(2026, 11, 23), 3)
    now = datetime(2026, 12, 1, 16, 0, tzinfo=C.TZ)
    start = days[0] - timedelta(days=400)
    same = [{"date": d, "o": 50.0, "h": 51, "l": 49, "c": 50.0, "v": 1} for d in days]
    stored = _stored({d: 50000.0 for d in days})
    fake = FakeHistoryClient({"XXX": same})
    assert dc.sync_symbol(fake, "XXX", stored, now, days[-1], True, start).status == "up_to_date"
    assert dc.sync_symbol(fake, "XXX", stored, now, days[-1] + timedelta(days=3), True, start).status == "no_session_bar"
    assert dc.sync_symbol(fake, "XXX", None, now, days[-1], True, start).status == "updated"
    assert dc.sync_symbol(FakeHistoryClient({}), "XXX", None, now, days[-1], True, start).status == "empty"
    assert dc.sync_symbol(FakeHistoryClient({}), "XXX", stored, now, days[-1], True, start).status == "unchanged"

    class Boom:
        def history(self, *a, **k):
            raise YuantaAPIError("offline")
    r = dc.sync_symbol(Boom(), "XXX", None, now, days[-1], True, start)
    assert r.status == "failed" and "offline" in r.error


# ---------------------------------------------------------------- end to end
def _fund_parquet(path):
    df = pd.DataFrame([
        {"ticker": "AAA", "eps_ttm": 5000.0, "bvps": 25000.0, "shares": 1e6, "eps_method": "ttm",
         "fetched_date": "2026-11-30", "sector": "Ngân hàng", "industry": "Ngân hàng", "group": "Ngân hàng",
         "period_end": "2026-09-30", "published": "2026-10-30", "ni_ttm": 5e9, "equity_parent": 2.5e10},
        {"ticker": "BBB", "eps_ttm": np.nan, "bvps": 10000.0, "shares": 2e6, "eps_method": "negative_ttm",
         "fetched_date": "2026-11-30", "sector": "Bất động sản", "industry": "Bất động sản", "group": "Bất động sản",
         "period_end": "2026-09-30", "published": "2026-10-30", "ni_ttm": -1e9, "equity_parent": 2e10},
        {"ticker": "CCC", "eps_ttm": 1000.0, "bvps": 5000.0, "shares": 1e6, "eps_method": "ttm",
         "fetched_date": "2026-11-30", "sector": "Hóa chất", "industry": "Hóa chất", "group": "Hóa chất",
         "period_end": "2024-06-30", "published": "2024-08-15", "ni_ttm": 1e9, "equity_parent": 5e9},
    ])
    write_parquet_if_changed(path, df)


def test_daily_end_to_end(data_dir, monkeypatch):
    days = trading_days(date(2026, 11, 23), 6)           # Mon 23.11 .. Mon 30.11 (session = last)
    session = days[-1]
    bars = lambda c: [{"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 100} for d in days]
    fake = FakeHistoryClient({
        "VNINDEX": bars(1600.0),
        "AAA": bars(50.0),                                # trades on the session date
        "BBB": bars(30.0)[:-1],                           # suspended on the session date
        "CCC": bars(10.0),                                # stale filing -> ratios blanked
    }, stocks=[{"symbol": s, "exchange": "HSX", "type": "ST"} for s in ("AAA", "BBB", "CCC")])
    monkeypatch.setattr(dc, "YuantaClient", lambda *a, **k: fake)
    _fund_parquet(data_dir / "fundamentals.parquet")

    assert dc.main([]) == 0
    hist = pd.read_parquet(data_dir / "ticker_history.parquet")
    sess_rows = hist[hist["date"] == pd.Timestamp(session)].set_index("ticker")
    assert "AAA" in sess_rows.index and "BBB" not in sess_rows.index       # no bar -> no row
    aaa = sess_rows.loc["AAA"]
    assert aaa["close"] == 50000.0 and aaa["pe"] == 10.0 and aaa["pb"] == 2.0
    assert aaa["sector"] == "Ngân hàng" and aaa["shares"] == 1e6
    ccc = sess_rows.loc["CCC"]
    assert pd.isna(ccc["pe"]) and pd.isna(ccc["pb"])                       # filing older than 400 days
    bbb = hist[hist["ticker"] == "BBB"]
    assert bbb["date"].max() == pd.Timestamp(days[-2])                     # history stops before the session

    sect = pd.read_parquet(data_dir / "sector_history.parquet")
    groups = set(sect[sect["date"] == pd.Timestamp(session)]["group"])
    assert {"VN-Index", "Ngân hàng", "Hóa chất"} <= groups

    csv = data_dir / "daily" / f"pe_pb_{session.isoformat()}.csv"
    assert csv.exists()
    head = csv.read_text(encoding="utf-8").splitlines()[0]
    assert head == ";".join(C.SNAPSHOT_COLS)

    st = json.loads((data_dir / "monitor" / "daily_status.json").read_text())
    assert st["session"] == session.isoformat() and st["snapshot_rows"] == 2

    # second run on the same day: no new session -> exit 0 without touching anything
    before = (data_dir / "ticker_history.parquet").read_bytes()
    assert dc.main([]) == 0
    assert (data_dir / "ticker_history.parquet").read_bytes() == before

    # --force recomputes the same session
    assert dc.main(["--force"]) == 0
    hist2 = pd.read_parquet(data_dir / "ticker_history.parquet")
    assert len(hist2) == len(hist)


def test_uncaught_crash_in_one_ticker_does_not_abort_the_run(data_dir, monkeypatch):
    """sync_symbol catches the expected errors; an unexpected one (malformed bar, dtype
    surprise) must isolate to that ticker instead of killing the whole daily publish."""
    days = trading_days(date(2026, 11, 23), 3)
    bars = lambda c: [{"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 100} for d in days]
    syms = ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF", "BOOM")   # 1 failure in 7 stays under the 20% gate
    fake = FakeHistoryClient({"VNINDEX": bars(1600.0), "AAA": bars(50.0), "DDD": bars(40.0)},
                             stocks=[{"symbol": s, "exchange": "HSX", "type": "ST"} for s in syms])
    monkeypatch.setattr(dc, "YuantaClient", lambda *a, **k: fake)
    _fund_parquet(data_dir / "fundamentals.parquet")
    orig = dc.sync_symbol

    def flaky(client, ticker, *a, **k):
        if ticker == "BOOM":
            raise TypeError("malformed bar from vendor")
        return orig(client, ticker, *a, **k)

    monkeypatch.setattr(dc, "sync_symbol", flaky)
    assert dc.main([]) == 0
    status = json.loads((data_dir / "monitor" / "daily_status.json").read_text(encoding="utf-8"))
    failed = {f["ticker"]: f["error"] for f in status["failures"]}
    assert "BOOM" in failed and "TypeError" in failed["BOOM"]
    assert "AAA" not in failed
    hist = pd.read_parquet(data_dir / "ticker_history.parquet")
    assert "BOOM" not in set(hist["ticker"])       # the healthy tickers still published
    assert {"AAA", "DDD"} <= set(hist["ticker"])


def test_adjustment_storm_caps_inline_redownloads_and_exits_3(data_dir, monkeypatch):
    """A vendor-wide restatement must not storm the API: cap inline re-downloads,
    mark the rest needs_backfill, exit 3 with a committed diagnosis."""
    days = trading_days(date(2026, 11, 23), 3)
    bars = lambda c: [{"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 100} for d in days]
    syms = ("AAA", "BBB", "CCC")
    fake = FakeHistoryClient({"VNINDEX": bars(1600.0), **{s: bars(50.0) for s in syms}},
                             stocks=[{"symbol": s, "exchange": "HSX", "type": "ST"} for s in syms])
    monkeypatch.setattr(dc, "YuantaClient", lambda *a, **k: fake)
    _fund_parquet(data_dir / "fundamentals.parquet")
    rows = [{"date": d, "ticker": t, "close": 50.0 * 2.0 * 1000.0} for t in syms for d in days[:-1]]  # 2x off
    write_parquet_if_changed(C.TICKER_HIST_FILE, pd.DataFrame(rows))
    assert dc.main(["--workers", "1"]) == 3           # sequential -> deterministic cap order
    status = json.loads((data_dir / "monitor" / "daily_status.json").read_text(encoding="utf-8"))
    assert status["adjustment_storm"] is True
    assert status["results"].get("adjusted", 0) >= 1
    assert any("needs_backfill" in f["error"] for f in status["failures"])
    assert status["adjusted_samples"] and "rel med=" in status["adjusted_samples"][0]["note"]


def test_unit_anomaly_fails_loudly_without_redownloading(data_dir, monkeypatch):
    """A ~1000x overlap ratio is a unit/precision change, not an adjustment: never
    re-download (that would corrupt the series), fail the ticker and keep publishing."""
    days = trading_days(date(2026, 11, 23), 3)
    bars = lambda c: [{"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 100} for d in days]
    syms = ("AAA", "BBB", "CCC", "DDD", "EEE")
    fake = FakeHistoryClient({"VNINDEX": bars(1600.0), **{s: bars(50.0) for s in syms}},
                             stocks=[{"symbol": s, "exchange": "HSX", "type": "ST"} for s in syms])
    monkeypatch.setattr(dc, "YuantaClient", lambda *a, **k: fake)
    _fund_parquet(data_dir / "fundamentals.parquet")
    rows = [{"date": d, "ticker": "AAA", "close": 50.0 * 1000.0 * 1000.0} for d in days[:-1]]
    write_parquet_if_changed(C.TICKER_HIST_FILE, pd.DataFrame(rows))   # 1000x off = unit flip

    assert dc.main(["--workers", "1"]) == 0
    calls = [c for c in fake.history_calls if c[0] == "AAA"]
    assert len(calls) == 1                            # overlap fetch only - no full re-download
    status = json.loads((data_dir / "monitor" / "daily_status.json").read_text(encoding="utf-8"))
    failed = {f["ticker"]: f["error"] for f in status["failures"]}
    assert "unit anomaly" in failed.get("AAA", "")
    hist = pd.read_parquet(data_dir / "ticker_history.parquet")
    aaa = hist[hist["ticker"] == "AAA"]               # stored rows kept as-is ...
    assert set(aaa["date"]) == {pd.Timestamp(d) for d in days[:-1]}    # ... no new dates appended
    assert (aaa["close"] == 50.0 * 1000.0 * 1000.0).all()              # ... and values untouched
    sess = hist[hist["date"] == pd.Timestamp(days[-1])]
    assert set(sess["ticker"]) == {"BBB", "CCC", "DDD", "EEE"}         # healthy tickers published


def test_fundamentals_staleness_uses_recorded_fetch_date_not_mtime(data_dir, monkeypatch, caplog):
    import logging
    _fund_parquet(data_dir / "fundamentals.parquet")
    path = data_dir / "fundamentals.parquet"
    df = pd.read_parquet(path)
    df["fetched_date"] = "2025-01-01"                 # old on paper, mtime is "today" after checkout
    write_parquet_if_changed(path, df)
    with caplog.at_level(logging.WARNING, logger="daily"):
        fund = dc.load_fundamentals()
    assert fund is not None and "days old" in caplog.text


def test_distress_caps_inline_redownloads_even_with_few_mismatches(data_dir, monkeypatch):
    """A corporate-action month mismatches ~25% of the universe and must NOT cap; actual
    API distress (syncs failing) must cap early instead of storming the edge."""
    days = trading_days(date(2026, 11, 23), 3)
    bars = lambda c: [{"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 100} for d in days]
    syms = [f"X{i:02d}" for i in range(24)]
    bad = set(sorted(syms)[:16])          # > STORM_FAIL_MIN within the first 20 syncs
    fake = FakeHistoryClient({"VNINDEX": bars(1600.0), **{s: bars(50.0) for s in syms}},
                             stocks=[{"symbol": s, "exchange": "HSX", "type": "ST"} for s in syms])
    orig_hist = fake.history

    def flaky(symbol, start, end_epoch=None):
        if symbol in bad:
            raise YuantaAPIError("edge refused the connection")
        return orig_hist(symbol, start, end_epoch)

    fake.history = flaky
    monkeypatch.setattr(dc, "YuantaClient", lambda *a, **k: fake)
    _fund_parquet(data_dir / "fundamentals.parquet")
    rows = [{"date": d, "ticker": t, "close": 50.0 * 2.0 * 1000.0} for t in syms for d in days[:-1]]
    write_parquet_if_changed(C.TICKER_HIST_FILE, pd.DataFrame(rows))

    assert dc.main(["--workers", "1"]) == 3
    status = json.loads((data_dir / "monitor" / "daily_status.json").read_text(encoding="utf-8"))
    assert status["adjustment_storm"] is True
    assert status["results"].get("failed", 0) >= 6                 # the distressed syncs
    assert any("needs_backfill" in f["error"] for f in status["failures"])


def test_uncaught_crash_leaves_committed_diagnostics(data_dir, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("vendor parser exploded")
    monkeypatch.setattr(dc, "_main", boom)
    try:
        dc.main([])
        raised = False
    except RuntimeError:
        raised = True
    assert raised
    status = json.loads((data_dir / "monitor" / "daily_status.json").read_text(encoding="utf-8"))
    assert "RuntimeError" in status["crash"] and "traceback" in status


def test_silent_death_paths_write_status(data_dir, monkeypatch):
    """The 2026-12-04 16:01 UTC run died without writing any status; every early return
    must now leave a stage marker so the committed JSON says where it died."""
    fake = FakeHistoryClient({"VNINDEX": []}, stocks=[])   # latest_session will find no bars
    monkeypatch.setattr(dc, "YuantaClient", lambda *a, **k: fake)
    assert dc.main([]) == 2
    status = json.loads((data_dir / "monitor" / "daily_status.json").read_text(encoding="utf-8"))
    assert status.get("stage") == "session"


def test_daily_appends_to_existing_multi_day_sector_history(data_dir, monkeypatch):
    """Regression for 2026-12-04 runs #134-#136: stored sector_history has Timestamp dates from
    parquet while the new session's aggregate had datetime.date; concat -> object column ->
    sort_values crashed with 'Cannot compare Timestamp with datetime.date' AFTER writing
    ticker_history.parquet, which then made `git pull --rebase` refuse (unstaged changes)."""
    days = trading_days(date(2026, 11, 23), 6)
    session = days[-1]
    bars = lambda c: [{"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 100} for d in days]
    fake = FakeHistoryClient({"VNINDEX": bars(1600.0), "AAA": bars(50.0), "BBB": bars(30.0)},
                             stocks=[{"symbol": s, "exchange": "HSX", "type": "ST", "ref_p": p}
                                     for s, p in (("AAA", 50000.0), ("BBB", 30000.0))])
    monkeypatch.setattr(dc, "YuantaClient", lambda *a, **k: fake)
    _fund_parquet(data_dir / "fundamentals.parquet")

    prior_rows = [{"date": d, "ticker": "AAA", "close": 50000.0, "pe": 10.0, "pb": 2.0,
                   "sector": "Ngân hàng", "industry": "Ngân hàng", "group": "Ngân hàng",
                   "shares": 1e6, "eps_ttm": 5000.0, "bvps": 25000.0} for d in days[:-1]]
    write_parquet_if_changed(C.TICKER_HIST_FILE, pd.DataFrame(prior_rows))
    prior_agg = metrics.aggregate_snapshot(pd.DataFrame(prior_rows))
    prior_agg["date"] = pd.to_datetime(prior_agg["date"])
    write_parquet_if_changed(C.SECTOR_HIST_FILE, prior_agg)

    assert dc.main([]) == 0
    sect = pd.read_parquet(C.SECTOR_HIST_FILE)
    assert pd.api.types.is_datetime64_any_dtype(sect["date"])
    assert sect["date"].nunique() == len(days)                       # all old days + new session
    vn = sect[(sect["group"] == "VN-Index") & (sect["date"] == pd.Timestamp(session))]
    assert len(vn) == 1 and vn.iloc[0]["count"] == 2                 # exactly one VN-Index row for today


def _healthy_filler(syms=("BBB", "CCC", "DDD", "EEE")):
    """Extra healthy tickers so a single repair in a unit test does not trip tiny-universe
    storm/failure gates meant for the ~412-stock HOSE universe."""
    days = trading_days(date(2026, 11, 23), 6)
    bars = {s: [{"date": d, "o": 30.0, "h": 30.3, "l": 29.7, "c": 30.0, "v": 100} for d in days] for s in syms}
    stocks = [{"symbol": s, "exchange": "HSX", "type": "ST", "ref_p": 30000.0} for s in syms]
    return bars, stocks


def test_legacy_zero_closes_trigger_full_redownload_and_are_purged(data_dir, monkeypatch):
    """vnstock left 0-VND closes on 133 tickers. Overlap zeros (and older zeros) must trigger a
    full Yuanta re-download so no 0-VND close survives in ticker_history.parquet."""
    days = trading_days(date(2026, 11, 23), 6)
    bars = lambda c: [{"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 100} for d in days]
    fb, fs = _healthy_filler()
    fake = FakeHistoryClient({"VNINDEX": bars(1600.0), "AAA": bars(50.0), **fb},
                             stocks=[{"symbol": "AAA", "exchange": "HSX", "type": "ST", "ref_p": 50000.0}, *fs])
    monkeypatch.setattr(dc, "YuantaClient", lambda *a, **k: fake)
    _fund_parquet(data_dir / "fundamentals.parquet")
    rows = [{"date": d, "ticker": "AAA", "close": 0.0 if i in (0, 3) else 50000.0}
            for i, d in enumerate(days[:-1])]
    write_parquet_if_changed(C.TICKER_HIST_FILE, pd.DataFrame(rows))

    assert dc.main(["--workers", "1"]) == 0
    hist = pd.read_parquet(C.TICKER_HIST_FILE)
    assert (hist["close"] > 0).all()
    aaa = hist[hist["ticker"] == "AAA"]
    assert len(aaa) == len(days) and (aaa["close"] == 50000.0).all()  # full series replaced, zeros gone
    status = json.loads((data_dir / "monitor" / "daily_status.json").read_text(encoding="utf-8"))
    assert "AAA" in status["adjusted"]


def test_vpg_internal_1000x_jump_is_repaired_by_redownload(data_dir, monkeypatch):
    """VPG trades below 1,000 VND; vnstock stored 1,000 VND until 2026-10-27 then 990,000 VND.
    That internal 990x jump proves STORED is corrupt, so the ~1000x overlap guard must repair it."""
    days = trading_days(date(2026, 11, 23), 6)
    bars = [{"date": d, "o": 1.0, "h": 1.01, "l": 0.98, "c": 1.0, "v": 100} for d in days]
    fb, fs = _healthy_filler()
    fake = FakeHistoryClient({"VNINDEX": [{"date": d, "o": 1600, "h": 1601, "l": 1599, "c": 1600, "v": 1} for d in days],
                              "VPG": bars, **fb},
                             stocks=[{"symbol": "VPG", "exchange": "HSX", "type": "ST", "ref_p": 1000.0}, *fs])
    monkeypatch.setattr(dc, "YuantaClient", lambda *a, **k: fake)
    _fund_parquet(data_dir / "fundamentals.parquet")
    rows = [{"date": d, "ticker": "VPG", "close": 1000.0 if i < 2 else 990000.0}
            for i, d in enumerate(days[:-1])]
    write_parquet_if_changed(C.TICKER_HIST_FILE, pd.DataFrame(rows))

    assert dc.main(["--workers", "1"]) == 0
    hist = pd.read_parquet(C.TICKER_HIST_FILE)
    vpg = hist[hist["ticker"] == "VPG"]
    assert len(vpg) == len(days) and (vpg["close"] == 1000.0).all()  # repaired to full VND (1.0k x 1000)
    calls = [c for c in fake.history_calls if c[0] == "VPG"]
    assert len(calls) == 2                                           # overlap + full re-download


def test_uniform_stored_unit_error_confirmed_by_board_refp_is_repaired(data_dir, monkeypatch):
    """Even without an internal jump, if stored is uniformly 1000x off while fresh history matches
    the price board's full-VND RefP, stored is the corrupt side and is re-downloaded."""
    days = trading_days(date(2026, 11, 23), 4)
    bars = lambda c: [{"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 100} for d in days]
    fb, fs = _healthy_filler()
    fake = FakeHistoryClient({"VNINDEX": bars(1600.0), "AAA": bars(50.0), **fb},
                             stocks=[{"symbol": "AAA", "exchange": "HSX", "type": "ST", "ref_p": 50000.0}, *fs])
    monkeypatch.setattr(dc, "YuantaClient", lambda *a, **k: fake)
    _fund_parquet(data_dir / "fundamentals.parquet")
    rows = [{"date": d, "ticker": "AAA", "close": 50000.0 * 1000.0} for d in days[:-1]]
    write_parquet_if_changed(C.TICKER_HIST_FILE, pd.DataFrame(rows))

    assert dc.main(["--workers", "1"]) == 0
    hist = pd.read_parquet(C.TICKER_HIST_FILE)
    aaa = hist[hist["ticker"] == "AAA"]
    assert len(aaa) == len(days) and (aaa["close"] == 50000.0).all()


def test_vendor_unit_flip_against_clean_stored_and_board_fails_loudly(data_dir, monkeypatch):
    """If stored matches the board RefP and the FRESH feed is 1000x off, keep stored untouched."""
    days = trading_days(date(2026, 11, 23), 4)
    bars = lambda c: [{"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 100} for d in days]
    fb, fs = _healthy_filler(("CCC", "DDD", "EEE", "FFF"))
    fake = FakeHistoryClient({"VNINDEX": bars(1600.0), "AAA": bars(0.05), "BBB": bars(30.0), **fb},
                             stocks=[{"symbol": s, "exchange": "HSX", "type": "ST", "ref_p": p}
                                     for s, p in (("AAA", 50000.0), ("BBB", 30000.0))] + fs)
    monkeypatch.setattr(dc, "YuantaClient", lambda *a, **k: fake)
    _fund_parquet(data_dir / "fundamentals.parquet")
    rows = [{"date": d, "ticker": "AAA", "close": 50000.0} for d in days[:-1]]
    write_parquet_if_changed(C.TICKER_HIST_FILE, pd.DataFrame(rows))

    assert dc.main(["--workers", "1"]) == 0
    status = json.loads((data_dir / "monitor" / "daily_status.json").read_text(encoding="utf-8"))
    assert any(f["ticker"] == "AAA" and "unit anomaly" in f["error"] for f in status["failures"])
    hist = pd.read_parquet(C.TICKER_HIST_FILE)
    aaa = hist[hist["ticker"] == "AAA"]
    assert set(aaa["date"]) == {pd.Timestamp(d) for d in days[:-1]}  # stored untouched


def test_fundamentals_refresh_recomputes_same_session_ratios_without_new_prices(data_dir, monkeypatch):
    """Weekend / post-filing case: prices are already stored through the latest session, then
    Fundamentals Refresh writes new EPS/BVPS. Both a plain run (fingerprint changed) and --force
    must recompute the session's P/E & P/B from the new fundamentals instead of keeping stale ratios."""
    days = trading_days(date(2026, 11, 23), 6)
    session = days[-1]
    bars = lambda c: [{"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 100} for d in days]
    fb, fs = _healthy_filler()
    fake = FakeHistoryClient({"VNINDEX": bars(1600.0), "AAA": bars(50.0), **fb},
                             stocks=[{"symbol": "AAA", "exchange": "HSX", "type": "ST", "ref_p": 50000.0}, *fs])
    monkeypatch.setattr(dc, "YuantaClient", lambda *a, **k: fake)
    fund_path = data_dir / "fundamentals.parquet"
    _fund_parquet(fund_path)

    assert dc.main(["--workers", "1"]) == 0
    hist = pd.read_parquet(C.TICKER_HIST_FILE).set_index(["ticker", "date"])
    assert hist.loc[("AAA", pd.Timestamp(session)), "pe"] == 10.0      # 50,000 / 5,000

    # New filing halves EPS and doubles BVPS; close prices do not change at all.
    df = pd.read_parquet(fund_path)
    df.loc[df["ticker"] == "AAA", "eps_ttm"] = 2500.0
    df.loc[df["ticker"] == "AAA", "bvps"] = 50000.0
    df["fetched_date"] = "2026-12-05"
    write_parquet_if_changed(fund_path, df)

    assert dc.main(["--workers", "1"]) == 0                            # no --force needed
    hist = pd.read_parquet(C.TICKER_HIST_FILE).set_index(["ticker", "date"])
    assert hist.loc[("AAA", pd.Timestamp(session)), "pe"] == 20.0      # 50,000 / 2,500
    assert hist.loc[("AAA", pd.Timestamp(session)), "pb"] == 1.0       # 50,000 / 50,000
    assert hist.loc[("AAA", pd.Timestamp(session)), "eps_ttm"] == 2500.0
    # Earlier days keep their stored basis (never clobber point-in-time history with flat filings).
    assert hist.loc[("AAA", pd.Timestamp(days[-2])), "pe"] == 10.0

    sect = pd.read_parquet(C.SECTOR_HIST_FILE)
    bank = sect[(sect["group"] == "Ngân hàng") & (sect["date"] == pd.Timestamp(session))]
    assert len(bank) == 1 and bank.iloc[0]["median_pe"] == 20.0 and bank.iloc[0]["median_pb"] == 1.0

    # Third run with no changes at all: early exit, files untouched.
    before = (data_dir / "ticker_history.parquet").read_bytes()
    assert dc.main([]) == 0
    assert (data_dir / "ticker_history.parquet").read_bytes() == before

    # Upgrade path: a daily_status.json without fundamentals_sha256 has never been reconciled.
    status_path = C.MONITOR_DIR / "daily_status.json"
    status = json.loads(status_path.read_text(encoding="utf-8"))
    status.pop("fundamentals_sha256", None)
    status_path.write_text(json.dumps(status), encoding="utf-8")
    df.loc[df["ticker"] == "AAA", "eps_ttm"] = 10000.0
    write_parquet_if_changed(fund_path, df)
    assert dc.main(["--workers", "1"]) == 0
    hist = pd.read_parquet(C.TICKER_HIST_FILE).set_index(["ticker", "date"])
    assert hist.loc[("AAA", pd.Timestamp(session)), "pe"] == 5.0       # 50,000 / 10,000
