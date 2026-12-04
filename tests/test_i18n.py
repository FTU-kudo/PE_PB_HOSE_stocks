# tests/test_i18n.py
"""The English dashboard must never leak Vietnamese sector/industry names; the VI page must keep them."""
import pandas as pd
import pytest

from scripts import config as C
from scripts.build_dashboard import INDUSTRY_TRANSLATION, SECTOR_TRANSLATION, translate_df
from scripts.classification import load_classification


def _distinct_names():
    """Every group/sector/industry name actually present in the committed data."""
    th = pd.read_parquet(C.TICKER_HIST_FILE)
    sh = pd.read_parquet(C.SECTOR_HIST_FILE)
    tl = th[th["date"] == th["date"].max()]
    groups = set(sh["group"].unique()) | set(tl["group"].unique())
    sectors = set(tl["sector"].unique())
    industries = set(tl["industry"].dropna().unique())
    return groups, sectors, industries


def test_every_committed_group_has_an_english_name():
    groups, sectors, _ = _distinct_names()
    missing = sorted(v for v in groups | sectors if v not in SECTOR_TRANSLATION)
    assert missing == [], f"add translations for: {missing}"


def test_every_committed_industry_has_an_english_name():
    _, _, industries = _distinct_names()
    missing = sorted(v for v in industries if v not in INDUSTRY_TRANSLATION)
    assert missing == [], f"add translations for: {missing}"


def test_entire_icb_dump_and_unclassified_fallback_have_english_names():
    """Fundamentals Refresh covers HSX+HNX+UPCOM; any HOSE transfer or reclassification can surface
    an ICB name that was not in yesterday's snapshot. Check the whole dump + 'Unknown' up front."""
    cls = load_classification()
    sectors = set(cls["sector"].dropna()) | set(cls["group"].dropna()) | {C.UNCLASSIFIED}
    industries = {v for v in cls["industry"].dropna() if v} | {C.UNCLASSIFIED}
    miss_sec = sorted(v for v in sectors if v not in SECTOR_TRANSLATION)
    miss_ind = sorted(v for v in industries if v not in INDUSTRY_TRANSLATION)
    assert miss_sec == [], f"add SECTOR_TRANSLATION for: {miss_sec}"
    assert miss_ind == [], f"add INDUSTRY_TRANSLATION for: {miss_ind}"
    for mapping in (SECTOR_TRANSLATION, INDUSTRY_TRANSLATION):
        non_ascii = {k: v for k, v in mapping.items() if not str(v).isascii()}
        assert non_ascii == {}, f"English translations must be ASCII: {non_ascii}"


def test_all_historical_labels_translate_on_english_page():
    """Legacy pre-migration rows in ticker_history/sector_history hold sector names in `industry`
    too; translate_df must leave zero Vietnamese labels anywhere in the 5y data on the EN page."""
    th = pd.read_parquet(C.TICKER_HIST_FILE)
    sh = pd.read_parquet(C.SECTOR_HIST_FILE)
    df = pd.DataFrame({
        "group": pd.Series(sorted(set(th["group"].dropna()) | set(sh["group"].dropna())), dtype=object),
        "sector": pd.Series(sorted(th["sector"].dropna().unique()), dtype=object),
        "industry": pd.Series(sorted(th["industry"].dropna().unique()), dtype=object),
    })
    en = translate_df(df.copy(), "en")   # raises ValueError if any non-ASCII label remains
    vi = translate_df(df.copy(), "vi")
    for col in ("group", "sector", "industry"):
        assert en[col].dropna().map(str.isascii).all()
        assert vi[col].tolist() == df[col].tolist()


def test_translate_df_blocks_untranslated_vietnamese_on_en_only():
    df = pd.DataFrame({"group": ["Ngân hàng", "Ngành mới chưa dịch"],
                       "industry": ["Ngân hàng", "Bán lẻ"]})   # legacy sector name in industry is allowed
    with pytest.raises(ValueError, match="Ngành mới chưa dịch"):
        translate_df(df.copy(), "en")
    vi = translate_df(df.copy(), "vi")
    assert vi["group"].tolist() == ["Ngân hàng", "Ngành mới chưa dịch"]


def test_english_translation_is_ascii_and_vietnamese_page_untouched():
    groups, sectors, industries = _distinct_names()
    from itertools import zip_longest
    rows = list(zip_longest(sorted(groups), sorted(sectors), sorted(industries), fillvalue=""))
    df = pd.DataFrame(rows, columns=["group", "sector", "industry"])
    df["ticker"] = "X"
    out = translate_df(df.copy(), "en")
    for col in ("group", "sector", "industry"):
        bad = out[~out[col].str.isascii()]
        assert bad.empty, f"non-ascii left on EN page: {bad[col].tolist()}"
    vi = translate_df(df.copy(), "vi")
    assert vi["group"].tolist() == df["group"].tolist()   # VI page keeps the raw Vietnamese names
