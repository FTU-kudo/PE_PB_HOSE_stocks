# tests/test_i18n.py
"""The English dashboard must never leak Vietnamese sector/industry names; the VI page must keep them."""
import pandas as pd

from scripts import config as C
from scripts.build_dashboard import INDUSTRY_TRANSLATION, SECTOR_TRANSLATION, translate_df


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
