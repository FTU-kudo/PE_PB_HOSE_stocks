# scripts/fetch_fundamentals.py
"""Weekly fundamentals refresh: quarterly statements -> TTM EPS, BVPS and shares for every HOSE stock.

Data source
------------
The Vietstock statement API served through the ysradar host (see scripts/fundamentals_api.py):
  GET https://ysradarapi.yuanta.com.vn/api/v3/vietstock/financial_statement/report
      ?report_type=KQKD|CDKT &stock_code=<SYM> &term_code=Q<n> &year_period=<y> &unit=1000000 ...
Each call returns the 5 quarters ending at the anchor, newest first; history is fetched by
walk_back (re-anchoring one quarter before the oldest period received). Money values are VND
million and are converted to VND here.

What is assumed (and cannot be avoided — documented so nobody has to guess later)
  * filing date: the API provides none, so `published` = period end + regulatory deadline
    (config.PUBLISH_LAG_DAYS). If the API ever exposes a real date it is used instead.
  * shares outstanding: not in the statements; ~= contributed capital / 10,000 VND par value.
  * quarterly figures are single quarters, not year-to-date (config.FUND_CUMULATIVE stays False;
    `looks_cumulative` reports suspects in data/monitor/fundamentals_status.json).

Outputs
  data/statements/<SYM>.json      raw KQKD + CDKT lines (source of truth)
  data/fundamentals/<SYM>.json    derived quarter records: period_end, published,
                                  net_income_parent, equity_parent, shares  (VND)
  data/fundamentals.parquet       flat latest snapshot consumed by the daily job:
                                  ticker, eps_ttm, bvps, shares, eps_method, fetched_date,
                                  sector, industry, group, period_end, published, ni_ttm, equity_parent
  data/monitor/fundamentals_status.json

Usage
  python scripts/fetch_fundamentals.py                  # incremental (skips stocks up to date)
  python scripts/fetch_fundamentals.py --full           # re-download history to FUND_FLOOR_YEAR
  python scripts/fetch_fundamentals.py --symbols ANV,VCB --limit 5
  python scripts/fetch_fundamentals.py --rebuild-only   # no API calls: rebuild derived files + parquet
Exit codes: 0 ok | 1 partial failures | 2 nothing usable
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts import config as C
from scripts.classification import load_classification
from scripts.fundamentals_api import (
    FundamentalsClient, assumed_publish, expected_latest_quarter,
    sane_period_end, walk_back,
)
from scripts.field_map import pick
from scripts.store import read_json, utc_now_iso, write_if_changed, write_parquet_if_changed
from scripts.statements import build_statements, merge_statements, statements_to_rows
from scripts.yuanta_api import YuantaAPIError, YuantaClient, now_vn

log = logging.getLogger("fundamentals")

PARQUET_COLS = ["ticker", "eps_ttm", "bvps", "shares", "eps_method", "fetched_date",
                "sector", "industry", "group", "period_end", "published", "ni_ttm", "equity_parent",
                "exchange"]


# ---------------------------------------------------------------- statements -> quarter records
def build_quarters(rows: list[dict]) -> tuple[list[dict], dict]:
    """Parsed long rows (income statement + balance sheet) -> quarter records in VND,
    plus the line item each field was matched from.

    Parent equity handling (bug-fixed, do not "simplify"):
      * the balance-sheet equity line includes minority interests from 2015 on; before 2015
        minority sat OUTSIDE equity as a separate line. The balance-sheet identity decides:
        if assets - liabilities - equity is closer to the minority amount than to 0, minority
        is outside and must NOT be subtracted again.
      * when no equity line is recognised (banks, odd layouts) equity is derived as
        total assets - total liabilities; if liabilities >= assets, equity stays None.
    """
    by: dict[tuple[int, int], list[dict]] = {}
    for r in rows:
        by.setdefault((r["year"], r["term"]), []).append(r)
    out, sources = [], {}
    for (y, q), rs in sorted(by.items()):
        ni, ni_src = pick(rs, "net_income_parent")
        if ni is None:
            ni, ni_src = pick(rs, "net_income_total")
            ni_src = f"FALLBACK total profit: {ni_src}" if ni_src else None
        eq, eq_src = pick(rs, "equity_total")
        if eq is None:
            ta, _ = pick(rs, "total_assets")
            tl, _ = pick(rs, "total_liabilities")
            if ta is not None and tl is not None and ta - tl > 0:
                eq, eq_src = ta - tl, "derived: total assets - total liabilities"
        mi, _ = pick(rs, "minority_interest")
        ta_, _ = pick(rs, "total_assets")
        tl_, _ = pick(rs, "total_liabilities")
        cc, cc_src = pick(rs, "charter_capital")
        if ni is None and eq is None and cc is None:
            continue
        end = rs[0]["period_end"]
        pub = next((r["published"] for r in rs if r.get("published")), None) or assumed_publish(end, q)
        minority_outside = bool(eq is not None and mi and ta_ is not None and tl_ is not None
                                and abs((ta_ - tl_ - eq) - mi) < abs(ta_ - tl_ - eq))
        out.append({"period_end": end.isoformat(), "published": pub.isoformat(),
                    "net_income_parent": None if ni is None else ni * C.FUND_UNIT,
                    "equity_parent": None if eq is None else (eq if minority_outside else eq - (mi or 0.0)) * C.FUND_UNIT,
                    "shares": None if cc is None or cc <= 0 else cc * C.FUND_UNIT / C.PAR_VALUE_VND})
        sources = {"net_income_parent": ni_src, "equity": eq_src, "charter_capital": cc_src}
    return out, sources


def merge_quarters(old: list[dict], new: list[dict]) -> list[dict]:
    """Union by period_end; fresh non-null values replace stored ones (restatements), nulls never erase data."""
    by = {q["period_end"]: dict(q) for q in old}
    for q in new:
        cur = by.setdefault(q["period_end"], dict(q))
        cur.update({k: v for k, v in q.items() if v is not None})
    return [by[k] for k in sorted(by)]


def looks_cumulative(quarters: list[dict]) -> bool:
    """Heuristic: net income rising Q1<Q2<Q3<Q4 within most years suggests year-to-date figures."""
    years: dict[str, dict[int, float]] = {}
    for q in quarters:
        if q.get("net_income_parent") is not None:
            years.setdefault(q["period_end"][:4], {})[(int(q["period_end"][5:7]) - 1) // 3 + 1] = q["net_income_parent"]
    full = [v for v in years.values() if len(v) == 4 and all(x > 0 for x in v.values())]
    return bool(full) and sum(v[1] < v[2] < v[3] < v[4] for v in full) / len(full) >= 0.8


# ---------------------------------------------------------------- derived per-symbol file
def rebuild_symbol(sym: str, stmt: dict | None = None, exchange: str = "") -> tuple[str, ...]:
    """Derive data/fundamentals/<SYM>.json from data/statements/<SYM>.json. No API calls, so
    label-matching or date fixes apply to the whole history instantly. Returns the fields the
    LATEST quarter is missing."""
    stmt_path = C.STATEMENTS_DIR / f"{sym}.json"
    stmt = stmt if stmt is not None else read_json(stmt_path)
    old_derived = read_json(C.FUND_DERIVED_DIR / f"{sym}.json") or {}
    exchange = exchange or old_derived.get("exchange", "")
    if not stmt or not stmt.get("periods"):
        return ("no_statements",)
    healed = False
    for p in stmt["periods"]:            # repair period dates written by an earlier parser (e.g. 1970-01-01)
        good = sane_period_end(p["y"], p["q"], date.fromisoformat(p["end"]) if p.get("end") else None).isoformat()
        if p.get("end") != good:
            p["end"], healed = good, True
        if p.get("pub") and p["pub"] < "1990":
            del p["pub"]
            healed = True
    if healed:
        write_if_changed(stmt_path, stmt)
    quarters, sources = build_quarters(statements_to_rows(stmt))
    if not quarters:
        return ("net_income_parent", "equity_parent", "shares")
    write_if_changed(C.FUND_DERIVED_DIR / f"{sym}.json", {
        "symbol": sym,
        "exchange": exchange,
        "basis": "as returned by the statement API (consolidated vs separate not verified)",
        "published_basis": "API filing date when provided, otherwise assumed: period end + regulatory deadline",
        "unit": "VND", "sources": sources, "quarters": quarters})
    latest = quarters[-1]
    return tuple(k for k in ("net_income_parent", "equity_parent", "shares") if latest.get(k) is None)


@dataclass
class Result:
    symbol: str
    status: str            # up_to_date | skipped_recent | updated | unchanged | empty | failed
    error: str | None = None
    missing: tuple = ()    # fields absent in the latest stored quarter


def sync_symbol(client, sym: str, today: date, full: bool = False, checked: dict | None = None,
                exchange: str = "") -> Result:
    """Download (or refresh) one symbol's statements, then rebuild its derived file."""
    stmt_path = C.STATEMENTS_DIR / f"{sym}.json"
    path = C.FUND_DERIVED_DIR / f"{sym}.json"
    try:
        old = read_json(path) or {}
        quarters = old.get("quarters", [])
        expected = expected_latest_quarter(today)
        have = max(((int(q["period_end"][:4]), (int(q["period_end"][5:7]) - 1) // 3 + 1)
                    for q in quarters if q.get("net_income_parent") is not None), default=None)
        if not full and have and have >= expected and stmt_path.exists():
            return Result(sym, "up_to_date")
        last_check = (checked or {}).get(sym)
        # throttle repeat requests only for stocks that already have statements
        # (a missing statements file always downloads)
        if not full and stmt_path.exists() and last_check and (today - date.fromisoformat(last_check)).days < C.FUND_RECHECK_DAYS:
            return Result(sym, "skipped_recent")
        deep = full or not stmt_path.exists()
        rows: list[dict] = []
        for rtype in C.FUND_REPORTS:
            rows += walk_back(client, sym, rtype, expected) if deep else walk_back(client, sym, rtype, expected, max_batches=1)
        if not rows:
            return Result(sym, "empty")
        stmt = merge_statements(read_json(stmt_path) or {}, build_statements(rows))
        changed = write_if_changed(stmt_path, {"symbol": sym, "unit": "VND million (ratios as provided)", **stmt})
        missing = rebuild_symbol(sym, stmt, exchange)
        return Result(sym, "updated" if changed else "unchanged", missing=missing)
    except (YuantaAPIError, OSError, KeyError, ValueError) as e:
        return Result(sym, "failed", error=str(e)[:300])


# ---------------------------------------------------------------- flat parquet snapshot
def latest_snapshot(sym: str, quarters: list[dict], today: date) -> dict:
    """One parquet row per symbol from its derived quarter records.

    TTM = sum of FOUR CONSECUTIVE single quarters of net profit attributable to the parent,
    taken at the latest filing (never fabricated from fewer quarters). EPS is published only
    when TTM > 0; BVPS = parent equity / shares. `published` of the latest filing feeds the
    staleness gate in scripts/metrics.py.
    """
    base = {"ticker": sym, "eps_ttm": np.nan, "bvps": np.nan, "shares": np.nan, "eps_method": "no_data",
            "fetched_date": str(today), "period_end": None, "published": None,
            "ni_ttm": np.nan, "equity_parent": np.nan}
    rows = [q for q in quarters if str(q.get("period_end") or "") >= "1990-01-01"]
    if not rows:
        return base
    rows.sort(key=lambda q: q["period_end"])
    keys = [int(q["period_end"][:4]) * 4 + (int(q["period_end"][5:7]) - 1) // 3 for q in rows]
    n = len(rows)
    ni = [q.get("net_income_parent") for q in rows]
    ttm: list = [None] * n
    for i in range(3, n):
        win = ni[i - 3:i + 1]
        if keys[i] - keys[i - 3] == 3 and all(v is not None for v in win):
            ttm[i] = float(sum(win))
    shares: list = [None] * n
    last_shares = None
    for i, q in enumerate(rows):                      # share count of the quarter, else the last known one
        s = q.get("shares")
        if s is not None and s > 0:
            last_shares = float(s)
        shares[i] = last_shares
    i = n - 1
    q = rows[i]
    base.update(period_end=q["period_end"], published=q.get("published"),
                ni_ttm=np.nan if ttm[i] is None else ttm[i],
                equity_parent=np.nan if q.get("equity_parent") is None else float(q["equity_parent"]),
                shares=np.nan if shares[i] is None else shares[i])
    if shares[i] is not None and q.get("equity_parent") is not None:
        base["bvps"] = float(q["equity_parent"]) / shares[i]
    if ttm[i] is None:
        base["eps_method"] = "no_ttm"                 # fewer than 4 consecutive profit quarters
    elif shares[i] is None:
        base["eps_method"] = "no_shares"
    elif ttm[i] <= 0:
        base["eps_method"] = "negative_ttm"           # loss-makers get no P/E, never a fabricated value
    else:
        base["eps_method"] = "ttm"
        base["eps_ttm"] = ttm[i] / shares[i]
    return base


def write_parquet(symbols: list[str], class_lookup: dict[str, dict], today: date,
                  exchange_of: dict[str, str] | None = None) -> pd.DataFrame:
    records = []
    exchange_of = exchange_of or {}
    for sym in symbols:
        j = read_json(C.FUND_DERIVED_DIR / f"{sym}.json") or {}
        snap = latest_snapshot(sym, j.get("quarters", []), today)
        cls = class_lookup.get(sym) or {}
        snap.update(sector=cls.get("sector") or C.UNCLASSIFIED,
                    industry=cls.get("industry") or "",
                    group=cls.get("group") or C.UNCLASSIFIED,
                    exchange=j.get("exchange") or exchange_of.get(sym, ""))
        records.append(snap)
    df = pd.DataFrame(records, columns=PARQUET_COLS) if records else pd.DataFrame(columns=PARQUET_COLS)
    write_parquet_if_changed(C.FUND_FILE, df)
    return df


# ---------------------------------------------------------------- floor marker (one-off full re-download)
def _marker_path() -> Path:
    return C.MONITOR_DIR / "fundamentals_start.json"


def floor_marker() -> int | None:
    m = read_json(_marker_path(), {}) or {}
    return m.get("fundamentals_floor_year")


def mark_floor() -> None:
    m = read_json(_marker_path(), {}) or {}
    m["fundamentals_floor_year"] = C.FUND_FLOOR_YEAR
    m["fundamentals_downloaded_utc"] = utc_now_iso()
    write_if_changed(_marker_path(), m)


# ---------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--full", action="store_true", help="re-download statement history to FUND_FLOOR_YEAR")
    ap.add_argument("--symbols", default="", help="comma-separated subset")
    ap.add_argument("--limit", type=int, default=0, help="first N symbols only (trial runs)")
    ap.add_argument("--workers", type=int, default=C.MAX_WORKERS)
    ap.add_argument("--rebuild-only", action="store_true", help="no API calls: rebuild derived files + parquet from stored statements")
    ap.add_argument("--no-index-sectors", action="store_true", help="skip the sector-index API lookup for symbols missing from industry.csv")
    ap.add_argument("--exchanges", default="", help="comma-separated exchange codes (default: config.EXCHANGES = HSX,HNX,UPCOM)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    today = now_vn().date()
    C.MONITOR_DIR.mkdir(parents=True, exist_ok=True)

    # ---- offline rebuild mode -------------------------------------------------
    if args.rebuild_only:
        syms = sorted({p.stem for p in C.STATEMENTS_DIR.glob("*.json")} | {p.stem for p in C.FUND_DERIVED_DIR.glob("*.json")})
        if not syms:
            log.error("nothing stored in %s / %s - run without --rebuild-only first", C.STATEMENTS_DIR, C.FUND_DERIVED_DIR)
            return 2
        cls = load_classification(tickers=syms)
        miss: Counter = Counter()
        built = 0
        for sym in syms:
            if not (C.STATEMENTS_DIR / f"{sym}.json").exists():
                miss["no_statements"] += 1
                continue
            built += 1
            for m in rebuild_symbol(sym):
                miss[m] += 1
        derived = sorted(p.stem for p in C.FUND_DERIVED_DIR.glob("*.json"))
        df = write_parquet(derived, cls.set_index("symbol").to_dict("index"), today)
        info = {"rebuilt": built, "missing_latest": dict(miss)}
        write_if_changed(C.MONITOR_DIR / "fundamentals_status.json",
                         {"updated_at": utc_now_iso(), "mode": "rebuild_only", "universe": len(derived), **info,
                          "valid_eps": int(df["eps_ttm"].notna().sum()), "valid_bvps": int(df["bvps"].notna().sum())})
        log.info("rebuild-only: %s | parquet rows %d | valid EPS %d | valid BVPS %d",
                 info, len(df), df["eps_ttm"].notna().sum(), df["bvps"].notna().sum())
        return 0

    # ---- universe (every market whose statements we store) -----------------------
    ex_list = [e.strip().upper() for e in (args.exchanges.split(",") if args.exchanges else C.EXCHANGES) if e.strip()]
    client = FundamentalsClient()
    stocks, exchange_of, per_exchange, dead = [], {}, Counter(), []
    for ex in ex_list:
        try:
            listed = client.list_stocks(exchange=ex)
        except YuantaAPIError as e:
            log.error("cannot list %s stocks: %s", ex, e)
            dead.append(ex)
            continue
        for s in listed:
            if s["type"] not in C.EQUITY_SYMBOL_TYPES:
                continue
            sym = s["symbol"]
            exchange_of.setdefault(sym, ex)
            per_exchange[ex] += 1
        stocks += listed
    type_counts = Counter(str(s["type"]) for s in stocks)
    syms = sorted(exchange_of)
    log.info("universe: %d listed symbols across %s (types=%s) -> %d equities %s",
             len(stocks), ex_list, dict(type_counts), len(syms), dict(per_exchange))
    if not syms:
        log.error("FATAL: no equities in the exchange list%s", f" (dead: {dead})" if dead else "")
        return 2
    if args.symbols:
        want = {s.strip().upper() for s in args.symbols.split(",") if s.strip()}
        syms = [s for s in syms if s in want] or sorted(want)
    if args.limit:
        syms = syms[:args.limit]

    # ---- classification (sector / industry / group) ------------------------------
    derived_syms = sorted(p.stem for p in C.FUND_DERIVED_DIR.glob("*.json")) if C.FUND_DERIVED_DIR.exists() else []
    parquet_syms = sorted(set(syms) | set(derived_syms))
    cls = load_classification(client=None if args.no_index_sectors else client, tickers=parquet_syms)
    class_lookup = cls.set_index("symbol").to_dict("index")
    log.info("classification: %d symbols | group counts (top 6): %s", len(cls),
             cls["group"].value_counts().head(6).to_dict())

    # ---- one-off full re-download when the floor year moved earlier ---------------
    fm = floor_marker()
    if not args.symbols and not args.full and (fm is None or fm > C.FUND_FLOOR_YEAR):
        log.info("statement floor moved to %s -> one full re-download", C.FUND_FLOOR_YEAR)
        args.full = True

    # ---- download -----------------------------------------------------------------
    checked = read_json(C.MONITOR_DIR / "fundamentals_checked.json", {}) or {}
    results: list[Result] = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = [ex.submit(sync_symbol, client, s, today, args.full, checked, exchange_of.get(s, "")) for s in syms]
        for i, f in enumerate(as_completed(futs), 1):
            r = f.result()
            results.append(r)
            if i % 50 == 0:
                log.info("progress %d/%d (%.0fs)", i, len(syms), time.time() - t0)
    counts = Counter(r.status for r in results)
    for r in results:
        if r.status in ("updated", "unchanged", "empty", "failed"):
            checked[r.symbol] = today.isoformat()
    write_if_changed(C.MONITOR_DIR / "fundamentals_checked.json", dict(sorted(checked.items())))

    # ---- derived files + parquet ---------------------------------------------------
    miss: Counter = Counter()
    for sym in parquet_syms:
        if (C.STATEMENTS_DIR / f"{sym}.json").exists():
            for m in rebuild_symbol(sym):
                miss[m] += 1
    df = write_parquet(parquet_syms, class_lookup, today, exchange_of)

    suspect = sum(looks_cumulative((read_json(C.FUND_DERIVED_DIR / f"{s}.json") or {}).get("quarters", []))
                  for s in parquet_syms if (C.FUND_DERIVED_DIR / f"{s}.json").exists())
    fails = sorted(({"symbol": r.symbol, "error": r.error} for r in results if r.status == "failed"), key=lambda x: x["symbol"])
    status = {"updated_at": utc_now_iso(), "mode": "full" if args.full else "incremental",
              "universe": len(syms), "exchanges": ex_list, "universe_per_exchange": dict(per_exchange),
              "dead_exchanges": dead, "results": dict(counts),
              "missing_latest_fields": dict(miss), "suspect_cumulative": suspect,
              "valid_eps": int(df["eps_ttm"].notna().sum()), "valid_bvps": int(df["bvps"].notna().sum()),
              "valid_shares": int(df["shares"].notna().sum()),
              "eps_method_breakdown": df["eps_method"].value_counts().to_dict(),
              "failed_list": fails[:100], "elapsed_s": round(time.time() - t0, 1)}
    write_if_changed(C.MONITOR_DIR / "fundamentals_status.json", status)

    missing_eps = sorted(df[df["eps_ttm"].isna()]["ticker"].tolist())
    missing_bvps = sorted(df[df["bvps"].isna()]["ticker"].tolist())
    log.info("results %s | missing latest fields %s | suspect cumulative %d | %.0fs",
             dict(counts), dict(miss), suspect, time.time() - t0)
    log.info("parquet: %d rows | valid EPS %d | valid BVPS %d | valid shares %d",
             len(df), status["valid_eps"], status["valid_bvps"], status["valid_shares"])
    if missing_eps:
        log.warning("MISSING TTM EPS (%d): %s", len(missing_eps), ", ".join(missing_eps))
    if missing_bvps:
        log.warning("MISSING BVPS (%d): %s", len(missing_bvps), ", ".join(missing_bvps))
    for f in fails[:10]:
        log.error("failure: %s -> %s", f["symbol"], f["error"])

    if args.full and not args.symbols and not args.limit and counts["failed"] <= 0.05 * max(len(syms), 1):
        mark_floor()
    ok = counts["updated"] + counts["unchanged"] + counts["up_to_date"] + counts["skipped_recent"]
    if ok == 0:
        return 2
    attempted = max(len(syms) - counts["up_to_date"] - counts["skipped_recent"], 1)
    return 1 if counts["failed"] / attempted > 0.2 else 0


if __name__ == "__main__":
    raise SystemExit(main())
