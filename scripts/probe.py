# scripts/probe.py
"""Connectivity probe: exercises every endpoint the pipeline uses and prints what happened.

Run it first when a workflow fails — its output goes straight into the job log:
    python -m scripts.probe          # all endpoints fatal (fundamentals / backfill jobs)
    python -m scripts.probe --core   # only price/universe endpoints fatal (daily job)

--core matters because the daily P/E-P/B job never calls the statement API: it reads
fundamentals from data/fundamentals.parquet. A ysradarapi outage must not stop the
daily publish, so in --core mode a statement failure is printed as WARNING and does
not affect the exit code.
Exit code: 0 all required endpoints OK | 1 at least one required endpoint failed.
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, timedelta

from scripts import config as C
from scripts.fundamentals_api import FundamentalsClient, expected_latest_quarter, parse_report
from scripts.field_map import pick
from scripts.store import utc_now_iso, write_if_changed
from scripts.yuanta_api import YuantaClient, history_end_epoch, now_vn


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m scripts.probe")
    ap.add_argument("--core", action="store_true",
                    help="make only the price/universe endpoints fatal; a statement-API "
                         "failure becomes a WARNING (the daily job never calls it)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s", stream=sys.stdout)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    c, ok = YuantaClient(), True
    now = now_vn()
    y, q = expected_latest_quarter(now.date())

    steps = [
        ("list_index", lambda: (lambda r: f"{len(r)} indexes, first: {[x['code'] for x in r[:6]]}")(c.list_indexes())),
        (f"list_stock_info exchange={C.EXCHANGE}",
         lambda: (lambda r: f"{len(r)} symbols, ST: {sum(1 for x in r if x['type'] in C.EQUITY_SYMBOL_TYPES)}")(
             c.list_stocks(exchange=C.EXCHANGE))),
        ("list_stock_info index_code=VNFIN", lambda: f"{len(c.list_stocks(index_code='VNFIN'))} stocks"),
        ("history VNINDEX to=future",
         lambda: (lambda b: f"{len(b)} bars, last: {b[-1]['date']} c={b[-1]['c']}" if b else "no bars")(
             c.history("VNINDEX", now.date() - timedelta(days=30), history_end_epoch(now)))),
        ("history VIC", lambda: (lambda b: f"{len(b)} bars, last: {b[-1]['date']} c={b[-1]['c']}" if b else "no bars")(
             c.history("VIC", date(2024, 1, 1)))),
    ]
    checks: list[dict] = []
    for name, fn in steps:
        try:
            detail = str(fn())
            print(f"OK   {name}: {detail}")
            checks.append({"step": name, "status": "ok", "detail": detail[:400]})
        except Exception as e:  # noqa: BLE001 - diagnostic tool
            ok = False
            print(f"FAIL {name}: {e}")
            checks.append({"step": name, "status": "fail", "error": str(e)[:400]})

    # statement API + the two fields valuation actually needs
    try:
        fc = FundamentalsClient()
        for rtype, fields in (("KQKD", ("net_income_parent",)), ("CDKT", ("equity_total", "charter_capital", "minority_interest"))):
            resp = fc.report("VCB", rtype, y, q)
            rows = parse_report(resp, rtype)
            cur = [r for r in rows if (r["year"], r["term"]) == (y, q)]
            hits = {f: pick(cur, f) for f in fields}
            detail = f"{len(rows)} rows, {len(cur)} in latest period"
            print(f"OK   report {rtype} VCB {y}Q{q}: {detail}")
            checks.append({"step": f"report {rtype} VCB {y}Q{q}", "status": "ok", "detail": detail,
                           "host": getattr(fc, "_fin_url", None),
                           "fields": {f: {"value": v, "source": src} for f, (v, src) in hits.items()}})
            for f, (v, src) in hits.items():
                print(f"     {f}: {v} <- {src}")
                if v is None:
                    print(f"     WARNING {f} not matched — check scripts/field_map.py against data/monitor/field_samples")
    except Exception as e:  # noqa: BLE001 - diagnostic tool
        if args.core:
            print(f"WARNING report VCB {y}Q{q} unreachable — statement API not needed by this job: {e}")
            checks.append({"step": f"report VCB {y}Q{q}", "status": "warning", "error": str(e)[:400]})
        else:
            ok = False
            print(f"FAIL report VCB {y}Q{q}: {e}")
            checks.append({"step": f"report VCB {y}Q{q}", "status": "fail", "error": str(e)[:400]})

    # Committed diagnostics: even when probe aborts a workflow before any collector runs,
    # data/monitor/probe_status.json records exactly which endpoint failed and why.
    C.MONITOR_DIR.mkdir(parents=True, exist_ok=True)
    write_if_changed(C.MONITOR_DIR / "probe_status.json", {
        "updated_at": utc_now_iso(), "mode": "core" if args.core else "strict",
        "ok": ok, "statement_host": getattr(locals().get("fc"), "_fin_url", None), "checks": checks})
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
