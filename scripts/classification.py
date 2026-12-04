# scripts/classification.py
"""Stock -> sector / industry / group, used for the dashboard's sector bars and the
"exclude group" view. Every stock gets exactly one group (a partition).

Sources, in order of precedence (first hit wins):
  1. The repo's own ICB dump `industry.csv` (symbol, organ_name, com_type_code, icb_level,
     icb_code, icb_name): icb_level 2 = sector, icb_level 4 (else 3) = industry. Vietnamese names.
     `sectors.csv` (symbol, industry_code, industry_name) supplies an industry-name fallback.
  2. Yuanta sector indexes (VNFIN, VNIT, ...): readable English sector names, for symbols the
     ICB dump does not cover (new listings). Only used when an API client is passed.
  3. "Unknown".

The Vingroup special group (config.VINGROUP_TICKERS) overrides the sector for `group`, so the
ecosystem can be excluded as one block. `sector` / `industry` keep their ICB values.
"""
from __future__ import annotations

import csv
import logging
from pathlib import Path

import pandas as pd

from scripts import config as C

log = logging.getLogger(__name__)


def _read_csv(path, sym_key: str, level_key: str | None, name_key: str) -> dict[str, dict]:
    got: dict[str, dict] = {}
    p = Path(path)
    if not p.exists():
        return got
    with p.open(encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh):
            sym = (r.get(sym_key) or "").strip().upper()
            if not sym:
                continue
            rec = got.setdefault(sym, {})
            name = (r.get(name_key) or "").strip()
            if not name:
                continue
            if level_key is None:                       # flat file: one industry name per symbol
                rec["industry"] = name
                continue
            lvl = (r.get(level_key) or "").strip()
            if lvl == "2":
                rec["sector"] = name
            elif lvl == "4":
                rec.setdefault("industry4", name)
            elif lvl == "3":
                rec.setdefault("industry3", name)
    return got


def load_icb_maps(icb_path=None, flat_path=None) -> dict[str, dict]:
    """symbol -> {"sector": ICB level-2 name, "industry": ICB level-4 (or 3) name} from industry.csv (+ sectors.csv fallback)."""
    icb = _read_csv(icb_path or C.ICB_FILE, "symbol", "icb_level", "icb_name")
    for rec in icb.values():
        rec["industry"] = rec.get("industry4") or rec.get("industry3") or ""
    flat = _read_csv(flat_path or C.FLAT_INDUSTRY_FILE, "symbol", None, "industry_name")
    for sym, rec in flat.items():
        cur = icb.setdefault(sym, {})
        if not cur.get("industry"):
            cur["industry"] = rec.get("industry", "")
    return icb


def sector_map_from_indexes(client, index_names: dict | None = None) -> dict[str, str]:
    """symbol -> readable sector name from the API's sector indexes (for symbols missing from the ICB dump)."""
    index_names = index_names or C.SECTOR_INDEX_NAMES
    out: dict[str, str] = {}
    for code, name in index_names.items():
        try:
            members = client.list_stocks(index_code=code)
        except Exception as exc:  # noqa: BLE001 - a missing sector index must not kill the run
            log.warning("sector index %s failed: %s", code, exc)
            continue
        for m in members:
            out.setdefault(m["symbol"], name)
    return out


def load_classification(client=None, tickers=None, icb_path=None, flat_path=None) -> pd.DataFrame:
    """One row per stock: symbol, sector, industry, group.

    `client` (optional): a YuantaClient used to fill sector gaps from the sector indexes.
    `tickers` (optional): restrict to these symbols; default = everything in the ICB dump.
    """
    icb = load_icb_maps(icb_path, flat_path)
    idx_map = sector_map_from_indexes(client) if client is not None else {}
    syms = sorted(tickers) if tickers is not None else sorted(set(icb) | set(idx_map))
    rows = []
    for sym in syms:
        rec = icb.get(sym, {})
        sector = rec.get("sector") or idx_map.get(sym) or C.UNCLASSIFIED
        industry = rec.get("industry") or ""
        group = C.VINGROUP_GROUP if sym in C.VINGROUP_TICKERS else sector
        rows.append({"symbol": sym, "sector": sector, "industry": industry, "group": group})
    return pd.DataFrame(rows, columns=["symbol", "sector", "industry", "group"])
