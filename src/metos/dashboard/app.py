import json
import os
import re
import sqlite3
import threading
import uuid
from datetime import UTC, datetime, timedelta, timezone

import dash
import pandas as pd
import plotly.graph_objects as go
import psycopg2
from dash import Input, Output, State, ctx, dcc, html
from flask import has_request_context
from flask import session as server_session
from plotly.subplots import make_subplots

from metos.auth.rbac import ROLE_PERMISSIONS, authenticate_user, register_user
from metos.dashboard.components import CARD_STYLE, THEME, build_kpi_card, nav_button
from metos.dashboard.layout import build_layout, build_technologist_entry_panel
from metos.dashboard.observations import prepare_observations
from metos.dashboard.presentation import (
    HOURS_LIST,
    build_columns,
    classify_flight_category,
    compute_alert_styles,
    evaluate_cell_style,
    format_synop_cell,
    load_matrix_from_db,
)
from metos.dashboard.views import (
    render_climate,
    render_forecasters,
    render_hydromet,
    render_observations,
)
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
    recent_station_activity as recent_hydromet_station_activity,
)
from metos.ingestion.hydromet_observations import (
    save_observation as save_hydromet_observation,
)
from metos.ingestion import wis2_pending, wis2_synop
from metos.ingestion.observation_time import infer_observation_time_utc
from metos.ingestion.stations import (
    DASHBOARD_STATIONS,
    DEFAULT_STATION_ICAO,
    FORM_737_STATIONS,
    station_identifier,
    station_wmo_id,
)
from metos.ingestion.storage import (
    SynopRepository,
    fetch_date_observations,
    fetch_metar_observations,
    fetch_synop_observations,
    fetch_wis2_detections,
    fetch_wis2_station_status,
    get_connection,
    parse_raw_metar,
    refresh_wis2_watchdog,
    save_metar_observations,
    save_observation,
)
from metos.ingestion.synop_decoder import SynopDecoder

__all__ = [
    "HOURS_LIST",
    "build_columns",
    "classify_flight_category",
    "compute_alert_styles",
    "evaluate_cell_style",
    "format_synop_cell",
    "load_matrix_from_db",
]

app = dash.Dash(
    __name__,
    title="Operation D · MetOS — One System. Every Desk in Sync.",
    suppress_callback_exceptions=True,
)
server = app.server
server.secret_key = os.environ.get("METOS_SESSION_SECRET")
server.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

app.layout = lambda: build_layout(app)


# Power-law rating curve parameters Q = a * (H - h0)^b for automatic discharge estimation
BASIN_RATING_CURVES = {
    "Tana": {"a": 38.0, "b": 1.78, "h0": 0.50, "watch_m": 3.4, "warn_m": 4.4, "crit_m": 5.4},
    "Mara": {"a": 22.5, "b": 1.70, "h0": 0.35, "watch_m": 2.8, "warn_m": 3.6, "crit_m": 4.5},
    "Yala": {"a": 18.4, "b": 1.68, "h0": 0.30, "watch_m": 2.6, "warn_m": 3.4, "crit_m": 4.2},
}

WIS2_LISTEN_DURATION_SECONDS = 300
WIS2_WATCHDOG_INTERVAL_SECONDS = 60
WIS2_SYNOPTIC_CHECK_HOURS_UTC = frozenset({0, 3, 6, 9, 12, 15, 18})
_wis2_listener_lock = threading.Lock()
_wis2_listener_thread = None
_wis2_watchdog_lock = threading.Lock()
_wis2_watchdog_thread = None


def _run_wis2_listener(client_id):
    try:
        wis2_synop.run(
            wis2_synop.DEFAULT_BROKER,
            wis2_synop.DEFAULT_CACHE_HOST,
            client_id,
            duration_seconds=WIS2_LISTEN_DURATION_SECONDS,
            watchdog=True,
        )
    except Exception:
        app.logger.exception("WIS2 dashboard listener stopped unexpectedly")


def start_wis2_listener():
    """Start one background WIS2 listener run in this dashboard process."""
    global _wis2_listener_thread
    with _wis2_listener_lock:
        if _wis2_listener_thread is not None and _wis2_listener_thread.is_alive():
            return False
        _wis2_listener_thread = threading.Thread(
            target=_run_wis2_listener,
            args=(f"metos-dash-{uuid.uuid4().hex[:8]}",),
            name="metos-wis2-listener",
            daemon=True,
        )
        _wis2_listener_thread.start()
        return True


def _synoptic_check_slot(now, last_check):
    slot = now.replace(minute=0, second=0, microsecond=0)
    if slot.hour not in WIS2_SYNOPTIC_CHECK_HOURS_UTC:
        return None
    if last_check is None:
        return slot if now - slot < timedelta(minutes=1) else None
    return slot if last_check < slot <= now else None


def _check_wis2_watchdog(now=None, last_check=None):
    now = now or datetime.now(UTC)
    wis2_pending.retry(wis2_synop.save_records)
    scheduled_slot = _synoptic_check_slot(now, last_check)
    status = refresh_wis2_watchdog()
    if (
        scheduled_slot is not None
        or status is None
        or status[0] in {"stale", "failed"}
        or (status[0] == "finished" and wis2_synop.save_status_is_stale(5))
    ):
        start_wis2_listener()
    return now


def _run_wis2_watchdog():
    wait = threading.Event()
    last_check = None
    while True:
        try:
            last_check = _check_wis2_watchdog(datetime.now(UTC), last_check)
        except (sqlite3.Error, psycopg2.Error, OSError, RuntimeError, TypeError, ValueError):
            app.logger.exception("WIS2 background watchdog check failed")
        wait.wait(WIS2_WATCHDOG_INTERVAL_SECONDS)


def start_wis2_watchdog():
    """Start one asynchronous WIS2 watchdog in this dashboard process."""
    global _wis2_watchdog_thread
    with _wis2_watchdog_lock:
        if _wis2_watchdog_thread is not None and _wis2_watchdog_thread.is_alive():
            return False
        _wis2_watchdog_thread = threading.Thread(
            target=_run_wis2_watchdog,
            name="metos-wis2-watchdog",
            daemon=True,
        )
        _wis2_watchdog_thread.start()
        return True


def compute_rating_discharge(basin_name: str, level_m: float | None) -> float | None:
    """Computes Q = a * (H - h0)^b when water level is known without a direct Q measurement."""
    if level_m is None or basin_name not in BASIN_RATING_CURVES:
        return None
    rc = BASIN_RATING_CURVES[basin_name]
    effective_head = max(0.0, float(level_m) - rc["h0"])
    return round(rc["a"] * (effective_head ** rc["b"]), 1)
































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
    """List each observed station once its report is saved; hide errors and empty states."""
    try:
        rows = fetch_wis2_station_status()
    except (sqlite3.Error, psycopg2.Error, OSError):
        app.logger.exception("Failed to load WIS2 station status")
        return ""
    return [
        html.Div(
            f"WIS2 {icao or wmo}: observed {observed} UTC; saved to the database at {saved_at}."
        )
        for wmo, icao, observed, saved_at in rows
    ]


@app.callback(
    Output("wis2-import-status", "children"),
    Output("db-sync-trigger", "data", allow_duplicate=True),
    Input("wis2-import-button", "n_clicks"),
    State("db-sync-trigger", "data"),
    prevent_initial_call=True,
)
def request_wis2_import(clicks, sync_count):
    if not clicks:
        return dash.no_update, dash.no_update
    if (
        not has_request_context()
        or server_session.get("role") not in {"technologist", "hydrologist"}
    ):
        return "Sign in as a technologist or hydrologist to request a WIS2 import.", dash.no_update
    try:
        started = start_wis2_listener()
    except (OSError, RuntimeError):
        app.logger.exception("Failed to start a WIS2 listener")
        return "", dash.no_update
    message = "WIS2 listener started." if started else "A WIS2 listener is already running."
    message += " New observations appear within 60 seconds, marked pending until saved."
    return (
        message,
        (sync_count or 0) + 1,
    )


@app.callback(
    Output("wis2-watchdog-status", "children"),
    Input("observation-refresh", "n_intervals"),
)
def update_wis2_watchdog(_interval):
    """Keep the background watchdog running; its failures are logged, not displayed."""
    try:
        start_wis2_watchdog()
    except RuntimeError:
        app.logger.exception("Failed to start WIS2 background watchdog")
    return ""


@app.callback(
    Output("wis2-detection-details", "children"),
    Output("wis2-detection-alert", "style"),
    Output("wis2-visible-detection", "data"),
    Output("wis2-dismissed-detection", "data"),
    Output("wis2-dismiss-alerts", "disabled"),
    Input("observation-refresh", "n_intervals"),
    Input("wis2-dismiss-alerts", "n_clicks"),
    State("wis2-dismissed-detection", "data"),
    State("wis2-visible-detection", "data"),
)
def update_wis2_detection_alert(_interval, _clicks, dismissed, visible):
    dismissed = dismissed if isinstance(dismissed, int) and dismissed >= 0 else 0
    visible = visible if isinstance(visible, int) and visible >= 0 else 0
    new_dismissed = dash.no_update
    if ctx.triggered_id == "wis2-dismiss-alerts":
        dismissed = max(dismissed, visible)
        new_dismissed = dismissed
    try:
        detections = fetch_wis2_detections(dismissed)
    except (sqlite3.Error, psycopg2.Error, OSError):
        app.logger.exception("Failed to load WIS2 detections")
        return (
            "WIS2 detection alerts unavailable: database error.",
            {"backgroundColor": "#fee2e2", "padding": "12px", "marginBottom": "12px"},
            0, dash.no_update, True,
        )
    if not detections:
        return None, {"display": "none"}, 0, new_dismissed, True
    details = [
        html.Strong("WIS2 SYNOP detections"),
        html.Ul([
            html.Li(
                f"{icao or wmo} (WMO {wmo}): observed {observed}; "
                f"detected {detected} · {source}"
            )
            for _, detected, wmo, icao, observed, source in detections
        ]),
    ]
    if len(detections) == 50:
        details.append(html.Div("Showing up to 50 alerts; dismiss these to see any remaining alerts."))
    return (
        details,
        {"backgroundColor": "#fef3c7", "border": "1px solid #d97706",
         "padding": "12px", "marginBottom": "12px"},
        detections[-1][0], new_dismissed, False,
    )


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
        (item for item in DASHBOARD_STATIONS if station_identifier(item) == icao),
        next(item for item in FORM_737_STATIONS if item["icao"] == DEFAULT_STATION_ICAO),
    )
    if source == "METAR":
        imported = fetch_metar_observations(selected_date, icao)
        manual = pd.DataFrame()
    else:
        imported = fetch_synop_observations(selected_date, icao, station_wmo_id(station))
        manual = fetch_date_observations(selected_date)
        if not manual.empty:
            manual = manual[manual["icao_code"] == icao]
    reports = prepare_observations(source, imported, manual, DASHBOARD_STATIONS)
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
    Output("hydromet-station", "options"),
    Output("hydromet-station", "value"),
    Input("active-nav-store", "data"),
    Input("observation-refresh", "n_intervals"),
    State("hydromet-station", "value"),
)
def update_hydromet_station_dropdown(active_nav, _refresh, selected_station):
    if active_nav != "hydromet":
        return dash.no_update, dash.no_update
    stations = list_hydromet_stations()
    activity = recent_hydromet_station_activity()
    stations.sort(key=lambda station: (station[0], station[1]) not in activity)
    options = []
    for source, station_id, name in stations:
        label = f"{name} ({'rainfall CSV' if source == 'rainfall_csv' else station_id})"
        observed = activity.get((source, station_id))
        if observed:
            label += f" · updated {observed}"
        options.append({"label": label, "value": json.dumps([source, station_id])})
    values = {option["value"] for option in options}
    value = selected_station if selected_station in values else (
        options[0]["value"] if options else None
    )
    return options, value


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
                server_session["role"] = session["role"]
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
        valid_stations = {station_identifier(station) for station in DASHBOARD_STATIONS}
        for line in lines:
            time_match = re.search(r"\b(\d{2})(\d{2})(\d{2})Z\b", line.upper())
            tokens = line.upper().split()
            icao_index = 1 if tokens and tokens[0] == "METAR" else 0
            if not time_match or len(tokens) <= icao_index or tokens[icao_index] not in valid_stations:
                return dash.no_update, "Each METAR needs a known station and DDHHMMZ time."
            try:
                day, hour, minute = map(int, time_match.groups())
                observed = infer_observation_time_utc(selected_date, day, hour, minute)
            except ValueError:
                return dash.no_update, "Invalid METAR date or time."
            parsed = parse_raw_metar(line, observed.date().isoformat())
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
    Input("observation-refresh", "n_intervals"),
    State("station-selector", "value"),
)
def filter_station_dropdown(selected_region, _refresh=0, selected_station=None):
    activity = {}
    try:
        now = datetime.now(UTC)
        cutoff = now - timedelta(hours=24)
        for _wmo, icao, observed, _saved_at in fetch_wis2_station_status():
            timestamp = datetime.fromisoformat(observed).astimezone(UTC)
            if cutoff <= timestamp <= now:
                activity[icao or _wmo] = timestamp
    except (sqlite3.Error, psycopg2.Error, OSError, TypeError, ValueError):
        app.logger.exception("Failed to refresh recent WIS2 station activity")
    stations = [
        station
        for station in DASHBOARD_STATIONS
        if selected_region == "ALL" or station["region"] == selected_region
    ]
    stations.sort(key=lambda station: station_identifier(station) not in activity)
    options = []
    for station in stations:
        identifier = station_identifier(station)
        label = f"{station['name']} ({identifier})"
        if identifier in activity:
            label += f" · WIS2 {activity[identifier].strftime('%d %b %H:%M UTC')}"
        options.append({"label": label, "value": identifier})
    values = {option["value"] for option in options}
    return options, selected_station if selected_station in values else options[0]["value"]


@app.callback(
    Output("meteogram-window-control", "style"),
    Output("meteogram-smoothing-control", "style"),
    Output("meteogram-gap-control", "style"),
    Input("active-nav-store", "data"),
)
def show_meteogram_window(active_nav):
    if active_nav == "meteograms":
        return {"width": "140px"}, {"width": "175px"}, {"width": "175px"}
    return ({"display": "none"},) * 3


def pending_wis2_reports(dates, icao=None, wmo=None):
    columns = [
        "wmo_station_id", "icao_code", "observation_time_utc", "temperature_c", "dewpoint_c",
        "wind_direction_deg", "wind_speed_kt", "pressure_hpa", "sea_level_pressure_hpa",
        "cloud_amount", "present_weather", "precipitation_mm", "raw_synop", "source",
    ]
    records = []
    for _, _, _, _, record in wis2_pending.pending_records():
        observed = datetime.fromisoformat(record[2]).astimezone(UTC)
        if observed.date().isoformat() not in dates:
            continue
        if icao and record[0] != wmo and record[1] != icao:
            continue
        records.append((*record[:-1], "WIS2 pending"))
    return pd.DataFrame(records, columns=columns)


@app.callback(
    Output("main-section-view", "children"),
    Input("active-nav-store", "data"),
    Input("station-selector", "value"),
    Input("region-filter", "value"),
    Input("date-picker", "date"),
    Input("db-sync-trigger", "data"),
    Input("observation-source", "value"),
    Input("observation-refresh", "n_intervals"),
    Input("meteogram-hours", "value"),
    Input("meteogram-smoothing", "value"),
    Input("meteogram-max-gap", "value"),
)
def render_main_section(
    active_nav, icao, selected_region, selected_date, _sync, source="SYNOP", _refresh=0,
    meteogram_hours=24, smooth_mode="pchip", max_gap_hours=3,
):
    if active_nav in ("technologist", "hydromet"):
        return None
    icao = icao or DEFAULT_STATION_ICAO
    station = next(
        (item for item in DASHBOARD_STATIONS if station_identifier(item) == icao),
        next(item for item in FORM_737_STATIONS if item["icao"] == DEFAULT_STATION_ICAO),
    )
    if active_nav == "climate":
        return render_climate(station)
    all_stations = active_nav == "forecasters"
    window = None
    dates = [selected_date]
    observation_limit = False
    if active_nav == "meteograms":
        now = datetime.now(UTC)
        day_start = datetime.fromisoformat(selected_date).replace(tzinfo=UTC)
        end = now if day_start.date() == now.date() else day_start + timedelta(days=1)
        observation_limit = meteogram_hours == "24-observations"
        period_hours = 168 if observation_limit else meteogram_hours
        start = end - timedelta(hours=period_hours)
        window = (start, end)
        dates = []
        day = start.date()
        last_day = (end - timedelta(microseconds=1)).date()
        while day <= last_day:
            dates.append(day.isoformat())
            day += timedelta(days=1)
    if source == "METAR":
        imported = pd.concat(
            [fetch_metar_observations(date, None if all_stations else icao) for date in dates],
            ignore_index=True,
        )
        manual = pd.DataFrame()
    else:
        wmo = station_wmo_id(station)
        pending = pending_wis2_reports(
            dates, None if all_stations else icao, None if all_stations else wmo,
        )
        database_error = False
        try:
            imported = pd.concat(
                [
                    fetch_synop_observations(
                        date, None if all_stations else icao, None if all_stations else wmo,
                    )
                    for date in dates
                ],
                ignore_index=True,
            )
            manual = pd.concat(
                [fetch_date_observations(date) for date in dates], ignore_index=True,
            )
        except (sqlite3.Error, psycopg2.Error, pd.errors.DatabaseError, OSError):
            app.logger.exception("Unable to load saved SYNOP observations")
            imported, manual = pd.DataFrame(), pd.DataFrame()
            database_error = True
        if not pending.empty:
            if not imported.empty:
                cached_keys = set(zip(
                    pending["wmo_station_id"],
                    pd.to_datetime(pending["observation_time_utc"], utc=True),
                ))
                keys = pd.Series(
                    list(zip(imported["wmo_station_id"],
                             pd.to_datetime(imported["observation_time_utc"], utc=True))),
                    index=imported.index,
                )
                imported = imported.loc[
                    ~(imported["source"].isin(["WIS2 BUFR", "WIS2 FM-12"])
                      & keys.isin(cached_keys))
                ]
            imported = pd.concat([imported, pending], ignore_index=True)
        if not all_stations and not manual.empty:
            manual = manual[manual["icao_code"] == icao]
    reports = prepare_observations(source, imported, manual, DASHBOARD_STATIONS)
    if window and not reports.empty:
        times = reports["observation_time_utc"]
        reports = reports[(times >= window[0]) & (times < window[1])]
    if observation_limit and not reports.empty:
        reports = reports.sort_values(
            "observation_time_utc", kind="stable"
        ).tail(24)
        window = (reports["observation_time_utc"].iloc[0], end)
    if active_nav in ("meteograms", "aviation"):
        view = render_observations(
            station, selected_date, source, reports, active_nav == "aviation", window,
            smooth_mode, max_gap_hours,
        )
        if source != "METAR" and database_error:
            return html.Div([
                html.P("Saved observations unavailable: database error. Showing cached pending reports.",
                       role="alert"),
                view,
            ])
        return view
    if active_nav == "forecasters":
        view = render_forecasters(station, selected_region, selected_date, source, reports)
        if source != "METAR" and database_error:
            return html.Div([
                html.P("Saved observations unavailable: database error. Showing cached pending reports.",
                       role="alert"),
                view,
            ])
        return view
    return render_climate(station)


if __name__ == "__main__":
    app.run(debug=True, use_reloader=False, port=8050)
