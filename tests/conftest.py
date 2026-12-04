# tests/conftest.py
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """Point every config path at a temporary directory (all modules read config at call time)."""
    from scripts import config as C
    monkeypatch.setattr(C, "DATA", tmp_path)
    monkeypatch.setattr(C, "DAILY_DIR", tmp_path / "daily")
    monkeypatch.setattr(C, "FUND_FILE", tmp_path / "fundamentals.parquet")
    monkeypatch.setattr(C, "TICKER_HIST_FILE", tmp_path / "ticker_history.parquet")
    monkeypatch.setattr(C, "SECTOR_HIST_FILE", tmp_path / "sector_history.parquet")
    monkeypatch.setattr(C, "STATEMENTS_DIR", tmp_path / "statements")
    monkeypatch.setattr(C, "FUND_DERIVED_DIR", tmp_path / "fundamentals")
    monkeypatch.setattr(C, "MONITOR_DIR", tmp_path / "monitor")
    monkeypatch.setattr(C, "INDEX_FILE", tmp_path / "index_constituents.json")
    monkeypatch.setattr(C, "INDEX_HIST_FILE", tmp_path / "index_history.parquet")
    return tmp_path


# ------------------------------------------------------------------ fake statement API
# Line items as the field map expects them (title.data[] periods, detail[].data[] items with
# parallel value[] lists) — the same shapes the live API returns.
KQKD_ITEMS = [("Lợi nhuận sau thuế thu nhập doanh nghiệp", "ni_total"),
              ("Lợi nhuận sau thuế của cổ đông công ty mẹ", "ni_parent"),
              ("Lãi cơ bản trên cổ phiếu", "eps")]
CDKT_ITEMS = [("TỔNG CỘNG TÀI SẢN", "assets"), ("D - VỐN CHỦ SỞ HỮU", "equity"),
              ("Lợi ích cổ đông không kiểm soát", "mi"), ("Vốn góp của chủ sở hữu", "cc"),
              ("Nợ phải trả và vốn chủ sở hữu", "liab_eq")]


def quarter_values(y, q, base=100.0):
    k = (y - 2018) * 4 + q
    return {"ni_total": base * k + 7, "ni_parent": base * k, "eps": 1.0, "assets": 1e6,
            "equity": 5000.0 + 10 * k, "mi": 200.0, "cc": 1000.0, "liab_eq": 9e5}


def prev_quarter(y, q):
    return (y - 1, 4) if q == 1 else (y, q - 1)


class FakeStatementClient:
    """Mimics the statement API: the 5 quarters ending at the anchor, newest first."""

    def __init__(self, last=(2026, 3), ignore_anchor=False):
        self.last, self.ignore_anchor, self.calls = last, ignore_anchor, []

    def report(self, stock, rtype, y, q):
        self.calls.append((stock, rtype, y, q))
        if self.ignore_anchor:
            y, q = self.last
        if (y, q) > self.last:                      # the API cannot return quarters that do not exist yet
            y, q = self.last
        periods, cur = [], (y, q)
        for _ in range(5):
            periods.append(cur)
            cur = prev_quarter(*cur)
        title = [{"year_period": py, "term_code": f"Q{pq}", "period_begin": f"{py}-01-01",
                  "period_end": f"{py}-{pq * 3:02d}-28", "audited_status_en": "Reviewed"} for py, pq in periods]
        items = KQKD_ITEMS if rtype == "KQKD" else CDKT_ITEMS
        data = [{"norm_id": 100 + i, "field_name": n, "field_name_en": None,
                 "value": [quarter_values(py, pq)[key] for py, pq in periods]}
                for i, (n, key) in enumerate(items)]
        return {"title": {"data": title}, "detail": [{"report_component_name_en": "X", "data": data}]}

    # universe / sector-index calls used by fetch_fundamentals
    FAKE_LISTINGS = {"HSX": ("AAA", "BBB"), "HNX": ("CCC",), "UPCOM": ("DDD",)}

    def list_stocks(self, exchange=None, index_code=None):
        if index_code is not None:                      # sector-index lookup: legacy shape
            return [{"symbol": s, "exchange": None, "type": "ST"} for s in ("AAA", "BBB", "CCC")]
        return [{"symbol": s, "exchange": exchange, "type": "ST"}
                for s in self.FAKE_LISTINGS.get(exchange, ())]


# ------------------------------------------------------------------ fake history API
def make_bars(start: date, days: list[date], close=50.0, step=0.1):
    """Synthetic history bars in the parsed client format (close in THOUSAND VND, like the API)."""
    bars, c = [], close
    for i, d in enumerate(sorted(days)):
        c = close + step * i
        bars.append({"date": d, "o": c, "h": c * 1.01, "l": c * 0.99, "c": c, "v": 1000.0 * (i + 1)})
    return bars


def trading_days(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


class FakeHistoryClient:
    """Replaces YuantaClient in end-to-end tests: serves canned bars + a canned universe."""

    def __init__(self, bars_by_symbol: dict, stocks: list | None = None):
        self.bars = {k: list(v) for k, v in bars_by_symbol.items()}
        self.stocks = stocks if stocks is not None else []
        self.history_calls: list = []

    def history(self, symbol, start, end_epoch=None):
        self.history_calls.append((symbol, start))
        return [b for b in self.bars.get(symbol, []) if b["date"] >= start]

    def list_stocks(self, exchange=None, index_code=None):
        return list(self.stocks)
