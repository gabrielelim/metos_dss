import dash
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from dash import Input, Output, State, ctx, dash_table, dcc, html
from plotly.subplots import make_subplots

from metos.auth.rbac import authenticate_user, register_user
from metos.ingestion.storage import (
    fetch_date_observations,
    fetch_metar_observations,
    parse_raw_metar,
    save_observation,
)

app = dash.Dash(
    __name__,
    title="MetOS | Kenya Meteorological Department",
    suppress_callback_exceptions=True,
)
server = app.server

FORM_737_STATIONS = [
    {
        "region": "HIGHLANDS & NAIROBI",
        "icao": "HKME",
        "wmo": "695",
        "name": "Meru",
        "basin": "Tana Upper",
        "is_aero": False,
        "elev_ft": 5000,
    },
    {
        "region": "HIGHLANDS & NAIROBI",
        "icao": "HKNY",
        "wmo": "694",
        "name": "Nanyuki",
        "basin": "Ewaso Ng'iro",
        "is_aero": True,
        "elev_ft": 6389,
    },
    {
        "region": "HIGHLANDS & NAIROBI",
        "icao": "HKNI",
        "wmo": "717",
        "name": "Nyeri",
        "basin": "Tana Upper",
        "is_aero": False,
        "elev_ft": 5830,
    },
    {
        "region": "HIGHLANDS & NAIROBI",
        "icao": "HKEM",
        "wmo": "720",
        "name": "Embu",
        "basin": "Tana Middle",
        "is_aero": False,
        "elev_ft": 4898,
    },
    {
        "region": "HIGHLANDS & NAIROBI",
        "icao": "HKRE",
        "wmo": "739",
        "name": "Moi Airbase",
        "basin": "Athi Upper",
        "is_aero": True,
        "elev_ft": 5375,
    },
    {
        "region": "HIGHLANDS & NAIROBI",
        "icao": "HKNA",
        "wmo": "740",
        "name": "Nairobi (JKIA)",
        "basin": "Athi Upper",
        "is_aero": True,
        "elev_ft": 5330,
    },
    {
        "region": "HIGHLANDS & NAIROBI",
        "icao": "HKNW",
        "wmo": "742",
        "name": "Nairobi (Wilson)",
        "basin": "Athi Upper",
        "is_aero": True,
        "elev_ft": 5536,
    },
    {
        "region": "HIGHLANDS & NAIROBI",
        "icao": "HKNC",
        "wmo": "741",
        "name": "Dagoretti",
        "basin": "Athi Upper",
        "is_aero": False,
        "elev_ft": 5900,
    },
    {
        "region": "NORTH EASTERN",
        "icao": "HKMA",
        "wmo": "624",
        "name": "Mandera",
        "basin": "Daua / Juba",
        "is_aero": True,
        "elev_ft": 758,
    },
    {
        "region": "NORTH EASTERN",
        "icao": "HKMY",
        "wmo": "619",
        "name": "Moyale",
        "basin": "Chalbi / Turbi",
        "is_aero": True,
        "elev_ft": 3650,
    },
    {
        "region": "NORTH EASTERN",
        "icao": "HKMB",
        "wmo": "641",
        "name": "Marsabit",
        "basin": "Chalbi / Ewaso",
        "is_aero": True,
        "elev_ft": 4390,
    },
    {
        "region": "NORTH EASTERN",
        "icao": "HKWJ",
        "wmo": "671",
        "name": "Wajir",
        "basin": "Ewaso Lower",
        "is_aero": True,
        "elev_ft": 770,
    },
    {
        "region": "NORTH EASTERN",
        "icao": "HKGA",
        "wmo": "723",
        "name": "Garissa",
        "basin": "Tana Lower",
        "is_aero": True,
        "elev_ft": 476,
    },
    {
        "region": "SOUTH EASTERN",
        "icao": "HKMK",
        "wmo": "745",
        "name": "Katumani",
        "basin": "Athi Middle",
        "is_aero": False,
        "elev_ft": 5250,
    },
    {
        "region": "SOUTH EASTERN",
        "icao": "HKMU",
        "wmo": "766",
        "name": "Makindu",
        "basin": "Athi Middle",
        "is_aero": True,
        "elev_ft": 3280,
    },
    {
        "region": "SOUTH EASTERN",
        "icao": "HKVO",
        "wmo": "793",
        "name": "Voi",
        "basin": "Tsavo / Sabaki",
        "is_aero": True,
        "elev_ft": 1837,
    },
    {
        "region": "COASTAL",
        "icao": "HKLU",
        "wmo": "772",
        "name": "Lamu (Manda)",
        "basin": "Coastal North",
        "is_aero": True,
        "elev_ft": 20,
    },
    {
        "region": "COASTAL",
        "icao": "HKML",
        "wmo": "799",
        "name": "Malindi",
        "basin": "Sabaki Mouth",
        "is_aero": True,
        "elev_ft": 80,
    },
    {
        "region": "COASTAL",
        "icao": "HKMS",
        "wmo": "798",
        "name": "Msabaha",
        "basin": "Coastal Central",
        "is_aero": False,
        "elev_ft": 300,
    },
    {
        "region": "COASTAL",
        "icao": "HKMP",
        "wmo": "797",
        "name": "Mtwapa",
        "basin": "Coastal Central",
        "is_aero": False,
        "elev_ft": 70,
    },
    {
        "region": "COASTAL",
        "icao": "HKMO",
        "wmo": "820",
        "name": "Mombasa (Moi Intl)",
        "basin": "Coastal South",
        "is_aero": True,
        "elev_ft": 200,
    },
    {
        "region": "NE HIGHLANDS TZ",
        "icao": "HTAR",
        "wmo": "789",
        "name": "Arusha",
        "basin": "Pangani Upper",
        "is_aero": True,
        "elev_ft": 4550,
    },
    {
        "region": "NE HIGHLANDS TZ",
        "icao": "HTKJ",
        "wmo": "791",
        "name": "Kilimanjaro",
        "basin": "Pangani Upper",
        "is_aero": True,
        "elev_ft": 2932,
    },
    {
        "region": "NE HIGHLANDS TZ",
        "icao": "HTMS",
        "wmo": "790",
        "name": "Moshi",
        "basin": "Pangani Upper",
        "is_aero": True,
        "elev_ft": 2720,
    },
    {
        "region": "NE HIGHLANDS TZ",
        "icao": "HTSE",
        "wmo": "816",
        "name": "Same",
        "basin": "Pangani Middle",
        "is_aero": False,
        "elev_ft": 2820,
    },
]
REGIONS = ["ALL", *dict.fromkeys(station["region"] for station in FORM_737_STATIONS)]
HOURS_LIST = [f"{hour:02d}00" for hour in range(24)]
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


def format_synop_cell(temp_c, dew_c, wind_dir, wind_speed, pressure, weather):
    temp = f"{round(temp_c)}" if pd.notna(temp_c) else "--"
    dewpoint = f"{round(dew_c)}" if pd.notna(dew_c) else "--"
    direction = f"{int(wind_dir):03d}°/" if pd.notna(wind_dir) else ""
    speed = f"{round(wind_speed)}kt" if pd.notna(wind_speed) else "0kt"
    qnh = f" Q{round(pressure)}" if pd.notna(pressure) else ""
    wx = f" {weather}" if weather else ""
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


def load_matrix_from_db(obs_date: str):
    saved = fetch_date_observations(obs_date)
    lookup = (
        {(row["obs_hour_utc"], row["icao_code"]): row for _, row in saved.iterrows()}
        if not saved.empty
        else {}
    )
    records = []
    for hour in HOURS_LIST:
        row_data = {"HOURS": hour}
        for station in FORM_737_STATIONS:
            record = lookup.get((hour, station["icao"]))
            row_data[station["icao"]] = (
                format_synop_cell(
                    record["temp_dry_c"],
                    record["dewpoint_c"],
                    record["wind_dir_deg"],
                    record["wind_speed_kt"],
                    record["pressure_hpa"],
                    record["present_wx_code"],
                )
                if record is not None
                else "—"
            )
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
                style={"fontSize": "24px", "fontWeight": "700", "color": accent, "margin": "4px 0"},
            ),
            html.Div(subtitle, style={"fontSize": "11px", "color": THEME["text_muted"]}),
        ],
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


def build_technologist_entry_panel(session: dict):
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
                                                value="HKNA",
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
                                        value=24,
                                        step=0.5,
                                        placeholder="Temp °C",
                                        style={"width": "80px"},
                                    ),
                                    dcc.Input(
                                        id="entry-dew",
                                        type="number",
                                        value=14,
                                        step=0.5,
                                        placeholder="Dewpoint °C",
                                        style={"width": "80px"},
                                    ),
                                    dcc.Input(
                                        id="entry-wdir",
                                        type="number",
                                        value=60,
                                        min=0,
                                        max=360,
                                        placeholder="Direction °",
                                        style={"width": "80px"},
                                    ),
                                    dcc.Input(
                                        id="entry-wind",
                                        type="number",
                                        value=12,
                                        min=0,
                                        max=120,
                                        placeholder="Wind kt",
                                        style={"width": "80px"},
                                    ),
                                    dcc.Input(
                                        id="entry-qnh",
                                        type="number",
                                        value=1016,
                                        min=950,
                                        max=1050,
                                        placeholder="QNH hPa",
                                        style={"width": "90px"},
                                    ),
                                    dcc.Dropdown(
                                        id="entry-oktas",
                                        options=[{"label": str(i), "value": i} for i in range(9)],
                                        value=4,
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


def render_metar_plot(station, selected_date, reports):
    title = f"Imported METAR observations · {station['icao']} · {selected_date} UTC"
    if reports.empty:
        return html.Div(
            style=CARD_STYLE,
            children=[html.H4(title), html.P("No imported METAR reports for this station and date.")],
        )

    figure = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.1,
        subplot_titles=("Temperature and dewpoint (°C)", "Wind speed (kt)"),
    )
    timestamps = reports["observation_time_utc"].tolist()
    for column, name, color in (
        ("temperature_c", "METAR temperature", THEME["swiss_red"]),
        ("dewpoint_c", "METAR dewpoint", "#16a34a"),
    ):
        figure.add_trace(
            go.Scatter(
                x=timestamps,
                y=reports[column].tolist(),
                name=name,
                mode="lines+markers",
                connectgaps=False,
                line={"color": color},
            ),
            row=1,
            col=1,
        )
    figure.add_trace(
        go.Scatter(
            x=timestamps,
            y=reports["wind_speed_kt"].tolist(),
            name="METAR wind speed",
            mode="lines+markers",
            connectgaps=False,
            line={"color": "#0ea5e9"},
        ),
        row=2,
        col=1,
    )
    figure.update_layout(
        template="plotly_white",
        height=440,
        margin={"l": 45, "r": 20, "t": 45, "b": 45},
        hovermode="x unified",
        legend={"orientation": "h", "y": 1.08},
    )
    figure.update_xaxes(title_text="Observation time (UTC)", row=2, col=1)
    return html.Div(style=CARD_STYLE, children=[html.H4(title), dcc.Graph(figure=figure)])


def render_meteograms(station, frame, selected_date, metar_observations):
    temps, dewpoints, winds, pressures, weather_codes = [], [], [], [], []
    for hour in HOURS_LIST:
        if not frame.empty and hour in frame.index:
            row = frame.loc[hour]
            temps.append(row["temp_dry_c"])
            dewpoints.append(row["dewpoint_c"])
            winds.append(row["wind_speed_kt"] if pd.notna(row["wind_speed_kt"]) else 0.0)
            pressures.append(row["pressure_hpa"])
            weather_codes.append(row["present_wx_code"] or "")
        else:
            temps.append(None)
            dewpoints.append(None)
            winds.append(0.0)
            pressures.append(None)
            weather_codes.append("")
    valid_temps = [value for value in temps if value is not None]
    valid_pressures = [value for value in pressures if value is not None]
    active_weather = list(dict.fromkeys(value for value in weather_codes if value))
    kpis = html.Div(
        style={"display": "flex", "gap": "14px", "marginBottom": "18px", "flexWrap": "wrap"},
        children=[
            build_kpi_card(
                "Daily max temperature",
                f"{max(valid_temps):.1f}°C" if valid_temps else "—",
                f"Min {min(valid_temps):.1f}°C · {station['name']}"
                if valid_temps
                else "No observations",
                THEME["swiss_red"],
            ),
            build_kpi_card(
                "Peak 10m wind",
                f"{max(winds):.0f} kt" if any(winds) else "—",
                "Alert threshold: 20 kt",
                "#0d9488",
            ),
            build_kpi_card(
                "Mean sea-level QNH",
                f"{np.mean(valid_pressures):.1f} hPa" if valid_pressures else "—",
                f"Coverage: {len(valid_temps)}/24 hours",
                "#1d4ed8",
            ),
            build_kpi_card(
                "Significant weather",
                ", ".join(active_weather) or "NIL / Clear",
                f"{station['icao']} · {station['basin']}",
                "#b45309" if active_weather else "#334155",
            ),
        ],
    )
    figure = make_subplots(
        rows=3,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.08,
        row_heights=[0.42, 0.30, 0.28],
        subplot_titles=(
            f"{station['name']} ({station['icao']} / WMO {station['wmo']}) — Temperature & Dewpoint · {selected_date}",
            "10m Wind Speed (kt) & Present Weather",
            "QNH Atmospheric Pressure (hPa)",
        ),
    )
    figure.add_trace(
        go.Scatter(
            x=HOURS_LIST,
            y=temps,
            name="Dry-bulb temperature",
            mode="lines+markers",
            connectgaps=False,
            line={"color": THEME["swiss_red"], "width": 2.8},
        ),
        row=1,
        col=1,
    )
    figure.add_trace(
        go.Scatter(
            x=HOURS_LIST,
            y=dewpoints,
            name="Dewpoint",
            mode="lines+markers",
            connectgaps=False,
            line={"color": "#16a34a", "width": 2.2},
        ),
        row=1,
        col=1,
    )
    bar_colors = [
        "#dc2626"
        if (wind >= 20 or wx in ("TS", "+RA", "FG"))
        else ("#16a34a" if (wind >= 15 or wx in ("RA", "SH", "BR")) else "#0ea5e9")
        for wind, wx in zip(winds, weather_codes)
    ]
    figure.add_trace(
        go.Bar(
            x=HOURS_LIST,
            y=winds,
            name="Wind speed",
            marker_color=bar_colors,
            text=weather_codes,
            textposition="outside",
        ),
        row=2,
        col=1,
    )
    figure.add_hline(y=20, line_dash="dot", line_color=THEME["swiss_red"], row=2, col=1)
    figure.add_trace(
        go.Scatter(
            x=HOURS_LIST,
            y=pressures,
            name="QNH",
            mode="lines+markers",
            connectgaps=False,
            line={"color": "#4f46e5", "width": 2.2},
        ),
        row=3,
        col=1,
    )
    figure.update_layout(
        template="plotly_white",
        height=540,
        margin={"l": 45, "r": 20, "t": 45, "b": 30},
        hovermode="x unified",
        legend={"orientation": "h", "y": 1.03},
    )
    figure.update_xaxes(showgrid=True, gridcolor="#f1f5f9")
    figure.update_yaxes(showgrid=True, gridcolor="#f1f5f9")
    return html.Div(
        [
            render_metar_plot(station, selected_date, metar_observations),
            kpis,
            html.Div(
                style=CARD_STYLE,
                children=[html.H4("Synoptic-hour observations"), dcc.Graph(figure=figure)],
            ),
        ]
    )


def render_aviation(station, frame, selected_date, metar_observations):
    rows, spreads, winds, pressures = [], [], [], []
    worst = ("VFR", "#16a34a", "Visual conditions")
    priority = {"VFR": 0, "MVFR": 1, "IFR": 2, "LIFR": 3}
    for hour in HOURS_LIST:
        if frame.empty or hour not in frame.index:
            spreads.append(None)
            winds.append(0.0)
            pressures.append(None)
            continue
        row = frame.loc[hour]
        temp, dew = row["temp_dry_c"], row["dewpoint_c"]
        wind_dir = int(row["wind_dir_deg"]) if pd.notna(row["wind_dir_deg"]) else 0
        wind_speed = float(row["wind_speed_kt"]) if pd.notna(row["wind_speed_kt"]) else 0.0
        pressure = row["pressure_hpa"]
        oktas = int(row["cloud_oktas"]) if pd.notna(row["cloud_oktas"]) else 0
        weather = str(row["present_wx_code"] or "")
        category, color, description = classify_flight_category(oktas, weather, wind_speed)
        if priority[category] > priority[worst[0]]:
            worst = category, color, description
        spread = round(temp - dew, 1) if pd.notna(temp) and pd.notna(dew) else None
        spreads.append(spread)
        winds.append(wind_speed)
        pressures.append(pressure)
        rows.append(
            {
                "UTC": hour,
                "CATEGORY": category,
                "WIND": f"{wind_dir:03d}° / {wind_speed:.0f} kt",
                "QNH": f"{pressure:.1f} hPa" if pd.notna(pressure) else "—",
                "SPREAD": f"{spread:.1f}°C" if spread is not None else "—",
                "TREND": "TEMPO TSRA"
                if "TS" in weather
                else ("BECMG fog" if "FG" in weather else "NOSIG"),
            }
        )
    latest_pressure = next((value for value in reversed(pressures) if value is not None), None)
    min_spread = min((value for value in spreads if value is not None), default=None)
    metar_rows = [
        {
            "Observed UTC": record["observation_time_utc"],
            "Raw METAR": record["raw_metar"] or "—",
            "Temperature °C": f"{record['temperature_c']:.1f}"
            if pd.notna(record["temperature_c"])
            else "—",
            "Dewpoint °C": f"{record['dewpoint_c']:.1f}"
            if pd.notna(record["dewpoint_c"])
            else "—",
            "Wind direction": f"{int(record['wind_direction_deg']):03d}°"
            if pd.notna(record["wind_direction_deg"])
            else "—",
            "Wind speed kt": f"{record['wind_speed_kt']:.1f}"
            if pd.notna(record["wind_speed_kt"])
            else "—",
            "Pressure hPa": f"{record['pressure_hpa']:.1f}"
            if pd.notna(record["pressure_hpa"])
            else "—",
            "Visibility km": f"{record['visibility_km']:.1f}"
            if pd.notna(record["visibility_km"])
            else "—",
            "Clouds": record["cloud_amount"] or "—",
            "Weather": record["present_weather"] or "—",
        }
        for _, record in metar_observations.iterrows()
    ]
    figure = make_subplots(
        rows=1, cols=2, subplot_titles=("Temperature-dewpoint spread", "Surface wind speed")
    )
    figure.add_trace(
        go.Scatter(x=HOURS_LIST, y=spreads, name="T-Td spread", mode="lines+markers"), row=1, col=1
    )
    figure.add_hline(y=3, line_dash="dash", line_color="#9333ea", row=1, col=1)
    figure.add_trace(
        go.Bar(x=HOURS_LIST, y=winds, name="Wind speed", marker_color=THEME["aviation_blue"]),
        row=1,
        col=2,
    )
    figure.add_hline(y=20, line_dash="dot", line_color=THEME["swiss_red"], row=1, col=2)
    figure.update_layout(template="plotly_white", height=340, hovermode="x unified")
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
                        "Flight category heuristic",
                        worst[0],
                        f"{station['icao']} · {worst[2]}",
                        worst[1],
                    ),
                    build_kpi_card(
                        "Aerodrome QNH",
                        f"{latest_pressure:.1f} hPa" if latest_pressure is not None else "—",
                        f"Field elevation: {station['elev_ft']} ft",
                        THEME["aviation_blue"],
                    ),
                    build_kpi_card(
                        "Minimum T-Td spread",
                        f"{min_spread:.1f}°C" if min_spread is not None else "—",
                        "Fog/stratus watch when < 3°C",
                        "#9333ea",
                    ),
                    build_kpi_card(
                        "Peak surface wind",
                        f"{max(winds):.0f} kt",
                        "Review local operational limits",
                        THEME["swiss_red"],
                    ),
                ],
            ),
            html.Div(
                style={**CARD_STYLE, "marginBottom": "16px"}, children=[dcc.Graph(figure=figure)]
            ),
            render_metar_plot(station, selected_date, metar_observations),
            html.Div(
                style={**CARD_STYLE, "marginBottom": "16px"},
                children=[
                    html.H4(
                        f"Observed METAR reports · {station['name']} ({station['icao']}) · "
                        f"{selected_date} · {len(metar_rows)} reports"
                    ),
                    dash_table.DataTable(
                        columns=[
                            {"name": name, "id": name}
                            for name in (
                                "Observed UTC",
                                "Raw METAR",
                                "Temperature °C",
                                "Dewpoint °C",
                                "Wind direction",
                                "Wind speed kt",
                                "Pressure hPa",
                                "Visibility km",
                                "Clouds",
                                "Weather",
                            )
                        ],
                        data=metar_rows,
                        page_action="native",
                        page_size=20,
                        style_table={"overflowX": "auto"},
                        style_cell={
                            "fontSize": "11px",
                            "padding": "6px 10px",
                            "textAlign": "left",
                            "minWidth": "100px",
                        },
                    )
                    if metar_rows
                    else html.P("No imported METAR reports for this station and date."),
                ],
            ),
            html.Div(
                style=CARD_STYLE,
                children=[
                    html.H4(
                        f"Synoptic-hour briefing · {station['name']} ({station['icao']})"
                    ),
                    dash_table.DataTable(
                        columns=[
                            {"name": name, "id": key}
                            for name, key in [
                                ("UTC", "UTC"),
                                ("Category", "CATEGORY"),
                                ("Wind", "WIND"),
                                ("QNH", "QNH"),
                                ("T-Td spread", "SPREAD"),
                                ("Trend", "TREND"),
                            ]
                        ],
                        data=rows,
                        style_table={
                            "overflowX": "auto",
                            "maxHeight": "340px",
                            "overflowY": "auto",
                        },
                        style_cell={"fontSize": "11px", "padding": "6px 10px", "textAlign": "left"},
                    ),
                ],
            ),
        ]
    )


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


def render_forecasters(station, selected_region, selected_date):
    records = load_matrix_from_db(selected_date)
    columns = build_columns(selected_region)
    visible = [column["id"] for column in columns if column["id"] != "HOURS"]
    count = sum(value != "—" for row in records for key, value in row.items() if key != "HOURS")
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
                    html.H4("KMD Digital Synoptic Meteogram · Form 737"),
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
                                html.Div(
                                    "+",
                                    style={
                                        "backgroundColor": THEME["swiss_red"],
                                        "width": "30px",
                                        "height": "30px",
                                        "display": "grid",
                                        "placeItems": "center",
                                        "borderRadius": "6px",
                                        "fontSize": "20px",
                                    },
                                ),
                                html.Div(
                                    [
                                        html.Div(
                                            "MetOS · KMD",
                                            style={"fontWeight": "700", "fontSize": "16px"},
                                        ),
                                        html.Div(
                                            "Operational DSS",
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
                                    id="date-picker", date="2026-12-05", display_format="DD/MM/YYYY"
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
                                            value="HKNA",
                                            clearable=False,
                                        )
                                    ],
                                ),
                                html.Div(id="topbar-auth-slot"),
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
                    children=[html.Div(id="tech-form-container"), html.Div(id="main-section-view")],
                ),
            ],
        ),
        html.Div(
            id="auth-modal-backdrop",
            style={
                "display": "none",
                "position": "fixed",
                "inset": "0",
                "backgroundColor": "rgba(15, 23, 42, 0.55)",
                "justifyContent": "center",
                "alignItems": "center",
                "zIndex": "1000",
                "padding": "20px",
                "boxSizing": "border-box",
            },
            children=[
                html.Div(
                    role="dialog",
                    **{"aria-modal": "true", "aria-labelledby": "auth-modal-title"},
                    style={
                        **CARD_STYLE,
                        "width": "min(760px, 100%)",
                        "maxHeight": "90vh",
                        "overflowY": "auto",
                    },
                    children=[
                        html.Div(
                            style={
                                "display": "flex",
                                "justifyContent": "space-between",
                                "alignItems": "center",
                            },
                            children=[
                                html.H3(
                                    "MetOS account", id="auth-modal-title", style={"margin": 0}
                                ),
                                html.Button("Close", id="close-auth-modal-btn", n_clicks=0),
                            ],
                        ),
                        dcc.Tabs(
                            id="auth-modal-tabs",
                            value="signin",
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
                                    label="Create technologist account",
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
                                                {"label": "Technologist", "value": "technologist"}
                                            ],
                                            value="technologist",
                                            clearable=False,
                                            disabled=True,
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
                    ],
                ),
            ],
        ),
    ],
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
    State("active-nav-store", "data"),
)
def switch_sidebar_nav(_meteograms, _aviation, _hydromet, _forecasters, _climate, _current_nav):
    nav_map = {
        "nav-meteograms": ("meteograms", "Home · Station Meteograms"),
        "nav-aviation": ("aviation", "Aviation Forecasters · Aerodrome Desk"),
        "nav-hydromet": ("hydromet", "Hydromet · Basin Rainfall"),
        "nav-forecasters": ("forecasters", "Forecasters Desk · Form 737"),
        "nav-climate": ("climate", "Climate Analysis · Monthly Normals"),
    }
    active, title = nav_map.get(ctx.triggered_id, ("meteograms", "Home · Station Meteograms"))
    buttons = [
        nav_button("Meteograms (Home)", "📈", "nav-meteograms", active == "meteograms"),
        nav_button("Aviation Forecasters", "✈️", "nav-aviation", active == "aviation"),
        nav_button("Hydromet", "💧", "nav-hydromet", active == "hydromet"),
        nav_button("Forecasters Desk", "🧭", "nav-forecasters", active == "forecasters"),
        nav_button("Climate Analysis", "🌍", "nav-climate", active == "climate"),
    ]
    return active, buttons, title


@app.callback(Output("tech-form-container", "children"), Input("tech-session-store", "data"))
def render_technologist_entry(session):
    if session and session.get("role") == "technologist":
        return build_technologist_entry_panel(session)
    return None


@app.callback(
    Output("auth-modal-backdrop", "style"),
    Input("open-auth-modal-btn", "n_clicks"),
    Input("close-auth-modal-btn", "n_clicks"),
    Input("tech-session-store", "data"),
    prevent_initial_call=True,
)
def toggle_auth_modal(open_clicks, _close_clicks, session):
    if ctx.triggered_id == "open-auth-modal-btn" and open_clicks and not session:
        return {
            "display": "flex",
            "position": "fixed",
            "inset": "0",
            "backgroundColor": "rgba(15, 23, 42, 0.55)",
            "justifyContent": "center",
            "alignItems": "center",
            "zIndex": "1000",
            "padding": "20px",
            "boxSizing": "border-box",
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
        if session and session.get("role") == "technologist":
            return session, "", base_style
        return (
            dash.no_update,
            "Invalid credentials or role not permitted.",
            {**base_style, "color": "#b91c1c"},
        )
    return dash.no_update, "", base_style


@app.callback(Output("topbar-auth-slot", "children"), Input("tech-session-store", "data"))
def update_topbar_auth_button(session):
    if session:
        return html.Div(
            style={"display": "flex", "alignItems": "center", "gap": "8px"},
            children=[
                html.Span(
                    f"{session['username']} ({session['role']})",
                    style={
                        "backgroundColor": THEME["teal"],
                        "color": "white",
                        "padding": "5px 11px",
                        "borderRadius": "16px",
                        "fontSize": "12px",
                        "fontWeight": "600",
                    },
                ),
                html.Button(
                    "Sign Out",
                    id="tech-logout-btn",
                    n_clicks=0,
                    style={
                        "backgroundColor": "#f1f5f9",
                        "border": "1px solid #cbd5e1",
                        "borderRadius": "6px",
                        "padding": "6px 10px",
                        "fontSize": "12px",
                        "cursor": "pointer",
                    },
                ),
            ],
        )
    return html.Button(
        "Sign In / Sign Up",
        id="open-auth-modal-btn",
        n_clicks=0,
        style={
            "backgroundColor": THEME["swiss_red"],
            "color": "white",
            "border": "none",
            "borderRadius": "6px",
            "padding": "7px 14px",
            "fontSize": "12px",
            "fontWeight": "600",
            "cursor": "pointer",
        },
    )


@app.callback(
    Output("tech-session-store", "data", allow_duplicate=True),
    Input("tech-logout-btn", "n_clicks"),
    prevent_initial_call=True,
)
def handle_tech_signout(clicks):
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
    if ctx.triggered_id == "submit-obs-btn":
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
    elif ctx.triggered_id == "submit-metar-btn" and raw_text:
        lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
        for line in lines:
            save_observation(parse_raw_metar(line, selected_date))
        message = f"Decoded and saved {len(lines)} METAR report(s)."
    else:
        return dash.no_update, ""
    return (sync_count or 0) + 1, message


@app.callback(Output("station-selector", "options"), Input("region-filter", "value"))
def filter_station_dropdown(selected_region):
    return [
        {"label": f"{station['name']} ({station['icao']})", "value": station["icao"]}
        for station in FORM_737_STATIONS
        if selected_region == "ALL" or station["region"] == selected_region
    ]


@app.callback(
    Output("main-section-view", "children"),
    Input("active-nav-store", "data"),
    Input("station-selector", "value"),
    Input("region-filter", "value"),
    Input("date-picker", "date"),
    Input("db-sync-trigger", "data"),
)
def render_main_section(active_nav, icao, selected_region, selected_date, _sync):
    icao = icao or "HKNA"
    station = next(
        (item for item in FORM_737_STATIONS if item["icao"] == icao), FORM_737_STATIONS[5]
    )
    saved = fetch_date_observations(selected_date)
    frame = (
        saved[saved["icao_code"] == icao].set_index("obs_hour_utc")
        if not saved.empty
        else pd.DataFrame()
    )
    if active_nav == "meteograms":
        metar_observations = fetch_metar_observations(selected_date, icao)
        return render_meteograms(station, frame, selected_date, metar_observations)
    if active_nav == "aviation":
        metar_observations = fetch_metar_observations(selected_date, icao)
        return render_aviation(station, frame, selected_date, metar_observations)
    if active_nav == "hydromet":
        return render_hydromet(station, frame, selected_date)
    if active_nav == "forecasters":
        return render_forecasters(station, selected_region, selected_date)
    return render_climate(station)


if __name__ == "__main__":
    app.run(debug=True, use_reloader=False, port=8050)
