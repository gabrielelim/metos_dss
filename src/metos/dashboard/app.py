import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone

import dash
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import psycopg2
from dash import Input, Output, State, ctx, dash_table, dcc, html
from flask import has_request_context
from flask import session as server_session
from plotly.subplots import make_subplots

from metos.auth.rbac import ROLE_PERMISSIONS, authenticate_user, register_user
from metos.dashboard.observations import prepare_observations
from metos.ingestion.basin_rainfall import (
    ImergSyncError,
    initialize_basin_monitor,
    save_hourly,
    save_tana_discharge,
    sync_imerg,
)
from metos.ingestion.basin_rainfall import (
    snapshot as basin_snapshot,
)
from metos.ingestion.hydromet import import_standardized_upload, initialize_default
from metos.ingestion.hydromet_observations import (
    fetch_basins as fetch_hydromet_basins,
)
from metos.ingestion.hydromet_observations import (
    fetch_observations as fetch_hydromet_observations,
)
from metos.ingestion.hydromet_observations import (
    list_stations as list_hydromet_stations,
)
from metos.ingestion.hydromet_observations import (
    save_observation as save_hydromet_observation,
)
from metos.ingestion.stations import DEFAULT_STATION_ICAO, FORM_737_STATIONS
from metos.ingestion.storage import (
    SynopRepository,
    fetch_date_observations,
    fetch_metar_observations,
    fetch_synop_observations,
    fetch_wis2_save_status,
    get_connection,
    parse_raw_metar,
    save_metar_observations,
    save_observation,
)
from metos.ingestion.synop_decoder import SynopDecoder

app = dash.Dash(
    __name__,
    title="Operation D · MetOS — One System. Every Desk in Sync.",
    suppress_callback_exceptions=True,
)
server = app.server
server.secret_key = os.environ.get("METOS_SESSION_SECRET")
server.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

REGIONS = ["ALL", *dict.fromkeys(station["region"] for station in FORM_737_STATIONS)]
HOURS_LIST = [f"{hour:02d}00" for hour in range(24)]

# Power-law rating curve parameters Q = a * (H - h0)^b for automatic discharge estimation
BASIN_RATING_CURVES = {
    "Tana": {"a": 38.0, "b": 1.78, "h0": 0.50, "watch_m": 3.4, "warn_m": 4.4, "crit_m": 5.4},
    "Mara": {"a": 22.5, "b": 1.70, "h0": 0.35, "watch_m": 2.8, "warn_m": 3.6, "crit_m": 4.5},
    "Yala": {"a": 18.4, "b": 1.68, "h0": 0.30, "watch_m": 2.6, "warn_m": 3.4, "crit_m": 4.2},
}

THEME = {
    "bg": "#f4f6f8",
    "surface": "#ffffff",
    "sidebar": "#182230",
    "border": "#e2e8f0",
    "text_primary": "#0f172a",
    "text_muted": "#64748b",
    "swiss_red": "#c8102e",
    "teal": "#0f766e",
    "aviation_blue": "#0369a1",
}
CARD_STYLE = {
    "backgroundColor": THEME["surface"],
    "border": f"1px solid {THEME['border']}",
    "borderRadius": "12px",
    "padding": "16px 20px",
    "boxShadow": "0 1px 3px rgba(15, 23, 42, 0.04)",
}


def compute_rating_discharge(basin_name: str, level_m: float | None) -> float | None:
    """Computes Q = a * (H - h0)^b when water level is known without a direct Q measurement."""
    if level_m is None or basin_name not in BASIN_RATING_CURVES:
        return None
    rc = BASIN_RATING_CURVES[basin_name]
    effective_head = max(0.0, float(level_m) - rc["h0"])
    return round(rc["a"] * (effective_head ** rc["b"]), 1)


def classify_flight_category(oktas: int, wx: str, wind_speed: float) -> tuple[str, str, str]:
    """Apply a simple visibility/weather heuristic to the available observations."""
    weather = (wx or "").upper()
    if "FG" in weather:
        return "LIFR", "#9333ea", "Low IFR / fog"
    if any(code in weather for code in ("TS", "+RA")) or (
        oktas is not None and oktas >= 7 and wind_speed >= 18
    ):
        return "IFR", "#dc2626", "Convective or low-ceiling risk"
    if any(code in weather for code in ("RA", "SH", "BR")) or (oktas is not None and oktas >= 5):
        return "MVFR", "#2563eb", "Marginal conditions"
    return "VFR", "#16a34a", "Visual conditions"


def format_synop_cell(temp_c, dew_c, wind_dir, wind_speed, pressure, weather, pressure_kind="QNH"):
    temp = f"{round(temp_c)}" if pd.notna(temp_c) else "--"
    dewpoint = f"{round(dew_c)}" if pd.notna(dew_c) else "--"
    direction = f"{int(wind_dir):03d}°/" if pd.notna(wind_dir) else ""
    speed = f"{round(wind_speed)}kt" if pd.notna(wind_speed) else "--"
    qnh = f" {'Q' if pressure_kind == 'QNH' else 'P'}{round(pressure)}" if pd.notna(pressure) else ""
    wx = f" {weather}" if pd.notna(weather) and weather else ""
    return f"{temp}/{dewpoint} | {direction}{speed}{qnh}{wx}".strip()


def evaluate_cell_style(row_idx: int, icao: str, wind_speed: float, weather: str):
    if any(code in (weather or "") for code in ("TS", "+RA", "FG")) or wind_speed >= 20:
        return {
            "if": {"row_index": row_idx, "column_id": icao},
            "backgroundColor": "#fee2e2",
            "color": "#991b1b",
            "fontWeight": "600",
        }
    if any(code in (weather or "") for code in ("RA", "DZ", "SH", "BR")) or wind_speed >= 15:
        return {
            "if": {"row_index": row_idx, "column_id": icao},
            "backgroundColor": "#dcfce7",
            "color": "#166534",
            "fontWeight": "600",
        }
    return None


def load_matrix_from_db(reports):
    lookup = {}
    for _, record in reports.iterrows():
        hour = record["observation_time_utc"].strftime("%H00")
        key = (hour, record["icao_code"])
        text = format_synop_cell(
            record["temperature_c"], record["dewpoint_c"],
            record["wind_direction_deg"], record["wind_speed_kt"],
            record["pressure_hpa"], record["present_weather"], record["pressure_kind"],
        )
        lookup.setdefault(key, []).append(
            f"{record['observation_time_utc'].strftime('%H:%M')} {record['display_source']}: {text}"
        )
    records = []
    for hour in HOURS_LIST:
        row_data = {"HOURS": hour}
        for station in FORM_737_STATIONS:
            row_data[station["icao"]] = "\n".join(lookup.get((hour, station["icao"]), [])) or "—"
        records.append(row_data)
    return records


def build_columns(selected_region: str):
    columns = [{"name": ["", "UTC", "HOUR"], "id": "HOURS"}]
    for station in FORM_737_STATIONS:
        if selected_region == "ALL" or station["region"] == selected_region:
            columns.append(
                {
                    "name": [
                        station["region"],
                        station["name"].upper(),
                        f"{station['icao']} · {station['wmo']}",
                    ],
                    "id": station["icao"],
                }
            )
    return columns


def compute_alert_styles(records: list[dict], visible_icaos: list[str]):
    styles = [
        {
            "if": {"column_id": "HOURS"},
            "backgroundColor": "#f8fafc",
            "fontWeight": "bold",
            "color": "#334155",
        }
    ]
    for row_index, row in enumerate(records):
        for icao in visible_icaos:
            cell = row.get(icao, "")
            if "|" not in cell:
                continue
            try:
                tokens = cell.split("|")[1].strip().split()
                speed = float(tokens[0].split("/")[-1].removesuffix("kt"))
                weather = " ".join(token for token in tokens[1:] if not token.startswith("Q"))
                style = evaluate_cell_style(row_index, icao, speed, weather)
                if style:
                    styles.append(style)
            except (ValueError, IndexError):
                continue
    return styles


def build_kpi_card(title: str, value: str, subtitle: str, accent: str = "#0f172a"):
    return html.Div(
        style={
            **CARD_STYLE,
            "flex": "1",
            "minWidth": "195px",
            "borderTop": f"3px solid {accent}",
            "padding": "12px 16px",
        },
        children=[
            html.Div(
                title,
                style={
                    "fontSize": "11px",
                    "fontWeight": "700",
                    "textTransform": "uppercase",
                    "color": THEME["text_muted"],
                },
            ),
            html.Div(
                value,
                style={
                    "fontSize": "24px",
                    "fontWeight": "700",
                    "fontVariantNumeric": "tabular-nums",
                    "color": accent,
                    "margin": "4px 0",
                },
            ),
            html.Div(subtitle, style={"fontSize": "11px", "color": THEME["text_muted"]}),
        ],
    )


def metos_logo(size, **kwargs):
    return html.Img(
        src=app.get_asset_url("metos_logo.png"),
        alt="MetOS logo",
        style={"width": size, "height": size, "objectFit": "contain", **kwargs},
    )


def nav_button(label: str, icon: str, button_id: str, active: bool):
    return html.Button(
        [html.Span(icon, style={"marginRight": "10px", "fontSize": "15px"}), html.Span(label)],
        id=button_id,
        n_clicks=0,
        style={
            "width": "100%",
            "textAlign": "left",
            "padding": "11px 14px",
            "marginBottom": "6px",
            "borderRadius": "8px",
            "border": "none",
            "backgroundColor": THEME["swiss_red"] if active else "transparent",
            "color": "#ffffff" if active else "#cbd5e1",
            "fontWeight": "600" if active else "500",
            "fontSize": "13px",
            "cursor": "pointer",
            "display": "flex",
            "alignItems": "center",
        },
    )


def build_technologist_entry_panel(session: dict, selected_station=DEFAULT_STATION_ICAO):
    return html.Div(
        style={**CARD_STYLE, "marginBottom": "16px", "borderLeft": f"4px solid {THEME['teal']}"},
        children=[
            html.Div(
                style={
                    "display": "flex",
                    "justifyContent": "space-between",
                    "alignItems": "center",
                    "marginBottom": "10px",
                },
                children=[
                    html.H4(
                        f"Technologist Synoptic Filling Form · {session['username']}",
                        style={"margin": 0, "color": THEME["teal"]},
                    ),
                    html.Span(
                        "ACTIVE ENTRY SESSION",
                        style={
                            "backgroundColor": "#ccfbf1",
                            "color": "#115e59",
                            "fontSize": "11px",
                            "fontWeight": "700",
                            "padding": "4px 10px",
                            "borderRadius": "12px",
                        },
                    ),
                ],
            ),
            dcc.Tabs(
                id="entry-mode-tabs",
                value="tab-manual",
                children=[
                    dcc.Tab(
                        label="Manual Form 737 Entry",
                        value="tab-manual",
                        children=[
                            html.Div(
                                style={
                                    "display": "flex",
                                    "gap": "8px",
                                    "alignItems": "flex-end",
                                    "flexWrap": "wrap",
                                    "marginTop": "12px",
                                },
                                children=[
                                    html.Div(
                                        [
                                            html.Label("Station:"),
                                            dcc.Dropdown(
                                                id="entry-station",
                                                options=[
                                                    {
                                                        "label": f"{s['icao']} · {s['name']}",
                                                        "value": s["icao"],
                                                    }
                                                    for s in FORM_737_STATIONS
                                                ],
                                                value=selected_station,
                                                clearable=False,
                                            ),
                                        ],
                                        style={"width": "160px"},
                                    ),
                                    html.Div(
                                        [
                                            html.Label("UTC Hour:"),
                                            dcc.Dropdown(
                                                id="entry-hour",
                                                options=[
                                                    {"label": h, "value": h} for h in HOURS_LIST
                                                ],
                                                value="1200",
                                                clearable=False,
                                            ),
                                        ],
                                        style={"width": "90px"},
                                    ),
                                    dcc.Input(
                                        id="entry-temp",
                                        type="number",
                                        step=0.5,
                                        placeholder="Temp °C",
                                        style={"width": "80px"},
                                    ),
                                    dcc.Input(
                                        id="entry-dew",
                                        type="number",
                                        step=0.5,
                                        placeholder="Dewpoint °C",
                                        style={"width": "80px"},
                                    ),
                                    dcc.Input(
                                        id="entry-wdir",
                                        type="number",
                                        min=0,
                                        max=360,
                                        placeholder="Direction °",
                                        style={"width": "80px"},
                                    ),
                                    dcc.Input(
                                        id="entry-wind",
                                        type="number",
                                        min=0,
                                        max=120,
                                        placeholder="Wind kt",
                                        style={"width": "80px"},
                                    ),
                                    dcc.Input(
                                        id="entry-qnh",
                                        type="number",
                                        min=950,
                                        max=1050,
                                        placeholder="QNH hPa",
                                        style={"width": "90px"},
                                    ),
                                    dcc.Dropdown(
                                        id="entry-oktas",
                                        options=[{"label": str(i), "value": i} for i in range(9)],
                                        placeholder="Cloud oktas",
                                        style={"width": "75px"},
                                    ),
                                    dcc.Dropdown(
                                        id="entry-wx",
                                        options=[
                                            {"label": label, "value": value}
                                            for label, value in [
                                                ("CLR / Nil", ""),
                                                ("RA", "RA"),
                                                ("+RA", "+RA"),
                                                ("TS", "TS"),
                                                ("SH", "SH"),
                                                ("FG", "FG"),
                                                ("BR", "BR"),
                                            ]
                                        ],
                                        value="",
                                        style={"width": "120px"},
                                    ),
                                    html.Button(
                                        "Save Observation",
                                        id="submit-obs-btn",
                                        n_clicks=0,
                                        style={
                                            "backgroundColor": THEME["teal"],
                                            "color": "white",
                                            "border": "none",
                                            "borderRadius": "6px",
                                            "padding": "8px 14px",
                                        },
                                    ),
                                ],
                            )
                        ],
                    ),
                    dcc.Tab(
                        label="Paste Raw METAR / Bulletin",
                        value="tab-metar",
                        children=[
                            dcc.Textarea(
                                id="raw-metar-input",
                                placeholder="Paste raw METAR lines:\nHKNA 051200Z 06015KT 24/14 Q1016 RA",
                                style={
                                    "width": "100%",
                                    "height": "68px",
                                    "fontFamily": "monospace",
                                },
                            ),
                            html.Button(
                                "Decode & Save METARs",
                                id="submit-metar-btn",
                                n_clicks=0,
                                style={
                                    "marginTop": "6px",
                                    "backgroundColor": THEME["aviation_blue"],
                                    "color": "white",
                                    "border": "none",
                                    "borderRadius": "6px",
                                    "padding": "7px 14px",
                                },
                            ),
                        ],
                    ),
                    dcc.Tab(
                        label="Decode SYNOP",
                        value="tab-synop",
                        children=[
                            dcc.Store(id="synop-preview-store"),
                            dcc.Textarea(
                                id="raw-synop-input",
                                placeholder="Paste AAXX YYGGiw IIiii ... or a station report starting with IIiii",
                                style={"width": "100%", "height": "90px", "fontFamily": "monospace"},
                            ),
                            html.Div(
                                "Select the report's UTC date above. For a report without an AAXX "
                                "header, select its UTC hour and wind indicator below. Review before saving.",
                                style={"fontSize": "12px", "marginTop": "6px"},
                            ),
                            html.Label("Report hour (UTC)", htmlFor="synop-hour"),
                            dcc.Dropdown(
                                id="synop-hour",
                                options=[{"label": f"{hour:02d}:00", "value": hour} for hour in range(24)],
                                placeholder="Select UTC hour (headerless reports only)",
                            ),
                            html.Label("Wind indicator (iw)", htmlFor="synop-wind-indicator"),
                            dcc.Dropdown(
                                id="synop-wind-indicator",
                                options=[
                                    {"label": "0 · estimated in m/s", "value": "0"},
                                    {"label": "1 · measured in m/s", "value": "1"},
                                    {"label": "3 · estimated in knots", "value": "3"},
                                    {"label": "4 · measured in knots", "value": "4"},
                                ],
                                placeholder="Select wind indicator (headerless reports only)",
                            ),
                            html.Button("Decode and preview", id="preview-synop-btn", n_clicks=0),
                            html.Button(
                                "Save SYNOP", id="save-synop-btn", n_clicks=0,
                                style={"marginLeft": "8px"},
                            ),
                            html.Div(id="synop-preview", style={"marginTop": "10px"}),
                            html.Div(id="synop-status", style={"marginTop": "8px", "fontSize": "12px"}),
                        ],
                    ),
                    dcc.Tab(
                        label="Standardized spreadsheet",
                        value="tab-spreadsheet",
                        children=[
                            html.P(
                                "Upload CSV or XLSX with station, lat, lon, and Day1…DayN columns. "
                                "Day1 is January 1 of the selected UTC year; blank, -, and 9999 "
                                "values are treated as missing.",
                                style={"fontSize": "12px", "color": THEME["text_muted"]},
                            ),
                            dcc.Upload(
                                id="tech-excel-upload",
                                accept=".csv,.xlsx",
                                multiple=False,
                                children=html.Div([
                                    "Drop a file here or ",
                                    html.Strong("choose a standardized spreadsheet"),
                                ]),
                                style={
                                    "width": "100%",
                                    "padding": "22px",
                                    "border": "1px dashed #0f766e",
                                    "borderRadius": "8px",
                                    "textAlign": "center",
                                    "backgroundColor": "#f8fafc",
                                    "cursor": "pointer",
                                },
                            ),
                            html.Div(
                                id="tech-excel-feedback",
                                role="status",
                                style={"marginTop": "10px", "fontSize": "12px"},
                            ),
                        ],
                    ),
                ],
            ),
            html.Div(
                id="entry-status-msg",
                style={
                    "fontSize": "12px",
                    "color": "#166534",
                    "fontWeight": "600",
                    "marginTop": "8px",
                },
            ),
        ],
    )


def render_observations(station, selected_date, source, reports, aviation=False):
    title = f"{source} observations · {station['name']} ({station['icao']}) · {selected_date} UTC"
    if reports.empty:
        return html.Div(style=CARD_STYLE, children=[
            html.H4(title),
            html.P(f"No {source} observations for this station and date."),
        ])

    figure = make_subplots(
        rows=3, cols=1, shared_xaxes=True, vertical_spacing=0.08,
        subplot_titles=(
            "Temperature and dewpoint (°C)",
            "Wind speed (kt)" if aviation else "Wind speed (kt) and reference thresholds",
            "Station, QNH and sea-level pressure (hPa)",
        ),
    )
    for label, group in reports.groupby("display_source", sort=False):
        x = group["observation_time_utc"].tolist()
        for field, name, color in (
            ("temperature_c", "Temperature", THEME["swiss_red"]),
            ("dewpoint_c", "Dewpoint", "#16a34a"),
        ):
            figure.add_trace(go.Scatter(
                x=x, y=group[field].tolist(), name=f"{label} {name}",
                mode="lines+markers", connectgaps=False,
                line={"color": color, "dash": "dot" if label == "Form 737" else "solid"},
                legendgroup=label,
            ), row=1, col=1)
        figure.add_trace(go.Scatter(
            x=x, y=group["wind_speed_kt"].tolist(), name=f"{label} wind",
            mode="lines+markers", connectgaps=False, legendgroup=label,
        ), row=2, col=1)
        figure.add_trace(go.Scatter(
            x=x, y=group["pressure_hpa"].tolist(),
            name=f"{label} {group['pressure_kind'].iloc[0]}",
            mode="lines+markers", connectgaps=False, legendgroup=label,
        ), row=3, col=1)
        if group["sea_level_pressure_hpa"].notna().any():
            figure.add_trace(go.Scatter(
                x=x, y=group["sea_level_pressure_hpa"].tolist(),
                name=f"{label} sea-level pressure", mode="lines+markers",
                connectgaps=False, legendgroup=label,
            ), row=3, col=1)
    if not aviation:
        for speed, label, color in (
            (15, "15 kt watch reference", "#d97706"),
            (20, "20 kt alert reference", THEME["swiss_red"]),
        ):
            figure.add_hline(
                y=speed, row=2, col=1, line_dash="dash", line_color=color,
                annotation_text=label, annotation_position="right",
            )
    figure.update_layout(
        template="plotly_white", height=600, hovermode="x unified",
        margin={"l": 45, "r": 20, "t": 55, "b": 45},
        uirevision=f"{source}-{station['icao']}-{selected_date}",
    )
    day_start = datetime.fromisoformat(selected_date).replace(tzinfo=timezone.utc)
    figure.update_xaxes(range=[day_start, day_start + timedelta(days=1)])
    figure.update_xaxes(title_text="Observation time (UTC)", row=3, col=1)

    def number(value, suffix=""):
        return f"{value:.1f}{suffix}" if pd.notna(value) else "—"

    rows = []
    for _, record in reports.iterrows():
        pressure = number(record["pressure_hpa"])
        rows.append({
            "UTC": record["observation_time_utc"].strftime("%Y-%m-%d %H:%M"),
            "Source": record["display_source"],
            "Temperature °C": number(record["temperature_c"]),
            "Dewpoint °C": number(record["dewpoint_c"]),
            "Wind direction": number(record["wind_direction_deg"], "°"),
            "Wind kt": number(record["wind_speed_kt"]),
            "QNH hPa": pressure if record["pressure_kind"] == "QNH" else "—",
            "Station pressure hPa": pressure if record["pressure_kind"] == "Station pressure" else "—",
            "Sea-level pressure hPa": number(record["sea_level_pressure_hpa"]),
            "Weather": record["present_weather"] if pd.notna(record["present_weather"]) else "—",
            "Clouds": record["cloud_amount"] if pd.notna(record["cloud_amount"]) else "—",
            "Visibility km": number(record["visibility_km"]),
            "Raw report": record["raw_report"] if pd.notna(record["raw_report"]) else "—",
        })
    table = dash_table.DataTable(
        columns=[{"name": name, "id": name} for name in rows[0]],
        data=rows, page_action="native", page_size=20,
        style_table={"overflowX": "auto"},
        style_cell={"fontSize": "11px", "padding": "6px 10px", "textAlign": "left"},
    )
    heading = "Aviation observations" if aviation else "Station meteogram"
    cards = []
    if not aviation:
        temps = reports["temperature_c"].dropna()
        wind = reports["wind_speed_kt"].dropna()
        spread = (reports["temperature_c"] - reports["dewpoint_c"]).dropna()
        ordered = reports.sort_values("observation_time_utc", kind="stable")
        pressure = ordered[
            ordered["pressure_hpa"].notna() | ordered["sea_level_pressure_hpa"].notna()
        ]
        latest = pressure.iloc[-1] if not pressure.empty else None
        if latest is not None and pd.notna(latest["pressure_hpa"]):
            latest_value, latest_kind = latest["pressure_hpa"], latest["pressure_kind"]
        elif latest is not None:
            latest_value, latest_kind = latest["sea_level_pressure_hpa"], "Sea-level pressure"
        else:
            latest_value, latest_kind = None, None
        cards = [html.Div(
            style={"display": "flex", "gap": "14px", "marginBottom": "16px", "flexWrap": "wrap"},
            children=[
                build_kpi_card(
                    "Daily max / min temperature",
                    f"{temps.max():.1f}° / {temps.min():.1f} °C" if not temps.empty else "—",
                    f"{station['name']} ({station['icao']})", THEME["swiss_red"],
                ),
                build_kpi_card(
                    "Minimum dewpoint spread",
                    f"{spread.min():.1f} °C" if not spread.empty else "—",
                    "Only paired temperature and dewpoint observations", THEME["teal"],
                ),
                build_kpi_card(
                    "Peak surface wind", f"{wind.max():.0f} kt" if not wind.empty else "—",
                    "15 / 20 kt chart references; review local limits", THEME["aviation_blue"],
                ),
                build_kpi_card(
                    "Latest pressure", f"{latest_value:.1f} hPa" if latest is not None else "—",
                    f"{latest_kind} · {latest['observation_time_utc']:%H:%M} UTC"
                    if latest is not None else "Not reported",
                    "#334155",
                ),
            ],
        )]
    else:
        qnh = reports.loc[reports["pressure_kind"] == "QNH", "pressure_hpa"].dropna()
        wind = reports["wind_speed_kt"].dropna()
        spread = (reports["temperature_c"] - reports["dewpoint_c"]).dropna()
        categories = []
        cloud_codes = {"SKC": 0, "CLR": 0, "CAVOK": 0, "FEW": 2, "SCT": 4, "BKN": 6, "OVC": 8}
        for _, record in reports.iterrows():
            if pd.isna(record["cloud_amount"]) or pd.isna(record["wind_speed_kt"]):
                continue
            cloud = str(record["cloud_amount"]).upper()
            oktas = next((value for code, value in cloud_codes.items() if cloud.startswith(code)), None)
            if cloud.endswith(" OKTAS"):
                oktas = int(cloud.split()[0])
            weather = record["present_weather"]
            if oktas is not None and pd.notna(weather) and not str(weather).isdigit():
                categories.append(classify_flight_category(oktas, str(weather), record["wind_speed_kt"]))
        priority = {"VFR": 0, "MVFR": 1, "IFR": 2, "LIFR": 3}
        worst = max(categories, key=lambda item: priority[item[0]]) if categories else None
        cards = [html.Div(
            style={"display": "flex", "gap": "14px", "marginBottom": "16px", "flexWrap": "wrap"},
            children=[
                build_kpi_card(
                    "Flight category heuristic", worst[0] if worst else "—",
                    "Simplified; only reports with cloud, wind and weather",
                    worst[1] if worst else "#334155",
                ),
                build_kpi_card(
                    "Latest QNH", f"{qnh.iloc[-1]:.1f} hPa" if not qnh.empty else "—",
                    "Not inferred from station or sea-level pressure", THEME["aviation_blue"],
                ),
                build_kpi_card(
                    "Minimum T-Td spread", f"{spread.min():.1f}°C" if not spread.empty else "—",
                    "Only reports with both measurements", "#9333ea",
                ),
                build_kpi_card(
                    "Peak surface wind", f"{wind.max():.0f} kt" if not wind.empty else "—",
                    "Review local operational limits", THEME["swiss_red"],
                ),
            ],
        )]
    return html.Div(cards + [
        html.Div(style=CARD_STYLE, children=[
            html.H4(f"{heading} · {title}"),
            dcc.Graph(figure=figure),
        ]),
        html.Div(style={**CARD_STYLE, "marginTop": "16px"}, children=[
            html.H4("Observed values"),
            table,
        ]),
    ])


def render_hydromet(station, frame, selected_date):
    rain_estimates = {"": 0.0, "BR": 0.0, "FG": 0.0, "SH": 2.5, "RA": 6.0, "+RA": 16.5, "TS": 22.0}
    hourly_rain = [
        rain_estimates.get(str(frame.loc[hour]["present_wx_code"] or ""), 0.0)
        if not frame.empty and hour in frame.index
        else 0.0
        for hour in HOURS_LIST
    ]
    cumulative = np.cumsum(hourly_rain)
    figure = make_subplots(specs=[[{"secondary_y": True}]])
    figure.add_trace(
        go.Bar(
            x=HOURS_LIST,
            y=hourly_rain,
            name="Estimated hourly precipitation (mm)",
            marker_color="#0284c7",
        ),
        secondary_y=False,
    )
    figure.add_trace(
        go.Scatter(
            x=HOURS_LIST,
            y=cumulative,
            name="Cumulative 24h estimate (mm)",
            mode="lines+markers",
            line={"color": "#1e3a8a", "width": 3},
        ),
        secondary_y=True,
    )
    figure.add_hline(y=25, line_dash="dash", line_color=THEME["swiss_red"], secondary_y=True)
    figure.update_layout(
        title=f"Hydromet catchment monitor · {station['basin']} · {selected_date}",
        template="plotly_white",
        height=440,
        hovermode="x unified",
    )
    return html.Div(
        [
            html.Div(
                style={
                    "display": "flex",
                    "gap": "14px",
                    "marginBottom": "16px",
                    "flexWrap": "wrap",
                },
                children=[
                    build_kpi_card(
                        "River basin",
                        station["basin"],
                        f"Reference station: {station['name']}",
                        "#0284c7",
                    ),
                    build_kpi_card(
                        "Reference station",
                        station["name"],
                        f"{station['icao']} · WMO {station['wmo']} · {station['region']} · "
                        f"{station['elev_ft']:,} ft",
                        "#1d4ed8",
                    ),
                    build_kpi_card(
                        "24h estimated rain",
                        f"{cumulative[-1]:.1f} mm",
                        "Weather-code proxy, not gauge data",
                        "#1e3a8a",
                    ),
                    build_kpi_card(
                        "Peak hourly estimate",
                        f"{max(hourly_rain):.1f} mm/h",
                        "Validate against measured rainfall",
                        THEME["swiss_red"] if max(hourly_rain) >= 15 else THEME["teal"],
                    ),
                ],
            ),
            html.Div(style=CARD_STYLE, children=[dcc.Graph(figure=figure)]),
        ]
    )


def render_forecasters(station, selected_region, selected_date, source, reports):
    records = load_matrix_from_db(reports)
    columns = build_columns(selected_region)
    visible = [column["id"] for column in columns if column["id"] != "HOURS"]
    count = sum(row[icao] != "—" for row in records for icao in visible)
    return html.Div(
        [
            html.Div(
                style={
                    "display": "flex",
                    "gap": "14px",
                    "marginBottom": "16px",
                    "flexWrap": "wrap",
                },
                children=[
                    build_kpi_card("Station", station["name"], station["icao"], "#1d4ed8"),
                    build_kpi_card(
                        "Synoptic date",
                        selected_date,
                        f"Region: {selected_region}",
                        THEME["swiss_red"],
                    ),
                    build_kpi_card(
                        "Recorded station-hours",
                        str(count),
                        "Available observations",
                        THEME["teal"],
                    ),
                ],
            ),
            html.Div(
                style=CARD_STYLE,
                children=[
                    html.H4(f"KMD Digital Meteogram · {source}"),
                    dash_table.DataTable(
                        data=records,
                        columns=columns,
                        merge_duplicate_headers=True,
                        fixed_columns={"headers": True, "data": 1},
                        style_table={
                            "overflowX": "auto",
                            "maxHeight": "520px",
                            "overflowY": "auto",
                        },
                        style_cell={
                            "minWidth": "125px",
                            "width": "135px",
                            "textAlign": "center",
                            "fontSize": "11px",
                            "padding": "6px 4px",
                            "whiteSpace": "pre-line",
                        },
                        style_data_conditional=compute_alert_styles(records, visible),
                    ),
                ],
            ),
        ]
    )


def render_climate(station):
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    normal_tmax = [25.6, 26.8, 26.5, 24.8, 23.6, 22.5, 21.8, 22.3, 24.4, 25.5, 24.1, 24.5]
    sample_tmax = [26.1, 27.2, 26.9, 25.3, 24.0, 22.8, 22.1, 22.9, 24.9, 26.0, 24.6, 25.1]
    normal_rain = [42, 48, 92, 185, 135, 38, 18, 22, 28, 68, 145, 88]
    sample_rain = [38, 52, 105, 210, 142, 31, 15, 19, 34, 82, 168, 96]
    figure = make_subplots(
        rows=1,
        cols=2,
        subplot_titles=(f"{station['name']} — Monthly mean Tmax", "Monthly rainfall totals"),
    )
    figure.add_trace(
        go.Scatter(
            x=months,
            y=normal_tmax,
            name="1991–2020 reference (°C)",
            line={"color": "#64748b", "dash": "dash"},
        ),
        row=1,
        col=1,
    )
    figure.add_trace(
        go.Scatter(
            x=months,
            y=sample_tmax,
            name="Illustrative sample (°C)",
            mode="lines+markers",
            line={"color": THEME["swiss_red"], "width": 2.5},
        ),
        row=1,
        col=1,
    )
    figure.add_trace(
        go.Bar(x=months, y=normal_rain, name="Reference rain (mm)", marker_color="#94a3b8"),
        row=1,
        col=2,
    )
    figure.add_trace(
        go.Bar(
            x=months, y=sample_rain, name="Illustrative sample rain (mm)", marker_color="#0284c7"
        ),
        row=1,
        col=2,
    )
    figure.update_layout(
        template="plotly_white", height=440, barmode="group", hovermode="x unified"
    )
    return html.Div(
        [
            html.Div(
                style={
                    "display": "flex",
                    "gap": "14px",
                    "marginBottom": "16px",
                    "flexWrap": "wrap",
                },
                children=[
                    build_kpi_card(
                        "Annual temperature anomaly",
                        "Illustrative",
                        "Replace with validated station data",
                        THEME["swiss_red"],
                    ),
                    build_kpi_card(
                        "Seasonal rainfall index",
                        "Illustrative",
                        "Not a verified operational product",
                        "#0284c7",
                    ),
                    build_kpi_card(
                        "Station climatology",
                        f"{station['name']} ({station['wmo']})",
                        station["region"],
                        THEME["teal"],
                    ),
                ],
            ),
            html.Div(style=CARD_STYLE, children=[dcc.Graph(figure=figure)]),
        ]
    )


app.layout = html.Div(
    style={
        "fontFamily": "Inter, sans-serif",
        "backgroundColor": THEME["bg"],
        "minHeight": "100vh",
        "display": "flex",
    },
    children=[
        dcc.Store(id="active-nav-store", data="meteograms"),
        dcc.Store(id="tech-session-store", storage_type="session"),
        dcc.Store(id="db-sync-trigger", data=0),
        dcc.Interval(id="observation-refresh", interval=60_000, n_intervals=0),
        html.Div(
            style={
                "width": "255px",
                "minWidth": "255px",
                "backgroundColor": THEME["sidebar"],
                "color": "white",
                "display": "flex",
                "flexDirection": "column",
                "justifyContent": "space-between",
                "padding": "20px 14px",
                "boxSizing": "border-box",
            },
            children=[
                html.Div(
                    [
                        html.Div(
                            [
                                metos_logo("36px", flex="0 0 auto"),
                                html.Img(
                                    src=app.get_asset_url("gears_poster.jpeg"),
                                    alt="Gears mark",
                                    id="sidebar-gears-logo",
                                    style={
                                        "width": "36px",
                                        "height": "36px",
                                        "objectFit": "contain",
                                        "backgroundColor": "white",
                                        "borderRadius": "6px",
                                        "padding": "2px",
                                        "boxSizing": "border-box",
                                        "flex": "0 0 auto",
                                    },
                                ),
                                html.Div(
                                    [
                                        html.Div(
                                            "Operation D",
                                            style={"fontWeight": "700", "fontSize": "16px"},
                                        ),
                                        html.Div(
                                            "MetOS · KENYA METEOROLOGY",
                                            style={"fontSize": "11px", "color": "#94a3b8"},
                                        ),
                                    ]
                                ),
                            ],
                            style={
                                "display": "flex",
                                "alignItems": "center",
                                "gap": "10px",
                                "padding": "0 6px 18px",
                                "borderBottom": "1px solid #334155",
                            },
                        ),
                        html.Div(
                            "OPERATIONAL DESKS",
                            style={
                                "fontSize": "10px",
                                "fontWeight": "700",
                                "color": "#64748b",
                                "margin": "18px 0 8px 8px",
                            },
                        ),
                        html.Div(
                            id="sidebar-nav-buttons",
                            children=[
                                nav_button("Meteograms (Home)", "📈", "nav-meteograms", True),
                                nav_button("Aviation Forecasters", "✈️", "nav-aviation", False),
                                nav_button("Hydromet", "💧", "nav-hydromet", False),
                                nav_button("Forecasters Desk", "🧭", "nav-forecasters", False),
                                nav_button("Climate Analysis", "🌍", "nav-climate", False),
                                nav_button("Technologist Entry", "✍️", "nav-technologist", False),
                            ],
                        ),
                    ]
                ),
            ],
        ),
        html.Div(
            style={
                "flex": "1",
                "display": "flex",
                "flexDirection": "column",
                "overflowX": "hidden",
            },
            children=[
                html.Div(
                    style={
                        "backgroundColor": THEME["surface"],
                        "borderBottom": f"1px solid {THEME['border']}",
                        "padding": "12px 24px",
                        "display": "flex",
                        "justifyContent": "space-between",
                        "alignItems": "center",
                        "flexWrap": "wrap",
                        "gap": "12px",
                    },
                    children=[
                        html.Div(
                            [
                                html.Span(
                                    id="topbar-section-title",
                                    children="Home · Station Meteograms",
                                    style={"fontWeight": "700", "fontSize": "16px"},
                                ),
                                html.Span(
                                    " | Kenya Meteorological Department",
                                    style={"fontSize": "12px", "color": THEME["text_muted"]},
                                ),
                            ]
                        ),
                        html.Div(
                            style={
                                "display": "flex",
                                "alignItems": "center",
                                "gap": "10px",
                                "flexWrap": "wrap",
                            },
                            children=[
                                dcc.DatePickerSingle(
                                    id="date-picker",
                                    date=datetime.now(timezone.utc).date().isoformat(),
                                    display_format="DD/MM/YYYY",
                                    clearable=False,
                                ),
                                html.Div(
                                    style={"width": "140px"},
                                    children=[
                                        html.Label(
                                            "Observation source",
                                            style={"fontSize": "11px", "color": THEME["text_muted"]},
                                        ),
                                        dcc.Dropdown(
                                            id="observation-source",
                                            options=[
                                                {"label": "METAR", "value": "METAR"},
                                                {"label": "SYNOP", "value": "SYNOP"},
                                            ],
                                            value="METAR",
                                            clearable=False,
                                            searchable=False,
                                        )
                                    ],
                                ),
                                html.Div(
                                    style={"width": "195px"},
                                    children=[
                                        dcc.Dropdown(
                                            id="region-filter",
                                            options=[
                                                {"label": f"Region: {region}", "value": region}
                                                for region in REGIONS
                                            ],
                                            value="HIGHLANDS & NAIROBI",
                                            clearable=False,
                                        )
                                    ],
                                ),
                                html.Div(
                                    style={"width": "225px"},
                                    children=[
                                        dcc.Dropdown(
                                            id="station-selector",
                                            options=[
                                                {
                                                    "label": f"{s['name']} ({s['icao']})",
                                                    "value": s["icao"],
                                                }
                                                for s in FORM_737_STATIONS
                                            ],
                                            value=DEFAULT_STATION_ICAO,
                                            clearable=False,
                                        )
                                    ],
                                ),
                                html.Div(
                                    id="topbar-auth-slot",
                                    style={"display": "flex", "alignItems": "center", "gap": "8px"},
                                    children=[
                                        html.Span(id="tech-auth-label"),
                                        html.Button(
                                            "Sign In / Sign Up", id="open-auth-modal-btn", n_clicks=0,
                                        ),
                                        html.Button(
                                            "Sign Out", id="tech-logout-btn", n_clicks=0,
                                            style={"display": "none"},
                                        ),
                                    ],
                                ),
                            ],
                        ),
                    ],
                ),
                html.Div(
                    style={
                        "padding": "20px 24px",
                        "maxWidth": "1480px",
                        "width": "100%",
                        "boxSizing": "border-box",
                    },
                    children=[
                        html.Div(
                            id="wis2-save-status",
                            role="status",
                            style={"marginBottom": "12px", "color": THEME["teal"], "fontSize": "13px"},
                        ),
                        html.Div(id="tech-form-container"),
                        html.Div(id="hydromet-workspace"),
                        html.Div(id="main-section-view"),
                    ],
                ),
            ],
        ),
        html.Div(
            id="auth-modal-backdrop",
            style={
                "display": "flex",
                "position": "fixed",
                "inset": "0",
                "backgroundColor": "#e8eff0",
                "justifyContent": "stretch",
                "alignItems": "stretch",
                "flexWrap": "wrap",
                "zIndex": "1000",
                "boxSizing": "border-box",
                "overflowY": "auto",
            },
            children=[
                html.Div(
                    style={
                        "flex": "1.08",
                        "minWidth": "360px",
                        "backgroundColor": "#0d2124",
                        "color": "white",
                        "padding": "44px 56px",
                        "display": "flex",
                        "flexDirection": "column",
                        "justifyContent": "space-between",
                        "gap": "32px",
                    },
                    children=[
                        html.Div([
                            metos_logo("48px"),
                            html.Img(
                                src=app.get_asset_url("gears_poster.jpeg"),
                                alt="Gears mark",
                                id="login-gears-logo",
                                style={
                                    "width": "48px",
                                    "height": "48px",
                                    "objectFit": "contain",
                                    "backgroundColor": "white",
                                    "borderRadius": "8px",
                                    "padding": "3px",
                                    "boxSizing": "border-box",
                                },
                            ),
                            html.Div([
                                html.Div(
                                    "Operation D",
                                    style={
                                        "fontFamily": "Georgia, serif",
                                        "fontSize": "22px",
                                        "fontWeight": "700",
                                    },
                                ),
                                html.Div(
                                    "Meteorological Operating System",
                                    style={"fontSize": "11px", "color": "#a8c1c5"},
                                ),
                            ]),
                        ], style={"display": "flex", "alignItems": "center", "gap": "14px"}),
                        html.Div([
                            html.H1(
                                ["One system.", html.Br(), "Every desk in sync."],
                                style={
                                    "fontFamily": "Georgia, serif",
                                    "fontSize": "clamp(36px, 5vw, 50px)",
                                    "lineHeight": "1.08",
                                    "margin": "0 0 20px",
                                },
                            ),
                            html.P(
                                "Operation D keeps meteorological work connected, "
                                "from station observations and hydromet monitoring to "
                                "aviation and forecast desks.",
                                style={
                                    "fontSize": "14px",
                                    "lineHeight": "1.65",
                                    "color": "#a8c1c5",
                                    "maxWidth": "440px",
                                    "margin": 0,
                                },
                            ),
                        ]),
                        html.Div([
                            html.Div([
                                html.Div(name, style={
                                    "fontFamily": "Georgia, serif",
                                    "fontSize": "18px",
                                    "fontWeight": "700",
                                }),
                                html.Div(tag, style={
                                    "fontSize": "10px",
                                    "letterSpacing": ".12em",
                                    "color": "#8ba8ad",
                                    "marginTop": "4px",
                                }),
                            ])
                            for name, tag in (
                                ("Technologist", "RECORDS"),
                                ("Hydrologist", "ANALYSES"),
                                ("Aviation", "AERODROMES"),
                                ("Meteorologist", "FORECASTS"),
                            )
                        ], style={"display": "flex", "gap": "24px", "flexWrap": "wrap"}),
                    ],
                ),
                html.Div(
                    role="dialog",
                    **{"aria-modal": "true", "aria-labelledby": "auth-modal-title"},
                    style={
                        **CARD_STYLE,
                        "flex": "1",
                        "minWidth": "360px",
                        "maxWidth": "none",
                        "maxHeight": "none",
                        "overflowY": "auto",
                        "border": "none",
                        "borderRadius": 0,
                        "boxShadow": "none",
                        "backgroundColor": "#e8eff0",
                        "display": "flex",
                        "alignItems": "center",
                        "justifyContent": "center",
                        "padding": "40px 32px",
                        "boxSizing": "border-box",
                    },
                    children=[
                        html.Div(style={"width": "100%", "maxWidth": "410px"}, children=[
                        metos_logo("64px", marginBottom="16px"),
                        html.Div(
                            style={
                                "display": "flex",
                                "justifyContent": "space-between",
                                "alignItems": "center",
                            },
                            children=[
                                html.H3(
                                    "Create your account", id="auth-modal-title",
                                    style={
                                        "fontFamily": "Georgia, serif",
                                        "fontSize": "32px",
                                        "margin": "0 0 6px",
                                    },
                                ),
                                html.Button(
                                    "Close",
                                    id="close-auth-modal-btn",
                                    n_clicks=0,
                                    style={"display": "none"},
                                ),
                            ],
                        ),
                        html.P(
                            "Join the MetOS operational workspace.",
                            id="auth-modal-description",
                            style={"fontSize": "14px", "color": THEME["text_muted"]},
                        ),
                        dcc.Tabs(
                            id="auth-modal-tabs",
                            value="signup",
                            children=[
                                dcc.Tab(
                                    label="Sign in",
                                    value="signin",
                                    children=[
                                        dcc.Input(
                                            id="modal-signin-user",
                                            type="text",
                                            placeholder="Username",
                                            style={
                                                "width": "100%",
                                                "marginTop": "16px",
                                                "padding": "10px",
                                                "boxSizing": "border-box",
                                            },
                                        ),
                                        dcc.Input(
                                            id="modal-signin-pass",
                                            type="password",
                                            placeholder="Password",
                                            style={
                                                "width": "100%",
                                                "marginTop": "8px",
                                                "padding": "10px",
                                                "boxSizing": "border-box",
                                            },
                                        ),
                                        html.Button(
                                            "Sign in",
                                            id="modal-signin-submit",
                                            n_clicks=0,
                                            style={"marginTop": "12px", "padding": "9px 16px"},
                                        ),
                                    ],
                                ),
                                dcc.Tab(
                                    label="Sign up",
                                    value="signup",
                                    children=[
                                        dcc.Input(
                                            id="modal-signup-name",
                                            type="text",
                                            placeholder="Full name",
                                            style={
                                                "width": "100%",
                                                "marginTop": "16px",
                                                "padding": "10px",
                                                "boxSizing": "border-box",
                                            },
                                        ),
                                        dcc.Input(
                                            id="modal-signup-user",
                                            type="text",
                                            placeholder="Username",
                                            style={
                                                "width": "100%",
                                                "marginTop": "8px",
                                                "padding": "10px",
                                                "boxSizing": "border-box",
                                            },
                                        ),
                                        dcc.Input(
                                            id="modal-signup-pass",
                                            type="password",
                                            placeholder="Password (12+ characters)",
                                            style={
                                                "width": "100%",
                                                "marginTop": "8px",
                                                "padding": "10px",
                                                "boxSizing": "border-box",
                                            },
                                        ),
                                        dcc.Dropdown(
                                            id="modal-signup-role",
                                            options=[
                                                {"label": "Technologist", "value": "technologist"},
                                                {"label": "Hydrologist", "value": "hydrologist"},
                                                {"label": "Forecaster", "value": "forecaster"},
                                            ],
                                            value="technologist",
                                            clearable=False,
                                            style={"marginTop": "8px"},
                                        ),
                                        html.Button(
                                            "Create account",
                                            id="modal-signup-submit",
                                            n_clicks=0,
                                            style={"marginTop": "12px", "padding": "9px 16px"},
                                        ),
                                    ],
                                ),
                            ],
                        ),
                        html.Div(
                            id="modal-auth-feedback",
                            style={"marginTop": "10px", "fontSize": "12px", "fontWeight": "600"},
                        ),
                        ]),
                    ],
                ),
            ],
        ),
    ],
)


@app.callback(
    Output("auth-modal-title", "children"),
    Output("auth-modal-description", "children"),
    Input("auth-modal-tabs", "value"),
)
def update_auth_modal_heading(mode):
    if mode == "signup":
        return "Create your account", "Join the MetOS operational workspace."
    return "Sign in", "Use your MetOS username and password."


@app.callback(
    Output("wis2-save-status", "children"),
    Input("observation-refresh", "n_intervals"),
)
def update_wis2_save_status(_interval):
    try:
        status = fetch_wis2_save_status()
    except (sqlite3.Error, psycopg2.Error, OSError):
        app.logger.exception("Failed to load WIS2 save status")
        return html.Span("WIS2 save status unavailable: database error.", style={"color": "#b91c1c"})
    if status is None:
        return html.Span("WIS2: no database save recorded yet.", style={"color": THEME["text_muted"]})
    saved_at, count = status
    return f"WIS2: saved {count} observation(s) to the database at {saved_at}."


@app.callback(
    Output("active-nav-store", "data"),
    Output("sidebar-nav-buttons", "children"),
    Output("topbar-section-title", "children"),
    Input("nav-meteograms", "n_clicks"),
    Input("nav-aviation", "n_clicks"),
    Input("nav-hydromet", "n_clicks"),
    Input("nav-forecasters", "n_clicks"),
    Input("nav-climate", "n_clicks"),
    Input("nav-technologist", "n_clicks"),
    Input("tech-session-store", "data"),
    State("active-nav-store", "data"),
)
def switch_sidebar_nav(
    _meteograms, _aviation, _hydromet, _forecasters, _climate, _technologist, session, _current_nav
):
    nav_map = {
        "nav-meteograms": ("meteograms", "Home · Station Meteograms"),
        "nav-aviation": ("aviation", "Aviation Forecasters · Aerodrome Desk"),
        "nav-hydromet": ("hydromet", "Hydromet · Basin Rainfall"),
        "nav-forecasters": ("forecasters", "Forecasters Desk · Form 737"),
        "nav-climate": ("climate", "Climate Analysis · Monthly Normals"),
        "nav-technologist": ("technologist", "Technologist · Form 737 Entry"),
    }
    all_nav = [
        ("Meteograms (Home)", "📈", "meteograms"),
        ("Aviation Forecasters", "✈️", "aviation"),
        ("Hydromet", "💧", "hydromet"),
        ("Forecasters Desk", "🧭", "forecasters"),
        ("Climate Analysis", "🌍", "climate"),
        ("Technologist Entry", "✍️", "technologist"),
    ]
    role_nav = {
        "hydrologist": ("hydromet",),
        "aviation": ("aviation",),
        "forecaster": ("meteograms", "aviation", "forecasters", "climate"),
        "technologist": ("meteograms", "aviation", "hydromet", "forecasters", "climate", "technologist"),
        "it_admin": tuple(item[2] for item in all_nav),
    }
    defaults = {
        "hydrologist": "hydromet",
        "aviation": "aviation",
        "forecaster": "forecasters",
        "technologist": "technologist",
        "it_admin": "meteograms",
    }
    role = session.get("role") if session else None
    allowed = role_nav.get(
        role,
        ("meteograms",) if session else tuple(item[2] for item in all_nav),
    )
    requested = nav_map.get(ctx.triggered_id)
    if requested and requested[0] in allowed:
        active, title = requested
    elif _current_nav in allowed and ctx.triggered_id != "tech-session-store":
        active, title = nav_map.get(_current_nav, nav_map["nav-meteograms"])
    else:
        active = defaults.get(role, "meteograms")
        title = next(title for nav, title in nav_map.values() if nav == active)
    buttons = [
        nav_button(label, icon, f"nav-{nav}", active == nav)
        for label, icon, nav in all_nav
        if nav in allowed
    ]
    return active, buttons, title


@app.callback(
    Output("tech-form-container", "children"),
    Input("tech-session-store", "data"),
    Input("active-nav-store", "data"),
    State("station-selector", "value"),
)
def render_technologist_entry(session, active_nav, selected_station):
    if active_nav != "technologist":
        return None
    if session and session.get("role") == "technologist":
        return build_technologist_entry_panel(session, selected_station or DEFAULT_STATION_ICAO)
    return html.Div(
        style=CARD_STYLE,
        children=[html.H4("Technologist entry"), html.P("Sign in as a technologist to enter observations.")],
    )


def basin_monitor_layout():
    return html.Div([
        dcc.Store(id="basin-refresh", data=0),
        html.Div([
            html.Div([
                html.Img(
                    src=app.get_asset_url("gears_poster.jpeg"),
                    alt="Gears mark",
                    style={
                        "width": "42px",
                        "height": "42px",
                        "objectFit": "contain",
                        "backgroundColor": "white",
                        "borderRadius": "8px",
                        "padding": "3px",
                        "boxSizing": "border-box",
                    },
                ),
                html.Div([
                    html.H3("HydroMet Watch", style={
                        "margin": "0 0 4px", "fontFamily": "Georgia, serif",
                    }),
                    html.P(
                        "Kenya river basins · gauge and SYNOP observations",
                        style={"margin": 0, "fontSize": "12px", "color": "#a8c1c5"},
                    ),
                ]),
            ], style={"display": "flex", "alignItems": "center", "gap": "12px"}),
            html.Div([
                html.Label("Active basin", htmlFor="basin-selector",
                           style={"fontSize": "12px", "fontWeight": "600", "color": "white"}),
                dcc.Dropdown(id="basin-selector",
                             options=[{"label": x, "value": x} for x in ("Mara", "Tana", "Yala")],
                             value="Tana", clearable=False),
            ], style={"width": "230px", "maxWidth": "100%"}),
        ], style={**CARD_STYLE, "backgroundColor": "#102a32", "color": "white",
                  "border": "none", "display": "flex", "justifyContent": "space-between",
                  "alignItems": "center", "gap": "12px", "flexWrap": "wrap",
                  "marginTop": "16px"}),
        html.Div(id="basin-kpis", style={
            "display": "grid",
            "gridTemplateColumns": "repeat(auto-fit, minmax(205px, 1fr))",
            "gap": "14px",
            "marginTop": "16px",
        }),
        html.Div([
            html.Div([
                html.Div([
                    html.H4("24-hour areal rainfall", style={"margin": "0 0 4px"}),
                    html.P(
                        "Hourly gauge estimates and available IMERG totals · UTC",
                        style={"margin": 0, "fontSize": "12px", "color": THEME["text_muted"]},
                    ),
                ], style={"marginBottom": "8px"}),
                dcc.Graph(
                    id="basin-hyetograph",
                    config={"displayModeBar": False, "responsive": True},
                ),
            ], style={**CARD_STYLE, "flex": "1 1 540px", "minWidth": 0}),
            html.Div([
                html.H4("Active advisories", style={"margin": "0 0 12px"}),
                html.Div(id="basin-advisories"),
                html.P(
                    "Rainfall thresholds are preliminary indicators; river stage is not assessed.",
                    style={"fontSize": "11px", "color": THEME["text_muted"], "marginTop": "14px"},
                ),
            ], style={**CARD_STYLE, "flex": "1 1 280px", "minWidth": 0}),
        ], style={
            "display": "flex",
            "flexWrap": "wrap",
            "gap": "16px",
            "marginTop": "16px",
        }),
        html.Div([
            html.Div([
                html.H4("Basin monitoring map", style={"margin": "0 0 6px"}),
                html.P("Click any basin polygon or station marker on the map to filter.",
                       style={"margin": 0, "fontSize": "12px", "color": THEME["text_muted"]}),
                dcc.Graph(id="basin-map"),
                html.Div(
                    style={"marginTop": "14px", "paddingTop": "12px",
                           "borderTop": f"1px solid {THEME['border']}"},
                    children=[
                        html.Div(
                            style={"display": "flex", "justifyContent": "space-between",
                                   "alignItems": "center", "marginBottom": "8px",
                                   "flexWrap": "wrap", "gap": "8px"},
                            children=[
                                html.Strong("MetOS Hydromet Copilot & Product Generator",
                                            style={"fontSize": "13px"}),
                                html.Div(style={"display": "flex", "gap": "6px"}, children=[
                                    html.Button("Generate Basin Bulletin", id="cp-basin-bulletin",
                                                n_clicks=0, style={"fontSize": "11px", "padding": "5px 10px", "borderRadius": "6px",
                                   "border": f"1px solid {THEME['border']}", "backgroundColor": "#0284c7", "color": "white", "cursor": "pointer"}),
                                    html.Button("Rank All Basins", id="cp-basin-rank",
                                                n_clicks=0, style={"fontSize": "11px", "padding": "5px 10px", "borderRadius": "6px",
                                   "border": f"1px solid {THEME['border']}", "backgroundColor": "#ffffff", "cursor": "pointer"}),
                                    html.Button("Audit Gauge Coverage", id="cp-basin-audit",
                                                n_clicks=0, style={"fontSize": "11px", "padding": "5px 10px", "borderRadius": "6px",
                                   "border": f"1px solid {THEME['border']}", "backgroundColor": "#ffffff", "cursor": "pointer"}),
                                ]),
                            ],
                        ),
                        dcc.Markdown(
                            id="hydromet-copilot-output",
                            style={"backgroundColor": "#f8fafc",
                                   "border": f"1px solid {THEME['border']}",
                                   "borderRadius": "8px", "padding": "10px 12px",
                                   "fontSize": "12px", "lineHeight": "1.55"},
                        ),
                    ],
                ),
            ], style={**CARD_STYLE, "flex": "11 1 540px", "minWidth": 0}),
            html.Div([
                html.Details(open=True, children=[
                    html.Summary("Manual rainfall & database sync"),
                    html.P("Hourly rainfall in mm, for the hour ending at the UTC time below. "
                           "00:00 ends the previous day. The top-bar date selects the displayed "
                           "day. Sign in as a hydrologist or technologist."),
                    html.Label("Gauge"),
                    dcc.Dropdown(id="basin-gauge", clearable=False),
                    html.Label("End date (UTC)"),
                    dcc.DatePickerSingle(id="basin-entry-date",
                                         date=datetime.now(timezone.utc).date().isoformat()),
                    html.Label("End time (UTC)", htmlFor="basin-entry-time"),
                    dcc.Input(id="basin-entry-time", type="text", placeholder="12:00"),
                    html.Label("Rainfall (mm)", htmlFor="basin-entry-value"),
                    dcc.Input(id="basin-entry-value", type="number", min=0),
                    html.Div([
                        html.Button("Save hourly rainfall", id="basin-save", n_clicks=0),
                        html.Button("Sync DB", id="basin-sync", n_clicks=0),
                        html.Button("Sync IMERG · Earthdata", id="basin-imerg-sync", n_clicks=0),
                    ], style={"display": "flex", "gap": "10px", "marginTop": "12px",
                              "flexWrap": "wrap"}),
                    html.P("TAHMO synchronization is not configured."),
                ]),
                html.Details(children=[
                    html.Summary("Manual Tana discharge entry"),
                    html.P("Enter a measured discharge for Tana on the top-bar UTC date. "
                           "The latest reading that day is shown with its gauge identifier; "
                           "outlet status is not verified."),
                    html.Label("River gauge identifier", htmlFor="tana-discharge-gauge"),
                    dcc.Input(id="tana-discharge-gauge", type="text", maxLength=100,
                              placeholder="Gauge name or ID"),
                    html.Label("Observation time (UTC)", htmlFor="tana-discharge-time"),
                    dcc.Input(id="tana-discharge-time", type="text", placeholder="12:00"),
                    html.Label("Measured discharge (m³/s)", htmlFor="tana-discharge-value"),
                    dcc.Input(id="tana-discharge-value", type="number", min=0),
                    html.Button("Save Tana discharge", id="tana-discharge-save", n_clicks=0,
                                style={"marginTop": "12px"}),
                ], style={"marginTop": "16px"}),
                html.Div(id="basin-status", role="status",
                         style={"marginTop": "8px", "fontSize": "12px", "fontWeight": "600",
                                "color": THEME["teal"]}),
                html.Details(children=[
                    html.Summary("NASA GPM IMERG Early · 3-hourly"),
                    html.P("Source: NASA GES DISC GPM_3IMERGHHE (V07). Sign in with an "
                           "Earthdata Login configured on the server to sync."),
                ]),
            ], style={**CARD_STYLE, "flex": "9 1 440px", "minWidth": 0}),
        ], style={"display": "flex", "gap": "16px", "flexWrap": "wrap", "marginTop": "16px"}),
        html.P("Preliminary indicators, not operational flood warnings. Thiessen weights use "
               "CSV gauge coordinates; verify station identity, coverage, boundaries and thresholds. "
               "Daily CSV totals and weather-code estimates are not mixed with hourly gauges."),
    ])


def basin_figures(basins, selected, day):
    features = [{"type": "Feature", "id": key, "properties": {"name": key},
                 "geometry": basin["geometry"]} for key, basin in basins.items()]
    geojson = {"type": "FeatureCollection", "features": features}
    fig = go.Figure()
    for available in (False, True):
        group = [b for b in basins.values() if (b["total"] is not None) == available]
        if not group:
            continue
        fig.add_trace(go.Choroplethmap(
            geojson=geojson, locations=[b["id"] for b in group],
            z=[b["total"] if available else 0 for b in group],
            colorscale="Blues" if available else [[0, "#cbd5e1"], [1, "#cbd5e1"]],
            showscale=available, marker_opacity=0.55, marker_line_width=1,
            customdata=[[b["id"], "", ""] for b in group],
            hovertext=[b["id"] for b in group],
            hovertemplate="%{hovertext}<br>" +
                          ("Partial/complete total: %{z:.1f} mm" if available else "No hourly data")
                          + "<extra></extra>",
            colorbar={"title": "mm"},
        ))
    gauges = [g for b in basins.values() for g in b["gauges"]]
    fig.add_trace(go.Scattermap(
        lat=[g["lat"] for g in gauges], lon=[g["lon"] for g in gauges],
        text=[g["name"] for g in gauges],
        customdata=[[b["id"], g["source"], g["id"]]
                    for b in basins.values() for g in b["gauges"]],
        mode="markers", marker={"size": 8, "color": "#c8102e"},
        hovertemplate="%{text}<extra></extra>", name="Gauge",
    ))
    fig.update_layout(map={"style": "open-street-map", "center": {"lat": 0, "lon": 37},
                           "zoom": 5}, margin={"l": 0, "r": 0, "t": 0, "b": 0},
                      height=620)
    basin = basins[selected]
    chart = make_subplots(specs=[[{"secondary_y": True}]])
    hours = [(datetime.fromisoformat(day) + timedelta(hours=i)).isoformat() for i in range(1, 25)]
    values = basin["hourly"]
    cumulative, total = [], 0.0
    for value in values:
        if value is None:
            cumulative.append(None)
        else:
            total += value
            cumulative.append(total)
    chart.add_trace(go.Bar(x=hours, y=values, name="Hourly areal rainfall (mm)"),
                    secondary_y=False)
    if basin["imerg"]:
        chart.add_trace(go.Scatter(
            x=[record["time"] for record in basin["imerg"]],
            y=[record["rainfall"] for record in basin["imerg"]],
            name="IMERG 3-hour accumulation (mm)", mode="lines+markers",
            line={"color": "#7c3aed", "width": 2, "shape": "hv"},
            marker={"size": 8},
            connectgaps=False,
        ), secondary_y=False)
    chart.add_trace(go.Scatter(x=hours, y=cumulative, name="Cumulative available rainfall (mm)",
                               mode="lines+markers", connectgaps=False), secondary_y=True)
    for threshold, color in zip(basin["thresholds"], ("#eab308", "#f97316", "#dc2626")):
        chart.add_hline(y=threshold, line_dash="dash", line_color=color, secondary_y=True,
                        annotation_text=f"{threshold:g} mm")
    chart.update_layout(title=f"{selected} · hourly ending UTC · {day}", template="plotly_white",
                        height=400, hovermode="x unified")
    chart.update_yaxes(title_text="Hourly mm", secondary_y=False)
    chart.update_yaxes(title_text="Cumulative mm (may be partial)", secondary_y=True)
    return fig, chart


def basin_rainfall_status(total, thresholds):
    if total is None:
        return "NO DATA"
    if total >= thresholds[2]:
        return "SEVERE"
    if total >= thresholds[1]:
        return "WARNING"
    if total >= thresholds[0]:
        return "WATCH"
    return "NORMAL"


def build_basin_advisories(basins):
    colors = {"WATCH": "#d99b12", "WARNING": "#e2641a", "SEVERE": "#c8102e"}
    rank = {"SEVERE": 0, "WARNING": 1, "WATCH": 2}
    advisories = []
    for basin in basins.values():
        status = basin_rainfall_status(basin["total"], basin["thresholds"])
        if status not in colors:
            continue
        threshold = basin["thresholds"][{"WATCH": 0, "WARNING": 1, "SEVERE": 2}[status]]
        advisories.append((rank[status], basin, status, threshold))
    advisories.sort(key=lambda item: (item[0], -item[1]["total"]))
    if not advisories:
        return html.Div(
            "No active rainfall-threshold advisories for the selected UTC day.",
            role="status",
            style={"fontSize": "13px", "color": THEME["text_muted"], "padding": "12px 0"},
        )
    return html.Div([
        html.Div([
            html.Span(style={
                "width": "10px",
                "height": "10px",
                "borderRadius": "50%",
                "backgroundColor": colors[status],
                "flex": "0 0 auto",
                "marginTop": "4px",
            }),
            html.Div([
                html.Div(
                    f"{status.title()}: {basin['id']}",
                    style={"fontWeight": "700", "fontSize": "13px"},
                ),
                html.Div(
                    f"Areal rainfall {basin['total']:.1f} mm, at or above the "
                    f"{status.lower()} threshold of {threshold:g} mm · "
                    f"{basin['reporting']}/{len(basin['gauges'])} gauges reporting.",
                    style={"fontSize": "11px", "color": THEME["text_muted"], "marginTop": "4px"},
                ),
            ]),
        ], style={
            "display": "flex",
            "gap": "10px",
            "alignItems": "flex-start",
            "padding": "12px 0",
            "borderBottom": f"1px solid {THEME['border']}",
        })
        for _, basin, status, threshold in advisories
    ])


@app.callback(
    Output("basin-selector", "value"), Input("basin-map", "clickData"),
    prevent_initial_call=True,
)
def choose_map_basin(click):
    if click and click.get("points"):
        data = click["points"][0].get("customdata")
        if data and data[0] in ("Mara", "Tana", "Yala"):
            return data[0]
    return dash.no_update


@app.callback(
    Output("basin-gauge", "options"), Output("basin-gauge", "value"),
    Input("basin-selector", "value"), Input("basin-map", "clickData"),
    State("date-picker", "date"),
)
def choose_basin_gauges(basin, click, day):
    basins = basin_snapshot(day)
    gauges = basins.get(basin, {}).get("gauges", [])
    options = [{"label": g["name"], "value": json.dumps([g["source"], g["id"]])}
               for g in gauges]
    if click and click.get("points"):
        data = click["points"][0].get("customdata")
        if data and len(data) == 3 and data[0] == basin:
            value = json.dumps(data[1:])
            if any(option["value"] == value for option in options):
                return options, value
    return options, options[0]["value"] if options else None


@app.callback(
    Output("basin-kpis", "children"), Output("basin-advisories", "children"),
    Output("basin-map", "figure"),
    Output("basin-hyetograph", "figure"),
    Input("basin-selector", "value"), Input("date-picker", "date"),
    Input("basin-refresh", "data"), Input("observation-refresh", "n_intervals"),
)
def update_basin_monitor(selected, day, _sync, _timer):
    basins = basin_snapshot(day)
    if selected not in basins:
        return [], build_basin_advisories(basins), go.Figure(), go.Figure()
    basin = basins[selected]
    total = basin["total"]
    thresholds = basin["thresholds"]
    level = basin_rainfall_status(total, thresholds)
    partial = basin["complete"] < len(basin["gauges"]) or any(v is None for v in basin["hourly"])
    detail = "Incomplete gauge coverage / hours" if partial else "All gauges report 24 hours"
    if basin["peak"] is not None:
        detail += f" · peak gauge {basin['peak']:.1f} mm"
    imerg = [record["rainfall"] for record in basin["imerg"] if record["rainfall"] is not None]
    imerg_detail = (f"{len(imerg)}/8 three-hour periods"
                    + (" · partial" if len(imerg) < 8 else "")
                    if basin["imerg"] else "Not synced for this basin and date")
    discharge = basin["discharge"]
    discharge_value = f"{discharge['value']:.1f} m³/s" if discharge else "—"
    discharge_detail = (f"{discharge['gauge']} · {discharge['time'][11:16]} UTC · "
                        "manual; outlet unverified" if discharge
                        else "No Tana discharge for selected day" if selected == "Tana"
                        else "No discharge source configured")
    cards = [
        build_kpi_card("Areal rainfall · UTC day", f"{total:.1f} mm" if total is not None else "—",
                       detail, "#0284c7"),
        build_kpi_card("IMERG rainfall · UTC day",
                       f"{sum(imerg):.1f} mm" if imerg else "—",
                       imerg_detail, "#7c3aed"),
        build_kpi_card("Outlet stage", "—", "No verified outlet gauge configured", "#0f766e"),
        build_kpi_card("Tana discharge · Q" if selected == "Tana" else "Outlet discharge · Q",
                       discharge_value, discharge_detail, "#1d4ed8"),
        build_kpi_card("Flood status", level,
                       "Rainfall threshold only; stage not assessed"
                       + (" · incomplete rainfall" if total is not None and partial else ""),
                       "#c8102e"),
        build_kpi_card("Flood warning", "—", "Official warning source not connected", "#b45309"),
        build_kpi_card("Gauge coverage", f"{basin['reporting']}/{len(basin['gauges'])}",
                       f"{basin['complete']} gauges have all 24 hours", "#0f766e"),
    ]
    return cards, build_basin_advisories(basins), *basin_figures(basins, selected, day)


@app.callback(
    Output("hydromet-copilot-output", "children"),
    Input("cp-basin-bulletin", "n_clicks"),
    Input("cp-basin-rank", "n_clicks"),
    Input("cp-basin-audit", "n_clicks"),
    Input("basin-selector", "value"),
    Input("date-picker", "date"),
    Input("basin-refresh", "data"),
)
def run_hydromet_copilot(_n_bul, _n_rank, _n_aud, selected, day, _refresh):
    basins = basin_snapshot(day)
    if selected not in basins:
        return "Select a river basin to generate hydrological products."
    b = basins[selected]
    total = b["total"]
    thresholds = b["thresholds"]
    status = basin_rainfall_status(total, thresholds)
    trig = ctx.triggered_id

    if trig == "cp-basin-rank":
        lines = ["**Multi-Basin Operational Ranking (UTC Day):**\n"]
        ranked = sorted(basins.values(),
                        key=lambda x: x["total"] if x["total"] is not None else -1.0,
                        reverse=True)
        for item in ranked:
            t_str = f"{item['total']:.1f} mm" if item["total"] is not None else "No data"
            lines.append(f"- **{item['id']} Basin:** Areal Rain **{t_str}** | "
                         f"Reporting Gauges: {item['reporting']}/{len(item['gauges'])}")
        return "\n".join(lines)

    if trig == "cp-basin-audit":
        return (
            f"**Gauge Network Coverage Audit — {selected} Basin ({day} UTC):**\n"
            f"- **Active Reporting Gauges:** {b['reporting']} of {len(b['gauges'])} mapped stations.\n"
            f"- **24-Hour Complete Records:** {b['complete']} gauges have full hourly telemetry.\n"
            f"- **Interpolation Note:** Missing stations are dynamically re-normalized in Thiessen weights."
        )

    rain_str = f"{total:.1f} mm" if total is not None else "No hourly gauge total recorded"
    peak_str = f"{b['peak']:.1f} mm" if b["peak"] is not None else "N/A"
    return (
        f"**KMD DAILY HYDROMET BASIN BULLETIN — {selected.upper()} BASIN ({day} UTC)**\n"
        f"- **Alert Status:** **{status}** (Watch: {thresholds[0]:g} mm | "
        f"Warning: {thresholds[1]:g} mm | Severe: {thresholds[2]:g} mm)\n"
        f"- **Calculated Areal Rainfall:** **{rain_str}** (Peak gauge: {peak_str} | "
        f"{b['reporting']}/{len(b['gauges'])} gauges active).\n"
        f"- **Operational Guidance:** Cross-check hourly gauge accumulations against GPM IMERG "
        f"3-hourly periods and monitor downstream river stage."
    )


def basin_writer():
    if not server.secret_key or not has_request_context():
        return None
    username = server_session.get("basin_user")
    if not isinstance(username, str) or not username:
        return None
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    try:
        cur = conn.cursor()
        cur.execute(f"""SELECT 1 FROM metos_users WHERE username = {ph}
                        AND role IN ('hydrologist', 'technologist') AND is_active = 1""",
                    (username,))
        return username if cur.fetchone() else None
    finally:
        conn.close()


def technologist_writer():
    if not server.secret_key or not has_request_context():
        return None
    username = server_session.get("basin_user")
    if not isinstance(username, str) or not username:
        return None
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"SELECT 1 FROM metos_users WHERE username = {ph} "
            f"AND role = {ph} AND is_active = 1",
            (username, "technologist"),
        )
        return username if cursor.fetchone() else None
    finally:
        conn.close()


@app.callback(
    Output("tech-excel-feedback", "children"),
    Output("db-sync-trigger", "data", allow_duplicate=True),
    Input("tech-excel-upload", "contents"),
    State("tech-excel-upload", "filename"),
    State("date-picker", "date"),
    State("tech-session-store", "data"),
    State("db-sync-trigger", "data"),
    prevent_initial_call=True,
)
def import_technologist_spreadsheet(contents, filename, selected_date, session, sync):
    if not contents:
        return dash.no_update, dash.no_update
    if not session or session.get("role") != "technologist":
        return "Sign in as a technologist before uploading observations.", dash.no_update
    username = technologist_writer()
    if not username:
        return "Sign in as an active technologist; configure METOS_SESSION_SECRET.", dash.no_update
    try:
        selected_year = datetime.fromisoformat(selected_date).year
        result = import_standardized_upload(contents, filename, selected_year)
    except (TypeError, ValueError) as exc:
        return str(exc), dash.no_update
    message = (
        f"Imported {result['stations']} stations ({result['mapped']} with basin matches); "
        f"saved {result['rainfall_imported']} daily readings and skipped "
        f"{result['rainfall_existing']} existing readings. Uploaded by {username}."
    )
    return (
        message,
        (sync or 0) + 1,
    )


@app.callback(
    Output("basin-status", "children"), Output("basin-refresh", "data"),
    Input("basin-save", "n_clicks"), Input("basin-sync", "n_clicks"),
    Input("basin-imerg-sync", "n_clicks"),
    Input("tana-discharge-save", "n_clicks"),
    State("basin-selector", "value"), State("basin-gauge", "value"),
    State("basin-entry-date", "date"), State("basin-entry-time", "value"),
    State("date-picker", "date"),
    State("tana-discharge-gauge", "value"), State("tana-discharge-time", "value"),
    State("tana-discharge-value", "value"),
    State("basin-entry-value", "value"), State("basin-refresh", "data"),
    prevent_initial_call=True,
)
def save_basin_entry(_save, _sync, _imerg_sync, _discharge_save, basin, station,
                     entry_day, clock, selected_day, discharge_gauge, discharge_time,
                     discharge_value, value, revision):
    if ctx.triggered_id == "basin-imerg-sync":
        if not basin_writer():
            return "Sign in as an active hydrologist or technologist to sync IMERG.", dash.no_update
        try:
            count = sync_imerg(basin, selected_day)
        except ImergSyncError as exc:
            return str(exc), dash.no_update
        return (f"IMERG sync: {count}/8 complete periods received; previous complete "
                "periods are retained."), (revision or 0) + 1
    if ctx.triggered_id == "basin-sync":
        return "Database refreshed. TAHMO is not configured.", (revision or 0) + 1
    username = basin_writer()
    if not username:
        return "Sign in as a hydrologist or technologist; configure METOS_SESSION_SECRET.", dash.no_update
    if ctx.triggered_id == "tana-discharge-save":
        try:
            saved = save_tana_discharge(
                basin, discharge_gauge, selected_day, discharge_time, discharge_value, username,
            )
        except ValueError as exc:
            return str(exc), dash.no_update
        if not saved:
            return "A discharge reading already exists for that gauge and time.", dash.no_update
        return "Tana discharge saved.", (revision or 0) + 1
    try:
        source, station_id = parse_hydromet_station(station)
        saved = save_hourly(basin, source, station_id, entry_day, clock, value, username)
    except ValueError as exc:
        return str(exc), dash.no_update
    if not saved:
        return "An observation already exists; nothing was replaced.", dash.no_update
    return "Hourly rainfall saved.", (revision or 0) + 1


@app.callback(
    Output("hydromet-workspace", "children"),
    Input("active-nav-store", "data"),
    Input("tech-session-store", "data"),
)
def render_hydromet_workspace(active_nav, session):
    if active_nav != "hydromet":
        return None
    initialize_default()
    initialize_basin_monitor()
    stations = list_hydromet_stations()
    options = [
        {"label": f"{name} ({'rainfall CSV' if source == 'rainfall_csv' else station_id})",
         "value": json.dumps([source, station_id])}
        for source, station_id, name in stations
    ]
    return dcc.Tabs(value="basin", children=[
        dcc.Tab(label="Overview", value="basin", children=[
            basin_monitor_layout(),
        ]),
        dcc.Tab(label="Weather-code monitor", value="monitor", children=[
            html.Div(id="hydromet-monitor"),
        ]),
        dcc.Tab(label="Rainfall & water level", value="measurements", children=[
            html.Div(style={**CARD_STYLE, "marginTop": "16px"}, children=[
                dcc.Store(id="hydromet-sync", data=0),
                html.H4("Measured hydromet observations"),
                html.P("Select a station and UTC date. CSV and dashboard stations are separate records."),
                html.Label("Station", htmlFor="hydromet-station"),
                dcc.Dropdown(id="hydromet-station", options=options,
                             value=options[0]["value"] if options else None, clearable=False),
                html.Div(id="hydromet-measurements"),
                html.H4("Add an observation"),
                html.P("Sign in as a hydrologist to save. Existing observations are not replaced."),
                html.P(
                    "Hydromet entry is disabled until METOS_SESSION_SECRET is configured."
                    if not server.secret_key else ""
                ),
                dcc.RadioItems(
                    id="hydromet-kind", value="rainfall",
                    options=[{"label": "Daily rainfall (mm)", "value": "rainfall"},
                             {"label": "Water level (m)", "value": "water_level"}],
                ),
                html.Label("Value", htmlFor="hydromet-value"),
                dcc.Input(id="hydromet-value", type="number", debounce=True),
                html.Div([
                    html.Label("Water-level time (HH:MM UTC)", htmlFor="hydromet-time"),
                    dcc.Input(id="hydromet-time", type="text", placeholder="12:00"),
                    html.Label("Gauge reference / datum", htmlFor="hydromet-reference"),
                    dcc.Input(id="hydromet-reference", type="text", maxLength=200),
                ], style={"display": "flex", "gap": "10px", "alignItems": "center",
                          "flexWrap": "wrap", "marginTop": "10px"}),
                html.Button("Save observation", id="hydromet-save", n_clicks=0,
                            style={"marginTop": "12px"}),
                html.Div(id="hydromet-status", role="status"),
            ]),
        ]),
    ])


@app.callback(
    Output("hydromet-monitor", "children"),
    Input("station-selector", "value"),
    Input("date-picker", "date"),
    Input("db-sync-trigger", "data"),
    Input("observation-source", "value"),
    Input("observation-refresh", "n_intervals"),
)
def update_hydromet_monitor(icao, selected_date, _sync, source, _refresh):
    icao = icao or DEFAULT_STATION_ICAO
    station = next(
        (item for item in FORM_737_STATIONS if item["icao"] == icao),
        next(item for item in FORM_737_STATIONS if item["icao"] == DEFAULT_STATION_ICAO),
    )
    if source == "METAR":
        imported = fetch_metar_observations(selected_date, icao)
        manual = pd.DataFrame()
    else:
        imported = fetch_synop_observations(selected_date, icao, f"63{station['wmo'].zfill(3)}")
        manual = fetch_date_observations(selected_date)
        if not manual.empty:
            manual = manual[manual["icao_code"] == icao]
    reports = prepare_observations(source, imported, manual, FORM_737_STATIONS)
    frame = pd.DataFrame()
    if not reports.empty:
        frame = reports.assign(
            obs_hour_utc=reports["observation_time_utc"].dt.strftime("%H00"),
            present_wx_code=reports["present_weather"],
        ).drop_duplicates("obs_hour_utc", keep="last").set_index("obs_hour_utc")
    return render_hydromet(station, frame, selected_date)


def parse_hydromet_station(value):
    try:
        station = json.loads(value)
    except (TypeError, ValueError):
        raise ValueError("Choose a station from the catalogue.") from None
    if (not isinstance(station, list) or len(station) != 2 or
            not all(isinstance(part, str) and part for part in station)):
        raise ValueError("Choose a station from the catalogue.")
    return station


@app.callback(
    Output("hydromet-measurements", "children"),
    Input("hydromet-station", "value"),
    Input("date-picker", "date"),
    Input("hydromet-sync", "data"),
)
def show_hydromet_measurements(selected_station, selected_date, _sync):
    if not selected_station:
        return html.P("No station is available.")
    try:
        source, station_id = parse_hydromet_station(selected_station)
        rain, levels = fetch_hydromet_observations(source, station_id, selected_date)
    except ValueError as exc:
        return html.P(str(exc))
    basins = fetch_hydromet_basins(source, station_id)
    basin_text = ", ".join(
        f"{basin} / {name or code}" if code else basin for basin, code, name in basins
    ) or "Unmapped"
    rain_text = f"{rain[0]:g} mm ({rain[1]})" if rain else "No rainfall observation"
    return html.Div([
        html.P(f"Basin / sub-basin: {basin_text}"),
        html.P(f"Daily rainfall: {rain_text}"),
        html.P("Water levels:"),
        html.Ul([
            html.Li(f"{timestamp} · {value:g} m · {reference} · {origin}")
            for timestamp, value, reference, origin in levels
        ]) if levels else html.P("No water-level observations for this date."),
        html.P("Dashboard station mappings use unverified exact-name CSV coordinate matches."
               if source == "dashboard" else ""),
    ])


def hydromet_writer():
    if not server.secret_key or not has_request_context():
        return None
    username = server_session.get("hydromet_user")
    if not isinstance(username, str) or not username:
        return None
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"SELECT 1 FROM metos_users WHERE username = {ph} AND role = {ph} AND is_active = 1",
            (username, "hydrologist"),
        )
        return username if cursor.fetchone() else None
    finally:
        conn.close()


@app.callback(
    Output("hydromet-status", "children"),
    Output("hydromet-sync", "data"),
    Input("hydromet-save", "n_clicks"),
    State("hydromet-station", "value"),
    State("date-picker", "date"),
    State("hydromet-kind", "value"),
    State("hydromet-value", "value"),
    State("hydromet-time", "value"),
    State("hydromet-reference", "value"),
    State("hydromet-sync", "data"),
    prevent_initial_call=True,
)
def save_hydromet_entry(clicks, station, day, kind, value, clock, reference, sync):
    if not clicks:
        return dash.no_update, dash.no_update
    username = hydromet_writer()
    if not username:
        return "Sign in as a hydrologist; METOS_SESSION_SECRET must be configured.", dash.no_update
    try:
        source, station_id = parse_hydromet_station(station)
        saved = save_hydromet_observation(source, station_id, kind, day, value, clock, reference, username)
    except ValueError as exc:
        return str(exc), dash.no_update
    if not saved:
        return "An observation already exists for that station and date/time; nothing was replaced.", dash.no_update
    return "Observation saved.", (sync or 0) + 1


@app.callback(
    Output("auth-modal-backdrop", "style"),
    Input("open-auth-modal-btn", "n_clicks"),
    Input("close-auth-modal-btn", "n_clicks"),
    Input("tech-session-store", "data"),
)
def toggle_auth_modal(open_clicks, _close_clicks, session):
    if not session:
        return {
            "display": "flex",
            "position": "fixed",
            "inset": "0",
            "backgroundColor": "#e8eff0",
            "justifyContent": "stretch",
            "alignItems": "stretch",
            "flexWrap": "wrap",
            "zIndex": "1000",
            "boxSizing": "border-box",
            "overflowY": "auto",
        }
    return {"display": "none"}


@app.callback(
    Output("tech-session-store", "data"),
    Output("modal-auth-feedback", "children"),
    Output("modal-auth-feedback", "style"),
    Input("modal-signin-submit", "n_clicks"),
    Input("modal-signup-submit", "n_clicks"),
    State("modal-signin-user", "value"),
    State("modal-signin-pass", "value"),
    State("modal-signup-name", "value"),
    State("modal-signup-user", "value"),
    State("modal-signup-pass", "value"),
    State("modal-signup-role", "value"),
    prevent_initial_call=True,
)
def process_modal_auth(
    _signin_clicks,
    _signup_clicks,
    signin_user,
    signin_pass,
    signup_name,
    signup_user,
    signup_pass,
    signup_role,
):
    base_style = {"marginTop": "10px", "fontSize": "12px", "fontWeight": "600"}
    if ctx.triggered_id == "modal-signup-submit":
        success, message = register_user(signup_user, signup_name, signup_pass, signup_role)
        color = "#166534" if success else "#b91c1c"
        return dash.no_update, message, {**base_style, "color": color}
    if ctx.triggered_id == "modal-signin-submit":
        session = authenticate_user(signin_user, signin_pass)
        if session and session.get("role") in ROLE_PERMISSIONS:
            if has_request_context() and server.secret_key:
                server_session.clear()
                if session["role"] in {"technologist", "hydrologist"}:
                    server_session["basin_user"] = session["username"]
                if session["role"] == "hydrologist":
                    server_session["hydromet_user"] = session["username"]
            return session, "", base_style
        return (
            dash.no_update,
            "Invalid credentials or role not permitted.",
            {**base_style, "color": "#b91c1c"},
        )
    return dash.no_update, "", base_style


@app.callback(
    Output("tech-auth-label", "children"),
    Output("tech-auth-label", "style"),
    Output("open-auth-modal-btn", "style"),
    Output("tech-logout-btn", "style"),
    Input("tech-session-store", "data"),
)
def update_topbar_auth_button(session):
    label = {
        "backgroundColor": THEME["teal"], "color": "white", "padding": "5px 11px",
        "borderRadius": "16px", "fontSize": "12px", "fontWeight": "600",
    }
    sign_in = {
        "backgroundColor": THEME["swiss_red"], "color": "white", "border": "none",
        "borderRadius": "6px", "padding": "7px 14px", "fontSize": "12px",
        "fontWeight": "600", "cursor": "pointer",
    }
    sign_out = {
        "backgroundColor": "#f1f5f9", "border": "1px solid #cbd5e1",
        "borderRadius": "6px", "padding": "6px 10px", "fontSize": "12px",
        "cursor": "pointer",
    }
    if session:
        return f"{session['username']} ({session['role']})", label, {"display": "none"}, sign_out
    return "", {"display": "none"}, sign_in, {"display": "none"}


@app.callback(
    Output("tech-session-store", "data", allow_duplicate=True),
    Input("tech-logout-btn", "n_clicks"),
    prevent_initial_call=True,
)
def handle_tech_signout(clicks):
    if clicks and has_request_context() and server.secret_key:
        server_session.clear()
    return None if clicks else dash.no_update


@app.callback(
    Output("db-sync-trigger", "data"),
    Output("entry-status-msg", "children"),
    Input("submit-obs-btn", "n_clicks"),
    Input("submit-metar-btn", "n_clicks"),
    State("tech-session-store", "data"),
    State("db-sync-trigger", "data"),
    State("date-picker", "date"),
    State("entry-station", "value"),
    State("entry-hour", "value"),
    State("entry-temp", "value"),
    State("entry-dew", "value"),
    State("entry-wdir", "value"),
    State("entry-wind", "value"),
    State("entry-qnh", "value"),
    State("entry-oktas", "value"),
    State("entry-wx", "value"),
    State("raw-metar-input", "value"),
    prevent_initial_call=True,
)
def handle_data_entry(
    _manual,
    _metar,
    session,
    sync_count,
    selected_date,
    icao,
    hour,
    temp,
    dew,
    wind_dir,
    wind_speed,
    qnh,
    oktas,
    weather,
    raw_text,
):
    if not session or session.get("role") != "technologist":
        return dash.no_update, "Sign in as Technologist to save observations."
    if ctx.triggered_id == "submit-obs-btn" and _manual:
        if not any(value is not None for value in (temp, dew, wind_dir, wind_speed, qnh, oktas)) and not weather:
            return dash.no_update, "Enter at least one observation before saving."
        save_observation(
            {
                "obs_date": selected_date,
                "obs_hour_utc": hour,
                "icao_code": icao,
                "temp_dry_c": temp,
                "dewpoint_c": dew,
                "wind_dir_deg": wind_dir,
                "wind_speed_kt": wind_speed,
                "pressure_hpa": qnh,
                "cloud_oktas": oktas,
                "present_wx_code": weather or "",
            }
        )
        message = f"Saved {icao} ({hour} UTC on {selected_date})."
    elif ctx.triggered_id == "submit-metar-btn" and _metar and raw_text:
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        if not lines:
            return dash.no_update, "Paste at least one METAR report."
        records = []
        valid_stations = {station["icao"] for station in FORM_737_STATIONS}
        for line in lines:
            time_match = re.search(r"\b(\d{2})(\d{2})(\d{2})Z\b", line.upper())
            tokens = line.upper().split()
            icao_index = 1 if tokens and tokens[0] == "METAR" else 0
            if not time_match or len(tokens) <= icao_index or tokens[icao_index] not in valid_stations:
                return dash.no_update, "Each METAR needs a known station and DDHHMMZ time."
            try:
                day, hour, minute = map(int, time_match.groups())
                observed = datetime.fromisoformat(selected_date).replace(
                    hour=hour, minute=minute, tzinfo=timezone.utc,
                )
                if observed.day != day:
                    return dash.no_update, "METAR day must match the selected UTC date."
            except ValueError:
                return dash.no_update, "Invalid METAR date or time."
            parsed = parse_raw_metar(line, selected_date)
            records.append((
                parsed["icao_code"], observed.isoformat(), line,
                parsed["temp_dry_c"], parsed["dewpoint_c"], parsed["wind_dir_deg"],
                parsed["wind_speed_kt"], parsed["pressure_hpa"],
                f"{parsed['cloud_oktas']} oktas" if parsed["cloud_oktas"] is not None else None,
                parsed["present_wx_code"], "Technologist METAR",
            ))
        save_metar_observations(records)
        message = f"Decoded and saved {len(lines)} METAR report(s)."
    else:
        return dash.no_update, ""
    return (sync_count or 0) + 1, message


@app.callback(
    Output("synop-preview", "children"),
    Output("synop-preview-store", "data"),
    Output("synop-status", "children"),
    Output("db-sync-trigger", "data", allow_duplicate=True),
    Input("preview-synop-btn", "n_clicks"),
    Input("save-synop-btn", "n_clicks"),
    State("raw-synop-input", "value"),
    State("date-picker", "date"),
    State("tech-session-store", "data"),
    State("synop-preview-store", "data"),
    State("db-sync-trigger", "data"),
    State("synop-hour", "value"),
    State("synop-wind-indicator", "value"),
    prevent_initial_call=True,
)
def handle_synop_entry(
    _preview, _save, raw, selected_date, session, preview, sync_count, hour=None, wind_indicator=None,
):
    if not session or session.get("role") != "technologist":
        return None, None, "Sign in as Technologist to save observations.", dash.no_update
    current = {"raw": raw, "date": selected_date, "hour": hour, "wind_indicator": wind_indicator}
    if ctx.triggered_id == "save-synop-btn" and (
        not preview or preview != current
    ):
        return None, None, "Decode the current report, date and header inputs before saving.", dash.no_update
    try:
        report = SynopDecoder().decode(raw, selected_date, hour, wind_indicator)
    except ValueError as exc:
        return None, None, str(exc), dash.no_update

    def show(value, unit=""):
        return f"{value:g}{unit}" if value is not None else "not reported"

    details = html.Div([
        html.Strong(f"{report.icao_code} ({report.wmo_station_id}) · {report.observation_time_utc}"),
        html.Div(f"Wind indicator (iw): {report.raw_synop.split()[1][-1]}"),
        html.Div(f"Temperature: {show(report.temperature_c, ' °C')} · Dewpoint: {show(report.dewpoint_c, ' °C')}"),
        html.Div(f"Wind: {show(report.wind_direction_deg, '°')} / {show(report.wind_speed_kt, ' kt')}"),
        html.Div(f"Station pressure: {show(report.pressure_hpa, ' hPa')} · "
                 f"Sea-level pressure: {show(report.sea_level_pressure_hpa, ' hPa')}"),
        html.Div(f"Cloud: {report.cloud_amount or 'not reported'} · "
                 f"Weather code: {report.present_weather or 'not reported'}"),
    ])
    if ctx.triggered_id == "preview-synop-btn" and _preview:
        return details, current, "Review the decoded values before saving.", dash.no_update
    if ctx.triggered_id == "save-synop-btn" and _save:
        if not SynopRepository().save(report):
            return details, current, "A SYNOP report already exists for this station and time; nothing was replaced.", dash.no_update
        return details, current, "SYNOP observation saved.", (sync_count or 0) + 1
    return dash.no_update, dash.no_update, dash.no_update, dash.no_update


@app.callback(
    Output("station-selector", "options"),
    Output("station-selector", "value"),
    Input("region-filter", "value"),
    State("station-selector", "value"),
)
def filter_station_dropdown(selected_region, selected_station):
    options = [
        {"label": f"{station['name']} ({station['icao']})", "value": station["icao"]}
        for station in FORM_737_STATIONS
        if selected_region == "ALL" or station["region"] == selected_region
    ]
    values = {option["value"] for option in options}
    return options, selected_station if selected_station in values else options[0]["value"]


@app.callback(
    Output("main-section-view", "children"),
    Input("active-nav-store", "data"),
    Input("station-selector", "value"),
    Input("region-filter", "value"),
    Input("date-picker", "date"),
    Input("db-sync-trigger", "data"),
    Input("observation-source", "value"),
    Input("observation-refresh", "n_intervals"),
)
def render_main_section(
    active_nav, icao, selected_region, selected_date, _sync, source="METAR", _refresh=0,
):
    if active_nav in ("technologist", "hydromet"):
        return None
    icao = icao or DEFAULT_STATION_ICAO
    station = next(
        (item for item in FORM_737_STATIONS if item["icao"] == icao),
        next(item for item in FORM_737_STATIONS if item["icao"] == DEFAULT_STATION_ICAO),
    )
    if active_nav == "climate":
        return render_climate(station)
    all_stations = active_nav == "forecasters"
    if source == "METAR":
        imported = fetch_metar_observations(selected_date, None if all_stations else icao)
        manual = pd.DataFrame()
    else:
        wmo = f"63{station['wmo'].zfill(3)}"
        imported = fetch_synop_observations(
            selected_date, None if all_stations else icao, None if all_stations else wmo,
        )
        manual = fetch_date_observations(selected_date)
        if not all_stations and not manual.empty:
            manual = manual[manual["icao_code"] == icao]
    reports = prepare_observations(source, imported, manual, FORM_737_STATIONS)
    if active_nav in ("meteograms", "aviation"):
        return render_observations(station, selected_date, source, reports, active_nav == "aviation")
    if active_nav == "forecasters":
        return render_forecasters(station, selected_region, selected_date, source, reports)
    return render_climate(station)


if __name__ == "__main__":
    app.run(debug=True, use_reloader=False, port=8050)
