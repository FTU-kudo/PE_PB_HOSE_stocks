# tests/test_dashboard.py
"""The generated dashboards must stay fully localized, token-free and structurally sound.

These tests exist because the i18n bug the user reported (VI page still showing English
section titles) was invisible to every other test: the template simply printed a literal.
get_dashboard_html() now refuses to emit a page with an unfilled __TOKEN__, and the checks
below assert that both pages compile with every UI string present in both languages.
"""
import json
import re

import pytest

from scripts import build_dashboard as bd

LANGS = ("en", "vi")
# Text that must never appear on a visitor-facing page (vendor name rule + old header bug)
FORBIDDEN = ("Yuanta", "ysradar", "Accessed at", "Truy cập lúc")


@pytest.mark.parametrize("lang", LANGS)
def test_template_has_no_unfilled_tokens(lang):
    html = bd.get_dashboard_html(lang)
    left = sorted(set(bd._TOKEN.findall(html)) - {"__DATA_JSON__"})
    assert left == [], f"unfilled tokens on {lang}: {left}"


@pytest.mark.parametrize("lang", LANGS)
def test_language_and_direction_markers(lang):
    html = bd.get_dashboard_html(lang)
    assert f'<html lang="{lang}"' in html
    if lang == "vi":
        assert "index.html" in html          # the toggle points back to EN
    else:
        assert "index-vi.html" in html


def test_every_ui_key_exists_in_both_languages():
    assert set(bd.UI_STR["en"]) == set(bd.UI_STR["vi"])


def test_no_vendor_or_stale_header_strings():
    for lang in LANGS:
        html = bd.get_dashboard_html(lang)
        for bad in FORBIDDEN:
            assert bad not in html, f"{bad!r} leaked into the {lang} page"


def test_vietnamese_page_keeps_raw_vietnamese_labels():
    """The EN page translates sector names; the VI page must keep the vendor's Vietnamese."""
    vi = bd.UI_STR["vi"]
    assert "P/E Trung vị Ngành" in vi["sec_pe"]
    assert "Dữ liệu cập nhật" in vi["data_updated"]
    assert "Thứ bảy" not in vi["data_updated"]      # the weekday comes from the date, not the label


def test_ui_is_embedded_for_the_browser():
    html = bd.get_dashboard_html("en")
    m = re.search(r"const UI = (\{.*?\});\n", html, re.S)
    assert m, "the UI dictionary must be inlined for tooltips/chips"
    ui = json.loads(m.group(1))
    assert ui["hose_wpe"] == bd.UI_STR["en"]["hose_wpe"]


def test_series_labels_are_localized_data_keys():
    """Chart legends/tooltips read their labels from the payload builders, so both languages
    must define the same set of series-name keys."""
    en, vi = bd.UI_STR["en"], bd.UI_STR["vi"]
    for key in ("s_vni_wpe", "s_vni_wpe_ex", "s_vni_wpb", "s_vni_wpb_ex", "metric_wpe", "metric_pe"):
        assert en[key] != vi[key], f"{key} was not localized"
    # axis titles are deliberately identical in both languages
    assert en["y_pe"] == "P/E" and en["y_pb"] == "P/B"


def test_delta_fields_are_signed_and_optional():
    import pandas as pd
    cur = {"weighted_pe": 10.0, "median_pe": 9.0, "weighted_pb": 1.5, "median_pb": 1.2}
    prev = pd.Series({"date": "2026-11-05", "weighted_pe": 10.5, "median_pe": None,
                      "weighted_pb": 1.5, "median_pb": 1.0})
    out = bd.delta_fields(cur, prev)
    assert out["date"] == "2026-11-05"
    assert out["weighted_pe"] == pytest.approx(-0.5)   # cheaper than yesterday
    assert out["median_pe"] is None                     # unknown previous value -> no badge
    assert out["weighted_pb"] == pytest.approx(0.0)     # unchanged is a real (zero) delta
    assert out["median_pb"] == pytest.approx(0.2)
    assert bd.delta_fields(cur, None)["date"] is None


def test_escaping_helpers():
    assert bd._esc("Food & Beverage") == "Food &amp; Beverage"
    assert bd._esc('<script>') == "&lt;script&gt;"
    assert bd._js("it's") == "it\\'s"
    assert bd._js("a\nb") == "a b"
