# scripts/recompute_point_in_time_history.py
"""Recompute P/E & P/B across the stored price history using POINT-IN-TIME filings. No API calls.

For every trading day of data/ticker_history.parquet the ratios use only filings whose
publication date is <= that day — no look-ahead, no back-filling with later values:

  * a filing becomes usable on its `published` date (real date if the API ever provides one,
    otherwise the assumed deadline: quarter end + PUBLISH_LAG_DAYS);
  * EPS = TTM net profit attributable to the parent (sum of four CONSECUTIVE single quarters)
    / shares outstanding, published only when TTM > 0;
  * BVPS = parent equity / shares outstanding;
  * both come from data/fundamentals/<SYM>.json (derived from data/statements/<SYM>.json);
  * a filing older than MAX_FILING_AGE_DAYS stops feeding ratios (company stopped reporting).

Stocks with no derived fundamentals keep whatever ratios are already stored (they are listed
in the log and in data/monitor/point_in_time_status.json); days before a stock's first usable
filing get no ratio rather than a fabricated one.

Run this after `scripts/fetch_fundamentals.py --full` or after any field-matching / date fix
(it is fully offline: `--rebuild-only` there regenerates the derived files first).

Usage
  python scripts/recompute_point_in_time_history.py
Outputs (overwrite):
  data/ticker_history.parquet (pe, pb, eps_ttm, bvps), data/sector_history.parquet,
  data/monitor/point_in_time_status.json
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts import config as C
from scripts import metrics
from scripts.store import read_json, utc_now_iso, write_if_changed, write_parquet_if_changed

log = logging.getLogger("point_in_time")


def qkey(period_end: str) -> int:
    return int(period_end[:4]) * 4 + (int(period_end[5:7]) - 1) // 3


def filing_points(quarters: list[dict]) -> tuple[list, list, float | None]:
    """Quarter records -> (eps points, bvps points, latest known share count).

    Points are (published, value) lists, one per filing, built from filings whose TTM / equity
    is known. Share count: the filing's own, else the most recent known one (share counts move
    slowly; the alternative is losing the ratio entirely).
    """
    rows = [q for q in quarters if str(q.get("period_end") or "") >= "1990-01-01" and q.get("published")]
    rows.sort(key=lambda q: q["period_end"])
    eps_pts: list[tuple] = []
    bv_pts: list[tuple] = []
    n = len(rows)
    keys = [qkey(q["period_end"]) for q in rows]
    ni = [q.get("net_income_parent") for q in rows]
    shares: list = [None] * n
    last_shares = None
    for i, q in enumerate(rows):
        s = q.get("shares")
        if s is not None and s > 0:
            last_shares = float(s)
        shares[i] = last_shares
    for i, q in enumerate(rows):
        pub = pd.Timestamp(q["published"])
        ttm = None
        if i >= 3 and keys[i] - keys[i - 3] == 3 and all(v is not None for v in ni[i - 3:i + 1]):
            ttm = float(sum(ni[i - 3:i + 1]))
        if ttm is not None and shares[i] and shares[i] > 0:
            eps_pts.append((pub, ttm / shares[i]))
        eq = q.get("equity_parent")
        if eq is not None and shares[i] and shares[i] > 0:
            bv_pts.append((pub, float(eq) / shares[i]))
    # one point per publication date (the latest filing of that day wins)
    dedup = lambda pts: [(p, v) for p, v in dict((pd.Timestamp(p), v) for p, v in pts).items()]  # noqa: E731
    return dedup(eps_pts), dedup(bv_pts), last_shares


def recompute_ticker(rows: pd.DataFrame, eps_pts: list, bv_pts: list,
                     max_age_days: int | None = None) -> pd.DataFrame:
    """Merge_asof (backward) each point series onto the ticker's daily rows, then P/E, P/B.

    A point only feeds a day when its publication date <= that day AND it is not older than
    max_age_days on that day (a company that stopped reporting stops feeding ratios).
    """
    out = rows.sort_values("date").reset_index(drop=True).copy()
    max_age_days = C.MAX_FILING_AGE_DAYS if max_age_days is None else max_age_days
    for pts, col in ((eps_pts, "eps_ttm"), (bv_pts, "bvps")):
        out[col] = np.nan
        if pts:
            right = pd.DataFrame(pts, columns=["filed", "v"]).sort_values("filed").drop_duplicates("filed", keep="last")
            # merge_asof demands identical key dtypes: parquet gives datetime64[us], JSON strings give [s]
            out["date"] = pd.to_datetime(out["date"]).astype("datetime64[us]")
            right["filed"] = pd.to_datetime(right["filed"]).astype("datetime64[us]")
            m = pd.merge_asof(out, right, left_on="date", right_on="filed", direction="backward")
            age = (pd.to_datetime(m["date"]) - pd.to_datetime(m["filed"])).dt.days
            ok = (age <= max_age_days).fillna(False)
            out[col] = np.where(ok, m["v"].values, np.nan)
    close = pd.to_numeric(out["close"], errors="coerce")
    eps = pd.to_numeric(out["eps_ttm"], errors="coerce")
    bv = pd.to_numeric(out["bvps"], errors="coerce")
    out["pe"] = np.where(eps > 0, close / eps, np.nan)
    out["pb"] = np.where(bv > 0, close / bv, np.nan)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s", datefmt="%H:%M:%S",
                        stream=sys.stdout)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    t0 = time.time()

    hist_path = C.TICKER_HIST_FILE
    if not Path(hist_path).exists():
        log.error("%s not found — run scripts/daily_compute.py or scripts/backfill_5y_history.py first", hist_path)
        return 1
    hist = pd.read_parquet(hist_path)
    hist["date"] = pd.to_datetime(hist["date"])
    for col in C.SNAPSHOT_COLS:
        if col not in hist.columns:
            hist[col] = np.nan
    log.info("Loaded %d rows | %d tickers | %s -> %s", len(hist), hist["ticker"].nunique(),
             hist["date"].min().date(), hist["date"].max().date())

    today = date.today()
    frames, no_data, stale = [], [], []
    for ticker, grp in hist.groupby("ticker"):
        j = read_json(C.FUND_DERIVED_DIR / f"{ticker}.json") or {}
        quarters = j.get("quarters", [])
        if not quarters:
            no_data.append(ticker)
            frames.append(grp)                       # keep whatever ratios are stored
            continue
        eps_pts, bv_pts, latest_shares = filing_points(quarters)
        r = recompute_ticker(grp[["date", "close"]], eps_pts, bv_pts)
        r["ticker"] = ticker
        pubs = [pd.Timestamp(q["published"]) for q in quarters if q.get("published")]
        if pubs and (pd.Timestamp(today) - max(pubs)).days > C.MAX_FILING_AGE_DAYS:
            stale.append(ticker)                     # reported only; the per-row gate already blanks ratios
        if "shares" in grp.columns:
            sh = pd.to_numeric(grp["shares"], errors="coerce")
            r["shares"] = sh.values if sh.notna().any() else np.nan
            if latest_shares:
                r["shares"] = r["shares"].fillna(latest_shares)
        else:
            r["shares"] = latest_shares if latest_shares else np.nan
        for col in ("sector", "industry", "group"):
            r[col] = grp[col].values if col in grp.columns else C.UNCLASSIFIED
            r[col] = r[col].fillna(C.UNCLASSIFIED).astype(str)
        frames.append(r)

    full = pd.concat(frames, ignore_index=True)
    # Repair 'Unknown' / blank labels across the whole history for tickers the ICB dump covers.
    metrics.fill_unknown_classification(full)
    full = metrics.apply_guardrails(full)
    full = full[C.SNAPSHOT_COLS].sort_values(["date", "ticker"]).reset_index(drop=True)

    valid_pe, valid_pb = int(full["pe"].notna().sum()), int(full["pb"].notna().sum())
    log.info("Point-in-time ratios | valid P/E %d/%d (%.1f%%) | valid P/B %d/%d (%.1f%%) | %.0fs",
             valid_pe, len(full), 100 * valid_pe / max(len(full), 1), valid_pb, len(full), 100 * valid_pb / max(len(full), 1),
             time.time() - t0)
    if no_data:
        log.warning("%d tickers have no stored statements — kept their previous ratios: %s",
                    len(no_data), ", ".join(sorted(no_data)[:30]))
    if stale:
        log.warning("%d tickers have a latest filing older than %d days — ratios blanked: %s",
                    len(stale), C.MAX_FILING_AGE_DAYS, ", ".join(sorted(stale)[:30]))

    write_parquet_if_changed(C.TICKER_HIST_FILE, full)
    sector_agg = metrics.aggregate_snapshot(full)
    sector_agg["date"] = pd.to_datetime(sector_agg["date"])
    write_parquet_if_changed(C.SECTOR_HIST_FILE, sector_agg[metrics.SECTOR_AGG_COLS])
    log.info("Saved %s and %s (%d rows across %d days)", C.TICKER_HIST_FILE, C.SECTOR_HIST_FILE,
             len(sector_agg), sector_agg["date"].nunique())

    write_if_changed(C.MONITOR_DIR / "point_in_time_status.json", {
        "updated_at": utc_now_iso(), "rows": len(full), "valid_pe": valid_pe, "valid_pb": valid_pb,
        "no_statements": sorted(no_data), "stale_filings": sorted(stale),
        "max_filing_age_days": C.MAX_FILING_AGE_DAYS, "elapsed_s": round(time.time() - t0, 1)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
