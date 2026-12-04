# tests/test_field_map.py
from scripts.field_map import norm, norm_en, pick


def _row(rtype, vi, value, norm_id=1, en=None):
    return {"report_type": rtype, "name_vi": vi, "name_en": en, "value": value, "norm_id": norm_id,
            "year": 2026, "term": 3, "period_end": None, "published": None, "audited": None, "component": None}


def test_norm_strips_enumerators_and_formula_suffixes():
    # bug-fixed behaviour: anchored regexes once failed on labels like "(20 = 10 - 11)"
    assert norm("XI. Lợi nhuận  sau thuế") == "lợi nhuận sau thuế"
    assert norm("D - VỐN CHỦ SỞ HỮU") == "vốn chủ sở hữu"
    assert norm("6. Lãi/Lỗ ...") .startswith("lãi/lỗ")
    assert norm("Vốn góp của chủ sở hữu (400)") == "vốn góp của chủ sở hữu"
    assert norm("Lưu chuyển tiền thuần trong kỳ (50=20+30+40)") == "lưu chuyển tiền thuần trong kỳ"
    assert norm_en("Owners' equity") == norm_en("Owner's equity") == "owners equity"


def test_pick_prefers_parent_over_total_and_minority():
    rows = [_row("KQKD", "Lợi nhuận sau thuế thu nhập doanh nghiệp", 100.0, 1),
            _row("KQKD", "Lợi nhuận sau thuế của cổ đông công ty mẹ", 90.0, 2),
            _row("KQKD", "Lợi ích cổ đông không kiểm soát", 10.0, 3)]
    v, src = pick(rows, "net_income_parent")
    assert v == 90.0 and "mẹ" in src
    v, _ = pick(rows, "net_income_total")
    assert v == 100.0


def test_pick_english_first_vietnamese_fallback():
    rows = [_row("KQKD", "Lợi nhuận sau thuế của cổ đông công ty mẹ", 90.0, 2,
                 en="Profit after tax for shareholders of parent company")]
    v, src = pick(rows, "net_income_parent")
    assert v == 90.0 and src.startswith("[EN]")
    rows_vi_only = [_row("KQKD", "Lợi nhuận sau thuế của cổ đông công ty mẹ", 90.0, 2, en=None)]
    v, src = pick(rows_vi_only, "net_income_parent")
    assert v == 90.0 and src.startswith("[VI fallback]")


def test_equity_line_not_liabilities_plus_equity():
    rows = [_row("CDKT", "Nợ phải trả và vốn chủ sở hữu", 9000.0, 5),
            _row("CDKT", "VỐN CHỦ SỞ HỮU", 5000.0, 6)]
    v, _ = pick(rows, "equity_total")
    assert v == 5000.0


def test_charter_capital_variants():
    for vi in ("Vốn góp của chủ sở hữu", "Vốn điều lệ", "Vốn đầu tư của chủ sở hữu"):
        assert pick([_row("CDKT", vi, 1000.0, 7)], "charter_capital")[0] == 1000.0
    assert pick([_row("CDKT", "Doanh thu", 5.0, 8)], "charter_capital") == (None, None)


def test_minority_and_totals_for_derivation():
    rows = [_row("CDKT", "Lợi ích cổ đông không kiểm soát", 200.0, 9),
            _row("CDKT", "TỔNG CỘNG TÀI SẢN", 1e6, 10),
            _row("CDKT", "Nợ phải trả", 9e5, 11)]
    assert pick(rows, "minority_interest")[0] == 200.0
    assert pick(rows, "total_assets")[0] == 1e6
    assert pick(rows, "total_liabilities")[0] == 9e5
