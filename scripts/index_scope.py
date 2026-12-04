# scripts/index_scope.py
"""Index-scope valuation lenses over the stored HOSE price history.

The dashboard can switch its whole view between index scopes (VN30, VN100, VNFIN, ...).
A scope's numbers are the statistics of its MEMBERS that have HOSE-listed price rows in
data/ticker_history.parquet, so every scope stays honest about coverage: scopes whose
members are entirely outside SNAPSHOT_EXCHANGES (HNX / UPCOM / HNX30) are not offered at
all, because no history is stored for them. Breadth (MA / RSI / composite) for all 25
indexes including those lives in the sibling VN_indexes_market_breadth repository.

Outputs
  data/index_constituents.json   scope -> {"label", "members"} from list_stock_info
  data/index_history.parquet     per date per scope aggregates, same columns as sector_history
  data/monitor/index_status.json coverage + row counts per scope

Usage
  python scripts/index_scope.py --refresh-constituents   # 25 API calls, then recompute
  python scripts/index_scope.py --recompute              # offline: history file already stored
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts import config as C
from scripts import metrics
from scripts.store import read_json, utc_now_iso, write_if_changed, write_parquet_if_changed
from scripts.yuanta_api import YuantaAPIError, YuantaClient

log = logging.getLogger("index_scope")


def _status_file() -> Path:
    return C.MONITOR_DIR / "index_status.json"   # read at call time so tests can redirect it


def refresh_constituents(client, scopes: dict | None = None) -> dict:
    """scope -> members, from list_stock_info (exchange codes for HOSE, index codes otherwise).
    A failing scope keeps its previous membership instead of dropping the scope."""
    scopes = scopes or C.INDEX_SCOPES
    old = read_json(C.INDEX_FILE, {}) or {}
    out: dict[str, dict] = {}
    for code, label in scopes.items():
        members = (old.get(code) or {}).get("members") or []
        try:
            if code == "HOSE":
                listed = client.list_stocks(exchange=C.EXCHANGE)
            else:
                listed = client.list_stocks(index_code=code)
            fresh = sorted({m["symbol"] for m in listed if str(m.get("type")) in C.EQUITY_SYMBOL_TYPES})
            if fresh:
                members = fresh
        except YuantaAPIError as e:
            log.warning("constituents for %s failed (%s) - keeping %d stored members", code, e, len(members))
        out[code] = {"label": label, "members": members}
    write_if_changed(C.INDEX_FILE, out)
    return out


def compute_index_history(hist: pd.DataFrame, constituents: dict) -> pd.DataFrame:
    """Per date per scope aggregate rows (sector_history columns), members restricted to
    tickers that actually appear in the stored history."""
    frames = []
    for code, rec in constituents.items():
        members = set(rec.get("members") or [])
        work = hist[hist["ticker"].isin(members)]
        if work.empty:
            continue
        work = work.copy()
        work["group"] = code
        agg = metrics.aggregate_snapshot(work)
        agg = agg[agg["group"] == code]
        if len(agg):
            frames.append(agg)
    if not frames:
        return pd.DataFrame(columns=metrics.SECTOR_AGG_COLS)
    out = pd.concat(frames, ignore_index=True)
    return out[metrics.SECTOR_AGG_COLS].sort_values(["date", "group"]).reset_index(drop=True)


def recompute(constituents: dict | None = None) -> dict:
    constituents = constituents if constituents is not None else (read_json(C.INDEX_FILE, {}) or {})
    if not Path(C.TICKER_HIST_FILE).exists():
        log.error("%s missing - run daily_compute first", C.TICKER_HIST_FILE)
        return {}
    hist = pd.read_parquet(C.TICKER_HIST_FILE)
    hist["date"] = pd.to_datetime(hist["date"])
    agg = compute_index_history(hist, constituents)
    write_parquet_if_changed(C.INDEX_HIST_FILE, agg)
    covered = set(hist["ticker"].astype(str))
    coverage = {code: {"members": len(rec.get("members") or []),
                       "in_history": len(set(rec.get("members") or []) & covered)}
                for code, rec in constituents.items()}
    status = {"updated_at": utc_now_iso(), "rows": len(agg),
              "scopes": {code: coverage.get(code, {"members": 0, "in_history": 0}) for code in constituents},
              "last_date": str(hist["date"].max().date()) if len(hist) else None}
    C.MONITOR_DIR.mkdir(parents=True, exist_ok=True)
    write_if_changed(_status_file(), status)
    log.info("index history: %d rows over %d scopes (last date %s)", len(agg), len(coverage), status["last_date"])
    return status


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--refresh-constituents", action="store_true", help="re-download scope membership from the API")
    ap.add_argument("--recompute", action="store_true", help="recompute index_history.parquet from stored history")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not (args.refresh_constituents or args.recompute):
        args.refresh_constituents = args.recompute = True
    constituents = None
    if args.refresh_constituents:
        try:
            constituents = refresh_constituents(YuantaClient())
        except YuantaAPIError as e:
            log.error("FATAL: cannot reach the universe endpoint: %s", e)
            return 2
    status = recompute(constituents)
    return 0 if status else 1


if __name__ == "__main__":
    raise SystemExit(main())
