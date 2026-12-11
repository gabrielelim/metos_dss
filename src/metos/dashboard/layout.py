from datetime import datetime, timezone

from dash import dcc, html

from metos.dashboard.components import CARD_STYLE, THEME, nav_button
from metos.dashboard.presentation import HOURS_LIST
from metos.ingestion.stations import (
    DASHBOARD_STATIONS,
    DEFAULT_STATION_ICAO,
    station_identifier,
)

REGIONS = ["ALL", *dict.fromkeys(station["region"] for station in DASHBOARD_STATIONS)]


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
                                                        "label": f"{station_identifier(s)} · {s['name']}",
                                                        "value": station_identifier(s),
                                                    }
                                                    for s in DASHBOARD_STATIONS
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
                            html.Div(
                                "METAR DDHHMMZ is UTC. The report day/time is inferred; "
                                "the selected date supplies its month and year.",
                                style={"fontSize": "12px", "marginTop": "6px"},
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
                                style={
                                    "width": "100%",
                                    "height": "90px",
                                    "fontFamily": "monospace",
                                },
                            ),
                            html.Div(
                                "AAXX YYGGiw provides the UTC day/hour; the selected date supplies "
                                "the month and year. For a station-only report, select its UTC hour "
                                "and wind indicator below. Review before saving.",
                                style={"fontSize": "12px", "marginTop": "6px"},
                            ),
                            html.Label("Report hour (UTC)", htmlFor="synop-hour"),
                            dcc.Dropdown(
                                id="synop-hour",
                                options=[
                                    {"label": f"{hour:02d}:00", "value": hour} for hour in range(24)
                                ],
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
                                "Save SYNOP",
                                id="save-synop-btn",
                                n_clicks=0,
                                style={"marginLeft": "8px"},
                            ),
                            html.Div(id="synop-preview", style={"marginTop": "10px"}),
                            html.Div(
                                id="synop-status", style={"marginTop": "8px", "fontSize": "12px"}
                            ),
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
                                children=html.Div(
                                    [
                                        "Drop a file here or ",
                                        html.Strong("choose a standardized spreadsheet"),
                                    ]
                                ),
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


def build_layout(app):
    def metos_logo(size, **kwargs):
        return html.Img(
            src=app.get_asset_url("metos_logo.png"),
            alt="MetOS logo",
            style={"width": size, "height": size, "objectFit": "contain", **kwargs},
        )

    return html.Div(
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
            dcc.Store(id="wis2-dismissed-detection", storage_type="local", data=0),
            dcc.Store(id="wis2-visible-detection", data=0),
            dcc.Interval(id="observation-refresh", interval=60_000, n_intervals=0),
            dcc.Interval(id="wis2-notice-refresh", interval=5_000, n_intervals=0),
            dcc.Interval(id="wis2-import-expiry", interval=120_000, n_intervals=0, disabled=True),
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
                                    nav_button(
                                        "Technologist Entry", "✍️", "nav-technologist", False
                                    ),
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
                                        id="meteogram-window-control",
                                        style={"width": "140px"},
                                        children=[
                                            html.Label(
                                                "Meteogram period",
                                                style={
                                                    "fontSize": "11px",
                                                    "color": THEME["text_muted"],
                                                },
                                            ),
                                            dcc.Dropdown(
                                                id="meteogram-hours",
                                                options=[
                                                    {
                                                        "label": "Last 24 observations",
                                                        "value": "24-observations",
                                                    },
                                                    *[
                                                        {"label": f"Last {hours} hours", "value": hours}
                                                        for hours in (6, 12, 24, 48, 72, 168)
                                                    ],
                                                ],
                                                value=24,
                                                clearable=False,
                                                searchable=False,
                                            ),
                                        ],
                                    ),
                                    html.Div(
                                        id="meteogram-smoothing-control",
                                        style={"width": "175px"},
                                        children=[
                                            html.Label(
                                                "Meteogram smoothing",
                                                style={"fontSize": "11px", "color": THEME["text_muted"]},
                                            ),
                                            dcc.Dropdown(
                                                id="meteogram-smoothing",
                                                options=[
                                                    {"label": "PCHIP (30 min)", "value": "pchip"},
                                                    {"label": "Plotly spline", "value": "spline"},
                                                    {"label": "Linear", "value": "linear"},
                                                ],
                                                value="pchip",
                                                clearable=False,
                                                searchable=False,
                                            ),
                                        ],
                                    ),
                                    html.Div(
                                        id="meteogram-gap-control",
                                        style={"width": "175px"},
                                        children=[
                                            html.Label(
                                                "Maximum gap to bridge",
                                                style={"fontSize": "11px", "color": THEME["text_muted"]},
                                            ),
                                            dcc.Dropdown(
                                                id="meteogram-max-gap",
                                                options=[
                                                    {"label": f"{hours} hours", "value": hours}
                                                    for hours in range(1, 13)
                                                ],
                                                value=3,
                                                clearable=False,
                                                searchable=False,
                                            ),
                                        ],
                                    ),
                                    html.Div(
                                        style={"width": "140px"},
                                        children=[
                                            html.Label(
                                                "Observation source",
                                                style={
                                                    "fontSize": "11px",
                                                    "color": THEME["text_muted"],
                                                },
                                            ),
                                            dcc.Dropdown(
                                                id="observation-source",
                                                options=[
                                                    {"label": "METAR", "value": "METAR"},
                                                    {"label": "SYNOP", "value": "SYNOP"},
                                                ],
                                                value="SYNOP",
                                                clearable=False,
                                                searchable=False,
                                            ),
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
                                                        "label": f"{s['name']} ({station_identifier(s)})",
                                                        "value": station_identifier(s),
                                                    }
                                                    for s in DASHBOARD_STATIONS
                                                ],
                                                value=DEFAULT_STATION_ICAO,
                                                clearable=False,
                                            )
                                        ],
                                    ),
                                    html.Div(
                                        id="topbar-auth-slot",
                                        style={
                                            "display": "flex",
                                            "alignItems": "center",
                                            "gap": "8px",
                                        },
                                        children=[
                                            html.Span(id="tech-auth-label"),
                                            html.Button(
                                                "Sign In / Sign Up",
                                                id="open-auth-modal-btn",
                                                n_clicks=0,
                                            ),
                                            html.Button(
                                                "Sign Out",
                                                id="tech-logout-btn",
                                                n_clicks=0,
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
                                id="wis2-watchdog-status",
                                role="status",
                                style={"marginBottom": "8px", "fontSize": "13px"},
                            ),
                            html.Div(
                                id="wis2-detection-alert",
                                role="alert",
                                style={"display": "none"},
                                children=[
                                    html.Div(id="wis2-detection-details"),
                                    html.Button(
                                        "Dismiss displayed alerts",
                                        id="wis2-dismiss-alerts",
                                        n_clicks=0,
                                    ),
                                ],
                            ),
                            html.Div(
                                id="wis2-save-status",
                                role="status",
                                style={
                                    "marginBottom": "12px",
                                    "color": THEME["teal"],
                                    "fontSize": "13px",
                                },
                            ),
                            html.Button(
                                "Run WIS2 import now",
                                id="wis2-import-button",
                                n_clicks=0,
                                style={"marginBottom": "8px"},
                            ),
                            html.Div(
                                id="wis2-import-status",
                                role="status",
                                style={"marginBottom": "12px", "fontSize": "13px"},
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
                            html.Div(
                                [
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
                                    html.Div(
                                        [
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
                                        ]
                                    ),
                                ],
                                style={"display": "flex", "alignItems": "center", "gap": "14px"},
                            ),
                            html.Div(
                                [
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
                                ]
                            ),
                            html.Div(
                                [
                                    html.Div(
                                        [
                                            html.Div(
                                                name,
                                                style={
                                                    "fontFamily": "Georgia, serif",
                                                    "fontSize": "18px",
                                                    "fontWeight": "700",
                                                },
                                            ),
                                            html.Div(
                                                tag,
                                                style={
                                                    "fontSize": "10px",
                                                    "letterSpacing": ".12em",
                                                    "color": "#8ba8ad",
                                                    "marginTop": "4px",
                                                },
                                            ),
                                        ]
                                    )
                                    for name, tag in (
                                        ("Technologist", "RECORDS"),
                                        ("Hydrologist", "ANALYSES"),
                                        ("Aviation", "AERODROMES"),
                                        ("Meteorologist", "FORECASTS"),
                                    )
                                ],
                                style={"display": "flex", "gap": "24px", "flexWrap": "wrap"},
                            ),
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
                            html.Div(
                                style={"width": "100%", "maxWidth": "410px"},
                                children=[
                                    metos_logo("64px", marginBottom="16px"),
                                    html.Div(
                                        style={
                                            "display": "flex",
                                            "justifyContent": "space-between",
                                            "alignItems": "center",
                                        },
                                        children=[
                                            html.H3(
                                                "Create your account",
                                                id="auth-modal-title",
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
                                                        style={
                                                            "marginTop": "12px",
                                                            "padding": "9px 16px",
                                                        },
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
                                                            {
                                                                "label": "Technologist",
                                                                "value": "technologist",
                                                            },
                                                            {
                                                                "label": "Hydrologist",
                                                                "value": "hydrologist",
                                                            },
                                                            {
                                                                "label": "Forecaster",
                                                                "value": "forecaster",
                                                            },
                                                        ],
                                                        value="technologist",
                                                        clearable=False,
                                                        style={"marginTop": "8px"},
                                                    ),
                                                    html.Button(
                                                        "Create account",
                                                        id="modal-signup-submit",
                                                        n_clicks=0,
                                                        style={
                                                            "marginTop": "12px",
                                                            "padding": "9px 16px",
                                                        },
                                                    ),
                                                ],
                                            ),
                                        ],
                                    ),
                                    html.Div(
                                        id="modal-auth-feedback",
                                        style={
                                            "marginTop": "10px",
                                            "fontSize": "12px",
                                            "fontWeight": "600",
                                        },
                                    ),
                                ],
                            ),
                        ],
                    ),
                ],
            ),
        ],
    )
