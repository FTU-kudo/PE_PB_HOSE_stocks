# scripts/build_dashboard.py
"""Build the self-contained GitHub Pages dashboards (EN + VI) with light/dark mode.

Everything the browser needs is inlined: payload JSON, UI dictionary, styles and
hand-written Chart.js plugins for the shared crosshair tooltip and the line-focus
dimming. Templates are plain strings filled by get_dashboard_html(), which refuses to
emit a page if any __TOKEN__ is left unfilled."""
import json, re, sys
from datetime import timedelta, datetime, timezone, timezone as _tz
from pathlib import Path

import numpy as np
import pandas as pd

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from scripts.config import (
    VINGROUP_TICKERS, VINGROUP_GROUP,
    TICKER_HIST_FILE, SECTOR_HIST_FILE,
    INDEX_HIST_FILE, INDEX_SCOPES,
    DOCS_DIR
)

SECTOR_TRANSLATION = {
    'Bán buôn': 'Wholesale',
    'Tiện ích': 'Utilities',
    'Thiết bị điện': 'Electrical Equipment',
    'Dịch vụ lưu trú, ăn uống, giải trí': 'Accommodation & Entertainment',
    'Ngân hàng': 'Banking',
    'Chứng khoán': 'Securities',
    'Bất động sản': 'Real Estate',
    'SX Phụ trợ': 'Auxiliary Manufacturing',
    'Chăm sóc sức khỏe': 'Healthcare',
    'Nông - Lâm - Ngư': 'Agriculture, Forestry & Fishery',
    'Vật liệu xây dựng': 'Construction Materials',
    'Xây dựng': 'Construction',
    'Khai khoáng': 'Mining',
    'Bán lẻ': 'Retail',
    'Hóa chất': 'Chemicals',
    'SX Thiết bị, máy móc': 'Machinery & Equipment',
    'Thực phẩm - Đồ uống': 'Food & Beverage',
    'Vận tải - kho bãi': 'Transportation & Logistics',
    'Công nghệ và thông tin': 'Information Technology',
    'SX Hàng gia dụng': 'Household Goods',
    'Bảo hiểm': 'Insurance',
    'Chế biến Thủy sản': 'Seafood Processing',
    'Sản phẩm cao su': 'Rubber Products',
    'Dịch vụ tư vấn, hỗ trợ': 'Consulting & Support Services',
    'Tài chính khác': 'Other Financials',
    'Unknown': 'Unknown',
    'Vingroup Ecosystem': 'Vingroup Ecosystem',
    'VN-Index': 'VN-Index',
    # --- current ICB level-2 sector names (post-migration classification) ---
    'Công nghệ Thông tin': 'Information Technology',
    'Du lịch và Giải trí': 'Travel & Leisure',
    'Dầu khí': 'Oil & Gas',
    'Dịch vụ tài chính': 'Financial Services',
    'Hàng & Dịch vụ Công nghiệp': 'Industrial Goods & Services',
    'Hàng cá nhân & Gia dụng': 'Personal & Household Goods',
    'Thực phẩm và đồ uống': 'Food & Beverage',
    'Truyền thông': 'Telecommunications & Media',
    'Viễn thông': 'Telecommunications',
    'Tài nguyên Cơ bản': 'Basic Resources',
    'Xây dựng và Vật liệu': 'Construction & Materials',
    'Y tế': 'Health Care',
    'Ô tô và phụ tùng': 'Automobiles & Parts',
    'Điện, nước & xăng dầu khí đốt': 'Utilities',
    # --- legacy group names still present in the 5-year sector history ---
    'SX Nhựa - Hóa chất': 'Plastics & Chemicals'
}

# ICB level-4 industry names as stored by classification.py (Vietnamese) -> English.
# The English page renders these in the stock table; the Vietnamese page keeps them raw.
INDUSTRY_TRANSLATION = {
    'Bán lẻ phức hợp': 'General Retail',
    'Bảo hiểm nhân thọ': 'Life Insurance',
    'Bảo hiểm phi nhân thọ': 'Non-Life Insurance',
    'Bất động sản': 'Real Estate',
    'Chuyển phát nhanh': 'Courier Services',
    'Chăm sóc y tế': 'Health Care Services',
    'Containers & Đóng gói': 'Containers & Packaging',
    'Công nghiệp phức hợp': 'Industrial Conglomerates',
    'Dược phẩm': 'Pharmaceuticals',
    'Dịch vụ Máy tính': 'Computer Services',
    'Dịch vụ giải trí': 'Recreation Services',
    'Dịch vụ tiêu dùng chuyên ngành': 'Specialized Consumer Services',
    'Dịch vụ truyền thông': 'Media Services',
    'Dịch vụ vận tải': 'Transportation Services',
    'Giải trí & Truyền thông': 'Entertainment & Media',
    'Hàng May mặc': 'Clothing & Accessories',
    'Hàng cá nhân': 'Personal Products',
    'Hàng không': 'Airlines',
    'Hàng điện & điện tử': 'Electrical & Electronic Goods',
    'Internet': 'Internet',
    'Khai khoáng': 'Mining',
    'Kho bãi, hậu cần và bảo dưỡng': 'Warehousing & Logistics',
    'Khách sạn': 'Hotels',
    'Lâm sản và Chế biến gỗ': 'Forestry & Wood Products',
    'Lốp xe': 'Tires',
    'Máy công nghiệp': 'Industrial Machinery',
    'Môi giới chứng khoán': 'Securities Brokerage',
    'Ngân hàng': 'Banking',
    'Nhựa, cao su & sợi': 'Plastics, Rubber & Textiles',
    'Nuôi trồng nông & hải sản': 'Farming & Aquaculture',
    'Nước': 'Water',
    'Phân phối hàng chuyên dụng': 'Specialized Wholesale',
    'Phân phối thực phẩm': 'Food Distribution',
    'Phân phối xăng dầu & khí đốt': 'Petroleum & Gas Distribution',
    'Phần mềm': 'Software',
    'Sách, ấn bản & sản phẩm văn hóa': 'Books, Publications & Cultural Products',
    'Sản phẩm hóa dầu, Nông dược & Hóa chất khác': 'Petrochemicals, Agrochemicals & Other Chemicals',
    'Sản xuất & Phân phối Điện': 'Electricity Production & Distribution',
    'Sản xuất bia': 'Brewers',
    'Sản xuất giấy': 'Paper Products',
    'Sản xuất và Khai thác dầu khí': 'Oil & Gas Production',
    'Sản xuất ô tô': 'Automobile Manufacturing',
    'Thiết bị gia dụng': 'Household Appliances',
    'Thiết bị viễn thông': 'Telecommunications Equipment',
    'Thiết bị và Dịch vụ Dầu khí': 'Oil & Gas Equipment & Services',
    'Thiết bị văn phòng': 'Office Equipment',
    'Thiết bị y tế': 'Medical Equipment',
    'Thiết bị điện': 'Electrical Equipment',
    'Thuốc lá': 'Tobacco',
    'Thép và sản phẩm thép': 'Steel',
    'Thực phẩm': 'Food Products',
    'Tài chính cá nhân': 'Consumer Finance',
    'Tư Vấn, Định giá, Môi giới Bất động sản': 'Real Estate Consultancy, Valuation & Brokerage',
    'Tư vấn & Hỗ trợ KD': 'Business Consulting & Support',
    'Vận tải Thủy': 'Marine Shipping',
    'Vận tải hành khách & Du lịch': 'Passenger Transport & Travel',
    'Vật liệu xây dựng & Nội thất': 'Construction Materials & Furnishings',
    'Xây dựng': 'Construction',
    'Đồ chơi': 'Toys',
    'Đồ gia dụng một lần': 'Disposable Household Goods',
    'Đồ uống & giải khát': 'Beverages',
    # --- remaining ICB level-3/4 industries across all exchanges (HSX/HNX/UPCOM) ---
    'Chất thải & Môi trường': 'Waste & Environmental Services',
    'Công nghệ sinh học': 'Biotechnology',
    'Dụng cụ y tế': 'Medical Supplies',
    'Giầy dép': 'Footwear',
    'Khai thác Than': 'Coal Mining',
    'Khai thác vàng': 'Gold Mining',
    'Kim Loại màu': 'Nonferrous Metals',
    'Nhà cung cấp thiết bị': 'Industrial Suppliers',
    'Nhà hàng và quán bar': 'Restaurants & Bars',
    'Nhôm': 'Aluminum',
    'OTHER': 'Other',
    'Phần cứng': 'Computer Hardware',
    'Phụ tùng ô tô': 'Auto Parts',
    'Quản lý tài sản': 'Asset Management',
    'Quỹ đầu tư': 'Investment Funds',
    'Tiện ích khác': 'Other Utilities',
    'Tài chính đặc biệt': 'Specialty Finance',
    'Tái bảo hiểm': 'Reinsurance',
    'Vang & Rượu mạnh': 'Distillers & Vintners',
    'Viễn thông cố định': 'Fixed Line Telecommunications',
    'Viễn thông di động': 'Mobile Telecommunications',
    'Xe tải & Đóng tàu': 'Commercial Vehicles & Shipbuilding',
    'Điện tử tiêu dùng': 'Consumer Electronics',
    'Đào tạo & Việc làm': 'Education & Employment Services',
    'Đường sắt': 'Rail Transportation',
    'Đồ gia dụng lâu bền': 'Durable Household Products',
    'Unknown': 'Unknown'
}

UI_STR = {
    'en': {
        'page_title': 'VN-HOSE P/E & P/B Dashboard',
        'title': '📊 VN-HOSE P/E & P/B',
        'as_of': 'As of',
        'valid_stocks': 'Valid stocks',
        'out_of': 'out of',
        'light_mode': 'Light mode',
        'dark_mode': 'Dark mode',
        'data_updated': 'Data updated',
        'prev_sess': 'vs previous session',
        'no_prev': 'no earlier session stored',
        'hose_wpe': 'HOSE Weighted P/E',
        'hose_pe': 'HOSE Median P/E',
        'hose_wpb': 'HOSE Weighted P/B',
        'hose_pb': 'HOSE Median P/B',
        'cap_weighted': 'Capitalization-weighted',
        'all_hose': 'All HOSE stocks',
        'vingroup': '🏙️ Vingroup Ecosystem',
        'special_group': 'Special Group',
        'close': 'Close',
        'market_val': '⚖️ Market Valuation',
        'exclude_vin': 'Sectors excluded from the VN-Index calculation (the rest of HOSE stays in):',
        'sec_wpe': '📊 Sector Weighted P/E',
        'sec_wpb': '📊 Sector Weighted P/B',
        'sec_pe': '📊 Sector Median P/E',
        'pe_legend': 'Green <12 · Blue <20 · Yellow <30 · Red ≥30',
        'sec_pb': '📊 Sector Median P/B',
        'pb_legend': 'Lower = cheaper vs book value',
        'sec_trend': '📈 Sector Trend',
        'sel_display': 'Sectors on the chart',
        'sel_all': '✅ Select all',
        'desel_all': '❌ Deselect all',
        'sel_vnidx': '📈 VN-Index only',
        'trend_msg': 'Trend appears after the second trading day.',
        'sector_filter': 'Sector filter',
        'search_sectors': 'Search sectors…',
        'n_selected': 'selected',
        'n_excluded': 'excluded',
        'clear': 'Clear',
        'no_match': 'No matches',
        'none_sel': 'No sector selected — pick at least one to draw a line.',
        'none_excl': 'Nothing excluded — the dashed lines match the index.',
        'hover_hint': 'Hover a legend entry or a chip to isolate that line.',
        'idx_title': '🔍 Index Valuation',
        'idx_sub': 'Pick an index scope to see its P/E & P/B. Members without HOSE-listed price history are excluded.',
        'idx_sub_hose': 'HOSE is the whole market — the four cards at the top already show these totals.',
        'idx_pick': 'Index scope',
        'idx_members': 'Members with data',
        'idx_weighted': 'Weighted P/E',
        'idx_median': 'Median P/E',
        'idx_wpb': 'Weighted P/B',
        'idx_medpb': 'Median P/B',
        'idx_msg': 'Index history not available yet.',
        'idx_p25': 'P/E p25–p75',
        'all_stocks': '📋 All HOSE Stocks',
        'ticker': 'Ticker',
        'close_vnd': 'Close (VND)',
        'sector': 'Sector',
        'industry': 'Industry',
        'group': 'Group',
        'footer': 'Auto-updated daily via GitHub Actions · Chart.js',
        'lang_toggle': '🇻🇳 Tiếng Việt',
        'lang_link': 'index-vi.html',
        'metric_wpe': 'Weighted P/E',
        'metric_wpb': 'Weighted P/B',
        'metric_pe': 'Median P/E',
        'metric_pb': 'Median P/B',
        's_vni_wpe': 'VN-Index W P/E',
        's_vni_wpe_ex': 'VN-Index W P/E (excluded)',
        's_vni_wpb': 'VN-Index W P/B',
        's_vni_wpb_ex': 'VN-Index W P/B (excluded)',
        'dt_search': 'Filter:',
        'dt_length': 'Show _MENU_ stocks',
        'dt_info': 'Showing _START_–_END_ of _TOTAL_ stocks',
        'dt_info_empty': 'No stocks to show',
        'dt_info_filtered': '(filtered from _MAX_ total)',
        'dt_empty': 'No matching stocks',
        'dt_first': '«',
        'dt_last': '»',
        'dt_next': '›',
        'dt_prev': '‹',
        'dt_all': 'All',
        'y_pe': 'P/E',
        'y_pb': 'P/B',
        'table_hint': 'Hover a row to inspect it · click a column header to sort · the ticker column stays pinned while you scroll sideways.',
        'axis_left': 'left axis',
        'axis_right': 'right axis',
        'formula': 'PE = Close / TTM EPS · PB = Close / BVPS',
        'hide_stats': 'Hide the summary (same numbers as the cards above)',
        'lang_hreflang': 'vi'
    },
    'vi': {
        'page_title': 'Định giá P/E & P/B sàn HOSE',
        'title': '📊 Định giá P/E & P/B sàn HOSE',
        'as_of': 'Ngày',
        'valid_stocks': 'Cổ phiếu hợp lệ',
        'out_of': 'trên tổng',
        'light_mode': 'Giao diện sáng',
        'dark_mode': 'Giao diện tối',
        'data_updated': 'Dữ liệu cập nhật',
        'prev_sess': 'so với phiên trước',
        'no_prev': 'chưa có phiên trước',
        'hose_wpe': 'P/E Trung bình (HOSE)',
        'hose_pe': 'P/E Trung vị (HOSE)',
        'hose_wpb': 'P/B Trung bình (HOSE)',
        'hose_pb': 'P/B Trung vị (HOSE)',
        'cap_weighted': 'Trọng số theo Vốn hóa',
        'all_hose': 'Toàn bộ cổ phiếu HOSE',
        'vingroup': '🏙️ Hệ sinh thái Vingroup',
        'special_group': 'Nhóm Đặc biệt',
        'close': 'Giá',
        'market_val': '⚖️ Định giá Thị trường',
        'exclude_vin': 'Các nhóm ngành bị loại khỏi cách tính VN-Index (phần còn lại của HOSE vẫn được tính):',
        'sec_wpe': '📊 P/E Theo Vốn Hóa',
        'sec_wpb': '📊 P/B Theo Vốn Hóa',
        'sec_pe': '📊 P/E Trung vị Ngành',
        'pe_legend': 'Xanh lá <12 · Xanh dương <20 · Vàng <30 · Đỏ ≥30',
        'sec_pb': '📊 P/B Trung vị Ngành',
        'pb_legend': 'Thấp hơn = rẻ hơn so với giá trị sổ sách',
        'sec_trend': '📈 Xu Hướng Định Giá',
        'sel_display': 'Các nhóm ngành hiển thị trên biểu đồ',
        'sel_all': '✅ Chọn tất cả',
        'desel_all': '❌ Bỏ chọn tất cả',
        'sel_vnidx': '📈 Chỉ chọn VN-Index',
        'trend_msg': 'Xu hướng sẽ xuất hiện sau ngày giao dịch thứ 2.',
        'sector_filter': 'Bộ lọc ngành',
        'search_sectors': 'Tìm ngành…',
        'n_selected': 'đã chọn',
        'n_excluded': 'bị loại',
        'clear': 'Xóa',
        'no_match': 'Không có kết quả',
        'none_sel': 'Chưa chọn ngành nào — hãy chọn ít nhất một ngành để vẽ đường.',
        'none_excl': 'Chưa loại trừ ngành nào — đường nét đứt trùng với đường chỉ số.',
        'hover_hint': 'Rê chuột lên chú giải hoặc chip để làm nổi bật đường đó.',
        'idx_title': '🔍 Định Giá Theo Rổ Chỉ Số',
        'idx_sub': 'Chọn rổ chỉ số để xem P/E & P/B. Thành viên chưa có lịch sử giá trên HOSE sẽ bị loại trừ.',
        'idx_sub_hose': 'HOSE là toàn bộ thị trường — 4 thẻ phía trên đã hiển thị chính các số liệu này.',
        'idx_pick': 'Rổ chỉ số',
        'idx_members': 'Thành viên có dữ liệu',
        'idx_weighted': 'P/E Theo Vốn Hóa',
        'idx_median': 'P/E Trung Vị',
        'idx_wpb': 'P/B Theo Vốn Hóa',
        'idx_medpb': 'P/B Trung Vị',
        'idx_msg': 'Chưa có lịch sử định giá theo rổ chỉ số.',
        'idx_p25': 'P/E p25–p75',
        'all_stocks': '📋 Toàn bộ cổ phiếu HOSE',
        'ticker': 'Mã CP',
        'close_vnd': 'Giá Đóng Cửa (VNĐ)',
        'sector': 'Nhóm Ngành',
        'industry': 'Ngành Nghề',
        'group': 'Nhóm',
        'footer': 'Cập nhật tự động mỗi ngày qua GitHub Actions · Chart.js',
        'lang_toggle': '🇬🇧 English',
        'lang_link': 'index.html',
        'metric_wpe': 'P/E (Vốn hóa)',
        'metric_wpb': 'P/B (Vốn hóa)',
        'metric_pe': 'P/E (Trung vị)',
        'metric_pb': 'P/B (Trung vị)',
        's_vni_wpe': 'VN-Index P/E (Vốn hóa)',
        's_vni_wpe_ex': 'VN-Index P/E (Vốn hóa, loại trừ)',
        's_vni_wpb': 'VN-Index P/B (Vốn hóa)',
        's_vni_wpb_ex': 'VN-Index P/B (Vốn hóa, loại trừ)',
        'dt_search': 'Lọc:',
        'dt_length': 'Hiển thị _MENU_ mã',
        'dt_info': 'Hiển thị _START_–_END_ trên _TOTAL_ mã',
        'dt_info_empty': 'Không có mã nào',
        'dt_info_filtered': '(lọc từ _MAX_ mã)',
        'dt_empty': 'Không tìm thấy mã phù hợp',
        'dt_first': '«',
        'dt_last': '»',
        'dt_next': '›',
        'dt_prev': '‹',
        'dt_all': 'Tất cả',
        'y_pe': 'P/E',
        'y_pb': 'P/B',
        'table_hint': 'Rê chuột lên hàng để xem · bấm tiêu đề cột để sắp xếp · cột mã CP luôn cố định khi cuộn ngang.',
        'axis_left': 'trục trái',
        'axis_right': 'trục phải',
        'formula': 'PE = Giá / EPS 4 quý · PB = Giá / BVPS',
        'hide_stats': 'Ẩn phần tóm tắt (trùng số liệu với các thẻ phía trên)',
        'lang_hreflang': 'en'
    }
}


def _safe(v):
    if v is None:
        return None
    try:
        if np.isnan(v) or np.isinf(v):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (float, np.floating)):
        return round(float(v), 2)
    return v


def _records(df):
    return [{k: _safe(v) for k, v in r.items()} for r in df.to_dict("records")]


def load_data():
    for p in (TICKER_HIST_FILE, SECTOR_HIST_FILE):
        if not Path(p).exists():
            print(f"ERROR: {p} not found. Run daily_compute.py first.")
            sys.exit(1)
    tick_h = pd.read_parquet(TICKER_HIST_FILE)
    sect_h = pd.read_parquet(SECTOR_HIST_FILE)
    tick_h["date"] = pd.to_datetime(tick_h["date"])
    sect_h["date"] = pd.to_datetime(sect_h["date"])
    ld = tick_h["date"].max()
    c5y = ld - timedelta(days=365 * 5)
    return (tick_h[tick_h["date"] == ld].copy(),
            tick_h[tick_h["date"] >= c5y].copy(),
            sect_h[sect_h["date"] == ld].copy(),
            sect_h[sect_h["date"] >= c5y].copy(),
            ld)


def load_index_hist():
    """Per-scope index aggregates from index_scope.py; None when the file is absent
    (first deploy before the daily job has produced it)."""
    if not Path(INDEX_HIST_FILE).exists():
        return None
    ixh = pd.read_parquet(INDEX_HIST_FILE)
    ixh["date"] = pd.to_datetime(ixh["date"])
    return ixh


IDX_TREND_CAP = 250   # trading days of per-scope history shipped to the browser


def build_index_payload(ixh):
    """{scopes: [latest snapshot per scope], trend: {code: {dates, wpe, wpb, pe, pb, count}}}.
    Trend is capped to the most recent IDX_TREND_CAP sessions per scope to keep the
    embedded JSON small; the snapshot always covers the latest stored date per scope."""
    if ixh is None or ixh.empty:
        return None
    ixh = ixh.copy()
    ixh["date"] = pd.to_datetime(ixh["date"])   # index_history stores dates as strings
    scopes, trend = [], {}
    for code, sub in ixh.groupby("group"):
        sub = sub.sort_values("date")
        latest = sub.iloc[-1]
        scopes.append({"code": code, "label": INDEX_SCOPES.get(code, code),
                       "count": int(latest["count"]),
                       "valid_pe": int(latest["valid_pe"]), "valid_pb": int(latest["valid_pb"]),
                       "median_pe": _safe(latest["median_pe"]), "median_pb": _safe(latest["median_pb"]),
                       "weighted_pe": _safe(latest["weighted_pe"]), "weighted_pb": _safe(latest["weighted_pb"]),
                       "p25_pe": _safe(latest["p25_pe"]), "p75_pe": _safe(latest["p75_pe"]),
                       "date": latest["date"].strftime("%Y-%m-%d")})
        tail = sub.tail(IDX_TREND_CAP)
        trend[code] = {"dates": tail["date"].dt.strftime("%Y-%m-%d").tolist(),
                       "wpe": [_safe(v) for v in tail["weighted_pe"]],
                       "wpb": [_safe(v) for v in tail["weighted_pb"]],
                       "pe": [_safe(v) for v in tail["median_pe"]],
                       "pb": [_safe(v) for v in tail["median_pb"]],
                       "count": [int(v) for v in tail["count"]]}
    scopes.sort(key=lambda s: (s["code"] != "HOSE", s["code"]))   # HOSE first, then alphabetical
    return {"scopes": scopes, "trend": trend,
            "last_date": ixh["date"].max().strftime("%Y-%m-%d")}


def translate_df(df, lang):
    if lang == "en":
        missing = {}
        # Pre-migration history stored sector-level names in `industry`; accept those too,
        # while an explicit INDUSTRY_TRANSLATION entry always wins.
        industry_table = {**SECTOR_TRANSLATION, **INDUSTRY_TRANSLATION}
        for col, table in (("group", SECTOR_TRANSLATION), ("sector", SECTOR_TRANSLATION),
                           ("industry", industry_table)):
            if col not in df.columns:
                continue
            df[col] = df[col].map(lambda x: table.get(x, x))
            # Last line of defense: never publish raw Vietnamese labels on the English page.
            vals = df[col].dropna().astype(str)
            bad = sorted(v for v in vals.unique() if v and not v.isascii())
            if bad:
                missing[col] = bad
        if missing:
            raise ValueError(f"Untranslated non-ASCII labels on EN dashboard — add to translation dicts: {missing}")
    return df


def delta_fields(cur: dict, prev) -> dict:
    """Session-over-session change for the four headline KPIs (previous stored session)."""
    out = {"date": None, "weighted_pe": None, "median_pe": None,
           "weighted_pb": None, "median_pb": None}
    if prev is None:
        return out
    out["date"] = pd.Timestamp(prev["date"]).strftime("%Y-%m-%d")
    for k in ("weighted_pe", "median_pe", "weighted_pb", "median_pb"):
        a, b = cur.get(k), _safe(prev[k])
        if a is not None and b is not None:
            out[k] = _safe(float(a) - float(b))
    return out


def build_payload(tl, t5y, sl, s5y, ld, lang, ixh=None):
    tl = translate_df(tl.copy(), lang)
    sl = translate_df(sl.copy(), lang)
    s5y = translate_df(s5y.copy(), lang)

    all_pe = tl["pe"].dropna(); all_pb = tl["pb"].dropna()
    vn_idx = sl[sl["group"] == "VN-Index"].iloc[-1] if not sl[sl["group"] == "VN-Index"].empty else None

    m_pe = _safe(vn_idx["median_pe"]) if vn_idx is not None else _safe(all_pe.median())
    m_pb = _safe(vn_idx["median_pb"]) if vn_idx is not None else _safe(all_pb.median())
    w_pe = _safe(vn_idx["weighted_pe"]) if vn_idx is not None else None
    w_pb = _safe(vn_idx["weighted_pb"]) if vn_idx is not None else None

    head = {"weighted_pe": w_pe, "median_pe": m_pe, "weighted_pb": w_pb, "median_pb": m_pb}
    vni_hist = s5y[s5y["group"] == "VN-Index"].sort_values("date")
    prev_row = vni_hist.iloc[-2] if len(vni_hist) >= 2 else None

    # Stamped in Vietnam time: the header must read like the data it describes, not UTC.
    market = {"date": ld.strftime("%Y-%m-%d"),
              "update_time": datetime.now(timezone(timedelta(hours=7))).isoformat(),
              "median_pe": m_pe, "median_pb": m_pb,
              "weighted_pe": w_pe, "weighted_pb": w_pb,
              "total": len(tl), "valid_pe": int(all_pe.notna().sum()),
              "valid_pb": int(all_pb.notna().sum()),
              "delta": delta_fields(head, prev_row)}

    vg = tl[tl["ticker"].isin(VINGROUP_TICKERS)][["ticker", "close", "pe", "pb"]].copy()
    vingroup = _records(vg)

    sect_cols = ["group", "count", "valid_pe", "valid_pb",
                 "median_pe", "median_pb", "mean_pe", "mean_pb",
                 "weighted_pe", "weighted_pb", "p25_pe", "p75_pe", "p25_pb", "p75_pb"]
    sl_sectors = sl[~sl["group"].isin(["VN-Index", "Unknown"])]
    avail = [c for c in sect_cols if c in sl_sectors.columns]
    sectors = _records(sl_sectors[avail].sort_values("median_pe", na_position="last"))

    trend_groups = s5y[~s5y["group"].isin(["VN-Index", "Unknown"])]["group"].unique().tolist()
    trend_groups.insert(0, "VN-Index")
    trend = {}
    for grp in trend_groups:
        sub = s5y[s5y["group"] == grp].sort_values("date")[["date", "median_pe", "median_pb", "weighted_pe", "weighted_pb", "sum_pe_mc", "sum_pe_ern", "sum_pb_mc", "sum_pb_bv"]]
        trend[grp] = {"dates": sub["date"].dt.strftime("%Y-%m-%d").tolist(),
                      "pe": [_safe(v) for v in sub["median_pe"]],
                      "pb": [_safe(v) for v in sub["median_pb"]],
                      "wpe": [_safe(v) for v in sub["weighted_pe"]],
                      "wpb": [_safe(v) for v in sub["weighted_pb"]],
                      "mc_pe": [_safe(v) for v in sub["sum_pe_mc"]],
                      "ern_pe": [_safe(v) for v in sub["sum_pe_ern"]],
                      "mc_pb": [_safe(v) for v in sub["sum_pb_mc"]],
                      "bv_pb": [_safe(v) for v in sub["sum_pb_bv"]]}

    tbl = ["ticker", "close", "pe", "pb", "sector", "industry", "group", "shares"]
    if "shares" not in tl.columns: tl["shares"] = 0
    tickers = _records(tl[[c for c in tbl if c in tl.columns]].sort_values("pe", na_position="last"))
    return {"market": market, "vingroup": vingroup, "sectors": sectors,
            "trend": trend, "tickers": tickers,
            "indexes": build_index_payload(ixh)}


# --------------------------------------------------------------------------- templating
def _esc(s) -> str:
    """HTML text/attribute escaping (the company name contains a bare '&')."""
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _js_ui(lang: str) -> str:
    """The whole UI dictionary, as a literal the browser can read (tooltips, chips, badges)."""
    return (json.dumps(UI_STR[lang], ensure_ascii=False)
            .replace("</", "<\\/"))


def _js(s) -> str:
    """Single-quoted JavaScript string escaping for UI labels injected into the script."""
    return (str(s).replace("\\", "\\\\").replace("'", "\\'")
            .replace("\r", "").replace("\n", " "))


_TOKEN = re.compile(r"__[A-Z0-9_]{2,}__")


def get_dashboard_html(lang: str) -> str:
    """Fill every __KEY__ (HTML) / __JKEY__ (JS) token; a leftover token is a hard error so a
    half-translated page can never ship."""
    if lang not in UI_STR:
        raise ValueError(f"unknown language: {lang}")
    html = DASHBOARD_HTML
    for k, v in UI_STR[lang].items():
        html = html.replace(f"__{k.upper()}__", _esc(v))
        html = html.replace(f"__J{k.upper()}__", _js(v))
    html = html.replace("__LANG__", lang)
    html = html.replace("__JUI__", _js_ui(lang))
    left = sorted({t for t in _TOKEN.findall(html) if t not in ("__DATA_JSON__",)})
    if left:
        raise ValueError(f"unfilled dashboard template tokens: {left}")
    return html

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="__LANG__" data-theme="dark">
<head>
<meta charset="UTF-8"/><meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>__PAGE_TITLE__</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.3/dist/chart.umd.min.js"></script>
<link rel="stylesheet" href="https://cdn.datatables.net/1.13.7/css/jquery.dataTables.min.css"/>
<script src="https://code.jquery.com/jquery-3.7.1.min.js"></script>
<script src="https://cdn.datatables.net/1.13.7/js/jquery.dataTables.min.js"></script>
<style>
:root{
  --bg:#0f172a;--card:#1e293b;--card2:#0f172a;--border:#334155;--text:#e2e8f0;--muted:#94a3b8;--dim:#64748b;
  --accent:#38bdf8;--accent2:#818cf8;--grid:#1e3a5f;--hover:#1e3a5f;--vg-bg:#0f172a;--vg-border:#1d4ed8;
  --btn-bg:#1e293b;--btn-border:#475569;--shadow:rgba(0,0,0,.4);
  --pe:#38bdf8;--pb:#34d399;--pos:#f87171;--neg:#4ade80;--crosshair:rgba(148,163,184,.55);
  --panel:rgba(15,23,42,.97);--chip-bg:#1e293b;
}
[data-theme="light"]{
  --bg:#f1f5f9;--card:#fff;--card2:#f8fafc;--border:#e2e8f0;--text:#1e293b;--muted:#475569;--dim:#94a3b8;
  --accent:#0284c7;--accent2:#6366f1;--grid:#e2e8f0;--hover:#eff6ff;--vg-bg:#eff6ff;--vg-border:#3b82f6;
  --btn-bg:#fff;--btn-border:#cbd5e1;--shadow:rgba(0,0,0,.08);
  --pe:#0284c7;--pb:#059669;--pos:#dc2626;--neg:#16a34a;--crosshair:rgba(100,116,139,.5);
  --panel:#fff;--chip-bg:#f8fafc;
}
*,*::before,*::after{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--text);font-family:ui-sans-serif,system-ui,sans-serif;font-size:14px;transition:background .25s,color .25s}
.page{max-width:1280px;margin:0 auto;padding:24px 16px 64px}
.card{background:var(--card);border:1px solid var(--border);border-radius:14px;padding:20px;box-shadow:0 2px 8px var(--shadow);transition:background .25s,border-color .25s}
.card-head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:4px}
.sec{font-size:.95rem;font-weight:700}
.sec-sub{color:var(--muted);font-size:.75rem;margin:8px 0 10px}
.hint{color:var(--dim);font-size:.72rem;margin-top:8px}
.lbl{color:var(--muted);font-size:.7rem;text-transform:uppercase;letter-spacing:.07em;margin-bottom:6px}
.big{font-size:2rem;font-weight:800;color:var(--accent);line-height:1.05}
.sub{color:var(--dim);font-size:.75rem;margin-top:6px}
.hl{color:var(--accent);font-weight:600}
.mb8{margin-bottom:28px}

/* ---------- header ---------- */
.hdr{display:flex;align-items:flex-start;justify-content:space-between;flex-wrap:wrap;gap:16px;margin-bottom:24px}
.brand{display:flex;align-items:center;gap:10px}
.brand h1{font-size:1.7rem;font-weight:800;letter-spacing:-.01em}
.hdr-meta{color:var(--muted);font-size:.83rem;margin-top:8px;display:flex;flex-wrap:wrap;align-items:center;gap:6px}
.hdr-meta .sep{color:var(--dim)}
.hdr-updated{font-size:.82rem}
.dot-live{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--neg);box-shadow:0 0 0 0 rgba(74,222,128,.6);animation:pulse 2.4s infinite;margin-right:2px}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(74,222,128,.5)}70%{box-shadow:0 0 0 7px rgba(74,222,128,0)}100%{box-shadow:0 0 0 0 rgba(74,222,128,0)}}
@media(prefers-reduced-motion:reduce){.dot-live{animation:none}}
.btns{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.theme-btn{display:inline-flex;align-items:center;gap:6px;padding:8px 14px;border:1px solid var(--btn-border);border-radius:8px;background:var(--btn-bg);color:var(--text);font-size:.8rem;font-weight:600;cursor:pointer;transition:background .2s,border-color .2s,color .2s;text-decoration:none;font-family:inherit}
.theme-btn:hover{border-color:var(--accent);color:var(--accent)}
.theme-btn:focus-visible,.pill:focus-visible,.ms-btn:focus-visible,.chip:focus-visible,select:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
#live-clock{display:flex;align-items:center;font-family:ui-monospace,monospace;font-size:1rem;font-weight:700;color:var(--accent);background:var(--card2);padding:7px 12px;border-radius:8px;border:1px solid var(--border)}
#live-clock svg{margin-right:7px;flex:none}

/* ---------- KPI ---------- */
.g4{display:grid;grid-template-columns:repeat(2,1fr);gap:14px;margin-bottom:24px}
.g2{display:grid;grid-template-columns:1fr;gap:16px;margin-bottom:28px}
.gvg{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}
@media(min-width:640px){.g4{grid-template-columns:repeat(4,1fr)}.gvg{grid-template-columns:repeat(4,1fr)}}
@media(min-width:1024px){.g2{grid-template-columns:repeat(2,1fr)}}
.kpi{display:flex;flex-direction:column;gap:2px}
.kpi-row{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}
.kpi-delta{font-size:.74rem;font-weight:700;padding:2px 7px;border-radius:999px;white-space:nowrap}
.kpi-delta.up{color:var(--pos);background:color-mix(in srgb,var(--pos) 14%,transparent)}
.kpi-delta.down{color:var(--neg);background:color-mix(in srgb,var(--neg) 14%,transparent)}
.kpi-delta.flat{color:var(--dim);background:transparent;font-weight:600}

/* ---------- pills / chips ---------- */
.pill-row{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.pill{display:inline-flex;align-items:center;gap:4px;padding:4px 10px;background:var(--card2);border:1px solid var(--border);border-radius:999px;font-size:.78rem;color:var(--text);cursor:pointer;user-select:none;transition:background .2s,border-color .2s,color .2s;font-family:inherit}
.pill:hover{border-color:var(--accent);color:var(--accent)}
.pill.active{background:var(--accent);border-color:var(--accent);color:#fff}
.filter-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px}
.filter-row.between{justify-content:space-between}

/* ---------- searchable multi-select ---------- */
.ms{position:relative;flex:none}
.ms-btn{display:inline-flex;align-items:center;gap:8px;padding:7px 12px;background:var(--btn-bg);border:1px solid var(--btn-border);border-radius:9px;color:var(--text);font-size:.8rem;font-weight:600;cursor:pointer;font-family:inherit}
.ms-btn:hover{border-color:var(--accent)}
.ms-btn .count{background:var(--accent);color:#fff;border-radius:999px;padding:1px 7px;font-size:.7rem}
.ms-caret{color:var(--muted);font-size:.7rem}
.ms-panel{position:absolute;z-index:60;top:calc(100% + 6px);left:0;width:270px;background:var(--panel);border:1px solid var(--border);border-radius:12px;box-shadow:0 12px 32px var(--shadow);padding:8px;display:none}
.ms-panel.open{display:block}
.ms-search{width:100%;padding:7px 10px;border-radius:8px;border:1px solid var(--border);background:var(--card2);color:var(--text);font-size:.8rem;font-family:inherit;margin-bottom:6px}
.ms-list{max-height:250px;overflow:auto}
.ms-opt{display:flex;align-items:center;gap:8px;padding:6px 8px;border-radius:7px;cursor:pointer;font-size:.8rem;width:100%;background:none;border:0;color:var(--text);text-align:left;font-family:inherit}
.ms-opt:hover{background:var(--hover)}
.ms-opt .tick{margin-left:auto;color:var(--accent);font-weight:800;opacity:0}
.ms-opt[aria-selected="true"] .tick{opacity:1}
.ms-dot{width:9px;height:9px;border-radius:50%;flex:none}
.ms-empty{padding:8px;color:var(--dim);font-size:.8rem}
.ms-chips{display:flex;flex-wrap:wrap;gap:6px;flex:1 1 220px;min-height:24px;align-items:center}
.chip{display:inline-flex;align-items:center;gap:6px;padding:3px 8px 3px 8px;background:var(--chip-bg);border:1px solid var(--border);border-radius:999px;font-size:.74rem;color:var(--text);white-space:nowrap}
.chip:hover{border-color:var(--accent)}
.chip .x{cursor:pointer;color:var(--muted);font-weight:800;line-height:1;padding:0 2px;background:none;border:0;font-size:.85rem;font-family:inherit}
.chip .x:hover{color:var(--pos)}
.chip .x:focus-visible{outline:2px solid var(--accent);outline-offset:1px;border-radius:3px}
.chip .dot{width:8px;height:8px;border-radius:50%;flex:none}
.chip .idx-tag{font-size:.6rem;font-weight:800;letter-spacing:.05em;color:var(--accent);border:1px solid currentColor;border-radius:4px;padding:0 4px}

/* ---------- legend ---------- */
.trend-legend{display:flex;flex-wrap:wrap;gap:4px 6px;margin:2px 0 10px}
.lg-item{display:inline-flex;align-items:center;gap:6px;padding:3px 8px;border-radius:7px;font-size:.75rem;color:var(--muted);cursor:pointer;border:1px solid transparent;background:none;font-family:inherit}
.lg-item:hover,.lg-item.hot{background:var(--hover);color:var(--text);border-color:var(--border)}
.lg-item.off{opacity:.45;text-decoration:line-through}
.lg-dot{width:14px;height:3px;border-radius:2px;flex:none}

/* ---------- charts ---------- */
.chart-wrap{position:relative;width:100%}
.axis-note{display:flex;gap:14px;font-size:.7rem;color:var(--muted);margin-bottom:6px;flex-wrap:wrap}
.axis-note b{font-weight:700}
.axis-note .pe{color:var(--pe)}
.axis-note .pb{color:var(--pb)}
.statchips{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0}
.stat-chip{background:var(--card2);border:1px solid var(--border);border-radius:10px;padding:9px 14px;min-width:120px}
.stat-chip .k{font-size:.7rem;color:var(--muted);margin-bottom:2px}
.stat-chip .v{font-size:1.2rem;font-weight:700}

/* ---------- custom tooltip ---------- */
.chart-tip{position:absolute;pointer-events:none;z-index:40;min-width:190px;max-width:320px;opacity:0;
  transition:opacity .12s ease;background:var(--panel);border:1px solid var(--border);border-radius:10px;
  box-shadow:0 8px 24px var(--shadow);padding:9px 11px;font-size:.76rem;line-height:1.45}
.chart-tip .tt-date{font-weight:800;font-size:.8rem;margin-bottom:5px;color:var(--text)}
.chart-tip .tt-row{display:flex;align-items:center;gap:7px;white-space:nowrap}
.chart-tip .tt-dot{width:9px;height:9px;border-radius:50%;flex:none}
.chart-tip .nm{overflow:hidden;text-overflow:ellipsis;max-width:190px;color:var(--muted)}
.chart-tip .tt-axis{font-size:.62rem;font-weight:800;letter-spacing:.05em;color:var(--dim);border:1px solid var(--border);border-radius:4px;padding:0 3px}
.chart-tip .val{margin-left:auto;font-weight:800;font-variant-numeric:tabular-nums;color:var(--text)}

/* ---------- vingroup ---------- */
.vg-card{background:var(--vg-bg);border:1px solid var(--vg-border);border-radius:12px;padding:14px;transition:background .25s,border-color .25s}
.vg-badge{display:inline-block;background:#1d4ed8;color:#fff;font-size:.65rem;font-weight:700;padding:2px 8px;border-radius:999px;margin-left:6px}
.vg-t{color:var(--accent);font-size:1.2rem;font-weight:800}
.vg-r{color:var(--muted);font-size:.8rem;margin-top:5px}

/* ---------- table ---------- */
.ovx{overflow-x:auto}
.tbl-wrap{overflow:auto;max-height:70vh;border:1px solid var(--border);border-radius:12px}
table.dataTable{background:var(--card)!important;color:var(--text)!important;border-collapse:separate!important;border-spacing:0;width:100%!important;margin:0!important}
table.dataTable thead th{background:var(--card2)!important;color:var(--muted)!important;border-bottom:1px solid var(--border)!important;padding:10px 12px!important;font-weight:700;position:sticky;top:0;z-index:5;box-shadow:inset 0 -1px 0 var(--border)}
table.dataTable tbody td{padding:8px 12px;border-bottom:1px solid var(--border);position:relative;z-index:1}
table.dataTable tbody tr:hover td{background:var(--hover)!important}
table.dataTable thead th:first-child,table.dataTable tbody td:first-child{position:sticky;left:0;z-index:6;background:var(--card)!important;box-shadow:1px 0 0 var(--border)}
table.dataTable thead th:first-child{background:var(--card2)!important;z-index:7;box-shadow:inset 0 -1px 0 var(--border),1px 0 0 var(--border)}
table.dataTable tbody tr:hover td:first-child{background:var(--hover)!important}
table.dataTable thead th select{display:block;margin-top:6px;width:100%;padding:4px;border-radius:5px;background:var(--card2);color:var(--text);border:1px solid var(--border);font-weight:400;font-size:.78rem;font-family:inherit}
.bar-cell{overflow:hidden}
.bar{position:absolute;left:0;top:18%;bottom:18%;border-radius:0 4px 4px 0;pointer-events:none;z-index:0}
.bar.pe{background:var(--pe);opacity:.20}
.bar.pb{background:var(--pb);opacity:.20}
.bar-cell span.num{position:relative;z-index:2}
.num-pe{font-weight:700}
.num-pb{font-weight:700;color:var(--accent2)}
.dataTables_wrapper .dataTables_filter input,.dataTables_wrapper .dataTables_length select{background:var(--card2);color:var(--text);border:1px solid var(--border);border-radius:6px;padding:5px 10px}
.dataTables_wrapper .dataTables_filter label,.dataTables_wrapper .dataTables_length label,.dataTables_wrapper .dataTables_info{color:var(--muted);font-size:.78rem}
.dataTables_wrapper .paginate_button{color:var(--muted)!important;border-radius:6px!important;padding:4px 10px!important}
.dataTables_wrapper .paginate_button.current{background:#1d4ed8!important;color:#fff!important;border-color:#1d4ed8!important}
.dataTables_wrapper .dataTables_paginate{padding-top:10px!important}
.dataTables_wrapper .dataTables_length{padding-bottom:8px}
.tbl-hint{color:var(--dim);font-size:.72rem;margin-top:10px}

.footer{text-align:center;color:var(--dim);font-size:.75rem;margin-top:44px}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
.empty-msg{color:var(--dim);font-size:.8rem;padding:6px 0}
@media(max-width:640px){
  .hdr h1{font-size:1.35rem}
  .big{font-size:1.6rem}
  .page{padding:16px 10px 48px}
  .card{padding:15px}
  .ms-panel{width:min(86vw,270px)}
}
</style>
</head>
<body>
<div class="page">
  <header class="hdr">
    <div>
      <div class="brand"><h1>__TITLE__</h1></div>
      <div class="hdr-meta">
        <span>__AS_OF__</span>
        <span class="hl" id="hdr-date"></span>
        <span class="sep">·</span>
        <span>__FORMULA__</span>
        <span class="sep">·</span>
        <span>__VALID_STOCKS__</span>
        <span><span class="hl" id="mkt-npe"></span> PE / <span class="hl" id="mkt-npb"></span> PB</span>
        <span>__OUT_OF__</span>
        <span id="mkt-tot"></span>
      </div>
      <div class="hdr-meta hdr-updated"><span class="dot-live" aria-hidden="true"></span><span>__DATA_UPDATED__</span> <span class="hl" id="update-time"></span></div>
    </div>
    <div class="btns">
      <div id="live-clock" aria-live="off">
        <svg width="20" height="20" viewBox="0 0 100 100" aria-hidden="true">
          <circle cx="50" cy="50" r="45" fill="none" stroke="currentColor" stroke-width="8"/>
          <line id="clock-h" x1="50" y1="50" x2="50" y2="28" stroke="currentColor" stroke-width="8" stroke-linecap="round"/>
          <line id="clock-m" x1="50" y1="50" x2="50" y2="16" stroke="currentColor" stroke-width="6" stroke-linecap="round"/>
        </svg>
        <span id="live-clock-text">--:--:--</span>
      </div>
      <a href="__LANG_LINK__" class="theme-btn" hreflang="__LANG_HREFLANG__" rel="alternate">__LANG_TOGGLE__</a>
      <button class="theme-btn" id="theme-btn" type="button" onclick="toggleTheme()">
        <span id="theme-icon" aria-hidden="true">☀️</span><span id="theme-label">__LIGHT_MODE__</span>
      </button>
    </div>
  </header>

  <div class="g4" id="kpi-row">
    <div class="card kpi"><div class="lbl">__HOSE_WPE__</div><div class="kpi-row"><span class="big" id="mkt-wpe">—</span><span class="kpi-delta flat" id="d-wpe" title="__PREV_SESS__"></span></div><div class="sub">__CAP_WEIGHTED__</div></div>
    <div class="card kpi"><div class="lbl">__HOSE_PE__</div><div class="kpi-row"><span class="big" id="mkt-pe">—</span><span class="kpi-delta flat" id="d-pe" title="__PREV_SESS__"></span></div><div class="sub">__ALL_HOSE__</div></div>
    <div class="card kpi"><div class="lbl">__HOSE_WPB__</div><div class="kpi-row"><span class="big" id="mkt-wpb">—</span><span class="kpi-delta flat" id="d-wpb" title="__PREV_SESS__"></span></div><div class="sub">__CAP_WEIGHTED__</div></div>
    <div class="card kpi"><div class="lbl">__HOSE_PB__</div><div class="kpi-row"><span class="big" id="mkt-pb">—</span><span class="kpi-delta flat" id="d-pb" title="__PREV_SESS__"></span></div><div class="sub">__ALL_HOSE__</div></div>
  </div>

  <div class="card mb8" id="idx-card" style="display:none">
    <div class="card-head">
      <div class="sec">__IDX_TITLE__</div>
      <select id="idx-select" aria-label="__IDX_PICK__"></select>
    </div>
    <div class="sec-sub" id="idx-sub">__IDX_SUB__</div>
    <label id="idx-hide-wrap" class="theme-btn" style="display:none;gap:6px;font-weight:500;cursor:pointer;margin-bottom:10px">
      <input type="checkbox" id="idx-hide" checked style="accent-color:var(--accent)"/> __HIDE_STATS__
    </label>
    <div class="statchips" id="idx-stats"></div>
    <div class="axis-note"><span class="pe">● <b>__Y_PE__</b> — __AXIS_LEFT__</span><span class="pb">● <b>__Y_PB__</b> — __AXIS_RIGHT__</span></div>
    <div class="chart-wrap" style="height:320px"><canvas id="chart-index" role="img" aria-label="__IDX_TITLE__"></canvas></div>
    <p class="hint" id="idx-msg"></p>
  </div>

  <div class="card mb8">
    <div class="card-head" style="margin-bottom:14px">
      <div class="sec">__VINGROUP__ <span class="vg-badge">__SPECIAL_GROUP__</span></div>
    </div>
    <div class="gvg" id="vg-cards"></div>
  </div>

  <div class="card mb8">
    <div class="card-head">
      <div class="sec">__MARKET_VAL__</div>
      <div class="pill-row" id="tf-pills"></div>
    </div>
    <div class="sec-sub">__EXCLUDE_VIN__</div>
    <div class="filter-row" id="excl-filter-row">
      <div class="ms" id="excl-ms"></div>
      <div class="ms-chips" id="excl-chips"></div>
      <button class="theme-btn" type="button" id="excl-clear">__CLEAR__</button>
    </div>
    <div class="axis-note"><span class="pe">● <b>__Y_PE__</b> — __AXIS_LEFT__</span><span class="pb">● <b>__Y_PB__</b> — __AXIS_RIGHT__</span></div>
    <div class="chart-wrap" style="height:350px"><canvas id="chart-ex-vin" role="img" aria-label="__MARKET_VAL__"></canvas></div>
    <p class="hint" id="excl-msg">__HOVER_HINT__</p>
  </div>

  <div class="g2">
    <div class="card"><div class="sec">__SEC_WPE__</div><div class="sec-sub">__CAP_WEIGHTED__</div><div class="chart-wrap" style="height:450px"><canvas id="chart-wpe" role="img" aria-label="__SEC_WPE__"></canvas></div></div>
    <div class="card"><div class="sec">__SEC_WPB__</div><div class="sec-sub">__CAP_WEIGHTED__</div><div class="chart-wrap" style="height:450px"><canvas id="chart-wpb" role="img" aria-label="__SEC_WPB__"></canvas></div></div>
  </div>

  <div class="g2">
    <div class="card"><div class="sec">__SEC_PE__</div><div class="sec-sub">__PE_LEGEND__</div><div class="chart-wrap" style="height:450px"><canvas id="chart-pe" role="img" aria-label="__SEC_PE__"></canvas></div></div>
    <div class="card"><div class="sec">__SEC_PB__</div><div class="sec-sub">__PB_LEGEND__</div><div class="chart-wrap" style="height:450px"><canvas id="chart-pb" role="img" aria-label="__SEC_PB__"></canvas></div></div>
  </div>

  <div class="card mb8">
    <div class="card-head">
      <div class="sec">__SEC_TREND__</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <div class="pill-row" id="trend-metric-pills" role="tablist"></div>
        <div class="pill-row" id="trend-tf-pills"></div>
      </div>
    </div>
    <div class="sec-sub" style="margin-bottom:6px">__SEL_DISPLAY__</div>
    <div class="filter-row">
      <div class="ms" id="trend-ms"></div>
      <div class="ms-chips" id="trend-chips"></div>
      <div class="pill-row">
        <button class="pill" type="button" id="btn-sel-all">__SEL_ALL__</button>
        <button class="pill" type="button" id="btn-desel-all">__DESEL_ALL__</button>
        <button class="pill" type="button" id="btn-sel-vnidx">__SEL_VNIDX__</button>
      </div>
    </div>
    <div class="trend-legend" id="trend-legend"></div>
    <div class="chart-wrap" style="height:350px"><canvas id="chart-trend" role="img" aria-label="__SEC_TREND__"></canvas></div>
    <p class="hint" id="trend-msg">__HOVER_HINT__</p>
  </div>

  <div class="card">
    <div class="sec" style="margin-bottom:10px">__ALL_STOCKS__</div>
    <div class="tbl-wrap">
      <table id="tbl" class="display compact nowrap" style="width:100%">
        <thead><tr><th>__TICKER__</th><th>__CLOSE_VND__</th><th>P/E</th><th>P/B</th><th>__SECTOR__</th><th>__INDUSTRY__</th><th>__GROUP__</th></tr></thead>
        <tbody id="tbl-body"></tbody>
      </table>
    </div>
    <p class="tbl-hint">__TABLE_HINT__</p>
  </div>
  <p class="footer">__FOOTER__</p>
</div>
<script>
const D = __DATA_JSON__;
const UI = __JUI__;
const LANG = (document.documentElement.lang === 'vi') ? 'vi' : 'en';
const TZ = 'Asia/Ho_Chi_Minh';
const WEEK_EN = ['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'];
const WEEK_VI = ['Chủ nhật','Thứ hai','Thứ ba','Thứ tư','Thứ năm','Thứ sáu','Thứ bảy'];
const VG = ['VIC','VHM','VRE','VPL'];
const charts = {};
/* 24 hues, medium saturation: readable on both dark and light backgrounds */
const PAL = ['#38bdf8','#f97316','#a78bfa','#22c55e','#f43f5e','#eab308','#14b8a6','#8b5cf6',
             '#ec4899','#84cc16','#06b6d4','#fb923c','#6366f1','#10b981','#f59e0b','#d946ef',
             '#0ea5e9','#ef4444','#7c3aed','#65a30d','#0891b2','#db2777','#4f46e5','#b45309'];

function isDark(){ return document.documentElement.getAttribute('data-theme') === 'dark'; }
function THEME(){
  return isDark()
    ? {grid:'#1e3a5f', ticks:'#94a3b8', leg:'#94a3b8', pe:'#38bdf8', pb:'#34d399',
       cross:'rgba(148,163,184,.55)', peRGB:'56,189,248', pbRGB:'52,211,153'}
    : {grid:'#e2e8f0', ticks:'#475569', leg:'#475569', pe:'#0284c7', pb:'#059669',
       cross:'rgba(100,116,139,.5)', peRGB:'2,132,199', pbRGB:'5,150,105'};
}

/* ------------------------------------------------------------------ formatting */
function fmt(v, dp){ dp = (dp === undefined) ? 2 : dp; return (v == null || !isFinite(v)) ? '—' : Number(v).toFixed(dp); }
function fmtK(v){ return (v == null || !isFinite(v)) ? '—' : (v / 1000).toFixed(1) + 'K'; }
function dmy(iso){ if(!iso) return ''; const p = String(iso).split('-'); return p.length === 3 ? p[2]+'/'+p[1]+'/'+p[0] : String(iso); }
function shortDate(iso, tf){
  const p = String(iso).split('-'); if(p.length !== 3) return iso;
  return (tf === '3M' || tf === 'YTD' || tf === '1Y') ? p[2]+'/'+p[1]+'/'+p[0] : p[1]+'/'+p[0];
}
function esc(s){
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
function vnParts(date){
  const f = new Intl.DateTimeFormat('en-GB', {timeZone:TZ, year:'numeric', month:'2-digit', day:'2-digit',
    hour:'2-digit', minute:'2-digit', second:'2-digit', weekday:'long'});
  const o = {}; f.formatToParts(date).forEach(x => { if(x.type !== 'literal') o[x.type] = x.value; });
  const wd = WEEK_EN.indexOf(o.weekday);
  return {hh:o.hour, mm:o.minute, ss:o.second, dd:o.day, mo:o.month, yy:o.year, wd: wd < 0 ? 0 : wd};
}
function fmtUpdated(iso){
  const p = vnParts(new Date(iso));
  return p.hh + ':' + p.mm + ' · ' + (LANG === 'vi' ? WEEK_VI[p.wd] : WEEK_EN[p.wd]) + ', ' + p.dd + '/' + p.mo + '/' + p.yy;
}
function peCol(v){
  const dk = isDark();
  if(v == null) return dk ? '#475569' : '#94a3b8';
  if(v < 12) return dk ? '#4ade80' : '#16a34a';
  if(v < 20) return dk ? '#38bdf8' : '#0284c7';
  if(v < 30) return dk ? '#facc15' : '#b45309';
  return dk ? '#f87171' : '#dc2626';
}

/* ------------------------------------------------------------------ chart chrome */
function axisPaint(chart, map){
  const c = THEME(), s = chart.options.scales || {};
  Object.keys(s).forEach(k => {
    const col = (map && map[k] === 'pe') ? c.pe : (map && map[k] === 'pb') ? c.pb : c.ticks;
    if(s[k].grid) s[k].grid.color = c.grid;
    if(s[k].ticks) s[k].ticks.color = col;
    if(s[k].title) s[k].title.color = col;
    if(s[k].border) s[k].border.color = c.grid;
  });
}
function paintAxes(chart, map){
  if(map) chart.$axisMap = map;
  axisPaint(chart, chart.$axisMap);
}

const crosshairPlugin = {
  id:'crosshair',
  afterDatasetsDraw(chart){
    const tip = chart.tooltip;
    if(!tip || !tip.getActiveElements || tip.getActiveElements().length === 0) return;
    const area = chart.chartArea; if(!area) return;
    const ctx = chart.ctx;
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(tip.caretX, area.top);
    ctx.lineTo(tip.caretX, area.bottom);
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = THEME().cross;
    ctx.stroke();
    ctx.restore();
  }
};

/* dim every non-focused line while a legend entry or chip is hovered */

const focusPlugin = {
  id:'focusDim',
  beforeDatasetDraw(chart, args){
    chart.$savedCtx = false;
    if(chart.$focus == null) return;
    chart.ctx.save(); chart.$savedCtx = true;
    if(args.index !== chart.$focus) chart.ctx.globalAlpha = 0.22;
  },
  afterDatasetDraw(chart){
    if(chart.$savedCtx){ chart.ctx.restore(); chart.$savedCtx = false; }
  }
};

function areaFill(which){
  return function(ctx){
    const area = ctx.chart.chartArea;
    if(!area) return 'rgba(0,0,0,0)';
    const c = THEME();
    const rgb = which === 'pb' ? c.pbRGB : c.peRGB;
    const g = ctx.chart.ctx.createLinearGradient(0, area.top, 0, area.bottom);
    g.addColorStop(0, 'rgba(' + rgb + ',' + (isDark() ? 0.28 : 0.20) + ')');
    g.addColorStop(1, 'rgba(' + rgb + ',0)');
    return g;
  };
}

/* custom HTML tooltip: date on top, every visible series sorted by value, 2 dp */
function extTooltip(ctx){
  const chart = ctx.chart, tip = ctx.tooltip, wrap = chart.canvas.parentNode;
  let el = wrap.querySelector('.chart-tip');
  if(!el){ el = document.createElement('div'); el.className = 'chart-tip'; wrap.appendChild(el); }
  if(!tip || tip.opacity === 0 || !tip.dataPoints || !tip.dataPoints.length){ el.style.opacity = 0; return; }
  const rows = tip.dataPoints.slice().sort((a, b) => (b.parsed.y == null ? -Infinity : b.parsed.y) - (a.parsed.y == null ? -Infinity : a.parsed.y));
  const iso = chart.data.labels[tip.dataPoints[0].dataIndex];
  let html = '<div class="tt-date">' + dmy(iso) + '</div>';
  rows.forEach(p => {
    const ds = chart.data.datasets[p.datasetIndex] || {};
    let col = ds.borderColor;
    if(typeof col !== 'string') col = (typeof ds.backgroundColor === 'string') ? ds.backgroundColor : '#888';
    const axisTag = (ds.yAxisID === 'y2') ? 'P/B' : 'P/E';
    html += '<div class="tt-row"><span class="tt-dot" style="background:' + col + '"></span>'
          + '<span class="nm">' + esc(ds.label || '') + '</span>'
          + '<span class="tt-axis">' + axisTag + '</span>'
          + '<span class="val">' + fmt(p.parsed.y) + '</span></div>';
  });
  el.innerHTML = html;
  el.style.opacity = 1;
  const cw = wrap.clientWidth, chh = wrap.clientHeight, tw = el.offsetWidth, th = el.offsetHeight;
  let left = tip.caretX + 14, top = tip.caretY - th / 2;
  if(left + tw > cw - 4) left = tip.caretX - tw - 14;
  if(left < 4) left = 4;
  top = Math.max(4, Math.min(top, chh - th - 4));
  el.style.left = left + 'px';
  el.style.top = top + 'px';
}

function focusChart(chart, idx){
  if(!chart || chart.$focus === idx) return;
  chart.$focus = idx;
  chart.data.datasets.forEach((ds, i) => {
    const base = ds.$bw || 2;
    ds.borderWidth = (idx == null) ? base : (i === idx ? Math.max(3, base + 0.8) : base);
  });
  chart.update('none');
}
function legendFocus(chart){
  const lg = chart.options.plugins && chart.options.plugins.legend;
  if(!lg) return;
  const prevHover = lg.onHover, prevLeave = lg.onLeave;
  lg.onHover = function(e, item, legend){
    if(prevHover) prevHover(e, item, legend);
    if(item) focusChart(chart, item.datasetIndex);
  };
  lg.onLeave = function(e, item, legend){
    if(prevLeave) prevLeave(e, item, legend);
    focusChart(chart, null);
  };
}

Chart.register(crosshairPlugin, focusPlugin);
Chart.defaults.font.family = 'ui-sans-serif,system-ui,sans-serif';
Chart.defaults.font.size = 11;
Chart.defaults.color = '#94a3b8';

function lineOpts(xExtra, yExtra){
  const c = THEME();
  return {
    responsive:true, maintainAspectRatio:false,
    interaction:{mode:'index', intersect:false},
    plugins:{
      legend:{display:false, labels:{color:c.leg, usePointStyle:true, boxWidth:8, boxHeight:8, padding:14}},
      tooltip:{external:extTooltip, mode:'index', intersect:false, position:'nearest'}
    },
    scales:Object.assign({
      x:{type:'category', grid:{color:c.grid, drawTicks:false},
         ticks:{color:c.ticks, maxRotation:0, autoSkip:true, maxTicksLimit:8, autoSkipPadding:14, align:'inner'}}
    }, yExtra || {}),
    elements:{line:{borderWidth:2, tension:.32, spanGaps:true}, point:{radius:0, hoverRadius:3, hitRadius:14}}
  };
}

/* ------------------------------------------------------------------ theme */
function applyChartTheme(){
  const c = THEME();
  Object.keys(charts).forEach(k => {
    const ch = charts[k]; if(!ch) return;
    if(ch.options.plugins && ch.options.plugins.legend && ch.options.plugins.legend.labels)
      ch.options.plugins.legend.labels.color = c.leg;
    ch.data.datasets.forEach(ds => {
      if(ds.$role === 'pe') ds.borderColor = c.pe;
      if(ds.$role === 'pb') ds.borderColor = c.pb;
    });
    paintAxes(ch);
    ch.update('none');
  });
}
function setTheme(t){
  document.documentElement.setAttribute('data-theme', t);
  try{ localStorage.setItem('vn-pe-pb-theme', t); }catch(e){}
  const dk = (t === 'dark');
  const icon = document.getElementById('theme-icon'), lbl = document.getElementById('theme-label');
  if(icon) icon.textContent = dk ? '☀️' : '🌙';
  if(lbl) lbl.textContent = dk ? UI.light_mode : UI.dark_mode;
  applyChartTheme();
}
function toggleTheme(){ setTheme(isDark() ? 'light' : 'dark'); }
(function initTheme(){
  let saved = null;
  try{ saved = localStorage.getItem('vn-pe-pb-theme'); }catch(e){}
  const pref = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', saved || pref);
})();

/* ------------------------------------------------------------------ searchable multi-select */
function makeMultiSelect(cfg){
  const mount = cfg.mount, chipsMount = cfg.chipsMount;
  const selected = new Set(cfg.selected || []);
  const state = {open:false};

  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'ms-btn';
  btn.setAttribute('aria-haspopup', 'true');
  btn.setAttribute('aria-expanded', 'false');
  btn.innerHTML = '<span>' + esc(cfg.label) + '</span><span class="count">0</span><span class="ms-caret">▾</span>';
  mount.appendChild(btn);

  const panel = document.createElement('div');
  panel.className = 'ms-panel';
  const search = document.createElement('input');
  search.type = 'search';
  search.className = 'ms-search';
  search.placeholder = cfg.searchPlaceholder || '';
  search.setAttribute('aria-label', cfg.searchPlaceholder || cfg.label);
  const list = document.createElement('div');
  list.className = 'ms-list';
  const empty = document.createElement('div');
  empty.className = 'ms-empty';
  empty.textContent = UI.no_match;
  empty.style.display = 'none';
  panel.appendChild(search); panel.appendChild(list); panel.appendChild(empty);
  mount.appendChild(panel);

  const opts = cfg.items.map(it => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'ms-opt';
    b.setAttribute('role', 'option');
    b.dataset.key = it.key;
    b.innerHTML = '<span class="ms-dot" style="background:' + it.color + '"></span><span>' + esc(it.label) + '</span><span class="tick">✓</span>';
    b.addEventListener('click', () => { toggle(it.key); });
    list.appendChild(b);
    return b;
  });

  function renderChips(){
    chipsMount.innerHTML = '';
    const keys = cfg.items.map(i => i.key).filter(k => selected.has(k));
    if(!keys.length){
      const e = document.createElement('span');
      e.className = 'empty-msg';
      e.textContent = cfg.emptyText || '';
      chipsMount.appendChild(e);
      return;
    }
    keys.forEach(k => {
      const it = cfg.items.find(i => i.key === k); if(!it) return;
      const chip = document.createElement('span');
      chip.className = 'chip';
      chip.innerHTML = '<span class="dot" style="background:' + it.color + '"></span><span>' + esc(it.label) + '</span>';
      const x = document.createElement('button');
      x.type = 'button';
      x.className = 'x';
      x.textContent = '×';
      x.setAttribute('aria-label', (LANG === 'vi' ? 'Bỏ ' : 'Remove ') + it.label);
      x.addEventListener('click', () => toggle(k));
      chip.appendChild(x);
      chip.addEventListener('mouseenter', () => { if(cfg.onFocus) cfg.onFocus(it); });
      chip.addEventListener('mouseleave', () => { if(cfg.onFocus) cfg.onFocus(null); });
      chipsMount.appendChild(chip);
    });
  }
  function renderCount(){
    btn.querySelector('.count').textContent = selected.size;
    opts.forEach(b => b.setAttribute('aria-selected', selected.has(b.dataset.key) ? 'true' : 'false'));
  }
  function toggle(key){
    if(selected.has(key)) selected.delete(key); else selected.add(key);
    renderCount(); renderChips(); cfg.onChange(selected);
  }
  function setOpen(v){
    state.open = v;
    panel.classList.toggle('open', v);
    btn.setAttribute('aria-expanded', v ? 'true' : 'false');
    if(v){ search.value = ''; filter(''); search.focus(); }
  }
  function filter(q){
    const s = q.trim().toLowerCase();
    let shown = 0;
    opts.forEach(b => {
      const it = cfg.items.find(i => i.key === b.dataset.key);
      const hit = !s || String(it.label).toLowerCase().indexOf(s) >= 0;
      b.style.display = hit ? '' : 'none';
      if(hit) shown++;
    });
    empty.style.display = shown ? 'none' : '';
  }
  btn.addEventListener('click', e => { e.stopPropagation(); setOpen(!state.open); });
  search.addEventListener('input', () => filter(search.value));
  panel.addEventListener('click', e => e.stopPropagation());
  document.addEventListener('click', () => { if(state.open) setOpen(false); });
  document.addEventListener('keydown', e => { if(e.key === 'Escape' && state.open) setOpen(false); });

  renderCount(); renderChips();
  return {
    selected,
    setAll(v){
      cfg.items.forEach(i => { if(v) selected.add(i.key); else selected.delete(i.key); });
      renderCount(); renderChips(); cfg.onChange(selected);
    },
    setOnly(key){
      selected.clear();
      if(key) selected.add(key);
      renderCount(); renderChips(); cfg.onChange(selected);
    }
  };
}

/* ------------------------------------------------------------------ boot */
document.addEventListener('DOMContentLoaded', () => {
  const c0 = THEME();
  let curTf = '5Y';        /* read by the Market Valuation x-axis tick callback */
  let trendTf = '5Y';      /* read by the Sector Trend x-axis tick callback */
  const dk = isDark();
  const themeIcon = document.getElementById('theme-icon'), themeLabel = document.getElementById('theme-label');
  if(themeIcon) themeIcon.textContent = dk ? '☀️' : '🌙';
  if(themeLabel) themeLabel.textContent = dk ? UI.light_mode : UI.dark_mode;

  const m = D.market;
  const setTxt = (id, v) => { const el = document.getElementById(id); if(el) el.textContent = v; };
  setTxt('hdr-date', dmy(m.date));
  setTxt('mkt-wpe', fmt(m.weighted_pe));
  setTxt('mkt-pe', fmt(m.median_pe));
  setTxt('mkt-wpb', fmt(m.weighted_pb));
  setTxt('mkt-pb', fmt(m.median_pb));
  setTxt('mkt-npe', m.valid_pe);
  setTxt('mkt-npb', m.valid_pb);
  setTxt('mkt-tot', String(m.total));
  setTxt('update-time', fmtUpdated(m.update_time));

  /* KPI change badges vs the previous stored session */
  const deltas = m.delta || {};
  const cur = {wpe:m.weighted_pe, pe:m.median_pe, wpb:m.weighted_pb, pb:m.median_pb};
  [['d-wpe','weighted_pe','wpe'], ['d-pe','median_pe','pe'], ['d-wpb','weighted_pb','wpb'], ['d-pb','median_pb','pb']]
  .forEach(([id, dk2, ck]) => {
    const el = document.getElementById(id); if(!el) return;
    const dd = deltas[dk2], cv = cur[ck];
    if(dd == null || cv == null){ el.textContent = ''; el.className = 'kpi-delta flat'; el.title = UI.no_prev; return; }
    const prev = cv - dd;
    const pct = prev ? (dd / prev) * 100 : null;
    const sign = dd > 0 ? '+' : (dd < 0 ? '−' : '');
    const psign = (pct == null) ? '' : (pct > 0 ? '+' : (pct < 0 ? '−' : ''));
    el.textContent = sign + Math.abs(dd).toFixed(2) + (pct == null ? '' : ' (' + psign + Math.abs(pct).toFixed(2) + '%)');
    el.className = 'kpi-delta ' + (dd > 0 ? 'up' : dd < 0 ? 'down' : 'flat');
    el.title = UI.prev_sess + (deltas.date ? ' (' + dmy(deltas.date) + ')' : '');
  });

  /* ---- live clock (Vietnam time, same timezone as the data) ---- */
  const hLine = document.getElementById('clock-h'), mLine = document.getElementById('clock-m'), textEl = document.getElementById('live-clock-text');
  function tick(){
    const now = new Date(), p = vnParts(now);
    if(textEl) textEl.textContent = p.hh + ':' + p.mm + ':' + p.ss + ' ICT';
    const h = parseInt(p.hh, 10) % 12, mm = parseInt(p.mm, 10);
    if(hLine) hLine.setAttribute('transform', 'rotate(' + (h * 30 + mm * 0.5) + ' 50 50)');
    if(mLine) mLine.setAttribute('transform', 'rotate(' + (mm * 6) + ' 50 50)');
  }
  tick(); setInterval(tick, 1000);

  /* ---- Vingroup cards ---- */
  const vgEl = document.getElementById('vg-cards');
  (D.vingroup || []).forEach(v => {
    const d = document.createElement('div');
    d.className = 'vg-card';
    d.innerHTML = '<div class="vg-t">' + esc(v.ticker) + '</div>'
      + '<div class="vg-r">' + UI.close + ': <span style="color:var(--text);font-weight:700">' + fmtK(v.close) + '</span></div>'
      + '<div class="vg-r">P/E: <span style="color:' + peCol(v.pe) + ';font-weight:700">' + fmt(v.pe) + '</span></div>'
      + '<div class="vg-r">P/B: <span style="color:var(--accent2);font-weight:700">' + fmt(v.pb) + '</span></div>';
    vgEl.appendChild(d);
  });

  /* ---- sector bar charts (unchanged logic, themed) ---- */
  const barOpts = () => ({
    indexAxis:'y', responsive:true, maintainAspectRatio:false,
    plugins:{legend:{display:false}},
    scales:{x:{grid:{color:c0.grid}, ticks:{color:c0.ticks}},
            y:{grid:{color:c0.grid}, ticks:{color:c0.ticks, font:{size:11}, autoSkip:false}}}
  });
  const sects = D.sectors.filter(s => s.median_pe != null).sort((a, b) => a.median_pe - b.median_pe);
  charts.pe = new Chart(document.getElementById('chart-pe'), {type:'bar', data:{labels:sects.map(s => s.group), datasets:[{data:sects.map(s => s.median_pe), backgroundColor:sects.map(s => peCol(s.median_pe)), borderRadius:5}]}, options:Object.assign(barOpts(), {plugins:{legend:{display:false}, tooltip:{enabled:true, callbacks:{label:ctx => ' P/E: ' + Number(ctx.parsed.x).toFixed(2)}}}})});
  charts.pb = new Chart(document.getElementById('chart-pb'), {type:'bar', data:{labels:sects.map(s => s.group), datasets:[{data:sects.map(s => s.median_pb), backgroundColor:'#818cf8', borderRadius:5}]}, options:Object.assign(barOpts(), {plugins:{legend:{display:false}, tooltip:{enabled:true, callbacks:{label:ctx => ' P/B: ' + Number(ctx.parsed.x).toFixed(2)}}}})});
  const sectsW = D.sectors.filter(s => s.weighted_pe != null).sort((a, b) => a.weighted_pe - b.weighted_pe);
  charts.wpe = new Chart(document.getElementById('chart-wpe'), {type:'bar', data:{labels:sectsW.map(s => s.group), datasets:[{data:sectsW.map(s => s.weighted_pe), backgroundColor:sectsW.map(s => peCol(s.weighted_pe)), borderRadius:5}]}, options:Object.assign(barOpts(), {plugins:{legend:{display:false}, tooltip:{enabled:true, callbacks:{label:ctx => ' P/E: ' + Number(ctx.parsed.x).toFixed(2)}}}})});
  charts.wpb = new Chart(document.getElementById('chart-wpb'), {type:'bar', data:{labels:sectsW.map(s => s.group), datasets:[{data:sectsW.map(s => s.weighted_pb), backgroundColor:'#34d399', borderRadius:5}]}, options:Object.assign(barOpts(), {plugins:{legend:{display:false}, tooltip:{enabled:true, callbacks:{label:ctx => ' P/B: ' + Number(ctx.parsed.x).toFixed(2)}}}})});

  /* ================================================================ Market Valuation */
  const trendKeys = Object.keys(D.trend || {});
  const sectorKeys = trendKeys.filter(k => k !== 'VN-Index');
  const sectorColor = {};
  sectorKeys.forEach((k, i) => { sectorColor[k] = PAL[i % PAL.length]; });

  const exclMS = makeMultiSelect({
    mount: document.getElementById('excl-ms'),
    chipsMount: document.getElementById('excl-chips'),
    label: UI.sector_filter,
    searchPlaceholder: UI.search_sectors,
    emptyText: UI.none_excl,
    items: sectorKeys.map(k => ({key:k, label:k, color:sectorColor[k]})),
    selected: [],
    onChange(){ window.updateMarketExChart(); }
  });
  document.getElementById('excl-clear').addEventListener('click', () => { exclMS.setAll(false); });

  const vni = D.trend && D.trend['VN-Index'];
  if(vni){
    const exP = [], exB = [];
    charts.ex_vin = new Chart(document.getElementById('chart-ex-vin'), {
      type:'line',
      data:{labels:vni.dates.slice(), datasets:[
        {label:UI.s_vni_wpe, data:vni.wpe.slice(), yAxisID:'y', $role:'pe', borderColor:c0.pe,
         backgroundColor:areaFill('pe'), fill:'origin', tension:.32, pointRadius:0, borderWidth:2.2, $bw:2.2},
        {label:UI.s_vni_wpe_ex, data:exP, yAxisID:'y', $role:'pe', borderColor:c0.pe,
         borderDash:[5,4], backgroundColor:'transparent', tension:.32, pointRadius:0, borderWidth:1.6, $bw:1.6},
        {label:UI.s_vni_wpb, data:vni.wpb.slice(), yAxisID:'y2', $role:'pb', borderColor:c0.pb,
         backgroundColor:'transparent', tension:.32, pointRadius:0, borderWidth:2.2, $bw:2.2},
        {label:UI.s_vni_wpb_ex, data:exB, yAxisID:'y2', $role:'pb', borderColor:c0.pb,
         borderDash:[5,4], backgroundColor:'transparent', tension:.32, pointRadius:0, borderWidth:1.6, $bw:1.6}
      ]},
      options:Object.assign(lineOpts(), {
        plugins:{
          legend:{display:true, position:'top', align:'start',
                  labels:{color:c0.leg, usePointStyle:true, boxWidth:8, boxHeight:8, padding:14, font:{size:11}}},
          tooltip:{external:extTooltip, mode:'index', intersect:false}
        },
        scales:{
          x:{type:'category', grid:{color:c0.grid, drawTicks:false},
             ticks:{color:c0.ticks, maxRotation:0, autoSkip:true, maxTicksLimit:7, autoSkipPadding:16, callback:function(v){ return shortDate(this.getLabelForValue(v), curTf); }}},
          y:{position:'left', title:{display:true, text:UI.y_pe, color:c0.pe}, border:{color:c0.grid},
             grid:{color:c0.grid}, ticks:{color:c0.pe, callback:v => Number(v).toFixed(1)}},
          y2:{position:'right', title:{display:true, text:UI.y_pb, color:c0.pb}, border:{color:c0.grid},
              grid:{drawOnChartArea:false}, ticks:{color:c0.pb}}
        }
      })
    });
    paintAxes(charts.ex_vin, {y:'pe', y2:'pb'});
    legendFocus(charts.ex_vin);
  }

  function cutoffFor(maxIso, tf){
    const p = String(maxIso).split('-');
    const y = +p[0], m = +p[1], day = +p[2];
    const back = function(months){
      const dd = new Date(Date.UTC(y, m - 1 - months, day));
      return dd.toISOString().slice(0, 10);
    };
    if(tf === '3M') return back(3);
    if(tf === 'YTD') return y + '-01-01';
    if(tf === '1Y') return back(12);
    if(tf === '3Y') return back(36);
    if(tf === '5Y') return back(60);
    return '1970-01-01';
  }
  function firstIndexAt(dates, cutoff){
    const i = dates.findIndex(x => x >= cutoff);
    return i === -1 ? 0 : i;
  }
  function buildDateIndex(){
    const map = {};
    Object.keys(D.trend || {}).forEach(g => {
      const ix = new Map();
      D.trend[g].dates.forEach((d, i) => ix.set(d, i));
      map[g] = ix;
    });
    return map;
  }
  const GIDX = buildDateIndex();

  window.updateMarketExChart = function(){
    if(!charts.ex_vin || !vni) return;
    const cutoff = cutoffFor(vni.dates[vni.dates.length - 1], curTf);
    const start = firstIndexAt(vni.dates, cutoff);
    const sliceDates = vni.dates.slice(start);
    const basePe = vni.wpe.slice(start), basePb = vni.wpb.slice(start);
    const exPe = [], exPb = [];
    const excluded = Array.from(exclMS.selected);
    sliceDates.forEach((dt, si) => {
      const gi = start + si;
      let mcPe = vni.mc_pe[gi] || 0, ernPe = vni.ern_pe[gi] || 0;
      let mcPb = vni.mc_pb[gi] || 0, bvPb = vni.bv_pb[gi] || 0;
      excluded.forEach(g => {
        const t = D.trend[g]; if(!t) return;
        const ix = GIDX[g] ? GIDX[g].get(dt) : undefined;
        if(ix === undefined) return;
        mcPe -= (t.mc_pe[ix] || 0); ernPe -= (t.ern_pe[ix] || 0);
        mcPb -= (t.mc_pb[ix] || 0); bvPb -= (t.bv_pb[ix] || 0);
      });
      exPe.push(ernPe > 0 ? mcPe / ernPe : null);
      exPb.push(bvPb > 0 ? mcPb / bvPb : null);
    });
    charts.ex_vin.data.labels = sliceDates;
    charts.ex_vin.data.datasets[0].data = basePe;
    charts.ex_vin.data.datasets[1].data = exPe;
    charts.ex_vin.data.datasets[2].data = basePb;
    charts.ex_vin.data.datasets[3].data = exPb;
    charts.ex_vin.update();
    const msg = document.getElementById('excl-msg');
    if(msg) msg.textContent = excluded.length ? UI.hover_hint : (UI.none_excl + ' · ' + UI.hover_hint);
  };

  const tfEl = document.getElementById('tf-pills');
  ['5Y', '3Y', '1Y', 'YTD', '3M'].forEach(tf => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'pill' + (curTf === tf ? ' active' : '');
    b.textContent = tf;
    b.addEventListener('click', () => {
      curTf = tf;
      Array.from(tfEl.children).forEach(c => c.classList.remove('active'));
      b.classList.add('active');
      window.updateMarketExChart();
    });
    tfEl.appendChild(b);
  });

  if(vni) window.updateMarketExChart();

  /* ================================================================ Sector Trend */
  const allGroups = trendKeys;
  if(allGroups.length){
    const allDates = Array.from(new Set(allGroups.flatMap(g => D.trend[g].dates))).sort();
    let curMetric = 'wpe';
    const metricLabels = {wpe:UI.metric_wpe, wpb:UI.metric_wpb, pe:UI.metric_pe, pb:UI.metric_pb};
    let fullTrendData = {};

    function buildTrendData(metricKey){
      const out = {};
      allGroups.forEach(g => {
        const t = D.trend[g], arr = new Array(allDates.length).fill(null);
        t.dates.forEach((d, i) => { const ai = allDates.indexOf(d); if(ai >= 0) arr[ai] = t[metricKey][i]; });
        out[g] = arr;
      });
      return out;
    }
    fullTrendData = buildTrendData(curMetric);

    const trendDS = allGroups.map((g, i) => ({
      label:g,
      data:fullTrendData[g].slice(),
      borderColor:sectorColor[g] || PAL[i % PAL.length],
      backgroundColor:'transparent',
      tension:.32, pointRadius:0, pointHoverRadius:0, borderWidth:2, $bw:2,
      spanGaps:true,
      hidden: g !== 'VN-Index'
    }));
    charts.trend = new Chart(document.getElementById('chart-trend'), {
      type:'line',
      data:{labels:allDates.slice(), datasets:trendDS},
      options:Object.assign(lineOpts(), {
        plugins:{legend:{display:false}, tooltip:{external:extTooltip, mode:'index', intersect:false}},
        scales:{
          x:{type:'category', grid:{color:c0.grid, drawTicks:false},
             ticks:{color:c0.ticks, maxRotation:0, autoSkip:true, maxTicksLimit:9, autoSkipPadding:14,
                    callback:function(v){ return shortDate(this.getLabelForValue(v), trendTf); }}},
          y:{title:{display:true, text:metricLabels[curMetric], color:c0.ticks}, border:{color:c0.grid},
             grid:{color:c0.grid}, ticks:{color:c0.ticks}}
        }
      })
    });
    paintAxes(charts.trend, {});

    /* selection UI */
    const trendMS = makeMultiSelect({
      mount: document.getElementById('trend-ms'),
      chipsMount: document.getElementById('trend-chips'),
      label: UI.sel_display,
      searchPlaceholder: UI.search_sectors,
      emptyText: UI.none_sel,
      items: allGroups.map(g => ({key:g, label:g, color:sectorColor[g] || PAL[allGroups.indexOf(g) % PAL.length]})),
      selected: ['VN-Index'],
      onChange(sel){
        charts.trend.data.datasets.forEach((ds, i) => { ds.hidden = !sel.has(allGroups[i]); });
        charts.trend.update();
        const msg = document.getElementById('trend-msg');
        if(msg) msg.textContent = sel.size ? UI.hover_hint : UI.none_sel;
      },
      onFocus(item){
        if(!item) { focusChart(charts.trend, null); return; }
        const i = allGroups.indexOf(item.key);
        if(i >= 0 && !charts.trend.data.datasets[i].hidden) focusChart(charts.trend, i);
      }
    });

    document.getElementById('btn-sel-all').addEventListener('click', () => trendMS.setAll(true));
    document.getElementById('btn-desel-all').addEventListener('click', () => trendMS.setAll(false));
    document.getElementById('btn-sel-vnidx').addEventListener('click', () => trendMS.setOnly('VN-Index'));

    /* metric pills */
    const metricPillsEl = document.getElementById('trend-metric-pills');
    ['wpe', 'wpb', 'pe', 'pb'].forEach(mKey => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'pill' + (curMetric === mKey ? ' active' : '');
      b.textContent = metricLabels[mKey];
      b.setAttribute('role', 'tab');
      b.setAttribute('aria-selected', curMetric === mKey ? 'true' : 'false');
      b.addEventListener('click', () => {
        curMetric = mKey;
        Array.from(metricPillsEl.children).forEach(c => { c.classList.remove('active'); c.setAttribute('aria-selected', 'false'); });
        b.classList.add('active'); b.setAttribute('aria-selected', 'true');
        fullTrendData = buildTrendData(mKey);
        charts.trend.options.scales.y.title.text = metricLabels[mKey];
        updateTrendTimeframe();
      });
      metricPillsEl.appendChild(b);
    });

    function updateTrendTimeframe(){
      const cutoff = cutoffFor(allDates[allDates.length - 1], trendTf);
      const start = firstIndexAt(allDates, cutoff);
      charts.trend.data.labels = allDates.slice(start);
      charts.trend.data.datasets.forEach((ds, i) => { ds.data = (fullTrendData[allGroups[i]] || []).slice(start); });
      charts.trend.update();
    }
    const trendTfEl = document.getElementById('trend-tf-pills');
    ['5Y', '3Y', '1Y', 'YTD', '3M'].forEach(tf => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'pill' + (trendTf === tf ? ' active' : '');
      b.textContent = tf;
      b.addEventListener('click', () => {
        trendTf = tf;
        Array.from(trendTfEl.children).forEach(c => c.classList.remove('active'));
        b.classList.add('active');
        updateTrendTimeframe();
      });
      trendTfEl.appendChild(b);
    });
    updateTrendTimeframe();
  } else {
    const el = document.getElementById('trend-msg');
    if(el) el.textContent = UI.trend_msg;
  }

  /* ================================================================ Stock table */
  const pes = D.tickers.map(t => t.pe).filter(v => v != null && v > 0);
  const pbs = D.tickers.map(t => t.pb).filter(v => v != null && v > 0);
  const peMin = pes.length ? Math.min.apply(null, pes) : 0, peMax = pes.length ? Math.max.apply(null, pes) : 1;
  const pbMin = pbs.length ? Math.min.apply(null, pbs) : 0, pbMax = pbs.length ? Math.max.apply(null, pbs) : 1;
  function bar(val, min, max, cls){
    if(val == null || !(val > 0) || max <= min) return '';
    const w = 4 + 88 * (val - min) / (max - min);
    return '<div class="bar ' + cls + '" style="width:' + w.toFixed(1) + '%"></div>';
  }
  const tbody = document.getElementById('tbl-body');
  D.tickers.forEach(t => {
    const isVG = VG.indexOf(t.ticker) >= 0;
    const tr = document.createElement('tr');
    tr.innerHTML = '<td>' + (isVG
        ? '<span style="color:var(--accent);font-weight:700">' + esc(t.ticker) + '</span> <span style="color:#3b82f6;font-size:.65rem">VG</span>'
        : '<span style="font-weight:600">' + esc(t.ticker) + '</span>') + '</td>'
      + '<td data-sort="' + (t.close || 0) + '">' + fmtK(t.close) + '</td>'
      + '<td class="bar-cell" data-sort="' + (t.pe == null ? 999999 : t.pe) + '">' + bar(t.pe, peMin, peMax, 'pe')
      + (t.pe == null ? '—' : '<span class="num num-pe" style="color:' + peCol(t.pe) + '">' + fmt(t.pe) + '</span>') + '</td>'
      + '<td class="bar-cell" data-sort="' + (t.pb == null ? 999999 : t.pb) + '">' + bar(t.pb, pbMin, pbMax, 'pb')
      + (t.pb == null ? '—' : '<span class="num num-pb">' + fmt(t.pb) + '</span>') + '</td>'
      + '<td style="color:var(--muted)">' + (t.sector ? esc(t.sector) : '—') + '</td>'
      + '<td style="color:var(--dim);font-size:.8rem">' + (t.industry ? esc(t.industry) : '—') + '</td>'
      + '<td style="color:var(--muted)">' + (t.group ? esc(t.group) : '—') + '</td>';
    tbody.appendChild(tr);
  });
  const dtLang = {
    search:UI.dt_search, lengthMenu:UI.dt_length, info:UI.dt_info, infoEmpty:UI.dt_info_empty,
    infoFiltered:UI.dt_info_filtered, emptyTable:UI.dt_empty, zeroRecords:UI.dt_empty,
    paginate:{first:UI.dt_first, last:UI.dt_last, next:UI.dt_next, previous:UI.dt_prev}
  };
  /* CDN blocked: rows are already plain DOM and the rest of the page must keep working,
     so everything DataTables-specific is guarded instead of aborting the boot handler. */
  if(window.jQuery && window.jQuery.fn && window.jQuery.fn.DataTable){
  $('#tbl').DataTable({
    pageLength:25, order:[[2, 'asc']], columnDefs:[{targets:[1, 2, 3], type:'num'}], language:dtLang,
    initComplete:function(){
      this.api().columns([4, 5, 6]).every(function(){
        const column = this;
        const select = $('<select aria-label="' + esc(column.header().textContent || '') + '"><option value="">' + esc(UI.dt_all) + '</option></select>')
          .appendTo($(column.header()))
          .on('change', function(){
            const val = $.fn.dataTable.util.escapeRegex($(this).val());
            column.search(val ? '^' + val + '$' : '', true, false).draw();
          });
        column.data().unique().sort().each(function(d){
          if(d && d !== '—'){
            const text = $('<div>').html(d).text();
            select.append('<option value="' + esc(text) + '">' + esc(text) + '</option>');
          }
        });
        $(select).on('click', e => e.stopPropagation());
      });
    }
  });
  } else {
    window.document.getElementById('tbl').classList.add('no-dt');
  }

  /* ================================================================ Index Valuation */
  if(D.indexes && D.indexes.scopes && D.indexes.scopes.length){
    document.getElementById('idx-card').style.display = '';
    const idxSel = document.getElementById('idx-select');
    const idxSub = document.getElementById('idx-sub');
    D.indexes.scopes.forEach(s => {
      const o = document.createElement('option');
      o.value = s.code;
      o.textContent = s.label + ' (' + s.count + ')';
      idxSel.appendChild(o);
    });
    const chip = (l, v, col) => '<div class="stat-chip"><div class="k">' + esc(l) + '</div><div class="v" style="color:' + (col || 'var(--text)') + '">' + v + '</div></div>';
    let idxChartTF = '5Y';
    function renderIdx(){
      const code = idxSel.value;
      const s = D.indexes.scopes.find(x => x.code === code);
      const t = D.indexes.trend[code];
      if(!s) return;
      const isHose = code === 'HOSE';
      /* HOSE totals already sit in the KPI cards above: the summary chips would be identical,
         so they are hidden there by default and the choice stays sticky. */
      let hideStats = false;
      try{ hideStats = localStorage.getItem('vn-pe-pb-idx-hide') !== '0'; }catch(e){}
      const hide = isHose && hideStats;
      document.getElementById('idx-stats').style.display = hide ? 'none' : '';
      document.getElementById('idx-hide-wrap').style.display = isHose ? '' : 'none';
      const hideBox = document.getElementById('idx-hide');
      if(hideBox) hideBox.checked = hideStats;
      if(idxSub) idxSub.textContent = isHose ? UI.idx_sub_hose : UI.idx_sub;
      document.getElementById('idx-stats').innerHTML =
        chip(UI.idx_weighted, fmt(s.weighted_pe), 'var(--pe)') +
        chip(UI.idx_median, fmt(s.median_pe)) +
        chip(UI.idx_wpb, fmt(s.weighted_pb), 'var(--pb)') +
        chip(UI.idx_medpb, fmt(s.median_pb)) +
        chip(UI.idx_members, s.count);
      const msg = document.getElementById('idx-msg');
      if(t){
        msg.textContent = UI.idx_p25 + ': ' + fmt(s.p25_pe) + ' – ' + fmt(s.p75_pe) + ' · ' + dmy(s.date);
        const cutoff = cutoffFor(t.dates[t.dates.length - 1], idxChartTF);
        const start = firstIndexAt(t.dates, cutoff);
        const labels = t.dates.slice(start);
        const wpe = t.wpe.slice(start), wpb = t.wpb.slice(start);
        if(charts.idx) charts.idx.destroy();
        charts.idx = new Chart(document.getElementById('chart-index'), {
          type:'line',
          data:{labels, datasets:[
            {label:UI.idx_weighted, data:wpe, yAxisID:'y', $role:'pe', borderColor:c0.pe, backgroundColor:areaFill('pe'),
             fill:'origin', tension:.32, pointRadius:0, borderWidth:2.2, $bw:2.2},
            {label:UI.idx_wpb, data:wpb, yAxisID:'y2', $role:'pb', borderColor:c0.pb, borderDash:[5,4],
             backgroundColor:'transparent', tension:.32, pointRadius:0, borderWidth:2, $bw:2}
          ]},
          options:Object.assign(lineOpts(), {
            plugins:{
              legend:{display:true, position:'top', align:'start',
                      labels:{color:c0.leg, usePointStyle:true, boxWidth:8, boxHeight:8, padding:14, font:{size:11}}},
              tooltip:{external:extTooltip, mode:'index', intersect:false}
            },
            scales:{
              x:{type:'category', grid:{color:c0.grid, drawTicks:false},
                 ticks:{color:c0.ticks, maxRotation:0, autoSkip:true, maxTicksLimit:8, autoSkipPadding:14,
                        callback:function(v){ return shortDate(this.getLabelForValue(v), idxChartTF); }}},
              y:{position:'left', title:{display:true, text:UI.y_pe, color:c0.pe}, border:{color:c0.grid},
                 grid:{color:c0.grid}, ticks:{color:c0.pe}},
              y2:{position:'right', title:{display:true, text:UI.y_pb, color:c0.pb}, border:{color:c0.grid},
                  grid:{drawOnChartArea:false}, ticks:{color:c0.pb}}
            }
          })
        });
        paintAxes(charts.idx, {y:'pe', y2:'pb'});
        legendFocus(charts.idx);
      } else {
        msg.textContent = UI.idx_msg;
      }
    }
    idxSel.addEventListener('change', renderIdx);
    const hideBox = document.getElementById('idx-hide');
    if(hideBox) hideBox.addEventListener('change', () => {
      try{ localStorage.setItem('vn-pe-pb-idx-hide', hideBox.checked ? '1' : '0'); }catch(e){}
      renderIdx();
    });
    renderIdx();
  }

  applyChartTheme();
});
</script>
</body>
</html>
"""


def build():
    Path(DOCS_DIR).mkdir(parents=True, exist_ok=True)
    tl, t5y, sl, s5y, ld = load_data()
    ixh = load_index_hist()
    if ixh is None:
        print("NOTE: index_history.parquet not found - index dropdown omitted (run scripts/index_scope.py).")


    # 1) Build English version
    payload_en = build_payload(tl, t5y, sl, s5y, ld, "en", ixh)
    json_en = Path(DOCS_DIR) / "data_latest.json"
    with open(json_en, "w", encoding="utf-8") as f:
        json.dump(payload_en, f, ensure_ascii=False, indent=2, default=str)
    
    html_en = "<!-- docs/index.html -->\n" + get_dashboard_html("en").replace("__DATA_JSON__", json.dumps(payload_en, ensure_ascii=False, default=str))
    file_en = Path(DOCS_DIR) / "index.html"
    with open(file_en, "w", encoding="utf-8") as f:
        f.write(html_en)
    print(f"EN Dashboard built → {file_en}")

    # 2) Build Vietnamese version
    payload_vi = build_payload(tl, t5y, sl, s5y, ld, "vi", ixh)
    json_vi = Path(DOCS_DIR) / "data_latest_vi.json"
    with open(json_vi, "w", encoding="utf-8") as f:
        json.dump(payload_vi, f, ensure_ascii=False, indent=2, default=str)
        
    html_vi = "<!-- docs/index-vi.html -->\n" + get_dashboard_html("vi").replace("__DATA_JSON__", json.dumps(payload_vi, ensure_ascii=False, default=str))
    file_vi = Path(DOCS_DIR) / "index-vi.html"
    with open(file_vi, "w", encoding="utf-8") as f:
        f.write(html_vi)
    print(f"VI Dashboard built → {file_vi}")


if __name__ == "__main__":
    build()
