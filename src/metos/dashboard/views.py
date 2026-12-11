from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from dash import dash_table, dcc, html
from plotly.subplots import make_subplots
from scipy.interpolate import PchipInterpolator

from metos.dashboard.components import CARD_STYLE, THEME, build_kpi_card
from metos.dashboard.presentation import (
    HOURS_LIST,
    build_columns,
    classify_flight_category,
    compute_alert_styles,
    load_matrix_from_db,
)
from metos.ingestion.stations import station_identifier, station_wmo_id


def meteogram_line(times, values, mode, max_gap_hours, step_minutes=30):
    """Return display-only line points, separated at long observation gaps."""
    data = pd.DataFrame({"time": times, "value": values})
    data["time"] = pd.to_datetime(data["time"], utc=True)
    data["value"] = pd.to_numeric(data["value"], errors="coerce")
    data = data.replace({"value": {np.inf: np.nan, -np.inf: np.nan}})
    data = data.dropna().sort_values("time", kind="stable").drop_duplicates("time")
    if data.empty:
        return [], []

    segments = (data["time"].diff() > pd.Timedelta(hours=max_gap_hours)).cumsum()
    line_times, line_values = [], []
    for _, segment in data.groupby(segments, sort=False):
        if line_times:
            line_times.append(None)
            line_values.append(None)
        times = pd.DatetimeIndex(segment["time"])
        values = segment["value"].to_numpy(dtype=float)
        if mode == "pchip" and len(segment) > 1:
            grid = pd.date_range(times[0], times[-1], freq=f"{step_minutes}min")
            grid = grid.union(times).sort_values()
            x = (times - times[0]).total_seconds().to_numpy() / 3600
            x_grid = (grid - times[0]).total_seconds().to_numpy() / 3600
            values = PchipInterpolator(x, values, extrapolate=False)(x_grid)
            times = grid
        line_times.extend(times.to_pydatetime().tolist())
        line_values.extend(values.tolist())
    return line_times, line_values


def render_observations(
    station, selected_date, source, reports, aviation=False, window=None,
    smooth_mode="pchip", max_gap_hours=3,
):
    period = (
        f"{window[0]:%Y-%m-%d %H:%M}–{window[1]:%Y-%m-%d %H:%M} UTC"
        if window else f"{selected_date} UTC"
    )
    identifier = station_identifier(station)
    title = f"{source} observations · {station['name']} ({identifier}) · {period}"
    if reports.empty:
        return html.Div(
            style=CARD_STYLE,
            children=[
                html.H4(title),
                html.P(f"No {source} observations for this station and selected period."),
            ],
        )

    figure = make_subplots(
        rows=3,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.08,
        subplot_titles=(
            "Temperature and dewpoint (°C)",
            "Wind speed (kt)" if aviation else "Wind speed (kt) bars and reference thresholds",
            "Station, QNH and sea-level pressure (hPa)",
        ),
    )
    for label, group in reports.groupby("display_source", sort=False):
        x = group["observation_time_utc"].tolist()
        manual_source = label in {"Form 737", "Technologist SYNOP"}
        dash_style = "dot" if manual_source else "solid"
        marker_symbol = "diamond" if manual_source else "circle"
        for field, name, color in (
            ("temperature_c", "Temperature", THEME["swiss_red"]),
            ("dewpoint_c", "Dewpoint", "#16a34a"),
        ):
            figure.add_trace(
                go.Scatter(
                    x=x,
                    y=group[field].tolist(),
                    name=f"{label} {name}",
                    mode="lines+markers" if aviation else "markers",
                    connectgaps=aviation,
                    line={"color": color, "dash": dash_style},
                    marker={"symbol": marker_symbol},
                    legendgroup=label,
                ),
                row=1,
                col=1,
            )
        figure.add_trace(
            go.Bar(
                x=x,
                y=group["wind_speed_kt"].tolist(),
                name=f"{label} wind",
                legendgroup=label,
                offsetgroup=label,
                marker_color=THEME["aviation_blue"] if manual_source else THEME["teal"],
            ),
            row=2,
            col=1,
        )
        figure.add_trace(
            go.Scatter(
                x=x,
                y=group["pressure_hpa"].tolist(),
                name=f"{label} {group['pressure_kind'].iloc[0]}",
                mode="lines+markers" if aviation else "markers",
                connectgaps=aviation,
                marker=({"symbol": marker_symbol} if aviation else
                        {"color": "#8b5cf6", "symbol": marker_symbol}),
                legendgroup=label,
            ),
            row=3,
            col=1,
        )
        if group["sea_level_pressure_hpa"].notna().any():
            figure.add_trace(
                go.Scatter(
                    x=x,
                    y=group["sea_level_pressure_hpa"].tolist(),
                    name=f"{label} sea-level pressure",
                    mode="lines+markers" if aviation else "markers",
                    connectgaps=aviation,
                    marker=({"symbol": marker_symbol} if aviation else
                            {"color": THEME["aviation_blue"], "symbol": marker_symbol}),
                    legendgroup=label,
                ),
                row=3,
                col=1,
            )
        if not aviation:
            for field, name, color, row in (
                ("temperature_c", "Temperature", THEME["swiss_red"], 1),
                ("dewpoint_c", "Dewpoint", "#16a34a", 1),
                ("pressure_hpa", group["pressure_kind"].iloc[0], "#8b5cf6", 3),
                ("sea_level_pressure_hpa", "sea-level pressure", THEME["aviation_blue"], 3),
            ):
                line_x, line_y = meteogram_line(
                    group["observation_time_utc"], group[field], smooth_mode, max_gap_hours,
                )
                if not line_x:
                    continue
                line = {"color": color, "dash": dash_style}
                if smooth_mode == "spline":
                    line.update(shape="spline", smoothing=0.85)
                figure.add_trace(
                    go.Scatter(
                        x=line_x, y=line_y, name=f"{label} {name} · {smooth_mode.upper()}",
                        mode="lines", connectgaps=False, line=line, legendgroup=label,
                    ),
                    row=row, col=1,
                )
    if not aviation:
        for speed, label, color in (
            (15, "15 kt watch reference", "#d97706"),
            (20, "20 kt alert reference", THEME["swiss_red"]),
        ):
            figure.add_hline(
                y=speed,
                row=2,
                col=1,
                line_dash="dash",
                line_color=color,
                annotation_text=label,
                annotation_position="right",
            )
    figure.update_layout(
        template="plotly_white",
        height=600,
        barmode="group",
        hovermode="x unified",
        margin={"l": 45, "r": 20, "t": 55, "b": 45},
        autosize=True,
    )
    day_start = datetime.fromisoformat(selected_date).replace(tzinfo=timezone.utc)
    figure.update_xaxes(range=list(window) if window else [day_start, day_start + timedelta(days=1)])
    figure.update_xaxes(title_text="Observation time (UTC)", row=3, col=1)

    def number(value, suffix=""):
        return f"{value:.1f}{suffix}" if pd.notna(value) else "—"

    rows = []
    for _, record in reports.sort_values(
        "observation_time_utc", ascending=False, kind="stable"
    ).iterrows():
        pressure = number(record["pressure_hpa"])
        rows.append(
            {
                "UTC": record["observation_time_utc"].strftime("%Y-%m-%d %H:%M"),
                "Source": record["display_source"],
                "Temperature °C": number(record["temperature_c"]),
                "Dewpoint °C": number(record["dewpoint_c"]),
                "Wind direction": number(record["wind_direction_deg"], "°"),
                "Wind kt": number(record["wind_speed_kt"]),
                "QNH hPa": pressure if record["pressure_kind"] == "QNH" else "—",
                "Station pressure hPa": pressure
                if record["pressure_kind"] == "Station pressure"
                else "—",
                "Sea-level pressure hPa": number(record["sea_level_pressure_hpa"]),
                "Weather": record["present_weather"]
                if pd.notna(record["present_weather"])
                else "—",
                "Clouds": record["cloud_amount"] if pd.notna(record["cloud_amount"]) else "—",
                "Visibility km": number(record["visibility_km"]),
                "Raw report": record["raw_report"] if pd.notna(record["raw_report"]) else "—",
            }
        )
    table = dash_table.DataTable(
        columns=[{"name": name, "id": name} for name in rows[0]],
        data=rows,
        page_action="native",
        page_size=20,
        sort_action="native",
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
        cards = [
            html.Div(
                style={
                    "display": "flex",
                    "gap": "14px",
                    "marginBottom": "16px",
                    "flexWrap": "wrap",
                },
                children=[
                    build_kpi_card(
                        "Period max / min temperature" if window else "Daily max / min temperature",
                        f"{temps.max():.1f}° / {temps.min():.1f} °C" if not temps.empty else "—",
                        f"{station['name']} ({identifier})",
                        THEME["swiss_red"],
                    ),
                    build_kpi_card(
                        "Minimum dewpoint spread",
                        f"{spread.min():.1f} °C" if not spread.empty else "—",
                        "Only paired temperature and dewpoint observations",
                        THEME["teal"],
                    ),
                    build_kpi_card(
                        "Peak surface wind",
                        f"{wind.max():.0f} kt" if not wind.empty else "—",
                        "15 / 20 kt chart references; review local limits",
                        THEME["aviation_blue"],
                    ),
                    build_kpi_card(
                        "Latest pressure",
                        f"{latest_value:.1f} hPa" if latest is not None else "—",
                        f"{latest_kind} · {latest['observation_time_utc']:%H:%M} UTC"
                        if latest is not None
                        else "Not reported",
                        "#334155",
                    ),
                ],
            )
        ]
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
            oktas = next(
                (value for code, value in cloud_codes.items() if cloud.startswith(code)), None
            )
            if cloud.endswith(" OKTAS"):
                oktas = int(cloud.split()[0])
            weather = record["present_weather"]
            if oktas is not None and pd.notna(weather) and not str(weather).isdigit():
                categories.append(
                    classify_flight_category(oktas, str(weather), record["wind_speed_kt"])
                )
        priority = {"VFR": 0, "MVFR": 1, "IFR": 2, "LIFR": 3}
        worst = max(categories, key=lambda item: priority[item[0]]) if categories else None
        cards = [
            html.Div(
                style={
                    "display": "flex",
                    "gap": "14px",
                    "marginBottom": "16px",
                    "flexWrap": "wrap",
                },
                children=[
                    build_kpi_card(
                        "Flight category heuristic",
                        worst[0] if worst else "—",
                        "Simplified; only reports with cloud, wind and weather",
                        worst[1] if worst else "#334155",
                    ),
                    build_kpi_card(
                        "Latest QNH",
                        f"{qnh.iloc[-1]:.1f} hPa" if not qnh.empty else "—",
                        "Not inferred from station or sea-level pressure",
                        THEME["aviation_blue"],
                    ),
                    build_kpi_card(
                        "Minimum T-Td spread",
                        f"{spread.min():.1f}°C" if not spread.empty else "—",
                        "Only reports with both measurements",
                        "#9333ea",
                    ),
                    build_kpi_card(
                        "Peak surface wind",
                        f"{wind.max():.0f} kt" if not wind.empty else "—",
                        "Review local operational limits",
                        THEME["swiss_red"],
                    ),
                ],
            )
        ]
    return html.Div(
        cards
        + [
            html.Div(
                style=CARD_STYLE,
                children=[
                    html.H4(f"{heading} · {title}"),
                    dcc.Graph(figure=figure, responsive=True),
                ],
            ),
            html.Div(
                style={**CARD_STYLE, "marginTop": "16px"},
                children=[
                    html.H4("Observed values · newest first by default"),
                    table,
                ],
            ),
        ]
    )


def render_hydromet(station, frame, selected_date):
    identifier = station_identifier(station)
    elevation = f" · {station['elev_ft']:,} ft" if station["elev_ft"] is not None else ""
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
                        f"{identifier} · WMO {station_wmo_id(station)} · {station['region']}"
                        f"{elevation}",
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
    identifier = station_identifier(station)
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
                    build_kpi_card("Station", station["name"], identifier, "#1d4ed8"),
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
