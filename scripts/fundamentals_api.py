# scripts/fundamentals_api.py
"""Quarterly financial-statement client, response parser and walk-back pagination.

Request/response layout (verified against the live API via browser captures and the ANV prototype):
  GET .../financial_statement/report?lang=vi&page_index=1&page_size=5&report_term_type=2
      &report_type=KQKD&stock_code=ANV&term_code=Q3&unit=1000000&year_period=2026
  -> {"success": true, "response": {"title": {"data": [{"year_period","term_code","period_begin",
        "period_end","audited_status_en", ...}]},
        "detail": [{"report_component_name_en", "data": [{"norm_id","field_name","field_name_en",
        "value":[one value per period]}]}]}}

page_index/page_size do NOT page: every call returns the 5 quarters ending at (year_period,
term_code), newest first. History is therefore fetched by re-anchoring one quarter before the
oldest period received (walk_back). Money values come back in VND million (unit=1000000).

`period_end` has an unreliable format; the (year_period, term_code) label is authoritative and
period_end is only kept when it is plausible for that quarter (see sane_period_end) — an old
parser once collapsed every quarter to 1970-01-01 and destroyed the TTM computation.
"""
from __future__ import annotations

import calendar
import logging
import re
from datetime import date, datetime, timedelta

import pandas as pd

from scripts import config as C
from scripts.yuanta_api import YuantaAPIError, YuantaClient

log = logging.getLogger(__name__)
_PUB_KEYS = ("publish", "release", "announc", "disclos", "submit")   # no such key is known to exist; checked anyway


# ---------------------------------------------------------------- quarter arithmetic
def prev_quarter(year: int, q: int) -> tuple[int, int]:
    return (year - 1, 4) if q == 1 else (year, q - 1)


def quarter_end(year: int, q: int) -> date:
    m = q * 3
    return date(year, m, calendar.monthrange(year, m)[1])


def assumed_publish(period_end: date, q: int) -> date:
    """Conservative public date: quarter end + regulatory deadline (the API exposes no filing date)."""
    return period_end + timedelta(days=C.PUBLISH_LAG_DAYS[q])


def expected_latest_quarter(today: date) -> tuple[int, int]:
    """Most recent quarter whose assumed publication date has passed."""
    y, q = today.year, (today.month - 1) // 3 + 1
    for _ in range(8):
        if assumed_publish(quarter_end(y, q), q) <= today:
            return y, q
        y, q = prev_quarter(y, q)
    return y, q


def _from_epoch(seconds: float) -> date | None:
    try:
        return datetime.fromtimestamp(seconds, C.TZ).date()
    except (OverflowError, OSError, ValueError):
        return None


def parse_date(v) -> date | None:
    """Any date the API might send: ISO text, dd/mm/yyyy, 20260930, epoch seconds / milliseconds, "/Date(1790726400000)/".

    Never returns 1970-01-01 for a number that is really an epoch value.
    """
    if v is None or (isinstance(v, float) and v != v):
        return None
    if isinstance(v, str):
        t = v.strip()
        m = re.search(r"/Date\((-?\d+)", t)
        if m:
            return _from_epoch(int(m.group(1)) / 1000)
        if re.fullmatch(r"\d{8,13}", t):
            v = int(t)
        else:
            m = re.match(r"(\d{4})-(\d{2})-(\d{2})", t)
            if m:
                try:
                    return date(int(m[1]), int(m[2]), int(m[3]))
                except ValueError:
                    return None
            m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", t)
            if m:
                try:
                    return date(int(m[3]), int(m[2]), int(m[1]))
                except ValueError:
                    return None
            return None
    if isinstance(v, (int, float)):
        n = int(v)
        if 19000101 <= n <= 21001231:
            try:
                return date(n // 10000, n // 100 % 100, n % 100)
            except ValueError:
                return None
        if n >= 10**11:
            return _from_epoch(n / 1000)
        if n >= 10**8:
            return _from_epoch(n)
    return None


def sane_period_end(year: int, q: int, candidate: date | None) -> date:
    """The (year, quarter) label is authoritative; a parsed date is kept only if it is plausible for that quarter."""
    ref = quarter_end(year, q)
    if candidate is not None and 1990 <= candidate.year <= 2100 and abs((candidate - ref).days) <= 120:
        return candidate
    return ref


def _date(v) -> date | None:
    d = parse_date(v)
    return d if d is not None and 1990 <= d.year <= 2100 else None


# ---------------------------------------------------------------- parsing
def parse_report(resp: dict, report_type: str) -> list[dict]:
    """Long rows: one per (period, line item). Missing values stay None."""
    periods = ((resp or {}).get("title") or {}).get("data") or []
    meta = []
    for p in periods:
        term = str(p.get("term_code", ""))
        if not (term.startswith("Q") and term[1:].isdigit()) or not str(p.get("year_period", "")).isdigit():
            meta.append(None)
            continue
        y, q = int(p["year_period"]), int(term[1:])
        pub = next((_date(v) for k, v in p.items() if any(t in k.lower() for t in _PUB_KEYS) and _date(v)), None)
        meta.append({"year": y, "term": q, "period_end": sane_period_end(y, q, parse_date(p.get("period_end"))),
                     "published": pub, "audited": p.get("audited_status_en")})
    rows = []
    for comp in (resp or {}).get("detail") or []:
        for item in comp.get("data") or []:
            vals = item.get("value") or []
            for i, m in enumerate(meta):
                if m is None:
                    continue
                v = pd.to_numeric(vals[i], errors="coerce") if i < len(vals) else None
                rows.append({**m, "report_type": report_type, "component": comp.get("report_component_name_en"),
                             "norm_id": item.get("norm_id"), "name_vi": item.get("field_name"), "name_en": item.get("field_name_en"),
                             "value": None if v is None or pd.isna(v) else float(v)})
    return rows


# ---------------------------------------------------------------- client
class FundamentalsClient(YuantaClient):
    """Statements client with host fallback: the two vendor hosts are not equally reachable
    from every IP (see config.FIN_REPORT_HOSTS); the first host that answers is pinned for
    the rest of the run so a dead host is never re-tried thousands of times."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._fin_url: str | None = None

    def report(self, stock: str, report_type: str, year: int, q: int) -> dict:
        params = {"lang": "vi", "page_index": 1, "page_size": 5, "report_term_type": 2,
                  "report_type": report_type, "stock_code": stock, "term_code": f"Q{q}",
                  "unit": C.FUND_UNIT, "year_period": year}
        hosts = ([self._fin_url] if self._fin_url else []) + \
                [h for h in C.FIN_REPORT_HOSTS if h != self._fin_url]
        last: YuantaAPIError | None = None
        for host in hosts:
            try:
                js = self._get(host + C.FIN_REPORT_PATH, params)
            except YuantaAPIError as e:
                log.warning("statement host %s failed (%s) - trying the next host", host, e)
                last = e
                continue
            if not isinstance(js, dict) or not js.get("success"):
                err = (js or {}).get("error") if isinstance(js, dict) else None
                code = (err or {}).get("error_code") if isinstance(err, dict) else None
                # 1005 = "Financial report not found": this company simply has no filing at/before
                # this anchor (pre-listing / non-reporter). That is empty history, not an outage.
                if str(code) in ("1005", "404"):
                    self._fin_url = host
                    return {}
                last = YuantaAPIError(f"{report_type} {stock} {year}Q{q}: {str(js)[:200]}")
                # Before a host is pinned, a JSON error on the first host may still mean the route
                # only exists on the other host — try it once before giving up.
                if self._fin_url is None and host != hosts[-1]:
                    log.warning("statement host %s returned success=false - trying the next host", host)
                    continue
                raise last
            self._fin_url = host
            return js.get("response") or {}
        raise last if last is not None else YuantaAPIError(f"no statement host configured for {stock}")


def walk_back(client, stock: str, report_type: str, anchor: tuple[int, int],
              floor_year: int | None = None, max_batches: int | None = None) -> list[dict]:
    """Fetch 5-quarter windows, each anchored one quarter before the oldest period already seen.

    A vendor SQL error on ONE old quarter (observed: error_code 5001 pyodbc.IntegrityError on
    2021Q3 / 2022Q4 for ~20 tickers) must not throw away the newer quarters already fetched:
    stop walking back and keep them. Only a failure on the FIRST batch fails the report.
    """
    floor_year = C.FUND_FLOOR_YEAR if floor_year is None else floor_year
    max_batches = C.FUND_MAX_BATCHES if max_batches is None else max_batches
    out, seen, prev = [], set(), None
    y, q = anchor
    for _ in range(max_batches):
        try:
            resp = client.report(stock, report_type, y, q)
        except YuantaAPIError as e:
            if out:
                log.warning("%s %s %dQ%d: vendor error on older batch (%s) - keeping %d newer rows",
                            stock, report_type, y, q, str(e)[:160], len(out))
                break
            raise
        rows = parse_report(resp, report_type)
        periods = sorted({(r["year"], r["term"]) for r in rows})
        if not periods or periods == prev:
            break
        prev = periods
        new = [p for p in periods if p not in seen]
        if not new:
            break
        seen.update(periods)
        out.extend(r for r in rows if (r["year"], r["term"]) in new)
        if periods[0][0] <= floor_year:
            break
        y, q = prev_quarter(*periods[0])
    return out
