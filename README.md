# HAGIP A1 – PV Energy Monitor

Interactive dashboard for a 3 kWp residential photovoltaic system in Belgium.
The pipeline ingests three raw data sources, assembles a unified 15-minute time series, and serves it through a Dash web application.

---

## Repository layout

```
hagip/
├── process_data.py          # Data pipeline  (run first)
├── app.py                   # Dashboard      (run second)
├── data/
│   └── merged_15min.parquet # Output of process_data.py
├── PV_data/
│   └── sunnyportal_YYYY-MM-DD.csv   # SMA SunnyPortal exports (one file/day)
└── smartmeter_data/
    ├── hourly/              # Fluvius JSON exports (one file/month)
    └── 541456700004361666_1SAG1100249031.csv   # Fluvius annual CSV
```

---

## Data sources

### 1. Smart meter – JSON (hourly)
- **Location:** `smartmeter_data/hourly/*.json`
- **Format:** Fluvius API export; UTC-aware ISO-8601 timestamps (`MeasureDateTime`).
- **Resolution:** 15 minutes (timestamps mark the *end* of each interval).
- **Channels used:**
  - `ReadingTypeId 1.8.0` – total grid import (kWh)
  - `ReadingTypeId 2.8.0` – total grid export (kWh)
- **Coverage:** 2021-12-31 → 2026-01-05

### 2. Smart meter – annual CSV
- **Location:** `smartmeter_data/541456700004361666_1SAG1100249031.csv`
- **Format:** Belgian Fluvius annual report; semicolon-separated; latin-1 encoding; date format `DD-MM-YY`.
- **Resolution:** 15 minutes (timestamps mark the *end* of each interval).
- **Channels used:** "Prélèvement Total" (import) and "Injection Total" (export).
- **Coverage:** 2025-04-12 → 2026-04-14

### 3. PV inverter – SunnyPortal CSV
- **Location:** `PV_data/sunnyportal_YYYY-MM-DD.csv`
- **Format:** SMA SunnyPortal daily export; German-style decimal comma; power in Watts; custom time format `HH.MM AM/PM`.
- **Resolution:** varies – 5-minute on most days, 15-minute on some days.
- **Timezone:** Europe/Berlin (identical to Europe/Brussels for DST purposes).
- **Coverage:** 2024-04-13 (isolated test day) + 2024-06-20 → 2026-04-12

---

## Data processing (`process_data.py`)

Run order and key steps:

1. **Load smart meter JSON**
   - Parses all `hourly/*.json` files.
   - Filters to channels 1.8.0 and 2.8.0.
   - Handles `None` consumption values (treated as zero).
   - Converts timestamps to UTC using `tz_convert("UTC")`.

2. **Load smart meter CSV**
   - Reads the annual Fluvius CSV (latin-1, semicolons, DD-MM-YY dates).
   - Localises timestamps to `Europe/Brussels` in bulk using `DatetimeIndex.tz_localize()` with `ambiguous="infer"` to handle the autumn DST transition; falls back to `ambiguous=False` on failure.
   - Converts to UTC.

3. **Merge smart meter sources**
   - The JSON covers the older period; the CSV covers a more recent window with some overlap.
   - The JSON is used up to the start date of the CSV; the CSV is used from that date onwards.
   - The two halves are concatenated, and duplicate timestamps (overlap zone) are de-duplicated.

4. **Load PV data**
   - Reads every `sunnyportal_*.csv` file.
   - Converts the proprietary `HH.MM AM/PM` time column to standard timestamps.
   - Localises per-day to `Europe/Berlin` using bulk `DatetimeIndex.tz_localize()` with `ambiguous="infer", nonexistent="shift_forward"` to handle DST gaps.
   - Resamples to a uniform **15-minute, right-labelled** grid using `resample("15min", closed="right", label="right").mean()` (handles both 5-min and 15-min source resolutions).
   - Converts average power (W) to energy per slot: `kWh = W_avg × 0.25 / 1000`.

5. **Merge and save**
   - Outer-joins smart meter and PV data on the UTC index.
   - Reindexes onto a gapless 15-minute UTC grid spanning the full dataset range.
   - Derives two additional columns:
     - `self_consumption_kwh = clip(pv_kwh − grid_export_kwh, 0)` – PV energy used on-site.
     - `demand_kwh = grid_import_kwh + self_consumption_kwh` – reconstructed total household demand.
   - Saves to `data/merged_15min.parquet` (UTC index, ~150 k rows).

### Data quality notes

| Column | NaN % | Reason |
|--------|-------|--------|
| `grid_import_kwh` | ~0 % | Smart meter covers entire period |
| `grid_export_kwh` | ~0 % | Smart meter covers entire period |
| `pv_kwh` | ~58 % | PV system installed mid-2024 only; nights also NaN |
| `self_consumption_kwh` | ~58 % | Derived from PV; NaN before PV installation |
| `demand_kwh` | ~0 % | Before PV: demand = grid import; after: sum |

Pre-PV period (before 2024-06-20): `pv_kwh` and `self_consumption_kwh` are NaN.
Post-PV period, night slots: `pv_kwh` is 0 (no generation), not NaN.

### Demand reconstruction

`demand_kwh` is reconstructed from two directly-measured quantities:

```
self_consumption_kwh = clip(pv_kwh − grid_export_kwh, 0)   # PV consumed on-site
demand_kwh           = grid_import_kwh + self_consumption_kwh
```

This is mathematically exact (energy balance): demand is whatever came from the grid plus whatever the PV system produced and consumed locally.

**Pre-PV period (before 2024-06-20):** No PV system existed.
`self_consumption_kwh` is NaN, so `demand_kwh = grid_import_kwh` exactly.
This is the true demand — not an estimate — because the household had no local generation.

**Consequence for SCR / SSR:** For periods without PV data, both ratios are undefined and display *N/A* in the dashboard.
The dashboard shows reference SCR / SSR values computed from 2025 (the first complete year of PV operation) as an indicative comparison.
These reference values are computed dynamically at dashboard startup from the parquet file.

### DST handling

DST transition days have fewer (spring, 92 slots) or more (autumn, 100 slots) than the usual 96 fifteen-minute intervals per day. The "complete day" detector in `app.py` uses a threshold of ≥ 90 valid readings rather than exactly 96 to correctly classify DST transition days as complete.

---

## Dashboard (`app.py`)

### Features

- **Four time scales:** all data (monthly bars), year (daily bars), month (hourly bars), day (15-min average power in kW).
- **Only complete periods are selectable:** a day is considered complete if it has ≥ 90 valid grid readings; a month requires all calendar days to be complete; a year requires all 12 months.
- **Chart layout:**
  - *Positive axis:* stacked bars – green (self-consumed PV) + blue (grid import) = total demand; golden-yellow line = PV generation.
  - *Negative axis:* red bars = grid export to network.
- **KPI cards** for the selected period: PV generation, total demand, grid import, grid export, SCR and SSR.
- **SCR** (Self-Consumption Ratio) = self-consumed PV / total PV generated — what fraction of your solar was used on-site rather than exported.
- **SSR** (Self-Sufficiency Ratio) = self-consumed PV / total demand — what fraction of your total electricity demand was covered by the PV system.
- When a period has no PV data (see below), SCR and SSR display **N/A** and an information banner shows reference values derived from 2025 (the first complete year with PV) as indicative estimates.

### Technology stack

| Package | Version |
|---------|---------|
| Python | 3.11 |
| pandas | 3.x |
| pyarrow | 23.x |
| plotly | 6.x |
| dash | 4.x |
| dash-bootstrap-components | 2.x |

---

## How to run

### Prerequisites

All dependencies are in the `data_processing` conda environment:

```bash
conda activate data_processing
# If packages are missing:
pip install dash dash-bootstrap-components pyarrow plotly pandas
```

### Step 1 – Build the parquet file

Run once (or whenever new data files are added):

```bash
conda run -n data_processing python process_data.py
```

Expected output:

```
Smart meter JSON : 115,664 rows
Smart meter CSV  :  35,228 rows
PV data          :  69,984 rows
Saved data/merged_15min.parquet  (150,236 rows × 5 columns)
```

### Step 2 – Launch the dashboard

```bash
conda run -n data_processing python app.py
```

Then open **http://localhost:8050** in a browser.

---

## Adding new data

| Source | Action |
|--------|--------|
| New PV day | Drop the new `sunnyportal_YYYY-MM-DD.csv` into `PV_data/` |
| New smart meter JSON | Drop the new monthly JSON into `smartmeter_data/hourly/` |
| Updated annual CSV | Replace `smartmeter_data/541456700004361666_1SAG1100249031.csv` |

After adding files, re-run `process_data.py` to regenerate the parquet, then restart `app.py`.
