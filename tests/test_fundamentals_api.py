# tests/test_fundamentals_api.py
from datetime import date

from scripts import config as C
import pytest

from scripts.fundamentals_api import (
    FundamentalsClient, assumed_publish, expected_latest_quarter, parse_date, parse_report,
    prev_quarter, quarter_end, sane_period_end, walk_back,
)
from scripts.yuanta_api import YuantaAPIError, vn_midnight_epoch

from .conftest import FakeStatementClient


def test_quarter_arithmetic():
    assert prev_quarter(2026, 1) == (2025, 4) and prev_quarter(2026, 3) == (2026, 2)
    assert quarter_end(2026, 3) == date(2026, 9, 30)
    assert quarter_end(2024, 4) == date(2024, 12, 31)   # leap year still ends Dec 31
    assert assumed_publish(date(2026, 9, 30), 3) == date(2026, 10, 30)


def test_expected_latest_quarter():
    assert expected_latest_quarter(date(2026, 11, 19)) == (2026, 3)   # Q3 deadline (30d) passed
    assert expected_latest_quarter(date(2026, 12, 4)) == (2026, 3)    # Q4 not publishable until 2027-03-31
    assert expected_latest_quarter(date(2026, 4, 10)) == (2025, 4)    # Q4-2025 deadline 2026-03-31 passed
    assert expected_latest_quarter(date(2026, 2, 1)) == (2025, 3)


def test_parse_date_accepts_every_format_the_api_might_send():
    target = date(2026, 9, 30)
    ms = vn_midnight_epoch(target) * 1000
    for raw in ("2026-09-30", "2026-09-30T00:00:00", "30/09/2026", 20260930, "20260930",
                ms, str(ms), vn_midnight_epoch(target), f"/Date({ms})/"):
        assert parse_date(raw) == target, raw
    # the old parser turned epoch-looking numbers into 1970-01-01 — never again
    assert parse_date(0) is None and parse_date(None) is None and parse_date("junk") is None
    assert parse_date(float("nan")) is None


def test_sane_period_end_quarter_label_wins():
    assert sane_period_end(2026, 3, date(1970, 1, 1)) == date(2026, 9, 30)
    assert sane_period_end(2026, 3, None) == date(2026, 9, 30)
    assert sane_period_end(2026, 3, date(2026, 9, 29)) == date(2026, 9, 29)      # plausible: kept
    assert sane_period_end(2026, 3, date(2026, 1, 15)) == date(2026, 9, 30)      # >120 days off: dropped


def test_parse_report_handles_nulls_and_odd_periods():
    ms = vn_midnight_epoch(date(2026, 9, 30)) * 1000
    resp = {"title": {"data": [
                {"year_period": 2026, "term_code": "Q3", "period_end": ms},
                {"year_period": 2026, "term_code": "Q2", "period_end": 0},
                {"year_period": "junk", "term_code": "Q1"},
            ]},
            "detail": [{"report_component_name_en": "Results",
                        "data": [{"norm_id": 1, "field_name": "x", "field_name_en": None, "value": [10, None, 30]}]}]}
    rows = parse_report(resp, "KQKD")
    assert [(r["year"], r["term"], r["period_end"], r["value"]) for r in rows] == [
        (2026, 3, date(2026, 9, 30), 10.0),
        (2026, 2, date(2026, 6, 30), None),        # null value kept as None, date healed from the label
    ]


def test_walk_back_reaches_floor_and_stops_when_paging_is_ignored():
    c = FakeStatementClient(last=(2026, 3))
    rows = walk_back(c, "ANV", "KQKD", (2026, 3), floor_year=2024, max_batches=16)
    # window 1: 2025Q3..2026Q3; oldest 2025Q3 > floor -> window 2 anchored 2025Q2: 2024Q2..2025Q2;
    # its oldest year 2024 <= floor -> stop. Union = 2024Q2..2026Q3 = 10 quarters.
    periods = sorted({(r["year"], r["term"]) for r in rows})
    assert periods[0] == (2024, 2) and periods[-1] == (2026, 3) and len(periods) == 10
    assert len(c.calls) == 2                         # two 5-quarter windows were anchored
    # a client that ignores the anchor must not loop forever
    c2 = FakeStatementClient(last=(2026, 3), ignore_anchor=True)
    rows2 = walk_back(c2, "ANV", "KQKD", (2026, 3), floor_year=2000, max_batches=16)
    assert len(c2.calls) == 2 and len({(r["year"], r["term"]) for r in rows2}) == 5


def test_walk_back_uses_config_floor_by_default(monkeypatch):
    monkeypatch.setattr(C, "FUND_FLOOR_YEAR", 2025)
    c = FakeStatementClient(last=(2026, 3))
    rows = walk_back(c, "ANV", "KQKD", (2026, 3))
    # first window already touches the floor year -> exactly one call, 2025Q3..2026Q3
    assert min((r["year"], r["term"]) for r in rows) == (2025, 3)
    assert len(c.calls) == 1


class _HostProbe(FundamentalsClient):
    """Transport stub: records every host tried, fails the ones listed as dead."""
    def __init__(self, dead):
        super().__init__()
        self.calls, self.dead = [], set(dead)

    def _get(self, url, params=None):
        self.calls.append(url)
        if any(url.startswith(d) for d in self.dead):
            raise YuantaAPIError("connect timeout")
        return {"success": True, "response": {"ping": 1}}


def test_report_falls_back_to_second_host_and_pins_it():
    probe = _HostProbe(["https://ysradar.yuanta.com.vn"])
    assert probe.report("VCB", "KQKD", 2026, 3) == {"ping": 1}
    assert len(probe.calls) == 2 and probe.calls[1].startswith("https://ysradarapi.")
    probe.calls.clear()
    probe.report("VCB", "KQKD", 2026, 3)          # pinned host used; dead one never retried
    assert len(probe.calls) == 1


def test_report_raises_when_every_host_is_dead():
    probe = _HostProbe(["https://ysradar.yuanta.com.vn", "https://ysradarapi.yuanta.com.vn"])
    with pytest.raises(YuantaAPIError):
        probe.report("VCB", "KQKD", 2026, 3)
    assert len(probe.calls) == 2


class _PayloadProbe(FundamentalsClient):
    def __init__(self, payloads):
        super().__init__()
        self.payloads = list(payloads)
        self.calls = []

    def _get(self, url, params=None):
        self.calls.append(url)
        return self.payloads.pop(0)


def test_report_not_found_error_1005_is_empty_history_not_failure():
    c = _PayloadProbe([{"success": False, "response": None,
                        "error": {"error_code": 1005, "message": "Financial report not found"}}])
    assert c.report("AVG", "KQKD", 2026, 3) == {}
    assert len(c.calls) == 1                          # definitive empty: second host not needed


def test_unpinned_success_false_tries_second_host_once():
    c = _PayloadProbe([{"success": False, "response": None, "error": {"error_code": 4040}},
                       {"success": True, "response": {"ok": 1}}])
    assert c.report("VCB", "KQKD", 2026, 3) == {"ok": 1}
    assert len(c.calls) == 2 and c.calls[1].startswith("https://ysradarapi.")


def test_walk_back_keeps_newer_quarters_when_vendor_sql_error_hits_old_batch():
    """Observed on ~20 tickers: 2021Q3 / 2022Q4 return error_code 5001 (pyodbc.IntegrityError).
    Newer quarters already fetched must survive instead of failing the whole stock."""
    base = FakeStatementClient(last=(2026, 3))

    class FlakyOldQuarter:
        def __init__(self):
            self.calls = 0

        def report(self, stock, rtype, y, q):
            self.calls += 1
            if (y, q) <= (2025, 2):                  # second window explodes on the older anchor
                raise YuantaAPIError("error_code 5001: pyodbc.IntegrityError 23000")
            return base.report(stock, rtype, y, q)

    c = FlakyOldQuarter()
    rows = walk_back(c, "ASG", "KQKD", (2026, 3), floor_year=2014, max_batches=16)
    periods = sorted({(r["year"], r["term"]) for r in rows})
    assert periods == [(2025, 3), (2025, 4), (2026, 1), (2026, 2), (2026, 3)]
    assert c.calls == 2                              # stopped at the broken older batch


def test_walk_back_raises_when_first_batch_fails():
    class DeadFirst:
        def report(self, *a, **k):
            raise YuantaAPIError("connect timeout")

    with pytest.raises(YuantaAPIError):
        walk_back(DeadFirst(), "VCB", "KQKD", (2026, 3))

