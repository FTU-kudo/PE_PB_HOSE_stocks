<!-- README.md -->
# 📊 VN-HOSE P/E & P/B Dashboard 🔍

Automated daily pipeline tracking **Price-to-Earnings (P/E)** and **Price-to-Book (P/B)** ratios
for ~400 stocks on the Ho Chi Minh Stock Exchange (HOSE), published as a self-contained
**GitHub Pages** dashboard — no server, no local setup, run everyday.

**Live dashboard →** [https://ftu-kudo.github.io/PE_PB_HOSE_stocks/](https://ftu-kudo.github.io/PE_PB_HOSE_stocks/)

All market data comes from the public **ysradar** market-data endpoints
(`scripts/config.py` → `BASE` / `URL_*` constants). **No API key and no GitHub secrets are
required.** Everything is stored as parquet / JSON / CSV inside this repository.

---

## Architecture overview

```mermaid
flowchart TD
    subgraph WEEKLY["🔄 Fundamentals Refresh — Mon–Fri 12:00 UTC (incremental)"]
        direction TB
        W1["<b>fetch_fundamentals.py</b>"]
        W2["list_stock_info?exchange=HSX,HNX,UPCOM\n→ ~1500 tickers stored\nICB sector / industry from local CSVs"]
        W3["financial_statement report API\nKQKD + CDKT, 5-quarter windows\nwalked back to FUND_FLOOR_YEAR\n→ data/statements/<TICKER>.json"]
        W4["TTM EPS = 4 consecutive quarters\nBVPS = latest equity / shares\nshares = contributed capital / 10,000\n→ data/fundamentals.parquet"]
        W1 --> W2 --> W3 --> W4
    end

    subgraph DAILY["📊 Daily Pipeline — Mon–Fri 09:05 UTC (16:05 ICT)"]
        direction TB
        D1["<b>daily_compute.py</b>"]
        D2["tradingview history endpoint\nincremental per-ticker sync\n(close in thousand VND → full VND)"]
        D3["PE = close / eps_ttm\nPB = close / bvps\nOutlier filter: PE 0.5–150 · PB 0.1–30"]
        D4["Sector aggregation\nmedian · mean · IQR · market-cap weighted\nVingroup Ecosystem isolated"]
        D5[("data/ticker_history.parquet\ndata/sector_history.parquet\ndata/daily/pe_pb_YYYY-MM-DD.csv")]
        D1 --> D2 --> D3 --> D4 --> D5
    end

    subgraph DASH["🌐 GitHub Pages"]
        P["<b>build_dashboard.py</b>\ndocs/index.html · docs/index-vi.html\ndocs/data_latest.json · docs/data_latest_vi.json"]
    end

    W4 -- "cached EPS / BVPS\n(refreshed daily)" --> D3
    D5 --> P
```

---

## Does the price feed provide daily P/E & P/B?

**No.** The charting history endpoint returns OHLCV only. We pull each company's quarterly
statements (income statement `KQKD` + balance sheet `CDKT`) ourselves and compute

* `eps_ttm` = sum of the four most recent consecutive quarters' parent-company net profit ÷ shares
* `bvps` = latest parent-company equity ÷ shares
* `PE = close / eps_ttm` (only when TTM earnings are positive), `PB = close / bvps` (only when equity is positive)

so we control every denominator, and a point-in-time rebuild
(`scripts/recompute_point_in_time_history.py`) can restate history using only filings that were
publicly available on each past day (no look-ahead).

---

## Special group — Vingroup Ecosystem

`VIC`, `VHM`, `VRE`, `VPL` are assigned to the **"Vingroup Ecosystem"** group
regardless of their ICB sector. They get their own dashboard card and are
excluded from their underlying sector's median to prevent distortion
(Vinhomes alone can move the Real Estate sector P/B by ±0.5x).

Edit `scripts/config.py` to change the group:

```python
VINGROUP_TICKERS = ["VIC", "VHM", "VRE", "VPL"]
VINGROUP_GROUP   = "Vingroup Ecosystem"
```

---

## Repository structure

```
.
├── .github/
│   └── workflows/
│       ├── daily_pe_pb.yml             # Mon–Fri 09:05 UTC (16:05 ICT)
│       ├── fundamentals_refresh.yml    # Mon–Fri 12:00 UTC, incremental
│       ├── backfill_history.yml        # manual: 5-year history rebuild
│       └── deploy_pages.yml            # publishes docs/ to GitHub Pages
│
├── scripts/
│   ├── config.py                       # all constants + endpoint URLs in one place
│   ├── yuanta_api.py                   # HTTP client: retries, rate limit, HTML-challenge hops, history paging
│   ├── fundamentals_api.py             # statement endpoints: report windows, walk-back, quarter maths
│   ├── statements.py                   # report JSON → tidy rows; per-ticker statement store
│   ├── field_map.py                    # line-item matching (English labels first, Vietnamese fallback)
│   ├── classification.py               # ICB sector / industry / group from local CSVs
│   ├── metrics.py                      # TTM EPS, P/E, P/B, guardrails, sector aggregation
│   ├── store.py                        # parquet / JSON IO with change detection
│   ├── fetch_fundamentals.py           # daily: universe → statements → derived JSON → parquet
│   ├── daily_compute.py                # daily: close → PE/PB → sector agg → history
│   ├── index_scope.py                  # daily: index membership → per-scope PE/PB history
│   ├── backfill_5y_history.py          # manual: full-window history rebuild
│   ├── recompute_point_in_time_history.py  # manual: no-look-ahead restatement of history
│   ├── probe.py                        # connectivity probe for every endpoint (run first when a job fails)
│   ├── generate_summary.py             # markdown summary of fundamentals coverage
│   └── build_dashboard.py              # daily: parquet → docs/ (EN + VI dashboards)
│
├── tests/                              # pytest suite — no network needed
│
├── data/
│   ├── fundamentals.parquet            # EPS, BVPS, shares, sector per ticker (daily; + exchange column)
│   ├── ticker_history.parquet          # daily PE/PB per ticker  (appended)
│   ├── sector_history.parquet          # daily sector aggregates (appended)
│   ├── index_constituents.json         # index scope membership (refreshed from the API)
│   ├── index_history.parquet           # daily per-scope aggregates for the dashboard dropdown
│   ├── daily/
│   │   └── pe_pb_YYYY-MM-DD.csv        # human-readable daily snapshot
│   ├── statements/                     # raw quarterly statement JSON per ticker (created at runtime)
│   ├── fundamentals/                   # derived per-ticker JSON (TTM series) (created at runtime)
│   └── monitor/                        # job status JSON written by each workflow
│
├── docs/
│   ├── index.html · index-vi.html      # GitHub Pages dashboards (rebuilt daily)
│   └── data_latest.json · data_latest_vi.json
│
├── industry.csv · sectors.csv          # ICB classification reference data
├── requirements.txt
├── .gitignore
└── README.md
```

---

## Data sources

| Data | Endpoint / file | Frequency | Script |
|------|-----------------|-----------|--------|
| Ticker universe | `GET {BASE}/api/v3/market_data/price_board/stock/list_stock_info?exchange=HSX\|HNX\|UPCOM` | Daily | `fetch_fundamentals.py` |
| Index membership | `GET {BASE}/api/v3/market_data/price_board/stock/list_stock_info?index_code=VN30…` | Daily | `index_scope.py` |
| Sector / ICB group | local `industry.csv` (+ sector-index lookup fallback) | Daily | `classification.py` |
| Quarterly statements | `GET https://ysradar.yuanta.com.vn` or `…ysradarapi…/api/v3/vietstock/financial_statement/report` (`KQKD`, `CDKT`); host with fallback — ysradar first, because ysradarapi often times out from CI IPs | Daily | `statements.py` |
| Shares outstanding | contributed-capital line inside the balance sheet | Daily | `fetch_fundamentals.py` |

**Coverage:** statements and derived fundamentals are stored for all three markets
(~1500 tickers, `fundamentals.parquet` carries an `exchange` column), while the daily
price sync, `data/ticker_history.parquet`, `data/sector_history.parquet` and both
dashboards stay **HOSE-only** (`config.SNAPSHOT_EXCHANGES = {"HSX"}`). Non-HOSE stocks
without an `industry.csv` entry are labelled `Unclassified`.

**Index scopes:** `index_scope.py` builds a P/E & P/B lens for the 22 index scopes whose
members have HOSE-listed price history (`config.INDEX_SCOPES`). HNX, UPCOM and HNX30 are
deliberately absent: no price history is stored for their members, so any valuation number
would be fabricated — breadth (MA / RSI / composite) for all 25 indexes including those
lives in the sibling market-breadth tracker. A scope refresh that fails keeps the previous
membership, and the dashboard dropdown simply disappears until the first successful run.

**Adjustment storms:** inline full re-downloads are cheap — a corporate-action month
mismatches ~25% of the universe and finishes in seconds — so the daily job caps them on
*API distress*, not on the mismatch count: once syncs fail faster than `max(STORM_FAIL_MIN,
STORM_FAIL_PCT x done)` the inline re-downloads stop (backstop: >`STORM_BACKSTOP_PCT` of
the universe mismatching, i.e. a vendor-wide rebase). Capped runs mark the rest
`needs_backfill`, exit 3 and point at `scripts/backfill_5y_history.py` (paced, single
writer). The first mismatching tickers' overlap ratios are committed to
`data/monitor/daily_status.json` (`adjusted_samples`), so any restatement is diagnosable
from the repo without reading logs: `min=0` means only some overlap dates moved (a split
or bonus-share date inside the window), a constant shift means a re-adjusted series, and
`stored_nonpositive=N` marks legacy 0-VND placeholders from the pre-migration vnstock store.
Legacy non-positive rows and provably corrupt stored series (an internal >20x overnight jump
such as VPG's `1,000 → 990,000` unit flip, or a stored close that contradicts the price board's
full-VND `RefP` while the fresh history matches it) are automatically repaired by one full
re-download. A ~1000x mismatch is refused only when the stored series is clean and agrees with
`RefP` — i.e. the *fresh* feed flipped units — so good history is never overwritten by a bad feed.

**Statement vendor errors:** `error_code 1005` ("Financial report not found") is empty history,
not a failure. When an older 5-quarter window fails with a vendor SQL error (`error_code 5001`,
`pyodbc.IntegrityError` on 2021Q3/2022Q4 for ~20 tickers), `walk_back` keeps all newer quarters
already downloaded instead of failing the whole stock. Partial fundamentals/backfill runs still
commit every file that succeeded before marking the workflow run red.

**Financial-sector statements:** banks, securities and insurance companies build their
KQKD/CDKT differently from non-financial firms — banks use the Circular-49 balance sheet
("Vốn và các quỹ / Capital and Reserves" instead of a "Vốn chủ sở hữu" line), securities
post the share count as "Cổ phiếu phổ thông / Common stock", insurers truncate the
parent-company label mid-word. One field map serves all layouts (English labels first,
Vietnamese fallback; vendor typos are part of the matching contract) and
`tests/test_field_map.py` pins the exact vendor labels per layout. The whole derivation
chain was cross-checked quarter-by-quarter against the sibling tracker's stored
statements for 13 tickers spanning all four layouts (VCB·TCB·ACB·VPB·MBB · SSI·VCI·MBS ·
BVH · HPG·VIC·FPT·VNM): bit-identical.
| Daily close price | `GET {BASE}/v2/tradingview/history` (thousand VND, vendor-adjusted) | Daily | `daily_compute.py` |

Prices are returned in **thousand VND** and are dividend/bonus-share adjusted by the vendor.
The adjustment scales every bar of a ticker equally, so P/E and P/B ratios are unaffected;
the stored `close` column is converted to full VND (`PRICE_UNIT_VND`).

---

## Outlier filter thresholds

| Ratio | Min | Max | What happens outside range |
|-------|-----|-----|----------------------------|
| P/E   | 0.5 | 150 | → `NaN` (loss-making or extreme outlier excluded from medians) |
| P/B   | 0.1 | 30  | → `NaN` (near-zero or negative book value excluded) |

Values are set to `NaN`, not capped, so sector medians are never skewed by outliers.

---

## Dashboard sections

| Section | Description |
|---------|-------------|
| **Market summary** | HOSE weighted/median P/E & P/B with a change badge vs the previous stored session |
| **Index valuation** | Dropdown over 22 index scopes (HOSE, VN30, VN100, …): weighted & median P/E/P/B, member count, p25–p75, trend |
| **Vingroup Ecosystem** | VIC · VHM · VRE · VPL individual close / P/E / P/B |
| **Market Valuation** | VN-Index weighted P/E & P/B, plus "excluded" variants after removing chosen sectors |
| **Sector bars** | Weighted and median P/E & P/B, horizontal, colour-coded |
| **Sector Trend** | Weighted/median P/E & P/B per sector over 5Y/3Y/1Y/YTD/3M |
| **All HOSE stocks** | Sortable / filterable table — ~400 rows, inline P/E and P/B data bars |

Both dashboards are generated from one template (`scripts/build_dashboard.py` →
`get_dashboard_html()`): `index.html` is English, `index-vi.html` is Vietnamese. Every
label — section titles, chart legends, axis titles, table headers, tooltips, empty states —
comes from the `UI_STR` dictionary, and the build **fails** if any `__TOKEN__` is left
unfilled, so a half-translated page cannot ship.

### Chart interaction

- **Shared crosshair tooltip** on every line chart (`mode: index`, `intersect: false`): one
  vertical guideline, one box, the date on top and every visible series sorted by value at
  2 decimals.
- **Focus dimming**: hovering a legend entry or a selected-sector chip thickens that line and
  dims the rest.
- **Sector selection**: a searchable multi-select with removable chips replaces the wall of
  pill buttons; *Select all*, *Deselect all* and *VN-Index only* stay as quick actions.
- **Dual axes**: P/E (left) carries a gradient area fill, P/B (right) is drawn as a solid
  line on the Market Valuation chart and dashed on the Index chart; each axis is tinted to
  its metric and labelled (`left axis` / `right axis`).
- **Sticky table**: the header row and the ticker column stay pinned while scrolling.
- Times and dates on the page are shown in **Vietnam time** (`Asia/Ho_Chi_Minh`), with the
  weekday spelled out in the page's language.

---

## Setup

### 1 — Clone the repo

```bash
git clone https://github.com/FTU-kudo/PE_PB_HOSE_stocks.git
cd PE_PB_HOSE_stocks
```

### 2 — No secrets to configure

The data endpoints are public: **no API key, no GitHub secrets, no `.env` file.**
If a data-vendor API-key secret from the previous setup still exists under *Settings →
Secrets and variables → Actions*, it can be deleted.

### 3 — Publish the dashboard (GitHub Pages and/or Vercel)

**Option A — GitHub Pages (built in):**
**Settings → Pages → Source: GitHub Actions**
*(We use a custom workflow `.github/workflows/deploy_pages.yml` with a 30-minute timeout instead of the default branch deploy).*

**Option B — Vercel (already connected to this repo):**
The Vercel project `kudos2/pe-pb-hose-stocks` already deploys `main` automatically from the
prebuilt static `docs/` folder (no `vercel.json` is used, so Vercel dashboard settings stay the
single source of truth). Every daily P/E & P/B push to `main` updates both GitHub Pages and Vercel.
If you ever re-create the Vercel project: Framework Preset = **Other**, **Root Directory = `docs`**
(or Root Directory = repo root with Build Command empty and Output Directory = `docs`), no
environment variables. Do not add a root `vercel.json` with a `buildCommand` on top of dashboard
output overrides — Vercel rejects that combination.

### 4 — Manual runs (which workflow updates Vercel, and in what order)

There is **no separate Vercel workflow**: any workflow that pushes updated `docs/` to `main`
triggers both GitHub Pages and Vercel automatically (~30–60 s after the push).

1. **Fast daily refresh (~2–5 min)** — latest closes + P/E & P/B from cached fundamentals:
   `Actions → 📊 Daily P/E & P/B Update → Run workflow` on `main` (leave `force_run = false`;
   set `true` only to force-rebuild the current session and `docs/`).
2. **Fresh statements + P/E & P/B (first run ~1–4 h, later runs minutes)**:
   `Actions → 🔄 Fundamentals Refresh → Run workflow` on `main`
   (`mode = incremental`, `publish_dashboard = true`). The first run on an empty
   `data/statements/` folder automatically walks full history. With `publish_dashboard = true`
   (default) it then syncs closes, recomputes P/E & P/B — including on weekends/holidays when
   there is no new price bar but `fundamentals.parquet` changed — updates index scopes, builds
   `docs/`, and pushes once. Set `publish_dashboard = false` only when testing with `symbols`/`limit`.
3. **Full 5-year point-in-time history rebuild (optional, once after a big statement refresh)**:
   `Actions → 📜 Rebuild price history → Run workflow` on `main`. Re-downloads 5y OHLCV,
   recomputes no-look-ahead sector & index-scope history from stored statements, builds `docs/`,
   and pushes.

Run them one at a time (they share the `market-data-update` concurrency lock, so a second run
queues safely behind the first). Note: `daily_compute.py` always publishes the full HOSE universe;
`symbols`/`limit` only restrict which tickers' statements are re-fetched.
From Monday onward everything runs on schedule automatically.

---

## Local development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python -m pytest tests -q             # full test suite, no network needed

python -m scripts.probe               # endpoint connectivity probe — run this first when a job fails
python scripts/fetch_fundamentals.py  # ~30–60 min first run, then incremental (~10 min)
python scripts/daily_compute.py       # ~3 min, run after market close
python scripts/build_dashboard.py     # instant

open docs/index.html
```

Useful flags (all scripts accept `--symbols`, `--limit`, `--workers` where relevant):

```bash
python scripts/fetch_fundamentals.py --limit 20          # trial run on 20 tickers
python scripts/fetch_fundamentals.py --rebuild-only      # re-derive JSON + parquet from stored statements (no API calls)
python scripts/backfill_5y_history.py --start 2024-01-01 # narrower window
python scripts/recompute_point_in_time_history.py        # strict no-look-ahead restatement
```

Each job writes a status file to `data/monitor/` (`probe_status.json`, `daily_status.json`,
`fundamentals_status.json`, `index_status.json`, `backfill_status.json`, `point_in_time_status.json`)
which is committed by the workflow — even when a probe or collector step fails — so every run is
diagnosable from the repo and the job summary alone.

---

## Extending the pipeline

| Goal | How |
|------|-----|
| **Telegram alert** | Add a post-build step in `daily_pe_pb.yml` that sends the sector summary table (`python scripts/generate_summary.py` already produces markdown) |
| **Google Sheets export** | Add `gspread` to requirements; write `data_latest.json` into a named sheet after dashboard build |
| **New ratio (e.g. EV/EBITDA)** | Add the line-item pattern in `scripts/field_map.py`, derive it in `scripts/metrics.py`, extend `SNAPSHOT_COLS` in `scripts/config.py` |
