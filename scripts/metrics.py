# scripts/metrics.py
"""Shared P/E, P/B formulas — one implementation used by the daily job, the backfill and the
point-in-time recompute, so the three can never drift apart.

Conventions
  close    full VND per share (history prices are thousand VND x config.PRICE_UNIT_VND)
  eps_ttm  trailing-twelve-month EPS in VND, from four CONSECUTIVE single quarters of net
           profit attributable to the parent; positive only (loss-makers get no P/E, never a
           fabricated value)
  bvps     parent equity (= total equity - minority interests) per share; stored as computed,
           the P/B guard requires > 0
  shares   shares outstanding (~= contributed capital / 10,000 VND par — not in the API)

Weighted P/E of a group = sum(close x shares | valid P/E) / sum(eps_ttm x shares | same rows);
weighted P/B likewise with bvps. These sums are additive across groups, which is what makes the
dashboard's "exclude group" view exact. Medians are not additive and are stored per group only.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from scripts import config as C
from scripts.classification import load_classification

SECTOR_AGG_COLS = ["date", "group", "count", "valid_pe", "valid_pb",
                   "median_pe", "median_pb", "mean_pe", "mean_pb",
                   "weighted_pe", "weighted_pb",
                   "sum_pe_mc", "sum_pe_ern", "sum_pb_mc", "sum_pb_bv",
                   "p25_pe", "p75_pe", "p25_pb", "p75_pb"]


def _mtime(path) -> float:
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return -1.0


@lru_cache(maxsize=16)
def _icb_lookup(icb_path: str, icb_mtime: float, flat_path: str, flat_mtime: float) -> dict[str, dict[str, str]]:
    """Cached symbol -> ICB classification. Keyed by path + mtime so monkeypatched/updated CSVs reload."""
    cls = load_classification(icb_path=icb_path, flat_path=flat_path)
    return {str(r["symbol"]): {"sector": r["sector"], "industry": r["industry"], "group": r["group"]}
            for r in cls.to_dict("records")}


def fill_unknown_classification(df: pd.DataFrame) -> pd.DataFrame:
    """Backfill missing/blank/'Unknown' sector, industry, group from the repo's ICB dump (in place).

    A stock with no row in fundamentals.parquet (new listing, missing/empty statements) used to get
    'Unknown' for all three columns even when industry.csv knew its sector (GDA, BMJ, HIO).
    Explicit non-Unknown values already on the frame are preserved; Vingroup override stays last.
    """
    icb_p, flat_p = str(C.ICB_FILE), str(C.FLAT_INDUSTRY_FILE)
    lookup = _icb_lookup(icb_p, _mtime(icb_p), flat_p, _mtime(flat_p))
    tickers = df["ticker"].astype(str)
    for col in ("sector", "industry", "group"):
        if col not in df.columns:
            df[col] = np.nan
        cur = df[col].where(df[col].notna(), "")
        cur = cur.astype(str).str.strip()
        missing = cur.eq("") | cur.eq(C.UNCLASSIFIED) | cur.str.lower().eq("nan")
        if lookup and missing.any():
            miss_t = tickers[missing]
            uniq = {t: lookup.get(t) or {} for t in miss_t.unique()}
            fallback = miss_t.map(lambda t: uniq[t].get(col) or "").reindex(df.index).fillna("")
            if col == "group":
                sec_fb = miss_t.map(lambda t: uniq[t].get("sector") or "").reindex(df.index).fillna("")
                fallback = fallback.where(fallback.ne(""), sec_fb)
            cur = cur.where(~missing | fallback.eq(""), fallback)
        df[col] = cur.mask(cur.eq(""), C.UNCLASSIFIED)
    df.loc[df["ticker"].isin(C.VINGROUP_TICKERS), "group"] = C.VINGROUP_GROUP
    return df


def apply_guardrails(df: pd.DataFrame) -> pd.DataFrame:
    """Blank P/E, P/B outside [PE_MIN, PE_MAX] / [PB_MIN, PB_MAX]; the Vingroup ecosystem is
    exempt from the UPPER bounds only (asset-heavy book, startup-style earnings). In place."""
    pe, pb = df["pe"], df["pb"]
    is_vin = df["group"] == C.VINGROUP_GROUP
    df.loc[~is_vin & ((pe < C.PE_MIN) | (pe > C.PE_MAX)), "pe"] = np.nan
    df.loc[~is_vin & ((pb < C.PB_MIN) | (pb > C.PB_MAX)), "pb"] = np.nan
    df.loc[is_vin & (pe < C.PE_MIN), "pe"] = np.nan
    df.loc[is_vin & (pb < C.PB_MIN), "pb"] = np.nan
    return df


def attach_fundamentals(rows: pd.DataFrame, fund: pd.DataFrame) -> pd.DataFrame:
    """Add eps_ttm/bvps/shares/sector/industry/group + P/E, P/B to a (date, ticker, close) frame.

    `fund` is indexed by ticker (flat, latest filing). Filings older than MAX_FILING_AGE_DAYS no
    longer feed ratios. Returns a frame with config.SNAPSHOT_COLS.
    """
    out = rows.copy()
    if out.empty:
        for col in C.SNAPSHOT_COLS:
            if col not in out.columns:
                out[col] = pd.Series(dtype="float64")
        return out[C.SNAPSHOT_COLS]

    for col in ("eps_ttm", "bvps", "shares", "sector", "industry", "group"):
        out[col] = fund[col].reindex(out["ticker"]).values if col in fund.columns else np.nan
    fill_unknown_classification(out)

    close = pd.to_numeric(out["close"], errors="coerce")
    eps = pd.to_numeric(out["eps_ttm"], errors="coerce")
    bvps = pd.to_numeric(out["bvps"], errors="coerce")
    out["pe"] = np.where(eps > 0, close / eps, np.nan)
    out["pb"] = np.where(bvps > 0, close / bvps, np.nan)

    if "published" in fund.columns:                      # stop feeding ratios from ancient filings
        # Positional numpy math: subtracting two Series with different indexes (e.g. a filtered
        # ticker frame vs reset_index) silently aligns on labels and blanks the wrong rows.
        pub_vals = pd.to_datetime(fund["published"], errors="coerce").reindex(out["ticker"].to_numpy()).to_numpy()
        date_vals = pd.to_datetime(out["date"]).to_numpy()
        age = (date_vals - pub_vals) / np.timedelta64(1, "D")
        stale = np.where(np.isnan(age), False, age > C.MAX_FILING_AGE_DAYS)   # unknown filing date -> False
        out.loc[stale, "pe"] = np.nan
        out.loc[stale, "pb"] = np.nan

    out = apply_guardrails(out)
    for col in ("date", "ticker", "close", "pe", "pb", "sector", "industry", "group", "shares", "eps_ttm", "bvps"):
        if col not in out.columns:
            out[col] = np.nan
    return out[C.SNAPSHOT_COLS]


def _agg_row(label: str, grp: pd.DataFrame, date_val) -> dict:
    pe = grp["pe"].dropna()
    pb = grp["pb"].dropna()
    shares = pd.to_numeric(grp.get("shares"), errors="coerce").fillna(0) if "shares" in grp.columns else pd.Series(0.0, index=grp.index)

    sum_pe_mc = sum_pe_ern = w_pe = np.nan
    if "eps_ttm" in grp.columns:
        eps = pd.to_numeric(grp["eps_ttm"], errors="coerce")
        v = grp[grp["pe"].notna() & (shares > 0) & (eps > 0)]
        if len(v):
            sum_pe_mc = float((v["close"] * shares[v.index]).sum())
            sum_pe_ern = float((eps[v.index] * shares[v.index]).sum())
            if sum_pe_ern > 0:
                w_pe = sum_pe_mc / sum_pe_ern

    sum_pb_mc = sum_pb_bv = w_pb = np.nan
    if "bvps" in grp.columns:
        bv = pd.to_numeric(grp["bvps"], errors="coerce")
        v = grp[grp["pb"].notna() & (shares > 0) & (bv > 0)]
        if len(v):
            sum_pb_mc = float((v["close"] * shares[v.index]).sum())
            sum_pb_bv = float((bv[v.index] * shares[v.index]).sum())
            if sum_pb_bv > 0:
                w_pb = sum_pb_mc / sum_pb_bv

    q = lambda s, p: (float(s.quantile(p)) if len(s) else np.nan)  # noqa: E731
    return {"date": date_val, "group": label,
            "count": len(grp), "valid_pe": len(pe), "valid_pb": len(pb),
            "median_pe": float(pe.median()) if len(pe) else np.nan,
            "median_pb": float(pb.median()) if len(pb) else np.nan,
            "mean_pe": float(pe.mean()) if len(pe) else np.nan,
            "mean_pb": float(pb.mean()) if len(pb) else np.nan,
            "weighted_pe": w_pe, "weighted_pb": w_pb,
            "sum_pe_mc": sum_pe_mc, "sum_pe_ern": sum_pe_ern,
            "sum_pb_mc": sum_pb_mc, "sum_pb_bv": sum_pb_bv,
            "p25_pe": q(pe, .25), "p75_pe": q(pe, .75),
            "p25_pb": q(pb, .25), "p75_pb": q(pb, .75)}


def aggregate_snapshot(df: pd.DataFrame) -> pd.DataFrame:
    """Group statistics for EVERY date in `df` (one "VN-Index" whole-market row + one row per group).

    `df` needs columns: date, group, close, pe, pb and (for weighted values) shares, eps_ttm, bvps.
    Returns the exact column order stored in data/sector_history.parquet.
    """
    if df is None or df.empty:
        return pd.DataFrame(columns=SECTOR_AGG_COLS)
    d = df.copy()
    # Keep datetime64 (midnight Timestamps), NOT .dt.date: parquet round-trips return Timestamps,
    # and concatenating Timestamp rows with datetime.date rows yields an object column whose
    # sort_values() raises "TypeError: Cannot compare Timestamp with datetime.date" (2026-12-04 crash).
    d["date"] = pd.to_datetime(d["date"]).dt.normalize()
    rows = []
    for dt, dt_df in d.groupby("date", sort=True):
        rows.append(_agg_row("VN-Index", dt_df, dt))
        for grp_name, grp in dt_df.groupby("group", sort=True):
            rows.append(_agg_row(str(grp_name), grp, dt))
    out = pd.DataFrame(rows, columns=SECTOR_AGG_COLS)
    return out.sort_values(["date", "group"]).reset_index(drop=True)
