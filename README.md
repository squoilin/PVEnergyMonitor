# PV Energy Monitor

An interactive web dashboard for analysing residential photovoltaic systems.
Point it at any pre-processed dataset and it will render PV generation, household demand and self-consumption across four time scales, from individual days up to a full multi-year overview.

---

## Repository layout

```
PVEnergyMonitor/
├── app.py                          # Dashboard (run this)
├── process_data.py                 # Example data-preparation pipeline (HAGIP A1)
├── data/
│   ├── merged_15min.csv            # Example dataset – HAGIP A1 (Belgium, 3 kWp)
│   └── pv_manon_merged_30min.csv   # Example dataset – PV Manon (France, ~3 kWp)
├── PV_data/                        # Raw SunnyPortal exports used by process_data.py
└── smartmeter_data/                # Raw smart-meter exports used by process_data.py
```

---

## Quick start

### Prerequisites

```bash
pip install dash dash-bootstrap-components pyarrow plotly pandas
```

Or with conda:

```bash
conda activate data_processing
```

### Launch with a built-in example dataset

```bash
# HAGIP A1 dataset (default)
python app.py

# PV Manon dataset
python app.py \
    --data-file data/pv_manon_merged_30min.csv \
    --title "Solar PV Monitor - PV Manon" \
    --subtitle "Enercoop + SunnyPortal data"
```

Then open **http://localhost:8050** in a browser.

### Launch with your own dataset

```bash
python app.py \
    --data-file /path/to/your_data.csv \
    --title "My PV System" \
    --subtitle "Optional subtitle"
```

A `.parquet` file can also be supplied; the format is auto-detected from the file extension.

---

## Expected data format

The dashboard reads any **CSV or Parquet** file with a UTC-aware datetime index and the five columns below.
Time resolution can be anything from 5 minutes to 1 hour; the dashboard resamples internally to 15-minute slots.

| Column | Unit | Description |
|--------|------|-------------|
| *(index)* | UTC datetime | Timestamp of the *end* of each interval |
| `grid_import_kwh` | kWh | Energy imported from the grid during the interval |
| `grid_export_kwh` | kWh | Energy exported to the grid during the interval |
| `pv_kwh` | kWh | PV generation during the interval (`NaN` before PV installation) |
| `self_consumption_kwh` | kWh | PV energy consumed on-site (`NaN` when PV unavailable) |
| `demand_kwh` | kWh | Total household demand during the interval |

### Derived quantities

The last two columns are computed from directly measured values:

```
self_consumption_kwh = clip(pv_kwh - grid_export_kwh, 0)
demand_kwh           = grid_import_kwh + self_consumption_kwh
```

Periods without a PV system: `pv_kwh` and `self_consumption_kwh` are `NaN`;
`demand_kwh` reduces to `grid_import_kwh`.

---

## Dashboard features

- **Four time scales:** full dataset (monthly bars), year (daily bars), month (hourly bars), day (15-min average power in kW).
- **Only complete periods are selectable:** a day requires >= 90 valid grid readings (handles DST transitions); a month requires all calendar days to be complete; a year requires all 12 months.
- **Chart layout:**
  - *Positive axis:* stacked bars – green (self-consumed PV) + blue (grid import) = total demand; golden-yellow line = PV generation.
  - *Negative axis:* red bars = grid export to network.
- **KPI cards** for the selected period: PV generation, total demand, grid import, grid export, **SCR** and **SSR**.
  - **SCR** (Self-Consumption Ratio) = self-consumed PV / total PV generated — fraction of solar energy used on-site rather than exported.
  - **SSR** (Self-Sufficiency Ratio) = self-consumed PV / total demand — fraction of total electricity demand covered by the PV system.
- When SCR/SSR are undefined (no PV data), an information banner shows reference values from the first complete year of PV operation.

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

## Preparing your own data with `process_data.py`

`process_data.py` is a ready-to-use example pipeline that builds `data/merged_15min.csv` from three
raw sources specific to the **HAGIP A1** household (Belgium). It illustrates the kind of processing
needed to turn heterogeneous raw exports into the standard format accepted by the dashboard.

### Raw data sources (HAGIP A1)

#### 1. Smart meter – JSON (hourly)
- **Location:** `smartmeter_data/hourly/*.json`
- **Format:** Fluvius API export; UTC-aware ISO-8601 timestamps (`MeasureDateTime`).
- **Resolution:** 15 minutes (timestamps mark the *end* of each interval).
- **Channels used:**
  - `ReadingTypeId 1.8.0` – total grid import (kWh)
  - `ReadingTypeId 2.8.0` – total grid export (kWh)
- **Coverage:** 2021-12-31 to 2026-01-05

#### 2. Smart meter – annual CSV
- **Location:** `smartmeter_data/541456700004361666_1SAG1100249031.csv`
- **Format:** Belgian Fluvius annual report; semicolon-separated; latin-1 encoding; date format `DD-MM-YY`.
- **Resolution:** 15 minutes (timestamps mark the *end* of each interval).
- **Channels used:** "Prelevement Total" (import) and "Injection Total" (export).
- **Coverage:** 2025-04-12 to present

#### 3. PV inverter – SunnyPortal CSV
- **Location:** `PV_data/sunnyportal_YYYY-MM-DD.csv`
- **Format:** SMA SunnyPortal daily export; German-style decimal comma; power in Watts; custom time format `HH.MM AM/PM`.
- **Resolution:** varies – 5-minute on most days, 15-minute on some days.
- **Timezone:** Europe/Berlin (identical to Europe/Brussels for DST purposes).
- **Coverage:** 2024-04-13 (isolated test day) + 2024-06-20 to present

### Processing steps

1. **Load smart meter JSON** – parse all `hourly/*.json`, filter to channels 1.8.0 and 2.8.0, convert to UTC.

2. **Load smart meter CSV** – parse the annual Fluvius CSV (latin-1, semicolons, `DD-MM-YY` dates),
   localise to `Europe/Brussels` with `ambiguous="infer"` for DST, convert to UTC.

3. **Merge smart meter sources** – join the JSON (older period) and CSV (recent period) on the UTC
   index; de-duplicate the overlap.

4. **Load PV data** – parse every `sunnyportal_*.csv`, convert proprietary timestamps to UTC,
   resample to a uniform **15-minute right-labelled** grid, convert average power (W) to energy
   (`kWh = W_avg * 0.25 / 1000`).

5. **Merge and save** – outer-join smart meter and PV data; reindex onto a gapless 15-minute UTC
   grid; derive `self_consumption_kwh` and `demand_kwh`; save to `data/merged_15min.csv`
   (and optionally `.parquet`).

### Running the pipeline

```bash
python process_data.py
```

Expected output:

```
Smart meter JSON : 115,664 rows
Smart meter CSV  :  35,228 rows
PV data          :  69,984 rows
Saved data/merged_15min.parquet  (150,236 rows x 5 columns)
```

### Adding new raw data

| Source | Action |
|--------|--------|
| New PV day | Drop the new `sunnyportal_YYYY-MM-DD.csv` into `PV_data/` |
| New smart meter JSON | Drop the new monthly JSON into `smartmeter_data/hourly/` |
| Updated annual CSV | Replace the existing CSV in `smartmeter_data/` |

After adding files, re-run `process_data.py`, then restart `app.py`.

### DST handling note

DST transition days have fewer (spring, 92 slots) or more (autumn, 100 slots) than the usual 96
fifteen-minute intervals per day. The "complete day" detector uses a threshold of >= 90 valid
readings rather than exactly 96 to correctly classify DST transition days as complete.

---

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.
