import dash
import plotly.graph_objects as go
from dash import Input, Output, State, ctx, dash_table, dcc, html
from plotly.subplots import make_subplots

STATIONS = {
    "WEBUYE_NZOIA": {
        "label": "Webuye · Nzoia",
        "station": "Webuye",
        "basin": "Nzoia",
        "basin_key": "NZOIA",
        "lat": 0.60,
        "lon": 34.77,
        "watch_m": 3.0,
        "warning_m": 3.8,
        "critical_m": 4.6,
        "rain_7d_mm": 31.5,
        "synop": {
            "temp_c": 24, "pressure_hpa": 1013, "rh_pct": 81,
            "wind_kt": 4, "wind_dir": 180,
        },
        "series": [
            {"ts": "3 Dec, 06:00", "level_m": 2.36, "rain_mm": 2.0},
            {"ts": "4 Dec, 06:00", "level_m": 2.51, "rain_mm": 3.5},
            {"ts": "5 Dec, 06:00", "level_m": 2.75, "rain_mm": 4.0},
            {"ts": "6 Dec, 06:00", "level_m": 3.16, "rain_mm": 6.5},
            {"ts": "7 Dec, 06:00", "level_m": 3.37, "rain_mm": 4.5},
            {"ts": "8 Dec, 06:00", "level_m": 3.53, "rain_mm": 5.0},
            {"ts": "9 Dec, 06:00", "level_m": 3.93, "rain_mm": 6.0},
        ],
    },
    "GARSEN_TANA": {
        "label": "Garsen · Tana",
        "station": "Garsen",
        "basin": "Tana",
        "basin_key": "TANA",
        "lat": -2.27,
        "lon": 40.11,
        "watch_m": 3.4,
        "warning_m": 4.2,
        "critical_m": 5.0,
        "rain_7d_mm": 24.0,
        "synop": {
            "temp_c": 31, "pressure_hpa": 1010, "rh_pct": 74,
            "wind_kt": 9, "wind_dir": 120,
        },
        "series": [
            {"ts": "3 Dec, 06:00", "level_m": 2.80, "rain_mm": 1.5},
            {"ts": "4 Dec, 06:00", "level_m": 2.95, "rain_mm": 2.0},
            {"ts": "5 Dec, 06:00", "level_m": 3.10, "rain_mm": 3.5},
            {"ts": "6 Dec, 06:00", "level_m": 3.28, "rain_mm": 5.0},
            {"ts": "7 Dec, 06:00", "level_m": 3.42, "rain_mm": 4.0},
            {"ts": "8 Dec, 06:00", "level_m": 3.55, "rain_mm": 4.5},
            {"ts": "9 Dec, 06:00", "level_m": 3.64, "rain_mm": 3.5},
        ],
    },
    "ATHI_BRIDGE": {
        "label": "Athi River · Athi",
        "station": "Athi River",
        "basin": "Athi",
        "basin_key": "ATHI",
        "lat": -1.45,
        "lon": 36.98,
        "watch_m": 2.8,
        "warning_m": 3.6,
        "critical_m": 4.4,
        "rain_7d_mm": 18.2,
        "synop": {
            "temp_c": 23, "pressure_hpa": 1015, "rh_pct": 76,
            "wind_kt": 7, "wind_dir": 90,
        },
        "series": [
            {"ts": "3 Dec, 06:00", "level_m": 1.85, "rain_mm": 1.0},
            {"ts": "4 Dec, 06:00", "level_m": 1.92, "rain_mm": 2.2},
            {"ts": "5 Dec, 06:00", "level_m": 2.05, "rain_mm": 3.0},
            {"ts": "6 Dec, 06:00", "level_m": 2.20, "rain_mm": 4.0},
            {"ts": "7 Dec, 06:00", "level_m": 2.32, "rain_mm": 3.0},
            {"ts": "8 Dec, 06:00", "level_m": 2.40, "rain_mm": 2.5},
            {"ts": "9 Dec, 06:00", "level_m": 2.48, "rain_mm": 2.5},
        ],
    },
}

BASINS = {
    "NZOIA": {
        "name": "Webuye · Nzoia Basin",
        "short": "Nzoia",
        "center": (0.60, 34.85),
        "outlet_gauge": "1DD01_WEBUYE",
        "yellow_mm": 15.0,
        "orange_mm": 30.0,
        "red_mm": 50.0,
        "polygon": [[0.15, 34.35], [1.15, 34.45], [1.10, 35.35], [0.20, 35.20], [0.15, 34.35]],
    },
    "TANA": {
        "name": "Garissa · Tana Basin",
        "short": "Tana",
        "center": (-0.55, 38.45),
        "outlet_gauge": "4DE02_GARISSA",
        "yellow_mm": 15.0,
        "orange_mm": 30.0,
        "red_mm": 50.0,
        "polygon": [[-1.10, 37.10], [0.05, 37.20], [-0.20, 39.80], [-1.35, 39.70], [-1.10, 37.10]],
    },
    "ATHI": {
        "name": "Athi River · Athi Basin",
        "short": "Athi",
        "center": (-1.55, 37.45),
        "outlet_gauge": "3DA02_ATHI",
        "yellow_mm": 15.0,
        "orange_mm": 30.0,
        "red_mm": 50.0,
        "polygon": [[-1.85, 36.65], [-1.15, 36.75], [-1.45, 38.25], [-2.15, 38.10], [-1.85, 36.65]],
    },
    "EWASO": {
        "name": "Archer's Post · Ewaso Ng'iro",
        "short": "Ewaso Ng'iro",
        "center": (0.65, 37.55),
        "outlet_gauge": "5E03_ARCHERS",
        "yellow_mm": 12.0,
        "orange_mm": 25.0,
        "red_mm": 45.0,
        "polygon": [[0.10, 36.75], [1.25, 36.85], [1.20, 38.45], [0.15, 38.30], [0.10, 36.75]],
    },
    "RIFT": {
        "name": "Naivasha · Rift Valley Basin",
        "short": "Rift",
        "center": (-0.65, 36.25),
        "outlet_gauge": "2GB01_MALEWA",
        "yellow_mm": 15.0,
        "orange_mm": 30.0,
        "red_mm": 50.0,
        "polygon": [[-0.95, 35.55], [-0.20, 35.65], [-0.35, 36.90], [-1.10, 36.80], [-0.95, 35.55]],
    },
}

COLORS = {
    "navy": "#14363b",
    "teal": "#0f6e78",
    "page": "#f2f6f6",
    "border": "#e0e9e9",
    "ink": "#173438",
    "muted": "#708488",
    "watch": "#c18a13",
    "warning": "#d96b1f",
    "critical": "#c93b3b",
    "normal": "#17816f",
}

STATUS_COLORS = {
    "Normal": COLORS["normal"],
    "Watch": COLORS["watch"],
    "Warning": COLORS["warning"],
    "Critical": COLORS["critical"],
}

app = dash.Dash(__name__, title="Operation D · MetOS — One System. Every Desk in Sync.")


def get_status(level_m, station):
    if level_m >= station["critical_m"]:
        return "Critical"
    if level_m >= station["warning_m"]:
        return "Warning"
    if level_m >= station["watch_m"]:
        return "Watch"
    return "Normal"


def status_badge(status):
    color = STATUS_COLORS[status]
    return html.Span(
        [html.Span(className="status-dot"), status],
        className="status-badge",
        style={"--status-color": color},
    )


def make_chart(station):
    series = station["series"]
    dates = [point["ts"].split(",")[0] for point in series]
    levels = [point["level_m"] for point in series]
    rainfall = [point["rain_mm"] for point in series]

    fig = make_subplots(specs=[[{"secondary_y": True}]])
    fig.add_trace(
        go.Bar(
            x=dates,
            y=rainfall,
            name="Rainfall",
            marker_color="#d9eff0",
            hovertemplate="%{x}<br>Rainfall: %{y:.1f} mm<extra></extra>",
        ),
        secondary_y=True,
    )
    fig.add_trace(
        go.Scatter(
            x=dates,
            y=levels,
            name="River level",
            mode="lines+markers",
            line={"color": COLORS["teal"], "width": 3, "shape": "spline"},
            marker={"size": 7, "color": COLORS["teal"]},
            hovertemplate="%{x}<br>River level: %{y:.2f} m<extra></extra>",
        ),
        secondary_y=False,
    )

    for label, key, color in (
        ("Watch", "watch_m", COLORS["watch"]),
        ("Warning", "warning_m", COLORS["warning"]),
        ("Critical", "critical_m", COLORS["critical"]),
    ):
        fig.add_hline(
            y=station[key],
            line_dash="dot",
            line_width=1.5,
            line_color=color,
            annotation_text=f"{label} · {station[key]:.1f} m",
            annotation_position="top left",
            annotation_font_color=color,
            secondary_y=False,
        )

    fig.update_layout(
        height=330,
        margin={"l": 8, "r": 8, "t": 28, "b": 8},
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"family": "Inter, system-ui, sans-serif", "color": COLORS["muted"], "size": 11},
        legend={"orientation": "h", "y": 1.13, "x": 0, "font": {"size": 11}},
        bargap=0.55,
        hovermode="x unified",
    )
    fig.update_xaxes(showgrid=False, linecolor=COLORS["border"])
    fig.update_yaxes(
        title_text="River level (m)",
        showgrid=True,
        gridcolor="#edf2f2",
        zeroline=False,
        secondary_y=False,
    )
    fig.update_yaxes(
        title_text="Rain (mm)",
        showgrid=False,
        rangemode="tozero",
        secondary_y=True,
    )
    return fig


def make_basin_map():
    station_by_basin = {
        station["basin_key"]: station for station in STATIONS.values()
    }
    fig = go.Figure()

    for basin_key, basin in BASINS.items():
        station = station_by_basin.get(basin_key)
        if station:
            latest_level = station["series"][-1]["level_m"]
            status = get_status(latest_level, station)
            fill_color = STATUS_COLORS[status]
            status_text = f"River status: {status}"
        else:
            fill_color = "#9aabad"
            status_text = "No seeded station observations"

        polygon = basin["polygon"]
        fig.add_trace(go.Scattergeo(
            lon=[point[1] for point in polygon],
            lat=[point[0] for point in polygon],
            mode="lines",
            fill="toself",
            fillcolor=fill_color,
            opacity=0.28,
            line={"color": fill_color, "width": 1.5},
            name=basin["short"],
            customdata=[[
                basin["name"],
                status_text,
                basin["outlet_gauge"],
                basin["yellow_mm"],
                basin["orange_mm"],
                basin["red_mm"],
            ]] * len(polygon),
            hovertemplate=(
                "<b>%{customdata[0]}</b><br>%{customdata[1]}"
                "<br>Outlet gauge: %{customdata[2]}"
                "<br>Rain thresholds (yellow / orange / red): "
                "%{customdata[3]:.0f} / %{customdata[4]:.0f} / "
                "%{customdata[5]:.0f} mm<extra></extra>"
            ),
        ))

    monitored = [
        station for station in STATIONS.values()
    ]
    fig.add_trace(go.Scattergeo(
        lon=[station["lon"] for station in monitored],
        lat=[station["lat"] for station in monitored],
        mode="markers+text",
        text=[station["station"] for station in monitored],
        textposition="top center",
        textfont={"size": 10, "color": COLORS["ink"]},
        marker={
            "size": 9,
            "color": [
                STATUS_COLORS[get_status(station["series"][-1]["level_m"], station)]
                for station in monitored
            ],
            "line": {"color": "white", "width": 1.5},
        },
        name="Monitoring stations",
        hovertemplate="%{text}<br>%{lat:.2f}°, %{lon:.2f}°<extra></extra>",
    ))
    fig.update_layout(
        height=370,
        margin={"l": 0, "r": 0, "t": 0, "b": 0},
        paper_bgcolor="rgba(0,0,0,0)",
        font={"family": "Inter, system-ui, sans-serif", "color": COLORS["muted"], "size": 10},
        legend={"orientation": "h", "y": 0, "x": 0, "font": {"size": 10}},
        geo={
            "scope": "africa",
            "projection": {"type": "mercator"},
            "center": {"lat": -0.5, "lon": 37.2},
            "lonaxis": {"range": [33.5, 40.2]},
            "lataxis": {"range": [-3.3, 2.0]},
            "showland": True,
            "landcolor": "#f4f8f8",
            "showocean": True,
            "oceancolor": "#eaf3f3",
            "showcoastlines": False,
            "showcountries": True,
            "countrycolor": "#cbd8d9",
            "showframe": False,
        },
    )
    return fig


def metric_card(label, value, note, accent=None):
    return html.Div(
        [
            html.Div(label, className="metric-label"),
            html.Div(
                value,
                className="metric-value",
                style={"color": accent or COLORS["teal"]},
            ),
            html.Div(note, className="metric-note"),
        ],
        className="metric-card",
    )


def overview_rows():
    rows = []
    for station in STATIONS.values():
        latest = station["series"][-1]["level_m"]
        previous = station["series"][-2]["level_m"]
        rows.append({
            "station": station["station"],
            "basin": station["basin"],
            "outlet_gauge": BASINS[station["basin_key"]]["outlet_gauge"],
            "level": f"{latest:.2f} m",
            "change": f"+{latest - previous:.2f} m",
            "rain": f"{station['rain_7d_mm']:.1f} mm",
            "status": get_status(latest, station),
        })
    return rows


def role_workspace(role_key):
    role = ROLES[role_key]
    if role_key == "technologist":
        rows = [
            {
                "Station": station["station"],
                "Basin": station["basin"],
                "Latest rainfall": f"{station['series'][-1]['rain_mm']:.1f} mm",
                "Latest level": f"{station['series'][-1]['level_m']:.2f} m",
                "Status": get_status(station["series"][-1]["level_m"], station),
            }
            for station in STATIONS.values()
        ]
        panel = dash_table.DataTable(
            data=rows,
            columns=[{"name": name, "id": name} for name in rows[0]],
            style_as_list_view=True,
            style_table={"overflowX": "auto"},
            style_cell={"padding": "12px", "textAlign": "left", "fontSize": "12px"},
        )
        note = "Seeded records only. Use the signed-in production dashboard for persistent spreadsheet imports."
    elif role_key == "aviation":
        rows = []
        for station in STATIONS.values():
            synop = station["synop"]
            if synop["rh_pct"] >= 80:
                category = "Reduced visibility watch"
            elif synop["wind_kt"] >= 15:
                category = "Crosswind review"
            else:
                category = "Routine review"
            rows.append(html.Div([
                html.Div(station["station"], style={"fontWeight": "700"}),
                html.Div(
                    f"{synop['temp_c']} °C · RH {synop['rh_pct']}% · "
                    f"Wind {synop['wind_dir']}° at {synop['wind_kt']} kt",
                    style={"fontSize": "12px", "color": COLORS["muted"], "marginTop": "5px"},
                ),
                html.Div(category, style={"fontSize": "11px", "marginTop": "6px"}),
            ], style={
                "backgroundColor": "#f4f8f8",
                "borderRadius": "9px",
                "padding": "14px",
            }))
        panel = html.Div(rows, style={
            "display": "grid",
            "gridTemplateColumns": "repeat(auto-fit, minmax(220px, 1fr))",
            "gap": "12px",
        })
        note = "Illustrative station conditions only; not an aerodrome METAR/TAF product."
    else:
        names = [station["station"] for station in STATIONS.values()]
        figure = go.Figure()
        figure.add_trace(go.Bar(
            x=names,
            y=[station["synop"]["temp_c"] for station in STATIONS.values()],
            name="Temperature (°C)",
            marker_color=COLORS["critical"],
        ))
        figure.add_trace(go.Scatter(
            x=names,
            y=[station["synop"]["pressure_hpa"] for station in STATIONS.values()],
            name="Pressure (hPa)",
            mode="lines+markers",
            yaxis="y2",
            line={"color": COLORS["teal"], "width": 2.5},
        ))
        figure.update_layout(
            template="plotly_white",
            height=330,
            margin={"l": 35, "r": 35, "t": 24, "b": 30},
            yaxis={"title": "Temperature (°C)"},
            yaxis2={"title": "Pressure (hPa)", "overlaying": "y", "side": "right"},
            legend={"orientation": "h", "y": 1.12},
        )
        panel = dcc.Graph(figure=figure, config={"displayModeBar": False})
        note = "Seeded synoptic values for interface preview; not an issued forecast."
    return html.Div([
        html.Div(role["subtitle"], className="eyebrow"),
        html.H1(role["title"]),
        html.P(note, className="subtitle"),
        html.Div(panel, className="panel"),
    ])


station_readings = [
    (station, station["series"][-1]["level_m"])
    for station in STATIONS.values()
]
alert_count = sum(
    get_status(level, station) != "Normal"
    for station, level in station_readings
)
highest_station, highest_level = max(station_readings, key=lambda item: item[1])

CSS = """
* { box-sizing: border-box; }
body {
  margin: 0; background: #f2f6f6; color: #173438;
  font-family: Inter, ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
}
.topbar {
  min-height: 72px; background: #14363b; color: white; display: flex;
  align-items: center; justify-content: space-between; padding: 0 5.5%; gap: 20px;
}
.brand { display: flex; align-items: center; gap: 12px; }
.brand-logo { width: 40px; height: 40px; object-fit: contain; flex: 0 0 auto; }
.brand-name { font-size: 15px; font-weight: 700; }
.brand-subtitle { color: #b7cacc; font-size: 10px; margin-top: 3px; letter-spacing: .08em; }
.top-meta { display: flex; align-items: center; gap: 18px; color: #d3e2e3; font-size: 11px; }
.live-pill {
  border: 1px solid #477579; border-radius: 20px; padding: 7px 11px;
  display: inline-flex; gap: 7px; align-items: center;
}
.live-dot { width: 7px; height: 7px; border-radius: 50%; background: #72d6a5; }
.page { max-width: 1440px; margin: auto; padding: 34px 5.5% 48px; }
.page-heading {
  display: flex; align-items: flex-end; justify-content: space-between;
  gap: 24px; margin-bottom: 24px;
}
.eyebrow { text-transform: uppercase; letter-spacing: .12em; font-size: 10px; font-weight: 700; color: #638084; }
h1 { font-size: 27px; letter-spacing: -.04em; margin: 7px 0 5px; }
.subtitle { color: #708488; font-size: 13px; }
.station-picker { width: 240px; }
.station-picker label {
  display: block; color: #708488; font-size: 10px; font-weight: 700;
  letter-spacing: .08em; margin-bottom: 7px; text-transform: uppercase;
}
.Select-control, .Select-menu-outer { border-color: #e0e9e9 !important; border-radius: 9px !important; }
.metrics { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 14px; margin-bottom: 18px; }
.metric-card, .panel {
  background: white; border: 1px solid #e0e9e9; border-radius: 13px;
  box-shadow: 0 2px 8px rgba(20,54,59,.025);
}
.metric-card { padding: 17px 19px; }
.metric-label { font-size: 11px; color: #708488; font-weight: 600; }
.metric-value { font-size: 25px; font-weight: 700; letter-spacing: -.04em; margin: 8px 0 3px; }
.metric-note { font-size: 11px; color: #849699; }
.main-grid {
  display: grid; grid-template-columns: minmax(0, 1.8fr) minmax(280px, .9fr);
  gap: 18px; margin-bottom: 18px;
}
.panel { padding: 20px 21px; }
.panel-heading { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; margin-bottom: 12px; }
.panel-title { font-size: 14px; font-weight: 700; }
.panel-subtitle { color: #849699; font-size: 11px; margin-top: 4px; }
.panel-tag { color: #638084; background: #f2f7f7; border-radius: 6px; padding: 6px 8px; font-size: 10px; white-space: nowrap; }
.station-summary { background: #f4f8f8; border-radius: 10px; padding: 15px; margin: 12px 0 15px; }
.summary-top { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 14px; }
.summary-station { font-size: 14px; font-weight: 700; }
.summary-basin { color: #849699; font-size: 11px; margin-top: 3px; }
.status-badge {
  color: var(--status-color); background: color-mix(in srgb, var(--status-color) 12%, white);
  border-radius: 20px; padding: 6px 9px; display: inline-flex; align-items: center;
  gap: 6px; font-size: 10px; font-weight: 700;
}
.status-dot { background: var(--status-color); height: 6px; width: 6px; border-radius: 50%; }
.reading-row { display: flex; align-items: baseline; gap: 7px; }
.reading-value { font-size: 32px; font-weight: 700; letter-spacing: -.05em; }
.reading-unit { color: #708488; font-size: 12px; }
.reading-change { color: #17816f; font-size: 11px; margin-left: auto; }
.threshold-label { color: #708488; font-size: 10px; margin-top: 5px; }
.weather-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.weather-item { border-top: 1px solid #edf2f2; padding-top: 10px; }
.weather-label { color: #849699; font-size: 10px; }
.weather-value { font-size: 13px; font-weight: 650; margin-top: 4px; }
.overview-panel { padding-bottom: 10px; }
.map-panel { margin-bottom: 18px; }
.footer-note { color: #849699; font-size: 10px; margin-top: 12px; }
@media (max-width: 900px) {
  .page { padding-left: 4%; padding-right: 4%; }
  .metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .main-grid { grid-template-columns: 1fr; }
}
@media (max-width: 560px) {
  .topbar { padding: 12px 4%; align-items: flex-start; }
  .top-meta { gap: 8px; flex-direction: column; align-items: flex-end; }
  .page-heading { align-items: stretch; flex-direction: column; }
  .station-picker { width: 100%; }
  .metrics { gap: 9px; }
  .metric-card { padding: 14px; }
  .metric-value { font-size: 21px; }
  .panel { padding: 16px; }
}
"""

app.index_string = app.index_string.replace(
    "</head>", f"<style>{CSS}</style></head>"
)

ROLES = {
    "technologist": {
        "code": "RAINFALL",
        "label": "Technologist",
        "title": "Technologist Workspace",
        "subtitle": "RECORDS · Synoptic, gauge & telemetry ingestion",
    },
    "hydrologist": {
        "code": "HYDRO2026",
        "label": "Hydrologist",
        "title": "Hydrologist Workspace",
        "subtitle": "ANALYSES · River basins, areal rainfall & discharge",
    },
    "aviation": {
        "code": "AVIATION26",
        "label": "Aviation Forecaster",
        "title": "Aviation Forecaster Workspace",
        "subtitle": "AERODROMES · Flight categories, crosswinds & fog risk",
    },
    "meteorologist": {
        "code": "FORECAST26",
        "label": "Meteorologist",
        "title": "Meteorologist Workspace",
        "subtitle": "FORECASTS · Forecast matrix, meteograms & verification",
    },
}

LOGIN_CSS = """
.login-screen { display: flex; min-height: 100vh; flex-wrap: wrap; }
.login-brand {
  flex: 1.08; min-width: 360px; background: #0d2124; color: white;
  padding: 44px 56px; display: flex; flex-direction: column;
  justify-content: space-between; gap: 32px;
}
.login-logo { font-family: Georgia, serif; font-size: 20px; font-weight: 700; }
.login-brand-lockup { display: flex; align-items: center; gap: 12px; }
.login-logo-image { width: 44px; height: 44px; object-fit: contain; }
.login-hero { font-family: Georgia, serif; font-size: 48px; line-height: 1.08; margin: 0 0 20px; }
.login-copy { font-size: 14px; line-height: 1.65; color: #a8c1c5; max-width: 440px; margin: 0; }
.login-desks { display: flex; gap: 26px; flex-wrap: wrap; }
.desk-name { font-family: Georgia, serif; font-size: 18px; font-weight: 700; }
.desk-tag { font-size: 10px; letter-spacing: .12em; color: #8ba8ad; margin-top: 4px; }
.login-form-wrap {
  flex: 1; min-width: 360px; background: #e8eff0; display: flex;
  align-items: center; justify-content: center; padding: 40px 32px;
}
.login-form { width: 100%; max-width: 410px; }
.login-form h2 { font-family: Georgia, serif; font-size: 32px; margin: 0 0 6px; }
.login-form p { color: #5a7175; font-size: 14px; margin: 0 0 24px; }
.login-form label { display: block; font-size: 13px; font-weight: 600; margin: 0 0 6px; }
.login-input {
  width: 100%; padding: 11px 14px; border-radius: 8px; font-size: 14px;
  border: 1px solid #cbd7d9; background: white; margin-bottom: 18px;
}
.code-row { display: flex; gap: 8px; margin-bottom: 8px; }
.code-row .login-input { margin-bottom: 0; letter-spacing: .4em; }
.ghost-btn, .primary-btn {
  border-radius: 8px; font-size: 13px; font-weight: 600; cursor: pointer; padding: 0 16px;
}
.ghost-btn { background: white; border: 1px solid #cbd7d9; color: #173438; }
.primary-btn {
  width: 100%; height: 44px; margin-top: 14px; background: #c8102e;
  border: none; color: white; font-size: 14px;
}
.login-form .login-hint { font-size: 11px; color: #5a7175; margin: 0; }
.login-error { color: #c93b3b; font-size: 12px; min-height: 18px; margin-top: 10px; }
.user-chip { display: inline-flex; gap: 10px; align-items: center; }
.signout-btn {
  background: transparent; color: #d3e2e3; border: 1px solid #477579;
  border-radius: 20px; padding: 6px 12px; font-size: 11px; cursor: pointer;
}
"""

app.index_string = app.index_string.replace(
    "</head>", f"<style>{LOGIN_CSS}</style></head>"
)


def desk_pillar(name, tag):
    return html.Div([
        html.Div(name, className="desk-name"),
        html.Div(tag, className="desk-tag"),
    ])


login_screen = html.Div([
    html.Div([
        html.Div([
            html.Img(
                src=app.get_asset_url("metos_logo.png"),
                alt="MetOS logo",
                className="login-logo-image",
            ),
            html.Div("Operation D", className="login-logo"),
        ], className="login-brand-lockup"),
        html.Div([
            html.H1("One system. Every desk in sync.", className="login-hero"),
            html.P(
                "MetOS keeps our work synchronised, from the technologist who "
                "records the data to the hydrologist, aviation forecaster and "
                "meteorologist who issue the forecast.",
                className="login-copy",
            ),
        ]),
        html.Div([
            desk_pillar("Technologist", "RECORDS"),
            desk_pillar("Hydrologist", "ANALYSES"),
            desk_pillar("Aviation", "AERODROMES"),
            desk_pillar("Meteorologist", "FORECASTS"),
        ], className="login-desks"),
    ], className="login-brand"),
    html.Div(
        html.Div([
            html.H2("Sign in"),
            html.P("Use your name, role and team access code."),
            html.Label("Your name", htmlFor="login-name"),
            dcc.Input(
                id="login-name", type="text", placeholder="e.g. Gabriel Elim",
                className="login-input", n_submit=0,
            ),
            html.Label("Role", htmlFor="login-role"),
            dcc.Dropdown(
                id="login-role",
                options=[
                    {"label": role["label"], "value": key}
                    for key, role in ROLES.items()
                ],
                value="technologist",
                clearable=False,
                searchable=False,
                style={"marginBottom": "18px"},
            ),
            html.Label("Team access code", htmlFor="login-code"),
            html.Div([
                dcc.Input(
                    id="login-code", type="password",
                    placeholder="Enter your team code", className="login-input", n_submit=0,
                ),
                html.Button("Show", id="toggle-code", type="button",
                            n_clicks=0, className="ghost-btn"),
            ], className="code-row"),
            html.P("Use the access code assigned to your selected role.", className="login-hint"),
            html.Button("Sign in", id="login-submit", type="button",
                        n_clicks=0, className="primary-btn"),
            html.Div(id="login-error", className="login-error"),
        ], className="login-form"),
        className="login-form-wrap",
    ),
], id="login-screen", className="login-screen")

dashboard_screen = html.Div([
    html.Header([
        html.Div([
            html.Img(
                src=app.get_asset_url("metos_logo.png"),
                alt="MetOS logo",
                className="brand-logo",
            ),
            html.Div([
                html.Div("Operation D", className="brand-name"),
                html.Div("MetOS · KENYA METEOROLOGY", className="brand-subtitle"),
            ]),
        ], className="brand"),
        html.Div([
            html.Span(
                [html.Span(className="live-dot"), " DEMO OBSERVATIONS"],
                className="live-pill",
            ),
            html.Span("Latest report · 9 Dec, 06:00"),
            html.Span([
                html.Span(id="user-chip"),
                html.Button("Sign out", id="logout-btn", n_clicks=0,
                            className="signout-btn"),
            ], className="user-chip"),
        ], className="top-meta"),
    ], className="topbar"),
    html.Div(id="role-workspace", className="page"),
    html.Main([
        html.Div([
            html.Div([
                html.Div(id="workspace-subtitle", className="eyebrow"),
                html.H1(id="workspace-title"),
                html.Div(
                    "A clear view of river levels, rainfall and station alerts.",
                    className="subtitle",
                ),
            ]),
            html.Div([
                html.Label("Selected station", htmlFor="station-select"),
                dcc.Dropdown(
                    id="station-select",
                    options=[
                        {"label": station["label"], "value": key}
                        for key, station in STATIONS.items()
                    ],
                    value="WEBUYE_NZOIA",
                    clearable=False,
                    searchable=False,
                ),
            ], className="station-picker"),
        ], className="page-heading"),
        html.Div([
            metric_card("REPORTING STATIONS", str(len(STATIONS)), "Across 3 river basins"),
            metric_card("ACTIVE ALERTS", str(alert_count), "Stations above normal", COLORS["warning"]),
            metric_card(
                "HIGHEST RIVER LEVEL",
                f"{highest_level:.2f} m",
                f"{highest_station['station']} · {highest_station['basin']}",
            ),
            metric_card(
                "WEEKLY RAINFALL",
                f"{sum(s['rain_7d_mm'] for s in STATIONS.values()):.1f} mm",
                "Combined across monitored stations",
                "#5472a5",
            ),
        ], className="metrics"),
        html.Div([
            html.Section([
                html.Div([
                    html.Div([
                        html.Div("River level & rainfall", className="panel-title"),
                        html.Div(
                            "Daily readings · threshold lines show alert levels",
                            className="panel-subtitle",
                        ),
                    ]),
                    html.Span("7-DAY VIEW", className="panel-tag"),
                ], className="panel-heading"),
                dcc.Graph(
                    id="level-chart",
                    config={"displayModeBar": False, "responsive": True},
                ),
            ], className="panel"),
            html.Aside([
                html.Div([
                    html.Div([
                        html.Div("Station conditions", className="panel-title"),
                        html.Div(id="station-location", className="panel-subtitle"),
                    ]),
                    html.Div(id="station-status"),
                ], className="panel-heading"),
                html.Div([
                    html.Div([
                        html.Div(id="station-name", className="summary-station"),
                        html.Div(id="station-basin", className="summary-basin"),
                    ], className="summary-top"),
                    html.Div([
                        html.Span(id="river-level", className="reading-value"),
                        html.Span("m", className="reading-unit"),
                        html.Span(id="level-change", className="reading-change"),
                    ], className="reading-row"),
                    html.Div(id="threshold-note", className="threshold-label"),
                ], className="station-summary"),
                html.Div([
                    html.Div([
                        html.Div("7-day rainfall", className="weather-label"),
                        html.Div(id="rainfall-value", className="weather-value"),
                    ], className="weather-item"),
                    html.Div([
                        html.Div("Temperature", className="weather-label"),
                        html.Div(id="temperature-value", className="weather-value"),
                    ], className="weather-item"),
                    html.Div([
                        html.Div("Humidity", className="weather-label"),
                        html.Div(id="humidity-value", className="weather-value"),
                    ], className="weather-item"),
                    html.Div([
                        html.Div("Wind", className="weather-label"),
                        html.Div(id="wind-value", className="weather-value"),
                    ], className="weather-item"),
                ], className="weather-grid"),
            ], className="panel"),
        ], className="main-grid"),
        html.Section([
            html.Div([
                html.Div([
                    html.Div("Spatial basin overview", className="panel-title"),
                    html.Div(
                        "Basin boundaries, monitoring stations and outlet gauge thresholds",
                        className="panel-subtitle",
                    ),
                ]),
                html.Span("5 BASINS", className="panel-tag"),
            ], className="panel-heading"),
            dcc.Graph(
                id="basin-map",
                figure=make_basin_map(),
                config={"displayModeBar": False, "responsive": True},
            ),
        ], className="panel map-panel"),
        html.Section([
            html.Div([
                html.Div([
                    html.Div("Basin overview", className="panel-title"),
                    html.Div(
                        "Latest reading from each monitored station",
                        className="panel-subtitle",
                    ),
                ]),
                html.Span("3 STATIONS", className="panel-tag"),
            ], className="panel-heading"),
            dash_table.DataTable(
                id="overview-table",
                columns=[
                    {"name": "STATION", "id": "station"},
                    {"name": "BASIN", "id": "basin"},
                    {"name": "OUTLET GAUGE", "id": "outlet_gauge"},
                    {"name": "RIVER LEVEL", "id": "level"},
                    {"name": "24H CHANGE", "id": "change"},
                    {"name": "7-DAY RAIN", "id": "rain"},
                    {"name": "STATUS", "id": "status"},
                ],
                data=overview_rows(),
                style_as_list_view=True,
                style_table={"overflowX": "auto"},
                style_cell={
                    "fontFamily": "inherit",
                    "fontSize": "12px",
                    "padding": "13px 10px",
                    "textAlign": "left",
                    "border": "none",
                    "color": COLORS["ink"],
                    "whiteSpace": "nowrap",
                },
                style_header={
                    "fontSize": "9px",
                    "fontWeight": "700",
                    "letterSpacing": ".08em",
                    "color": COLORS["muted"],
                    "backgroundColor": "white",
                    "borderBottom": f"1px solid {COLORS['border']}",
                },
                style_data_conditional=[
                    {
                        "if": {"filter_query": f'{{status}} = "{status}"', "column_id": "status"},
                        "color": color,
                        "fontWeight": "700",
                    }
                    for status, color in STATUS_COLORS.items()
                ],
            ),
            html.Div(
                "Sample observations supplied with the dashboard · Not for operational flood warnings.",
                className="footer-note",
            ),
        ], className="panel overview-panel"),
    ], className="page", id="river-dashboard", style={"display": "none"}),
], id="dashboard-screen", className="app-shell", style={"display": "none"})

app.layout = html.Div([
    dcc.Store(id="session", storage_type="session"),
    login_screen,
    dashboard_screen,
])


@app.callback(
    Output("session", "data"),
    Output("login-error", "children"),
    Input("login-submit", "n_clicks"),
    Input("login-code", "n_submit"),
    Input("login-name", "n_submit"),
    Input("logout-btn", "n_clicks"),
    State("login-name", "value"),
    State("login-role", "value"),
    State("login-code", "value"),
    prevent_initial_call=True,
)
def handle_auth(_submit, _code_enter, _name_enter, _logout, name, role, code):
    if ctx.triggered_id == "logout-btn":
        return None, ""
    if not (name or "").strip():
        return dash.no_update, "Please enter your name."
    if role not in ROLES:
        return dash.no_update, "Choose a valid role."
    if (code or "").strip().upper() != ROLES[role]["code"]:
        return dash.no_update, "Incorrect access code for this role."
    return {"name": name.strip(), "role": role}, ""


@app.callback(
    Output("login-code", "type"),
    Output("toggle-code", "children"),
    Input("toggle-code", "n_clicks"),
)
def toggle_code_visibility(clicks):
    return ("text", "Hide") if clicks % 2 else ("password", "Show")


@app.callback(
    Output("login-screen", "style"),
    Output("dashboard-screen", "style"),
    Output("user-chip", "children"),
    Output("workspace-title", "children"),
    Output("workspace-subtitle", "children"),
    Output("login-code", "value"),
    Output("river-dashboard", "style"),
    Output("role-workspace", "children"),
    Input("session", "data"),
)
def route_screen(session):
    if (
        not isinstance(session, dict)
        or session.get("role") not in ROLES
        or not isinstance(session.get("name"), str)
        or not session["name"].strip()
    ):
        return {}, {"display": "none"}, "", "", "", "", {"display": "none"}, None
    role_key = session["role"]
    role = ROLES[role_key]
    return (
        {"display": "none"},
        {},
        f"{session['name']} · {role['label']}",
        role["title"],
        role["subtitle"],
        "",
        {} if role_key == "hydrologist" else {"display": "none"},
        None if role_key == "hydrologist" else role_workspace(role_key),
    )


@app.callback(
    Output("level-chart", "figure"),
    Output("station-location", "children"),
    Output("station-name", "children"),
    Output("station-basin", "children"),
    Output("station-status", "children"),
    Output("station-status", "style"),
    Output("river-level", "children"),
    Output("level-change", "children"),
    Output("threshold-note", "children"),
    Output("rainfall-value", "children"),
    Output("temperature-value", "children"),
    Output("humidity-value", "children"),
    Output("wind-value", "children"),
    Input("station-select", "value"),
)
def update_station_view(station_key):
    station = STATIONS[station_key]
    latest, previous = station["series"][-1], station["series"][-2]
    level = latest["level_m"]
    change = level - previous["level_m"]
    status = get_status(level, station)

    thresholds = {
        "Critical": ("Critical", station["critical_m"]),
        "Warning": ("Warning", station["warning_m"]),
        "Watch": ("Watch", station["watch_m"]),
        "Normal": ("Watch", station["watch_m"]),
    }
    threshold_name, threshold_value = thresholds[status]
    synop = station["synop"]
    direction = {0: "N", 90: "E", 180: "S", 270: "W"}.get(
        synop["wind_dir"], f"{synop['wind_dir']}°"
    )

    return (
        make_chart(station),
        f"{station['lat']:.2f}°, {station['lon']:.2f}°",
        station["station"],
        f"{station['basin']} Basin",
        status_badge(status),
        {"display": "flex", "justifyContent": "flex-end"},
        f"{level:.2f}",
        f"{'↑' if change >= 0 else '↓'} {abs(change):.2f} m since previous reading",
        f"{threshold_name} threshold · {threshold_value:.1f} m",
        f"{station['rain_7d_mm']:.1f} mm",
        f"{synop['temp_c']} °C",
        f"{synop['rh_pct']}%",
        f"{direction} · {synop['wind_kt']} kt",
    )


if __name__ == "__main__":
    app.run(debug=True)
