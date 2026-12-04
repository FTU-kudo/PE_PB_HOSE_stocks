# scripts/probe.py
"""Connectivity probe: exercises every endpoint the pipeline uses and prints what happened.

Run it first when a workflow fails — its output goes straight into the job log:
    python -m scripts.probe
Exit code: 0 all endpoints OK | 1 at least one failed.
"""
from __future__ import annotations

import logging
import sys
from datetime import date, timedelta

from scripts import config as C
from scripts.fundamentals_api import FundamentalsClient, expected_latest_quarter, parse_report
from scripts.field_map import pick
from scripts.yuanta_api import YuantaClient, history_end_epoch, now_vn


def main() -> int:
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
    for name, fn in steps:
        try:
            print(f"OK   {name}: {fn()}")
        except Exception as e:  # noqa: BLE001 - diagnostic tool
            ok = False
            print(f"FAIL {name}: {e}")

    # statement API + the two fields valuation actually needs
    try:
        fc = FundamentalsClient()
        for rtype, fields in (("KQKD", ("net_income_parent",)), ("CDKT", ("equity_total", "charter_capital", "minority_interest"))):
            resp = fc.report("VCB", rtype, y, q)
            rows = parse_report(resp, rtype)
            cur = [r for r in rows if (r["year"], r["term"]) == (y, q)]
            hits = {f: pick(cur, f) for f in fields}
            print(f"OK   report {rtype} VCB {y}Q{q}: {len(rows)} rows, {len(cur)} in latest period")
            for f, (v, src) in hits.items():
                print(f"     {f}: {v} <- {src}")
                if v is None:
                    print(f"     WARNING {f} not matched — check scripts/field_map.py against data/monitor/field_samples")
    except Exception as e:  # noqa: BLE001 - diagnostic tool
        ok = False
        print(f"FAIL report VCB {y}Q{q}: {e}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
