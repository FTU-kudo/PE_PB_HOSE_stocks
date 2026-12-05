# scripts/daily_compute.py
"""Daily P/E & P/B snapshot for every HOSE stock (scheduled weekdays ~16:05 ICT = 09:05 UTC).

    P/E = close / eps_ttm        P/B = close / bvps

eps_ttm / bvps / shares / sector come from data/fundamentals.parquet (built weekly by
scripts/fetch_fundamentals.py from the quarterly statement API). Close prices come from the
ysradar charting history endpoint — the same source the weekly fundamentals use — so no
third-party library is involved anywhere in the pipeline.

Design rules (identical to the proven collector in the sibling market-breadth project):
  * The latest trading session is DATA-DRIVEN: it is the last VNINDEX bar. Weekends and
    Vietnamese holidays simply produce no new bar, so nothing is requested and nothing is
    committed. A run on a day with no new session exits 0 without touching the data.
  * Bars dated "today" are dropped before the session is final (15:15 ICT) so a partial
    session is never stored.
  * History prices are THOUSAND VND and are converted to full VND (x config.PRICE_UNIT_VND).
  * Each run re-fetches config.OVERLAP_DAYS of history per stock. If overlapping closes
    disagree with what is stored (dividend / bonus-share adjustment of the vendor's history),
    that stock is fully re-downloaded from its first stored date and its whole series is
    recomputed — the stored series stays internally consistent.
  * Stocks with no bar on the session date (suspended) get no row for that day; they are
    counted in data/monitor/daily_status.json instead of being shown with a fake close.

Outputs
  data/ticker_history.parquet   date, ticker, close, pe, pb, sector, industry, group, shares, eps_ttm, bvps
  data/sector_history.parquet   per date: whole-market "VN-Index" row + one row per group
  data/daily/pe_pb_<session>.csv  the snapshot (semicolon separated, same columns)
  data/monitor/daily_status.json

Usage
  python scripts/daily_compute.py [--force] [--workers N] [--limit N]
Exit codes: 0 ok (incl. "no new session") | 1 partial failures | 2 fatal
"""
from __future__ import annotations

import argparse
import hashlib
import logging
import sys
import time
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts import config as C
from scripts import metrics
from scripts.store import read_json, utc_now_iso, write_if_changed, write_parquet_if_changed
from scripts.yuanta_api import YuantaAPIError, YuantaClient, history_end_epoch, now_vn, session_is_final

log = logging.getLogger("daily")


@dataclass
class SyncResult:
    ticker: str
    status: str                       # updated | adjusted | unchanged | up_to_date | no_session_bar | empty | failed
    rows: pd.DataFrame | None = None  # index=date, column=close (full VND) — rows to write / replace
    error: str | None = None
    note: str | None = None           # overlap rel stats, committed to daily_status.json for diagnosis


# Inline full re-downloads are cheap (a corporate-action month mismatches ~25% of the
# universe and completes in seconds), so the cap must fire on API DISTRESS, not on the
# mismatch count: a busy dividend season is not a storm. Two triggers:
#   distress  - syncs are actually failing faster than the edge tolerates
#   backstop  - so many tickers mismatch that the vendor rebased its whole history
# Capped runs mark the rest needs_backfill, exit 3 and point at the paced rebuild tool.
def storm_capped(storm: dict, universe_size: int) -> bool:
    done, failed, adjusted = storm["done"], storm["failed"], storm["adjusted"]
    if done >= 20 and failed > max(C.STORM_FAIL_MIN, C.STORM_FAIL_PCT * done):
        return True
    return adjusted > C.STORM_BACKSTOP_PCT * universe_size


# ---------------------------------------------------------------- helpers
def load_fundamentals() -> pd.DataFrame | None:
    path = C.FUND_FILE
    if not Path(path).exists():
        log.error("%s not found — run: python scripts/fetch_fundamentals.py", path)
        return None
    df = pd.read_parquet(path)
    if "ticker" not in df.columns:
        df = df.reset_index()
    df["ticker"] = df["ticker"].astype(str).str.upper()
    df = df[df["ticker"].str.len() == 3].drop_duplicates(subset=["ticker"], keep="first").set_index("ticker")
    for col in ("eps_ttm", "bvps"):
        if col not in df.columns:
            log.error("Column '%s' missing from %s. Available: %s", col, path, list(df.columns))
            return None
    # mtime lies on CI: a fresh checkout touches every file, so prefer the recorded fetch date.
    age = None
    if "fetched_date" in df.columns:
        fd = pd.to_datetime(df["fetched_date"], errors="coerce", utc=True).max()
        if pd.notna(fd):
            age = (now_vn().date() - fd.tz_convert(C.TZ).date()).days
    if age is None:
        age = (now_vn().date() - datetime.fromtimestamp(path.stat().st_mtime, C.TZ).date()).days
    if age > C.FUND_STALE_DAYS:
        log.warning("Fundamentals cache is %d days old — run scripts/fetch_fundamentals.py", age)
    log.info("Fundamentals: %d tickers | valid EPS %d | valid BVPS %d | valid shares %d | cache age %d d",
             len(df), df["eps_ttm"].notna().sum(), df["bvps"].notna().sum(),
             df["shares"].notna().sum() if "shares" in df.columns else -1, age)
    return df


def latest_session(client: YuantaClient, now) -> date:
    """The last VNINDEX bar = the latest finished trading session (data-driven calendar)."""
    bars = client.history(C.BENCHMARK, now.date() - timedelta(days=45))
    if not session_is_final(now):
        bars = [b for b in bars if b["date"] < now.date()]
    if not bars:
        raise YuantaAPIError(f"no {C.BENCHMARK} bars in the last 45 days — cannot determine the session date")
    return bars[-1]["date"]


def fundamentals_fingerprint() -> str | None:
    """SHA-256 of data/fundamentals.parquet (rewritten only when its bytes change).

    Stored in daily_status.json so a run right after Fundamentals Refresh — even on a weekend
    or holiday with no new price bar — knows the EPS/BVPS inputs changed and recomputes the
    latest session's ratios instead of exiting 'no new session' with stale P/E & P/B.
    """
    p = Path(C.FUND_FILE)
    if not p.exists():
        return None
    return hashlib.sha256(p.read_bytes()).hexdigest()


def bars_to_close_frame(bars: list[dict]) -> pd.DataFrame:
    """[{date,c,...}] -> DataFrame indexed by date with close in FULL VND (history is thousand VND)."""
    if not bars:
        return pd.DataFrame(columns=["close"], index=pd.DatetimeIndex([], name="date"))
    df = pd.DataFrame(bars)
    df["date"] = pd.to_datetime(df["date"])
    df["close"] = pd.to_numeric(df["c"], errors="coerce") * C.PRICE_UNIT_VND
    df = df.dropna(subset=["close"]).set_index("date")[["close"]].sort_index()
    df = df[~df.index.duplicated(keep="last")]
    return df


def stored_series_is_corrupt(stored: pd.DataFrame, new: pd.DataFrame, board_ref_vnd: float | None = None) -> str | None:
    """Return why the STORED series (not the fresh fetch) is broken, else None.

    Legacy vnstock rows in ticker_history.parquet contain 0-VND placeholders (133 tickers) and,
    for VPG, a 1000x unit flip (1,000 -> 990,000 VND on 2026-10-28). Refusing to re-download
    those kept them corrupt forever. Stored data is provably corrupt when ANY of these holds:
      * it contains non-positive closes (no real trade has close <= 0);
      * the price board's full-VND RefP agrees with the fresh history but not with stored;
      * stored itself jumps >20x (or <1/20x) between consecutive sessions (VPG: 990x overnight).
    Only when none of these holds is a ~1000x mismatch treated as a vendor-side unit flip.
    """
    closes = pd.to_numeric(stored["close"], errors="coerce")
    if bool((closes <= 0).any()):
        return f"stored has {int((closes <= 0).sum())} non-positive closes"
    pos = closes.dropna()
    if not len(pos):
        return "stored has no positive closes"
    if board_ref_vnd and board_ref_vnd > 0 and len(new):
        fresh_last = float(pd.to_numeric(new["close"], errors="coerce").dropna().iloc[-1])
        stored_last = float(pos.iloc[-1])
        if (0.5 * board_ref_vnd <= fresh_last <= 2.0 * board_ref_vnd
                and not (0.2 * board_ref_vnd <= stored_last <= 5.0 * board_ref_vnd)):
            return (f"stored last {stored_last:.0f} VND disagrees with board RefP {board_ref_vnd:.0f} VND "
                    f"while fresh history matches ({fresh_last:.0f} VND)")
    tail = pos.iloc[-60:]
    prev = tail.shift(1)
    gap = (tail.index - tail.index.to_series().shift(1)).dt.days
    ratio = (tail / prev).where(gap <= 7).dropna()
    if len(ratio) and bool(((ratio > 20) | (ratio < 0.05)).any()):
        worst = float(ratio.iloc[np.log(ratio).abs().argmax()])
        return f"stored has an internal {worst:.4g}x overnight jump (legacy unit mix)"
    return None


def sync_symbol(client: YuantaClient, ticker: str, stored: pd.DataFrame | None, now, session: date,
                final: bool, full_start: date, storm: dict | None = None,
                board_ref_vnd: float | None = None) -> SyncResult:
    """Incremental history sync for one stock (port of the sibling collector's sync rules)."""
    try:
        have = stored is not None and not stored.empty
        start = full_start
        if have:
            start = max(full_start, (stored.index[-1].date() - timedelta(days=C.OVERLAP_DAYS)))

        def fetch(from_date: date) -> pd.DataFrame:
            bars = client.history(ticker, from_date, history_end_epoch(now))
            if not final:
                bars = [b for b in bars if b["date"] < now.date()]
            bars = [b for b in bars if b["date"] <= session]
            return bars_to_close_frame(bars)

        new = fetch(start)
        if new.empty:
            return SyncResult(ticker, "unchanged" if have else "empty")

        note = None
        adjusted = False
        if have:
            nonpos = int((pd.to_numeric(stored["close"], errors="coerce") <= 0).sum())
            common = stored.index.intersection(new.index)
            pos_common = common[pd.to_numeric(stored.loc[common, "close"], errors="coerce") > 0]
            rel = (stored.loc[pos_common, "close"] / new.loc[pos_common, "close"] - 1).abs() if len(pos_common) else pd.Series(dtype=float)
            adjusted = nonpos > 0 or bool((rel > C.ADJUSTMENT_TOL).any())
            if adjusted:
                med = float(rel.median()) if len(rel) else float("nan")
                note = (f"rel med={med:.4g} min={float(rel.min()):.4g} max={float(rel.max()):.4g}"
                        if len(rel) else "no positive overlap")
                if nonpos:
                    note = f"stored_nonpositive={nonpos}; {note}"
                if storm is not None and storm.get("capped"):
                    return SyncResult(ticker, "failed",
                                      error="needs_backfill: inline re-download capped during adjustment storm",
                                      note=note)
                if med > 100:
                    corrupt = stored_series_is_corrupt(stored, new, board_ref_vnd)
                    if corrupt:
                        note = f"{note}; repairing corrupt stored series ({corrupt})"
                        log.warning("%s: ~%.0fx overlap mismatch is corrupt stored data (%s) - re-downloading",
                                    ticker, med + 1.0, corrupt)
                    else:
                        # Fresh history disagrees with BOTH a clean stored series and the price board:
                        # a vendor-side unit flip. Fail loudly instead of overwriting good history.
                        log.error("%s: overlap ratio ~%.0fx (median |rel| %.0f) - vendor unit/precision anomaly, not re-downloading",
                                  ticker, med + 1.0, med)
                        return SyncResult(ticker, "failed", error=f"unit anomaly: median |rel| {med:.0f}", note=note)
        if adjusted:
            log.warning("%s: overlap mismatch -> full re-download from %s (price adjustment) [%s]",
                        ticker, full_start, note)
            full = fetch(full_start)
            if full.empty:
                return SyncResult(ticker, "failed", error="re-fetch returned no bars")
            return SyncResult(ticker, "adjusted", full, note=note)
        if have:
            fresh_dates = new.index.difference(stored.index)
            if not len(fresh_dates):
                st = "up_to_date" if stored.index[-1].date() >= session else "no_session_bar"
                return SyncResult(ticker, st)
            return SyncResult(ticker, "updated", new.loc[fresh_dates])
        return SyncResult(ticker, "updated", new)
    except (YuantaAPIError, OSError, KeyError, ValueError) as e:
        return SyncResult(ticker, "failed", error=str(e)[:300])


def load_history() -> pd.DataFrame:
    path = C.TICKER_HIST_FILE
    if Path(path).exists():
        df = pd.read_parquet(path)
    else:
        df = pd.DataFrame(columns=C.SNAPSHOT_COLS)
    for col in C.SNAPSHOT_COLS:
        if col not in df.columns:
            df[col] = np.nan
    df["date"] = pd.to_datetime(df["date"])
    return df[C.SNAPSHOT_COLS]


def _write_status(payload: dict) -> None:
    """Committed diagnostics channel: the daily workflow stages data/monitor/ even when the
    compute step fails, so every death path leaves evidence in the repo."""
    C.MONITOR_DIR.mkdir(parents=True, exist_ok=True)
    write_if_changed(C.MONITOR_DIR / "daily_status.json", payload)


def main(argv: list[str] | None = None) -> int:
    """Wrapper so an uncaught crash still leaves a diagnosable daily_status.json."""
    try:
        return _main(argv)
    except Exception as e:  # noqa: BLE001
        log.exception("daily_compute crashed")
        try:
            _write_status({"updated_at": utc_now_iso(), "session": None,
                           "crash": f"{type(e).__name__}: {e}"[:500],
                           "traceback": traceback.format_exc()[-1500:]})
        except Exception:  # noqa: BLE001
            log.exception("could not write crash status")
        raise


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--force", action="store_true", help="recompute the snapshot even when no new session is detected")
    ap.add_argument("--workers", type=int, default=C.MAX_WORKERS)
    ap.add_argument("--limit", type=int, default=0, help="first N tickers only (trial runs)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s", datefmt="%H:%M:%S",
                        stream=sys.stdout)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    t0 = time.time()

    for d in (C.DATA, C.DAILY_DIR, C.MONITOR_DIR):
        Path(d).mkdir(parents=True, exist_ok=True)

    now = now_vn()
    client = YuantaClient()

    # 1) session date -------------------------------------------------------------
    try:
        session = latest_session(client, now)
    except YuantaAPIError as e:
        log.error("FATAL: %s", e)
        _write_status({"updated_at": utc_now_iso(), "session": None, "stage": "session", "error": str(e)[:300]})
        return 2
    final = session_is_final(now)
    log.info("=== Daily P/E & P/B pipeline | session %s (final: %s) ===", session, final)

    hist = load_history()
    last_stored = hist["date"].max().date() if len(hist) else None
    prev_status = read_json(C.MONITOR_DIR / "daily_status.json", {}) or {}
    fund_hash = fundamentals_fingerprint()
    prev_hash = prev_status.get("fundamentals_sha256")
    # prev_hash None = status predates hash tracking, so stored ratios have never been reconciled
    # against this fundamentals parquet yet; reconcile once, then idempotent on later runs.
    fundamentals_changed = bool(fund_hash and prev_hash != fund_hash)
    if last_stored is not None and session <= last_stored and not args.force and not fundamentals_changed:
        log.info("No new trading session (stored through %s) and fundamentals unchanged. Nothing to do.",
                 last_stored)
        return 0
    if fundamentals_changed and last_stored is not None and session <= last_stored:
        log.info("Fundamentals cache changed since the last compute — refreshing %s ratios.", session)

    # 2) fundamentals + universe ----------------------------------------------------
    fund = load_fundamentals()
    if fund is None:
        _write_status({"updated_at": utc_now_iso(), "session": None, "stage": "fundamentals",
                       "error": "fundamentals parquet missing or missing eps_ttm/bvps columns"})
        return 1
    board_ref: dict[str, float] = {}
    try:
        stocks = client.list_stocks(exchange=C.EXCHANGE)
        universe = sorted({s["symbol"] for s in stocks if s["type"] in C.EQUITY_SYMBOL_TYPES})
        if not universe:
            raise YuantaAPIError("empty exchange list")
        board_ref = {s["symbol"]: float(s["ref_p"]) for s in stocks
                     if s.get("ref_p") is not None and float(s["ref_p"]) > 0}
    except YuantaAPIError as e:
        universe = sorted(hist["ticker"].astype(str).unique().tolist()) if len(hist) else []
        log.warning("Universe list failed (%s) — falling back to the %d stored tickers", e, len(universe))
    if not universe:
        log.error("FATAL: no tickers to sync")
        _write_status({"updated_at": utc_now_iso(), "session": None, "stage": "universe",
                       "error": "empty universe and no stored tickers to fall back to"})
        return 2
    if args.limit:
        universe = universe[:args.limit]
    log.info("Universe: %d %s equities", len(universe), C.EXCHANGE_LABEL)

    # 3) per-stock history sync -----------------------------------------------------
    by_ticker = {}
    if len(hist):
        for t, g in hist.groupby("ticker"):
            by_ticker[str(t)] = g.set_index("date")[["close"]]
    full_start = (now.date() - timedelta(days=int(C.BACKFILL_YEARS) * 365 + 10))

    results: list[SyncResult] = []
    storm = {"adjusted": 0, "failed": 0, "done": 0, "capped": False}
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        fut_ticker = {ex.submit(sync_symbol, client, t, by_ticker.get(t), now, session, final, full_start, storm,
                                board_ref.get(t)): t
                      for t in universe}
        for i, f in enumerate(as_completed(fut_ticker), 1):
            ticker = fut_ticker[f]
            try:
                r = f.result()
            except Exception as e:  # noqa: BLE001 - sync_symbol catches the expected errors; anything
                # else (malformed bar, pandas dtype surprise, ...) must not abort the whole publish:
                # the traceback goes to the job log and the ticker lands in `failures`.
                log.exception("uncaught crash while syncing %s", ticker)
                r = SyncResult(ticker, "failed", error=f"uncaught {type(e).__name__}: {e}"[:300])
            results.append(r)
            storm["done"] += 1
            if r.status == "failed":
                storm["failed"] += 1
            if r.status == "adjusted":
                storm["adjusted"] += 1
            if not storm["capped"] and storm_capped(storm, len(universe)):
                storm["capped"] = True
                log.error("adjustment storm (%d mismatched, %d/%d syncs failed): capping inline full "
                          "re-downloads; the rest are marked needs_backfill",
                          storm["adjusted"], storm["failed"], storm["done"])
            if i % 100 == 0:
                log.info("progress %d/%d (%.0fs)", i, len(universe), time.time() - t0)
    counts = Counter(r.status for r in results)
    failures = sorted(({"ticker": r.ticker, "error": r.error} for r in results if r.status == "failed"),
                      key=lambda x: x["ticker"])
    if storm["capped"]:
        samples = [{"ticker": r.ticker, "note": r.note} for r in results if r.note][:8]
        write_if_changed(C.MONITOR_DIR / "daily_status.json",
                         {"updated_at": utc_now_iso(), "session": session.isoformat(),
                          "results": dict(counts), "failures": failures[:50], "snapshot_rows": 0,
                          "adjustment_storm": True, "adjusted_samples": samples})
        log.error("sync is distressed (%d mismatched, %d/%d failed) - the API is not tolerating the "
                  "re-download load. Run scripts/backfill_5y_history.py (paced, one writer) to rebuild "
                  "in one pass; see data/monitor/daily_status.json adjusted_samples for the overlap "
                  "ratios.", storm["adjusted"], storm["failed"], storm["done"])
        return 3
    adjusted = sorted(r.ticker for r in results if r.status == "adjusted")
    log.info("history sync: %s | adjusted: %d | %.0fs", dict(counts), len(adjusted), time.time() - t0)

    # 4) merge new rows into the history (enriched with the flat fundamentals) -------
    # Non-positive legacy placeholders (delisted stocks never re-downloaded) must never reach aggregations.
    hist = hist[pd.to_numeric(hist["close"], errors="coerce") > 0].copy() if len(hist) else hist
    frames = []
    for r in results:
        if r.rows is not None and len(r.rows):
            f = r.rows.reset_index()
            f["ticker"] = r.ticker
            frames.append(f[["date", "ticker", "close"]])
    new = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=["date", "ticker", "close"])
    if len(new):
        new = metrics.attach_fundamentals(new, fund)
    if adjusted:
        hist = hist[~hist["ticker"].isin(adjusted)]
    if len(new):
        keep = ~pd.MultiIndex.from_arrays([hist["date"], hist["ticker"]]).isin(
            pd.MultiIndex.from_arrays([new["date"], new["ticker"]]))
        hist = pd.concat([hist[keep], new], ignore_index=True)
    hist = hist.sort_values(["date", "ticker"]).reset_index(drop=True)
    refreshed_snapshot = False
    if last_stored is not None and session <= last_stored and (args.force or fundamentals_changed) and len(hist):
        # Re-enrich ONLY the latest session's rows from current fundamentals. Previously --force
        # left stored ratios untouched when there were no new price bars. Earlier days keep their
        # stored basis so point-in-time history is never overwritten with flat latest filings.
        m = hist["date"] == pd.Timestamp(session)
        if m.any():
            ref = metrics.attach_fundamentals(hist.loc[m, ["date", "ticker", "close"]], fund)
            for col in C.SNAPSHOT_COLS:
                if col not in ("date", "ticker", "close"):
                    hist.loc[m, col] = ref[col].to_numpy()
            refreshed_snapshot = True
            log.info("Recomputed %d session rows from current fundamentals", int(m.sum()))
    changed_prices = bool(len(new)) or bool(adjusted) or refreshed_snapshot
    if not changed_prices and not args.force:
        log.error("No new price data at all (%s)", dict(counts))
        write_if_changed(C.MONITOR_DIR / "daily_status.json",
                         {"updated_at": utc_now_iso(), "session": session.isoformat(), "results": dict(counts),
                          "failures": failures[:50], "snapshot_rows": 0})
        return 1

    # 5) snapshot for the session ----------------------------------------------------
    snap = hist[hist["date"] == pd.Timestamp(session)].copy()
    for col in C.SNAPSHOT_COLS:
        if col not in snap.columns:
            snap[col] = np.nan
    snap = snap[C.SNAPSHOT_COLS]
    valid_pe, valid_pb = int(snap["pe"].notna().sum()), int(snap["pb"].notna().sum())
    log.info("Snapshot %s | rows %d | valid P/E %d | valid P/B %d", session, len(snap), valid_pe, valid_pb)

    sector_agg = metrics.aggregate_snapshot(snap)
    log.info("Sector summary (top 10 by count):\n" +
             sector_agg[sector_agg["group"] != "VN-Index"].nlargest(10, "count")[
                 ["group", "count", "valid_pe", "median_pe", "median_pb"]].to_string(index=False))

    # 6) compute every output frame BEFORE touching disk (an in-memory error leaves no dirty parquet) --
    sector_agg = sector_agg.copy()
    sector_agg["date"] = pd.to_datetime(sector_agg["date"])
    sect_path = C.SECTOR_HIST_FILE
    if Path(sect_path).exists():
        sect = pd.read_parquet(sect_path)
        sect["date"] = pd.to_datetime(sect["date"])
        sect = sect[sect["date"].dt.normalize() != pd.Timestamp(session)]
        combined = pd.concat([sect, sector_agg], ignore_index=True)
    else:
        combined = sector_agg
    # Normalise dtypes before dedup/sort: mixing Timestamps with datetime.date in an object
    # column crashes sort_values with "Cannot compare Timestamp with datetime.date".
    combined["date"] = pd.to_datetime(combined["date"])
    for col in metrics.SECTOR_AGG_COLS:
        if col not in combined.columns:
            combined[col] = np.nan
    combined = combined[metrics.SECTOR_AGG_COLS]
    combined = combined.drop_duplicates(subset=["date", "group"], keep="last")
    combined = combined.sort_values(["date", "group"]).reset_index(drop=True)

    write_parquet_if_changed(C.TICKER_HIST_FILE, hist)
    write_parquet_if_changed(sect_path, combined)

    csv_path = C.DAILY_DIR / f"pe_pb_{session.isoformat()}.csv"
    snap.to_csv(csv_path, index=False, sep=";")
    log.info("Daily CSV saved -> %s | sector history %d rows / %d days", csv_path, len(combined), combined["date"].nunique())

    status = {"updated_at": utc_now_iso(), "session": session.isoformat(), "force": bool(args.force),
              "fundamentals_sha256": fund_hash, "fundamentals_refreshed": refreshed_snapshot,
              "universe": len(universe), "results": dict(counts), "adjusted": adjusted[:50],
              "failures": failures[:50], "history_rows": len(hist),
              "adjusted_samples": [{"ticker": r.ticker, "note": r.note} for r in results if r.note][:8],
              "snapshot_rows": len(snap), "valid_pe": valid_pe, "valid_pb": valid_pb,
              "no_session_bar": counts["no_session_bar"], "elapsed_s": round(time.time() - t0, 1)}
    write_if_changed(C.MONITOR_DIR / "daily_status.json", status)

    fail_rate = len(failures) / max(len(universe), 1)
    if not len(snap):
        log.error("Snapshot is empty — nothing was written for %s", session)
        return 1
    if fail_rate > 0.2:
        log.error("Failure rate too high: %d/%d", len(failures), len(universe))
        return 1
    log.info("=== Daily pipeline complete | %s ===", session)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
