# scripts/config.py
"""Central configuration for the HOSE P/E & P/B pipeline.

Market data comes from the ysradar price-board / charting API and quarterly
financial statements from the Vietstock statement API. No third-party data
library is used; every endpoint is called directly (see scripts/yuanta_api.py
and scripts/fundamentals_api.py).

Modules must read these values at CALL time (`from scripts import config as C`
then `C.FUND_FILE`) so tests can point them at a temporary directory.
"""
from __future__ import annotations

import os
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("DATA_DIR", ROOT / "data"))
TZ = ZoneInfo("Asia/Ho_Chi_Minh")

# ---- Universe & special groups ------------------------------------------------
VINGROUP_TICKERS = ["VIC", "VHM", "VRE", "VPL"]
VINGROUP_GROUP = "Vingroup Ecosystem"
EXCHANGE = "HSX"                 # API exchange code; HSX == HOSE
EXCHANGE_LABEL = "HOSE"
# Statements are stored for every market (the sibling collector covers all three); the
# daily snapshot, history and dashboard stay limited to SNAPSHOT_EXCHANGES.
EXCHANGES = ["HSX", "HNX", "UPCOM"]
EXCHANGE_LABELS = {"HSX": "HOSE", "HNX": "HNX", "UPCOM": "UPCOM"}
SNAPSHOT_EXCHANGES = {"HSX"}     # exchanges whose stocks reach data/daily, history and docs/
EQUITY_SYMBOL_TYPES = {"ST"}     # SymbolType values treated as ordinary equities
BENCHMARK = "VNINDEX"            # its last bar defines the latest trading session

# ---- Guard-rails for displayed P/E and P/B -------------------------------------
# Outliers outside these bounds are blanked (NaN). The Vingroup ecosystem is
# exempt from the UPPER bounds only (startup-style losses / asset-heavy book).
PE_MIN, PE_MAX = 0.5, 150
PB_MIN, PB_MAX = 0.1, 30

# ---- API endpoints --------------------------------------------------------------
BASE = "https://ysradar.yuanta.com.vn"
URL_INDEX_LIST = f"{BASE}/api/v3/market_data/price_board/index/list_index"
URL_STOCK_INFO = f"{BASE}/api/v3/market_data/price_board/stock/list_stock_info"
URL_HISTORY = f"{BASE}/v2/tradingview/history"
# The statements API is served from two hosts. From GitHub-runner IPs ysradarapi frequently
# times out at connect while ysradar (the price host) answers fine, so try ysradar first and
# pin, for the lifetime of the client, whichever host answered.
FIN_REPORT_PATH = "/api/v3/vietstock/financial_statement/report"
FIN_REPORT_HOSTS = ("https://ysradar.yuanta.com.vn", "https://ysradarapi.yuanta.com.vn")
URL_FIN_REPORT = FIN_REPORT_HOSTS[0] + FIN_REPORT_PATH

# ---- HTTP / session timing -------------------------------------------------------
HTTP_TIMEOUT = 30
HTTP_RETRIES = 5
MAX_WORKERS = 8
SESSION_FINAL_AT = time(15, 15)   # bars dated "today" are dropped before this time (ICT)
OVERLAP_DAYS = 15                 # re-fetched each daily run to detect price adjustments
STORM_FAIL_MIN = 15             # inline re-downloads are capped once this many syncs fail ...
STORM_FAIL_PCT = 0.10           # ... or this share of finished syncs fail (API distress).
                                # Deliberately persistent: a short vendor blip must not cap a
                                # whole run; the 20% failure-rate gate is the backstop for blips.
STORM_BACKSTOP_PCT = 0.6        # ... or this share of the universe mismatches (vendor rebase)
ADJUSTMENT_TOL = 1e-4             # relative close mismatch that triggers a full re-download
SAFE_NAME = r"^[A-Za-z0-9_.\-]{1,32}$"

# ---- Prices -----------------------------------------------------------------------
PRICE_UNIT_VND = 1000.0   # history endpoint prices are thousand VND (VIC 51.06); stored close is full VND
BACKFILL_YEARS = 5        # default rebuild window of scripts/backfill_5y_history.py

# ---- Fundamentals (quarterly statements -> EPS / BVPS / shares) --------------------
FUND_REPORTS = ["KQKD", "CDKT"]   # income statement + balance sheet (cash flow / ratios not needed here)
FUND_FLOOR_YEAR = 2014            # oldest statement year to download (5y window + buffer for TTM & point-in-time)
FUND_MAX_BATCHES = 16             # each request returns 5 quarters -> up to 80 quarters of history
FUND_UNIT = 1_000_000             # request unit: statement money values come back in VND million
PAR_VALUE_VND = 10_000            # shares outstanding ~= contributed capital / par value (not in the API)
PUBLISH_LAG_DAYS = {1: 30, 2: 45, 3: 30, 4: 90}   # assumed filing deadline after quarter end (API gives no filing date)
FUND_RECHECK_DAYS = 3             # do not re-request a symbol that already has statements more often than this
MAX_FILING_AGE_DAYS = 400         # a filing older than this no longer feeds P/E, P/B (company stopped reporting)
FUND_STALE_DAYS = 8               # warn when fundamentals.parquet is older than this

# ---- Sector / industry classification ---------------------------------------------
# Layer 1: the repo's own ICB dump (Vietnamese names, level 2 = sector, level 4 = industry).
ICB_FILE = ROOT / "industry.csv"
# Layer 1b: flat symbol -> industry-name fallback.
FLAT_INDUSTRY_FILE = ROOT / "sectors.csv"
# Layer 2: Yuanta sector indexes, for symbols missing from the ICB dump (English names).
SECTOR_INDEX_NAMES = {
    "VNFIN": "Financials", "VNIT": "Information Technology", "VNCOND": "Consumer Discretionary",
    "VNCONS": "Consumer Staples", "VNENE": "Energy", "VNHEAL": "Health Care", "VNIND": "Industrials",
    "VNMAT": "Materials", "VNREAL": "Real Estate", "VNUTI": "Utilities",
}
# Dropdown lenses over the STORED HOSE price history (code -> label). A scope's valuation
# = statistics of its members that have HOSE-listed price rows, so scopes whose members
# are entirely outside SNAPSHOT_EXCHANGES (HNX, UPCOM, HNX30) are omitted: no history is
# stored for them and any number shown would be fabricated. Breadth for all 25 indexes
# (incl. those) lives in the sibling VN_indexes_market_breadth repo.
INDEX_SCOPES = {
    "HOSE": "HOSE",
    "VN30": "VN30", "VN100": "VN100", "VNALL": "VNALL", "VNXALL": "VNXALL", "VNX50": "VNX50",
    "VNMID": "VNMID", "VNSML": "VNSML",
    "VNFIN": "VNFIN", "VNFINLEAD": "VNFINLEAD", "VNFINSELECT": "VNFINSELECT",
    "VNIT": "VNIT", "VNCOND": "VNCOND", "VNCONS": "VNCONS", "VNENE": "VNENE", "VNHEAL": "VNHEAL",
    "VNIND": "VNIND", "VNMAT": "VNMAT", "VNREAL": "VNREAL", "VNUTI": "VNUTI",
    "VNDIAMOND": "VNDIAMOND", "VNSI": "VNSI",
}
UNCLASSIFIED = "Unknown"

# ---- Artifact paths ------------------------------------------------------------------
DATA_DIR = str(DATA)
DAILY_DIR = DATA / "daily"
FUND_FILE = DATA / "fundamentals.parquet"
TICKER_HIST_FILE = DATA / "ticker_history.parquet"
SECTOR_HIST_FILE = DATA / "sector_history.parquet"
STATEMENTS_DIR = DATA / "statements"          # raw KQKD/CDKT statements per symbol (source of truth)
FUND_DERIVED_DIR = DATA / "fundamentals"      # derived per-symbol quarter records (P/E, P/B inputs)
MONITOR_DIR = DATA / "monitor"                # run status / failure diagnostics (JSON)
DOCS_DIR = ROOT / "docs"
INDEX_FILE = DATA / "index_constituents.json"        # scope -> {label, members} refreshed from list_stock_info
INDEX_HIST_FILE = DATA / "index_history.parquet"     # per date per scope aggregates (sector_history shape)
DASHBOARD_FILE = DOCS_DIR / "index.html"
JSON_FILE = DOCS_DIR / "data_latest.json"

# Columns of the daily snapshot CSV / ticker history (order matters for the CSV header).
SNAPSHOT_COLS = ["date", "ticker", "close", "pe", "pb", "sector", "industry", "group",
                 "shares", "eps_ttm", "bvps"]
