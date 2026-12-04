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


# ---- real vendor labels, one per financial layout ------------------------------------
# Extracted verbatim from the statements the sibling tracker stores (2026-12-04). The
# sectors build their FS differently: banks follow the Circular-49 balance sheet
# ("Vốn và các quỹ / Capital and Reserves" instead of a "Vốn chủ sở hữu" line), securities
# post the share count as "Cổ phiếu phổ thông / Common stock", insurers truncate the
# parent-company label mid-word. Vendor typos ("atttributable", "parents company",
# "parent compan") are part of the contract and must keep matching.

VCB_ROWS = [  # Vietnam Joint Stock Bank for Commerce - State Capital Investment, Q3 2026
    _row("KQKD", "Lợi nhuận sau thuế", 9041121.0, 4378, en="Net profit after tax"),
    _row("KQKD", "XLợi nhuận sau thuế của cổ đông của Ngân hàng mẹ (XIII-XIV)", 9033302.0, 4380,
         en="XNet profit atttributable to the equity holders of the Bank"),
    _row("CDKT", "Vốn và các quỹ", 253761146.0, 4325, en="Capital and Reserves"),
    _row("CDKT", "Vốn điều lệ", 83556751.0, 4337, en="Charter capital"),
    _row("CDKT", "Lợi ích cổ đông không kiểm soát", 92442.0, 5699, en="Minority's interest"),
    _row("CDKT", "TỔNG CỘNG TÀI SẢN", 2682408935.0, 4375, en="TOTAL ASSETS"),
    _row("CDKT", "TỔNG NỢ PHẢI TRẢ", 2428647789.0, 4304, en="TOTAL LIABILITIES"),
]
SSI_ROWS = [  # Ho Chi Minh City Securities Corporation, Q3 2026
    _row("KQKD", "LỢI NHUẬN KẾ TOÁN SAU THUẾ TNDN (90-100)", 1124990.9, 4585, en="Net profit after tax"),
    _row("KQKD", "Lợi nhuận sau thuế phân bổ cho chủ sở hữu", 1124923.5, 4587,
         en="Profit after tax for shareholders of the parents company"),
    _row("CDKT", "Vốn chủ sở hữu", 39352489.8, 4478, en="Owner's equity"),
    _row("CDKT", "Cổ phiếu phổ thông", 30032938.0, 5424, en="Common stock"),
    _row("CDKT", "Lợi ích cổ đông không nắm quyền kiểm soát", 230696.0, 4482, en="Minority interest"),
]
BVH_ROWS = [  # Tập đoàn Bảo hiểm Việt Nam, Q3 2026
    _row("KQKD", "Lợi nhuận sau thuế thu nhập doanh nghiệp", 834835.5, 3200, en="Profit after tax"),
    _row("KQKD", "Lợi nhuận sau thuế của cổ đông của Công ty mẹ", 824311.2, 3202,
         en="Profit after tax for shareholders of the parent compan"),
    _row("CDKT", "Vốn chủ sở hữu", 27313151.9, 3097, en="Owner's equity"),
    _row("CDKT", "Vốn góp của chủ sở hữu", 7423227.6, 3161, en="Capital from owners"),
]


def test_bank_layout_circular49_parent_and_capital_and_reserves():
    v, src = pick(VCB_ROWS, "net_income_parent")
    assert v == 9033302.0 and "Bank" in src          # vendor typo "atttributable" still matches
    assert pick(VCB_ROWS, "net_income_total")[0] == 9041121.0
    assert pick(VCB_ROWS, "equity_total")[0] == 253761146.0   # no "Vốn chủ sở hữu" line exists
    assert pick(VCB_ROWS, "charter_capital")[0] == 83556751.0
    assert pick(VCB_ROWS, "minority_interest")[0] == 92442.0
    assert pick(VCB_ROWS, "total_assets")[0] == 2682408935.0
    assert pick(VCB_ROWS, "total_liabilities")[0] == 2428647789.0


def test_securities_layout_parent_typo_and_common_stock():
    assert pick(SSI_ROWS, "net_income_parent")[0] == 1124923.5   # "parents company" typo
    assert pick(SSI_ROWS, "charter_capital")[0] == 30032938.0    # share count posted as Common stock
    assert pick(SSI_ROWS, "equity_total")[0] == 39352489.8
    assert pick(SSI_ROWS, "minority_interest")[0] == 230696.0


def test_insurance_layout_truncated_label_and_vi_fallback():
    assert pick(BVH_ROWS, "net_income_parent")[0] == 824311.2    # EN label truncated at "compan"
    # EN "Capital from owners" matches nothing -> Vietnamese fallback must win
    v, src = pick(BVH_ROWS, "charter_capital")
    assert v == 7423227.6 and src.startswith("[VI fallback]")
