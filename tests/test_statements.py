# tests/test_statements.py
from datetime import date

from scripts.statements import build_statements, merge_statements, statements_to_rows


def _row(rtype, vi, en, value, y, q, norm_id=1, end=None, pub=None):
    return {"report_type": rtype, "year": y, "term": q, "period_end": end or date(y, q * 3, 28),
            "published": pub, "audited": None, "component": "C", "norm_id": norm_id,
            "name_vi": vi, "name_en": en, "value": value}


def test_build_statements_columns_align_with_periods():
    rows = [_row("KQKD", "Doanh thu", "Revenue", 10.0, 2025, 4),
            _row("KQKD", "Doanh thu", "Revenue", 12.0, 2026, 1),
            _row("CDKT", "Vốn", "Equity", 50.0, 2026, 1)]
    st = build_statements(rows)
    assert [(p["y"], p["q"]) for p in st["periods"]] == [(2025, 4), (2026, 1)]
    kq = st["reports"]["KQKD"][0]
    assert kq["v"] == [10.0, 12.0]
    assert st["reports"]["CDKT"][0]["v"] == [None, 50.0]


def test_merge_statements_union_and_nulls_never_erase():
    rows_a = [_row("KQKD", "Doanh thu", "Revenue", 10.0, 2025, 4),
              _row("KQKD", "Doanh thu", "Revenue", 12.0, 2026, 1)]
    rows_b = [_row("KQKD", "Doanh thu", "Revenue", None, 2026, 1),      # restatement gap
              _row("KQKD", "Lợi nhuận", "Profit", 3.0, 2026, 2)]        # new period
    merged = merge_statements(build_statements(rows_a), build_statements(rows_b))
    assert [(p["y"], p["q"]) for p in merged["periods"]] == [(2025, 4), (2026, 1), (2026, 2)]
    rev = [l for l in merged["reports"]["KQKD"] if l["vi"] == "Doanh thu"][0]
    assert rev["v"] == [10.0, 12.0, None]


def test_statements_to_rows_roundtrip():
    rows = [_row("KQKD", "Doanh thu", "Revenue", 10.0, 2026, 1, end=date(2026, 3, 31), pub=date(2026, 4, 30)),
            _row("CDKT", "Vốn", "Equity", 50.0, 2026, 1, norm_id=2, end=date(2026, 3, 31))]
    st = build_statements(rows)
    back = statements_to_rows(st)
    assert len(back) == 2
    by = {(r["report_type"], r["year"], r["term"]): r for r in back}
    assert by[("KQKD", 2026, 1)]["value"] == 10.0
    assert by[("KQKD", 2026, 1)]["published"] == date(2026, 4, 30)
    assert by[("CDKT", 2026, 1)]["name_en"] == "Equity"


def test_impossible_stored_dates_are_healed_on_read():
    rows = [_row("KQKD", "Doanh thu", "Revenue", 10.0, 2026, 3, end=date(2026, 9, 30))]
    st = build_statements(rows)
    st["periods"][0]["end"] = "1970-01-01"          # what the old broken parser stored
    back = statements_to_rows(st)
    assert back[0]["period_end"] == date(2026, 9, 30)   # the (y, q) label wins, never 1970
