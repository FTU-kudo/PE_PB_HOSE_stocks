# scripts/backfill_5y_history.py
"""Rebuild the daily close-price history and P/E & P/B for the whole window (default: 5 years).

Prices come from the ysradar charting history endpoint (the same source as the daily job).
Two properties of that source matter:

  * Prices are THOUSAND VND and are vendor-ADJUSTED for dividends / bonus shares: the newest
    bar equals the traded price, older bars are scaled. P/E and P/B are ratios, so the
    adjustment is harmless for them; the stored `close` column is full VND (x PRICE_UNIT_VND).
  * P/E and P/B here use the CURRENT flat fundamentals (data/fundamentals.parquet, latest
    filing for every day of the window) — the same approximation the daily job appends with.
    Run `python scripts/recompute_point_in_time_history.py` afterwards for strict
    point-in-time ratios from the stored quarterly statements (no look-ahead).

Usage
  python scripts/backfill_5y_history.py [--start YYYY-MM-DD] [--workers N] [--symbols A,B] [--limit N]
Outputs (overwrite):
  data/ticker_history.parquet, data/sector_history.parquet, data/monitor/backfill_status.json
Exit codes: 0 ok | 1 partial / nothing usable
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts import config as C
from scripts import metrics
from scripts.daily_compute import bars_to_close_frame, load_fundamentals
from scripts.store import utc_now_iso, write_if_changed, write_parquet_if_changed
from scripts.yuanta_api import YuantaAPIError, YuantaClient, history_end_epoch, now_vn, session_is_final

log = logging.getLogger("backfill")


def fetch_ticker(client: YuantaClient, ticker: str, start: date, now, final: bool) -> tuple[str, pd.DataFrame, str | None]:
    """Full history for one ticker -> (ticker, rows[date,ticker,close VND], error)."""
    try:
        bars = client.history(ticker, start, history_end_epoch(now))
        if not final:
            bars = [b for b in bars if b["date"] < now.date()]
        if not bars:
            return ticker, pd.DataFrame(columns=["date", "ticker", "close"]), "empty"
        df = bars_to_close_frame(bars).reset_index()
        df["ticker"] = ticker
        return ticker, df[["date", "ticker", "close"]], None
    except (YuantaAPIError, OSError, ValueError) as e:
        return ticker, pd.DataFrame(columns=["date", "ticker", "close"]), str(e)[:300]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--start", default="", help="YYYY-MM-DD (default: today - BACKFILL_YEARS - 10 days)")
    ap.add_argument("--workers", type=int, default=C.MAX_WORKERS)
    ap.add_argument("--symbols", default="", help="comma-separated subset of the fundamentals universe")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s", datefmt="%H:%M:%S",
                        stream=sys.stdout)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    t0 = time.time()

    fund = load_fundamentals()
    if fund is None:
        log.error("Fundamentals file missing or invalid — run scripts/fetch_fundamentals.py first.")
        return 1
    client = YuantaClient()
    tickers = sorted(t for t in fund.index.astype(str) if len(t) == 3)
    if "exchange" in fund.columns:
        # statements are stored for all three markets, but price history (and therefore the
        # dashboard) covers SNAPSHOT_EXCHANGES only. An empty exchange tag (older cache) must
        # not silently drop a HOSE stock.
        ex_of = fund["exchange"].fillna("").astype(str).to_dict()
        tickers = [t for t in tickers if not ex_of.get(t, "") or ex_of.get(t, "") in C.SNAPSHOT_EXCHANGES]
        log.info("history universe filtered to %s: %d tickers", sorted(C.SNAPSHOT_EXCHANGES), len(tickers))
    # Union with the live exchange list so stocks listed after the last fundamentals refresh
    # (e.g. VPL before statements arrive) still get price history.
    if C.EXCHANGE in C.SNAPSHOT_EXCHANGES and not args.symbols:
        try:
            live = {s["symbol"] for s in client.list_stocks(exchange=C.EXCHANGE) if s["type"] in C.EQUITY_SYMBOL_TYPES}
            if live:
                extra = sorted(live - set(tickers))
                if extra:
                    log.info("live %s list adds %d tickers missing from fundamentals cache: %s",
                             C.EXCHANGE, len(extra), ", ".join(extra[:15]))
                tickers = sorted(set(tickers) | live)
        except YuantaAPIError as e:
            log.warning("live universe lookup failed (%s) - using %d cached tickers", e, len(tickers))
    if args.symbols:
        want = {s.strip().upper() for s in args.symbols.split(",") if s.strip()}
        tickers = [t for t in tickers if t in want] or sorted(want)
    if args.limit:
        tickers = tickers[:args.limit]
    if not tickers:
        log.error("No tickers to backfill")
        return 1

    now = now_vn()
    start = date.fromisoformat(args.start) if args.start else (now.date() - timedelta(days=int(C.BACKFILL_YEARS) * 365 + 10))
    final = session_is_final(now)
    log.info("=== Backfill | %d tickers | %s -> now | adjusted prices, flat fundamentals ===", len(tickers), start)
    frames, errors = [], Counter()
    empty: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = [ex.submit(fetch_ticker, client, t, start, now, final) for t in tickers]
        for i, f in enumerate(as_completed(futs), 1):
            ticker, df, err = f.result()
            if err == "empty":
                empty.append(ticker)
            elif err:
                errors[ticker] = err
            if len(df):
                frames.append(df)
            if i % 100 == 0:
                log.info("progress %d/%d (%.0fs)", i, len(tickers), time.time() - t0)

    if not frames:
        log.error("No history fetched for any ticker. errors: %s", dict(list(errors.items())[:5]))
        return 1

    hist = pd.concat(frames, ignore_index=True)
    hist["date"] = pd.to_datetime(hist["date"])
    hist = hist.drop_duplicates(subset=["date", "ticker"], keep="last").sort_values(["date", "ticker"]).reset_index(drop=True)
    log.info("Fetched %d rows | %d tickers | %s -> %s | %.0fs",
             len(hist), hist["ticker"].nunique(), hist["date"].min().date(), hist["date"].max().date(), time.time() - t0)

    full = metrics.attach_fundamentals(hist[["date", "ticker", "close"]], fund)
    valid_pe, valid_pb = int(full["pe"].notna().sum()), int(full["pb"].notna().sum())
    log.info("Recomputed P/E & P/B | valid P/E %d/%d (%.1f%%) | valid P/B %d/%d (%.1f%%)",
             valid_pe, len(full), 100 * valid_pe / len(full), valid_pb, len(full), 100 * valid_pb / len(full))

    write_parquet_if_changed(C.TICKER_HIST_FILE, full[C.SNAPSHOT_COLS])
    sector_agg = metrics.aggregate_snapshot(full)
    sector_agg["date"] = pd.to_datetime(sector_agg["date"])
    write_parquet_if_changed(C.SECTOR_HIST_FILE, sector_agg[metrics.SECTOR_AGG_COLS])
    log.info("Saved %s (%d rows) and %s (%d rows across %d days)",
             C.TICKER_HIST_FILE, len(full), C.SECTOR_HIST_FILE, len(sector_agg), sector_agg["date"].nunique())

    status = {"updated_at": utc_now_iso(), "start": start.isoformat(), "tickers_requested": len(tickers),
              "tickers_with_data": int(hist["ticker"].nunique()), "empty": empty[:50],
              "failed": dict(list(errors.items())[:50]), "rows": len(hist),
              "first_date": str(hist["date"].min().date()), "last_date": str(hist["date"].max().date()),
              "valid_pe": valid_pe, "valid_pb": valid_pb, "elapsed_s": round(time.time() - t0, 1)}
    write_if_changed(C.MONITOR_DIR / "backfill_status.json", status)

    if empty:
        log.warning("No history returned for %d tickers: %s", len(empty), ", ".join(empty[:30]))
    if errors:
        log.error("Failed for %d tickers: %s", len(errors), "; ".join(f"{k}: {v}" for k, v in list(errors.items())[:10]))
    fail_rate = (len(empty) + len(errors)) / max(len(tickers), 1)
    return 1 if fail_rate > 0.2 else 0


if __name__ == "__main__":
    raise SystemExit(main())
