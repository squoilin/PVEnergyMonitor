#!/usr/bin/env python3
"""
app.py - Interactive dashboard for PV system monitoring.

Usage:
    # Default (hagip, CSV):
    conda run -n data_processing python app.py

    # Explicit parquet (backward-compatible, faster load):
    conda run -n data_processing python app.py --parquet

    # Custom data file (CSV or parquet, format auto-detected from extension):
    conda run -n data_processing python app.py \\
        --data-file /path/to/pv_manon_merged_30min.csv \\
        --title "PV Manon" --subtitle "Enercoop + SunnyPortal data"

    then open http://localhost:8050

The dashboard shows:
  Positive axis: PV generation (line), self-consumed PV + grid import (stacked bars = demand)
  Negative axis: grid export to grid (bars)
  KPIs: SCR and SSR for the selected period

Non-15-min source data (e.g. 30-min) is automatically upsampled to 15-min by
distributing energy evenly across the finer slots.
"""

import argparse
import calendar
import math
import sys
from collections import Counter
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import dash
import dash_bootstrap_components as dbc
from dash import dcc, html, Input, Output, callback

# ---------------------------------------------------------------------------
# CLI arguments
# ---------------------------------------------------------------------------
_parser = argparse.ArgumentParser(description="PV monitoring dashboard")
_parser.add_argument(
    "--data-file", default=None,
    help="Path to data file (.csv or .parquet). Overrides --parquet.",
)
_parser.add_argument(
    "--parquet", action="store_true",
    help="Load data/merged_15min.parquet instead of the default CSV.",
)
_parser.add_argument(
    "--title", default="Solar PV Monitor - HAGIP A1",
    help="Main dashboard title.",
)
_parser.add_argument(
    "--subtitle", default="3 kWp system  |  smart-meter + SMA SunnyPortal data",
    help="Dashboard subtitle shown below the title.",
)
# parse_known_args so Dash's own reloader flags don't cause errors
_args, _ = _parser.parse_known_args()

# Resolve data file path
_BASE = Path(__file__).parent
if _args.data_file is not None:
    DATA_FILE = Path(_args.data_file)
elif _args.parquet:
    DATA_FILE = _BASE / "data" / "merged_15min.parquet"
else:
    DATA_FILE = _BASE / "data" / "merged_15min.csv"

DASHBOARD_TITLE    = _args.title
DASHBOARD_SUBTITLE = _args.subtitle

LOCAL_TZ  = "Europe/Brussels"
PORT      = 8050

C = {
    "pv":          "#e8a000",   # amber          - PV generation
    "self_cons":   "#1a9e52",   # green          - self-consumed PV
    "grid_import": "#2e78c8",   # blue           - grid import
    "grid_export": "#e03040",   # red            - grid export
    "bg":          "#f4f6f9",
    "card_bg":     "#ffffff",
    "panel_bg":    "#ffffff",
    "text":        "#1a1a2e",
    "subtext":     "#666688",
    "border":      "#d0d4e0",
}

# ---------------------------------------------------------------------------
# Load data at startup
# ---------------------------------------------------------------------------
print(f"Loading dataset from {DATA_FILE} ...", end="", flush=True)
if DATA_FILE.suffix.lower() == ".parquet":
    _DF_UTC = pd.read_parquet(DATA_FILE)
else:
    _DF_UTC = pd.read_csv(DATA_FILE, index_col=0, parse_dates=True)
    # Ensure UTC-aware index
    if _DF_UTC.index.tz is None:
        _DF_UTC.index = pd.to_datetime(_DF_UTC.index, utc=True)
    else:
        _DF_UTC.index = _DF_UTC.index.tz_convert("UTC")

# Auto-detect and normalise to 15-min resolution
if len(_DF_UTC) > 1:
    _detected_min = int(
        (_DF_UTC.index[1] - _DF_UTC.index[0]).total_seconds() / 60
    )
else:
    _detected_min = 15

if _detected_min > 15 and _detected_min % 15 == 0:
    _factor = _detected_min // 15
    print(f" [upsampling {_detected_min}→15 min ×{_factor}]", end="", flush=True)
    # Forward-fill then divide: distributes energy evenly over finer slots
    _DF_UTC = _DF_UTC.resample("15min").ffill().div(_factor)

DF = _DF_UTC.copy()
DF.index = _DF_UTC.index.tz_convert(LOCAL_TZ)
print(f" {len(DF):,} rows  ({DF.index.min().date()} -> {DF.index.max().date()})")


# ---------------------------------------------------------------------------
# Complete-period detection
# ---------------------------------------------------------------------------

def _find_complete_days(df):
    """Return DatetimeIndex of local days with >= 90 valid grid readings."""
    counts = df["grid_import_kwh"].notna().resample("D").sum()
    return counts[counts >= 90].index


def _find_complete_months(complete_days):
    """Return list of (year, month) where every calendar day is complete."""
    if len(complete_days) == 0:
        return []
    s = pd.Series(1, index=complete_days)
    result = []
    for (y, m), grp in s.groupby([s.index.year, s.index.month]):
        _, n_days = calendar.monthrange(int(y), int(m))
        if len(grp) >= n_days:
            result.append((int(y), int(m)))
    return result


def _find_complete_years(complete_months):
    """Return years where all 12 months are complete."""
    mc = Counter(y for y, m in complete_months)
    return [y for y, cnt in sorted(mc.items()) if cnt == 12]


COMPLETE_DAYS   = _find_complete_days(DF)
COMPLETE_MONTHS = _find_complete_months(COMPLETE_DAYS)
COMPLETE_YEARS  = _find_complete_years(COMPLETE_MONTHS)

print(f"Complete years : {COMPLETE_YEARS}")
print(f"Complete months: {len(COMPLETE_MONTHS)}")
print(f"Complete days  : {len(COMPLETE_DAYS)}")


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

def _agg(df, view):
    """Return (aggregated_df, y_axis_label)."""
    if view == "day":
        return df * 4.0, "Power (kW)"
    elif view == "month":
        return df.resample("h").sum(min_count=1), "Energy (kWh / h)"
    elif view == "year":
        return df.resample("D").sum(min_count=1), "Energy (kWh / day)"
    else:
        return df.resample("ME").sum(min_count=1), "Energy (kWh / month)"


# ---------------------------------------------------------------------------
# KPI computation
# ---------------------------------------------------------------------------

def _kpis(df):
    pv  = df["pv_kwh"].sum(min_count=1)
    exp = df["grid_export_kwh"].sum(min_count=1)
    imp = df["grid_import_kwh"].sum(min_count=1)
    sc  = df["self_consumption_kwh"].sum(min_count=1)
    dem = df["demand_kwh"].sum(min_count=1)
    scr = (sc / pv  * 100) if (pd.notna(sc) and pd.notna(pv)  and pv  > 0) else None
    ssr = (sc / dem * 100) if (pd.notna(sc) and pd.notna(dem) and dem > 0) else None
    return {"pv": pv, "import": imp, "export": exp, "sc": sc, "demand": dem,
            "scr": scr, "ssr": ssr}


def _fmt(v, unit="kWh"):
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return "N/A"
    if unit == "%":
        return f"{v:.1f} %"
    if abs(v) >= 1000:
        return f"{v/1000:.2f} MWh"
    return f"{v:.1f} kWh"


# Reference SCR / SSR from 2025 (first complete year with PV).
# Used to give indicative estimates when the selected period has no PV data.
_ref2025 = DF[DF.index.year == 2025]
_ref2025_kpi = _kpis(_ref2025)
REF_SCR = _ref2025_kpi["scr"]
REF_SSR = _ref2025_kpi["ssr"]

# First timestamp with real PV generation (used to detect partial-coverage periods)
PV_START = DF["pv_kwh"].first_valid_index()   # Europe/Brussels tz

# All years present in the dataset (including incomplete current year)
ALL_YEARS = list(range(DF.index.year.min(), DF.index.year.max() + 1))


# ---------------------------------------------------------------------------
# Dropdown helpers
# ---------------------------------------------------------------------------
_MN = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"]


def _yr_opts():
    return [{"label": str(y), "value": y} for y in ALL_YEARS]

def _mo_opts(year):
    if year is None:
        return []
    # Include any month that has at least one complete day (catches partial months
    # like the current month at the end of the dataset).
    months = sorted({d.month for d in COMPLETE_DAYS if d.year == year})
    return [{"label": _MN[m-1], "value": m} for m in months]

def _day_opts(year, month):
    if year is None or month is None:
        return []
    days = sorted(d.day for d in COMPLETE_DAYS if d.year == year and d.month == month)
    return [{"label": str(d), "value": d} for d in days]


# ---------------------------------------------------------------------------
# Layout helpers
# ---------------------------------------------------------------------------

def _kpi_card(label, vid):
    return dbc.Card(
        dbc.CardBody([
            html.Div(label, style={"fontSize": "0.75rem", "color": C["subtext"],
                                   "marginBottom": "4px"}),
            html.Div("—", id=vid, style={"fontSize": "1.1rem", "fontWeight": 700,
                                          "color": C["text"]}),
        ]),
        style={"background": C["card_bg"], "border": f"1px solid {C['border']}",
               "borderRadius": "8px"},
        className="h-100",
    )


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------
app = dash.Dash(
    __name__,
    external_stylesheets=[dbc.themes.FLATLY],
    title=DASHBOARD_TITLE,
    suppress_callback_exceptions=True,
)

app.layout = dbc.Container(
    fluid=True,
    style={"background": C["bg"], "minHeight": "100vh", "color": C["text"],
           "padding": "24px 24px 12px"},
    children=[

        # Header
        dbc.Row(dbc.Col(html.Div([
            html.H3(DASHBOARD_TITLE,
                    style={"fontWeight": 700, "marginBottom": 0}),
            html.Small(DASHBOARD_SUBTITLE,
                       style={"color": C["subtext"]}),
        ])), className="mb-4"),

        # Period selector
        dbc.Row(
            dbc.Col(dbc.Card(dbc.CardBody(
                dbc.Row([
                    dbc.Col([
                        html.Label("View", className="text-muted small"),
                        dcc.Dropdown(
                            id="dd-view",
                            options=[
                                {"label": "All data",  "value": "all"},
                                {"label": "Year",      "value": "year"},
                                {"label": "Month",     "value": "month"},
                                {"label": "Day",       "value": "day"},
                            ],
                            value="all", clearable=False,
                        ),
                    ], xs=12, sm=3),
                    dbc.Col([
                        html.Label("Year", className="text-muted small"),
                        dcc.Dropdown(id="dd-year", options=[], value=None,
                                     clearable=False, placeholder="—", disabled=True),
                    ], xs=12, sm=3),
                    dbc.Col([
                        html.Label("Month", className="text-muted small"),
                        dcc.Dropdown(id="dd-month", options=[], value=None,
                                     clearable=False, placeholder="—", disabled=True),
                    ], xs=12, sm=3),
                    dbc.Col([
                        html.Label("Day", className="text-muted small"),
                        dcc.Dropdown(id="dd-day", options=[], value=None,
                                     clearable=False, placeholder="—", disabled=True),
                    ], xs=12, sm=3),
                ], className="g-3"),
            ), style={"background": C["panel_bg"], "border": f"1px solid {C['border']}",
                      "borderRadius": "8px"})),
            className="mb-3",
        ),

        # KPI cards
        dbc.Row([
            dbc.Col(_kpi_card("PV Generation",       "kpi-pv"),  xs=6, sm=4, md=2),
            dbc.Col(_kpi_card("Total Demand",         "kpi-dem"), xs=6, sm=4, md=2),
            dbc.Col(_kpi_card("Grid Import",          "kpi-imp"), xs=6, sm=4, md=2),
            dbc.Col(_kpi_card("Grid Export",          "kpi-exp"), xs=6, sm=4, md=2),
            dbc.Col(_kpi_card("Self-Cons. Ratio SCR", "kpi-scr"), xs=6, sm=6, md=2),
            dbc.Col(_kpi_card("Self-Sufficiency Ratio (SSR)", "kpi-ssr"), xs=6, sm=6, md=2),
        ], className="mb-3 g-2"),

        # No-PV information banner
        dbc.Row(dbc.Col(
            dbc.Alert(id="notice-no-pv", color="info", is_open=False,
                      className="mb-0 small py-2"),
            width=12,
        ), className="mb-3"),

        # Chart
        dbc.Row(dbc.Col(dbc.Card(dbc.CardBody(
            dcc.Graph(
                id="chart",
                config={
                    "displayModeBar": True,
                    "modeBarButtonsToRemove": ["lasso2d", "select2d"],
                    "toImageButtonOptions": {"format": "svg", "width": 1800, "height": 700},
                    "scrollZoom": True,
                },
                style={"height": "520px"},
            )
        ), style={"background": C["panel_bg"], "border": f"1px solid {C['border']}",
                  "borderRadius": "8px"})), className="mb-3"),

        # Footer legend
        dbc.Row(dbc.Col(html.Small([
            html.Span("Color guide: ", style={"color": C["subtext"]}),
            html.Span("Self-Consumption (green)",
                      style={"color": C["self_cons"], "marginRight": "12px"}),
            html.Span("+ Grid Import (blue) = Demand. ",
                      style={"color": C["grid_import"], "marginRight": "12px"}),
            html.Span("Grid Export shown on negative axis (red). ",
                      style={"color": C["grid_export"], "marginRight": "12px"}),
            html.Span("PV Generation = yellow line. ",
                      style={"color": C["pv"], "marginRight": "16px"}),
            html.Span(
                "SCR (Self-Consumption Ratio) = self-consumed PV / PV generated.  "
                "SSR (Self-Sufficiency Ratio) = self-consumed PV / total demand.",
                style={"color": C["subtext"]},
            ),
        ]), className="mt-1")),
    ],
)


# ---------------------------------------------------------------------------
# Callbacks
# ---------------------------------------------------------------------------

@callback(
    Output("dd-year",  "options"),  Output("dd-year",  "value"),  Output("dd-year",  "disabled"),
    Output("dd-month", "options"),  Output("dd-month", "value"),  Output("dd-month", "disabled"),
    Output("dd-day",   "options"),  Output("dd-day",   "value"),  Output("dd-day",   "disabled"),
    Input("dd-view",  "value"),
    Input("dd-year",  "value"),
    Input("dd-month", "value"),
)
def sync_dropdowns(view, year, month):
    yr_dis  = view not in ("year", "month", "day")
    mo_dis  = view not in ("month", "day")
    day_dis = view != "day"

    yr_opts = _yr_opts() if not yr_dis else []
    yr_val  = (year if year in [o["value"] for o in yr_opts]
               else (yr_opts[-1]["value"] if yr_opts else None))

    mo_opts = _mo_opts(yr_val) if not mo_dis else []
    mo_val  = (month if month in [o["value"] for o in mo_opts]
               else (mo_opts[-1]["value"] if mo_opts else None))

    day_opts = _day_opts(yr_val, mo_val) if not day_dis else []
    day_val  = day_opts[0]["value"] if day_opts else None

    return (yr_opts, yr_val, yr_dis,
            mo_opts, mo_val, mo_dis,
            day_opts, day_val, day_dis)


@callback(
    Output("chart",   "figure"),
    Output("kpi-pv",  "children"),
    Output("kpi-dem", "children"),
    Output("kpi-imp", "children"),
    Output("kpi-exp", "children"),
    Output("kpi-scr", "children"),
    Output("kpi-ssr", "children"),
    Output("notice-no-pv", "children"),
    Output("notice-no-pv", "is_open"),
    Input("dd-view",  "value"),
    Input("dd-year",  "value"),
    Input("dd-month", "value"),
    Input("dd-day",   "value"),
)
def update_dashboard(view, year, month, day):
    # Slice
    df = DF
    if view == "year" and year is not None:
        df = DF[DF.index.year == year]
    elif view == "month" and year is not None and month is not None:
        df = DF[(DF.index.year == year) & (DF.index.month == month)]
    elif view == "day" and year is not None and month is not None and day is not None:
        df = DF[(DF.index.year == year) & (DF.index.month == month) & (DF.index.day == day)]

    # KPIs
    kpi = _kpis(df)

    # Aggregate
    agg, y_label = _agg(df, view)

    has_pv = bool(agg["pv_kwh"].notna().any() and agg["pv_kwh"].sum() > 0)
    x = agg.index

    def v(col):
        return agg[col].fillna(0).clip(lower=0).tolist()

    exp_raw  = agg["grid_export_kwh"].fillna(0).clip(lower=0).tolist()
    neg_exp  = [-val for val in exp_raw]

    fig = go.Figure()

    # Grid export (negative)
    fig.add_trace(go.Bar(
        x=x, y=neg_exp, name="Grid Export",
        marker_color=C["grid_export"], opacity=0.85, legendrank=40,
        hovertemplate="%{x}<br>Export: %{customdata:.3f}<extra></extra>",
        customdata=exp_raw,
    ))

    if has_pv:
        # Self-consumption (green bars, bottom of positive stack)
        fig.add_trace(go.Bar(
            x=x, y=v("self_consumption_kwh"),
            name="Self-Consumption (PV to load)",
            marker_color=C["self_cons"], opacity=0.85, legendrank=20,
            hovertemplate="%{x}<br>Self-consumption: %{y:.3f}<extra></extra>",
        ))
        # Grid import (blue bars, stacked on self-consumption -> demand)
        fig.add_trace(go.Bar(
            x=x, y=v("grid_import_kwh"),
            name="Grid Import",
            marker_color=C["grid_import"], opacity=0.85, legendrank=30,
            hovertemplate="%{x}<br>Grid import: %{y:.3f}<extra></extra>",
        ))
        # PV generation (yellow line + subtle fill)
        fig.add_trace(go.Scatter(
            x=x, y=agg["pv_kwh"].fillna(0).tolist(),
            mode="lines", name="PV Generation",
            line={"color": C["pv"], "width": 2.5},
            fill="tozeroy", fillcolor="rgba(247,183,49,0.07)",
            legendrank=10,
            hovertemplate="%{x}<br>PV generation: %{y:.3f}<extra></extra>",
        ))
    else:
        # No PV: demand = grid import
        fig.add_trace(go.Bar(
            x=x, y=v("grid_import_kwh"),
            name="Grid Import (= Demand)",
            marker_color=C["grid_import"], opacity=0.85, legendrank=30,
            hovertemplate="%{x}<br>Grid import: %{y:.3f}<extra></extra>",
        ))

    # Chart title
    if view == "month" and year and month:
        title_str = pd.Timestamp(year=int(year), month=int(month), day=1).strftime("%B %Y")
    elif view == "day" and year and month and day:
        title_str = f"{year}-{int(month):02d}-{int(day):02d}"
    elif view == "year" and year:
        title_str = f"Year {year}"
    else:
        title_str = "All Available Data"

    # x-axis tick format
    if view == "day":
        xfmt, dtick = "%H:%M", 2 * 3_600_000
    elif view == "month":
        xfmt, dtick = "%d %b", None
    elif view == "year":
        xfmt, dtick = "%b", None
    else:
        xfmt, dtick = "%b '%y", None

    fig.update_layout(
        template="plotly_white",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(240,243,248,0.6)",
        barmode="relative",
        title={"text": title_str, "font": {"size": 14, "color": C["text"]},
               "x": 0.01, "xanchor": "left"},
        xaxis={"tickformat": xfmt, "dtick": dtick,
               "gridcolor": C["border"], "showgrid": True, "linecolor": C["border"]},
        yaxis={"title": {"text": y_label, "font": {"size": 12}},
               "gridcolor": C["border"], "linecolor": C["border"],
               "zeroline": True, "zerolinecolor": "#aaaacc"},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.01,
                "xanchor": "left", "x": 0,
                "bgcolor": "rgba(255,255,255,0.85)", "bordercolor": C["border"],
                "borderwidth": 1, "font": {"size": 12}},
        margin={"l": 60, "r": 20, "t": 50, "b": 40},
        hovermode="x unified",
        bargap=0.05 if view == "day" else 0.02,
    )

    no_pv_text = ""
    no_pv_open = False
    partial_pv = len(df) > 0 and df.index[0] < PV_START
    if partial_pv and REF_SCR is not None:
        if not has_pv:
            no_pv_text = (
                f"No PV data for this period — demand shown equals grid import only. "
                f"Reference values from 2025 (first complete year with PV): "
                f"SCR \u2248 {REF_SCR:.1f}\u202f%,  SSR \u2248 {REF_SSR:.1f}\u202f%."
            )
        else:
            no_pv_text = (
                f"PV data only available from {PV_START.date()} — demand before that date "
                f"equals grid import only (self-consumption unknown). "
                f"SCR and SSR shown cover the full period and will be lower than "
                f"steady-state values. "
                f"Reference 2025 full-year values: "
                f"SCR \u2248 {REF_SCR:.1f}\u202f%,  SSR \u2248 {REF_SSR:.1f}\u202f%."
            )
        no_pv_open = True

    return (fig,
            _fmt(kpi["pv"]), _fmt(kpi["demand"]), _fmt(kpi["import"]),
            _fmt(kpi["export"]), _fmt(kpi["scr"], "%"), _fmt(kpi["ssr"], "%"),
            no_pv_text, no_pv_open)


if __name__ == "__main__":
    print(f"Dashboard ready -> http://localhost:{PORT}")
    app.run(debug=False, port=PORT, host="0.0.0.0")
