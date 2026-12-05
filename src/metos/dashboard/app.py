import dash
import pandas as pd
import plotly.graph_objects as go
from dash import Input, Output, State, ctx, dash_table, dcc, html
from plotly.subplots import make_subplots

from metos.auth.rbac import authenticate_user, delete_user, list_all_users, upsert_user
from metos.ingestion.storage import fetch_date_observations, parse_raw_metar, save_observation

app = dash.Dash(
    __name__, title="MetOS - Digital Form 737 Meteogram", suppress_callback_exceptions=True
)

FORM_737_STATIONS = [
    {"region": "HIGHLANDS & NAIROBI", "icao": "HKME", "wmo": "695", "name": "MERU"},
    {"region": "HIGHLANDS & NAIROBI", "icao": "HKNY", "wmo": "694", "name": "NANYUKI"},
    {"region": "HIGHLANDS & NAIROBI", "icao": "HKNI", "wmo": "717", "name": "NYERI"},
    {"region": "HIGHLANDS & NAIROBI", "icao": "HKEM", "wmo": "720", "name": "EMBU"},
    {"region": "HIGHLANDS & NAIROBI", "icao": "HKRE", "wmo": "739", "name": "MOI AB"},
    {"region": "HIGHLANDS & NAIROBI", "icao": "HKNA", "wmo": "740", "name": "JKIA"},
    {"region": "HIGHLANDS & NAIROBI", "icao": "HKNW", "wmo": "742", "name": "WILSON"},
    {"region": "HIGHLANDS & NAIROBI", "icao": "HKNC", "wmo": "741", "name": "DAGORETTI"},
    {"region": "NORTH EASTERN", "icao": "HKMA", "wmo": "624", "name": "MANDERA"},
    {"region": "NORTH EASTERN", "icao": "HKMY", "wmo": "619", "name": "MOYALE"},
    {"region": "NORTH EASTERN", "icao": "HKMB", "wmo": "641", "name": "MARSABIT"},
    {"region": "NORTH EASTERN", "icao": "HKWJ", "wmo": "671", "name": "WAJIR"},
    {"region": "NORTH EASTERN", "icao": "HKGA", "wmo": "723", "name": "GARISSA"},
    {"region": "SOUTH EASTERN", "icao": "HKMK", "wmo": "745", "name": "KATUMANI"},
    {"region": "SOUTH EASTERN", "icao": "HKMU", "wmo": "766", "name": "MAKINDU"},
    {"region": "SOUTH EASTERN", "icao": "HKVO", "wmo": "793", "name": "VOI"},
    {"region": "COASTAL", "icao": "HKLU", "wmo": "772", "name": "LAMU"},
    {"region": "COASTAL", "icao": "HKML", "wmo": "799", "name": "MALINDI"},
    {"region": "COASTAL", "icao": "HKMS", "wmo": "798", "name": "MSABAHA"},
    {"region": "COASTAL", "icao": "HKMP", "wmo": "797", "name": "MTWAPA"},
    {"region": "COASTAL", "icao": "HKMO", "wmo": "820", "name": "MOMBASA"},
    {"region": "NE HIGHLANDS TZ", "icao": "HTAR", "wmo": "789", "name": "ARUSHA"},
    {"region": "NE HIGHLANDS TZ", "icao": "HTKJ", "wmo": "791", "name": "KILIMANJARO"},
    {"region": "NE HIGHLANDS TZ", "icao": "HTMS", "wmo": "790", "name": "MOSHI"},
    {"region": "NE HIGHLANDS TZ", "icao": "HTSE", "wmo": "816", "name": "SAME"},
]
REGIONS = ["ALL", *dict.fromkeys(station["region"] for station in FORM_737_STATIONS)]
HOURS_LIST = [f"{hour:02d}00" for hour in range(24)]
CARD_STYLE = {
    "backgroundColor": "#f8fafc",
    "border": "1px solid #cbd5e1",
    "borderRadius": "8px",
    "padding": "12px 16px",
}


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
            "backgroundColor": "#f8d7da",
            "color": "#842029",
            "fontWeight": "bold",
        }
    if any(code in (weather or "") for code in ("RA", "DZ", "SH", "BR")) or wind_speed >= 15:
        return {
            "if": {"row_index": row_idx, "column_id": icao},
            "backgroundColor": "#d1e7dd",
            "color": "#0f5132",
            "fontWeight": "bold",
        }
    return None


def load_matrix_from_db(obs_date_str: str):
    saved = fetch_date_observations(obs_date_str)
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
                else "--/--"
            )
        records.append(row_data)
    return records


def build_columns(selected_region: str):
    columns = [{"name": ["", "SYNOPTIC", "HOURS (UTC)"], "id": "HOURS"}]
    for station in FORM_737_STATIONS:
        if selected_region == "ALL" or station["region"] == selected_region:
            columns.append(
                {
                    "name": [
                        station["region"],
                        station["name"],
                        f"{station['icao']} ({station['wmo']})",
                    ],
                    "id": station["icao"],
                }
            )
    return columns


def compute_alert_styles(records: list[dict], visible_icaos: list[str]):
    styles = [{"if": {"column_id": "HOURS"}, "backgroundColor": "#f1f5f9", "fontWeight": "bold"}]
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


def build_login_view():
    return html.Div(
        style={"maxWidth": "430px", "margin": "80px auto", **CARD_STYLE},
        children=[
            html.H3("Kenya Meteorological Department"),
            html.P("MetOS Operational Portal — Team Sign In"),
            html.Label("Username"),
            dcc.Input(id="login-username", type="text", style={"width": "100%"}),
            html.Label("Password"),
            dcc.Input(id="login-password", type="password", style={"width": "100%"}),
            html.Button("Sign In to MetOS", id="login-submit-btn", n_clicks=0),
            html.Div(id="login-error-msg"),
        ],
    )


def build_technologist_filling_form():
    return html.Div(
        style={**CARD_STYLE, "flex": "2.3", "minWidth": "520px"},
        children=[
            html.H4("Synoptic Observation Entry"),
            dcc.Tabs(
                id="entry-mode-tabs",
                value="manual",
                children=[
                    dcc.Tab(
                        label="Manual Entry",
                        value="manual",
                        children=[
                            html.Div(
                                [
                                    dcc.Dropdown(
                                        id="entry-station",
                                        options=[
                                            {
                                                "label": f"{s['icao']} - {s['name']}",
                                                "value": s["icao"],
                                            }
                                            for s in FORM_737_STATIONS
                                        ],
                                        value="HKNA",
                                    ),
                                    dcc.Dropdown(
                                        id="entry-hour",
                                        options=[{"label": h, "value": h} for h in HOURS_LIST],
                                        value="1200",
                                    ),
                                    dcc.Input(
                                        id="entry-temp",
                                        type="number",
                                        value=24,
                                        placeholder="Temp °C",
                                    ),
                                    dcc.Input(
                                        id="entry-dew",
                                        type="number",
                                        value=14,
                                        placeholder="Dewpoint °C",
                                    ),
                                    dcc.Input(
                                        id="entry-wdir",
                                        type="number",
                                        value=60,
                                        min=0,
                                        max=360,
                                        placeholder="Direction °",
                                    ),
                                    dcc.Input(
                                        id="entry-wind",
                                        type="number",
                                        value=12,
                                        min=0,
                                        max=120,
                                        placeholder="Wind kt",
                                    ),
                                    dcc.Input(
                                        id="entry-qnh",
                                        type="number",
                                        value=1016,
                                        min=950,
                                        max=1050,
                                        placeholder="QNH hPa",
                                    ),
                                    dcc.Dropdown(
                                        id="entry-oktas",
                                        options=[{"label": str(i), "value": i} for i in range(9)],
                                        value=4,
                                    ),
                                    dcc.Dropdown(
                                        id="entry-wx",
                                        options=[
                                            {"label": label, "value": value}
                                            for label, value in [
                                                ("Clear", ""),
                                                ("Rain", "RA"),
                                                ("Heavy rain", "+RA"),
                                                ("Thunderstorm", "TS"),
                                                ("Showers", "SH"),
                                                ("Fog", "FG"),
                                                ("Mist", "BR"),
                                            ]
                                        ],
                                        value="",
                                    ),
                                    html.Button(
                                        "Save observation", id="submit-obs-btn", n_clicks=0
                                    ),
                                ],
                                style={"display": "flex", "gap": "8px", "flexWrap": "wrap"},
                            )
                        ],
                    ),
                    dcc.Tab(
                        label="Paste METAR",
                        value="metar",
                        children=[
                            dcc.Textarea(
                                id="raw-metar-input",
                                placeholder="Paste METAR lines",
                                style={"width": "100%", "height": "70px"},
                            ),
                            html.Button("Decode & Save METARs", id="submit-metar-btn", n_clicks=0),
                        ],
                    ),
                ],
            ),
            html.Div(id="entry-status-msg"),
        ],
    )


def build_it_user_management_panel():
    users = list_all_users()
    users["status"] = users["is_active"].map({1: "Active", 0: "Disabled"})
    return html.Div(
        style={**CARD_STYLE, "flex": "2.3", "minWidth": "520px"},
        children=[
            html.H4("IT Team — User Management"),
            dcc.Input(id="mgmt-username", placeholder="Username"),
            dcc.Input(id="mgmt-fullname", placeholder="Full name"),
            dcc.Dropdown(
                id="mgmt-role",
                options=[
                    {"label": label, "value": value}
                    for label, value in [
                        ("Technologists", "technologist"),
                        ("Forecasters", "forecaster"),
                        ("IT Admin", "it_admin"),
                    ]
                ],
                value="technologist",
            ),
            dcc.Input(
                id="mgmt-password", type="password", placeholder="Password (blank keeps current)"
            ),
            dcc.Dropdown(
                id="mgmt-active",
                options=[{"label": "Active", "value": 1}, {"label": "Disabled", "value": 0}],
                value=1,
            ),
            html.Button("Save / Update User", id="mgmt-save-btn", n_clicks=0),
            html.Button("Delete User", id="mgmt-delete-btn", n_clicks=0),
            html.Div(id="mgmt-status-msg"),
            dash_table.DataTable(
                id="users-mgmt-table",
                columns=[
                    {"name": name, "id": key}
                    for name, key in [
                        ("Username", "username"),
                        ("Full Name", "full_name"),
                        ("Role", "role"),
                        ("Status", "status"),
                    ]
                ],
                data=users[["username", "full_name", "role", "status"]].to_dict("records"),
            ),
        ],
    )


def build_dashboard_view(session: dict):
    permissions = session["permissions"]
    role_panel = (
        build_technologist_filling_form()
        if permissions["can_fill_form"]
        else (
            build_it_user_management_panel()
            if permissions["can_admin_system"]
            else html.Div(
                style={**CARD_STYLE, "flex": "2.3"},
                children=[
                    html.H4("Forecasters Operational View"),
                    html.P("Read-only observations and station meteograms."),
                ],
            )
        )
    )
    return html.Div(
        [
            html.Div(
                [
                    html.Div(
                        [
                            html.H3("KENYA METEOROLOGICAL DEPARTMENT"),
                            html.P("MetOS Digital Synoptic Meteogram — Form 737"),
                        ]
                    ),
                    html.Div(
                        [
                            dcc.DatePickerSingle(
                                id="date-picker", date="2026-12-05", display_format="DD/MM/YYYY"
                            ),
                            html.Span(f"{permissions['label']} ({session['username']})"),
                            html.Button("Sign Out", id="logout-btn", n_clicks=0),
                        ]
                    ),
                ],
                style={"display": "flex", "justifyContent": "space-between", "flexWrap": "wrap"},
            ),
            html.Div(
                [
                    html.Div(
                        style={**CARD_STYLE, "flex": "1", "minWidth": "300px"},
                        children=[
                            html.H4("Station and Region Filter"),
                            dcc.Dropdown(
                                id="region-filter",
                                options=[{"label": region, "value": region} for region in REGIONS],
                                value="ALL",
                            ),
                            dcc.Dropdown(
                                id="station-selector",
                                options=[
                                    {
                                        "label": f"{s['name']} ({s['icao']} / {s['wmo']})",
                                        "value": s["icao"],
                                    }
                                    for s in FORM_737_STATIONS
                                ],
                                value="HKNA",
                            ),
                        ],
                    ),
                    role_panel,
                ],
                style={
                    "display": "flex",
                    "gap": "16px",
                    "flexWrap": "wrap",
                    "marginBottom": "16px",
                },
            ),
            dash_table.DataTable(
                id="form737-table",
                columns=build_columns("ALL"),
                merge_duplicate_headers=True,
                fixed_columns={"headers": True, "data": 1},
                style_table={"overflowX": "auto", "maxHeight": "460px", "overflowY": "auto"},
                style_cell={"minWidth": "115px", "width": "125px", "textAlign": "center"},
            ),
            dcc.Graph(id="station-meteogram-chart", style={"height": "400px"}),
        ]
    )


app.layout = html.Div(
    [
        dcc.Store(id="user-session-store", storage_type="session"),
        dcc.Store(id="db-sync-trigger", data=0),
        html.Div(id="page-content"),
    ],
    style={
        "fontFamily": "Arial, sans-serif",
        "padding": "16px",
        "maxWidth": "1650px",
        "margin": "0 auto",
    },
)


@app.callback(
    Output("user-session-store", "data"),
    Output("login-error-msg", "children"),
    Input("login-submit-btn", "n_clicks"),
    State("login-username", "value"),
    State("login-password", "value"),
    prevent_initial_call=True,
)
def handle_login(_clicks, username, password):
    session = authenticate_user(username, password)
    return (session, "") if session else (dash.no_update, "Invalid or disabled user credentials.")


@app.callback(
    Output("user-session-store", "data", allow_duplicate=True),
    Input("logout-btn", "n_clicks"),
    prevent_initial_call=True,
)
def handle_logout(clicks):
    return None if clicks else dash.no_update


@app.callback(Output("page-content", "children"), Input("user-session-store", "data"))
def render_page(session):
    return build_dashboard_view(session) if session else build_login_view()


@app.callback(
    Output("users-mgmt-table", "data"),
    Output("mgmt-status-msg", "children"),
    Input("mgmt-save-btn", "n_clicks"),
    Input("mgmt-delete-btn", "n_clicks"),
    State("user-session-store", "data"),
    State("mgmt-username", "value"),
    State("mgmt-fullname", "value"),
    State("mgmt-role", "value"),
    State("mgmt-password", "value"),
    State("mgmt-active", "value"),
    prevent_initial_call=True,
)
def handle_user_management(
    _save_clicks, _delete_clicks, session, username, full_name, role, password, is_active
):
    if not session or not session.get("permissions", {}).get("can_admin_system"):
        return dash.no_update, "Access denied: IT Team privileges required."
    try:
        if ctx.triggered_id == "mgmt-save-btn":
            upsert_user(username, full_name, role, password, is_active)
            message = f"Saved user '{username.strip().lower()}'."
        elif ctx.triggered_id == "mgmt-delete-btn":
            delete_user(username)
            message = f"Deleted user '{username.strip().lower()}'."
        else:
            return dash.no_update, ""
    except (ValueError, AttributeError) as error:
        return dash.no_update, f"Error: {error}"
    users = list_all_users()
    users["status"] = users["is_active"].map({1: "Active", 0: "Disabled"})
    return users[["username", "full_name", "role", "status"]].to_dict("records"), message


@app.callback(
    Output("db-sync-trigger", "data"),
    Output("entry-status-msg", "children"),
    Input("submit-obs-btn", "n_clicks"),
    Input("submit-metar-btn", "n_clicks"),
    State("user-session-store", "data"),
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
    _manual_clicks,
    _metar_clicks,
    session,
    sync_count,
    selected_date,
    icao,
    hour,
    temp,
    dew,
    wind_dir,
    wind_speed,
    pressure,
    oktas,
    weather,
    raw_text,
):
    if not session or not session.get("permissions", {}).get("can_fill_form"):
        return dash.no_update, "Access denied: only Technologists can enter observations."
    try:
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
                    "pressure_hpa": pressure,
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
    except (ValueError, IndexError) as error:
        return dash.no_update, f"Could not save observation: {error}"
    return (sync_count or 0) + 1, message


@app.callback(
    Output("form737-table", "columns"),
    Output("form737-table", "data"),
    Output("form737-table", "style_data_conditional"),
    Output("station-selector", "options"),
    Input("date-picker", "date"),
    Input("region-filter", "value"),
    Input("db-sync-trigger", "data"),
)
def refresh_matrix(selected_date, selected_region, _sync):
    records = load_matrix_from_db(selected_date)
    columns = build_columns(selected_region)
    visible = [column["id"] for column in columns if column["id"] != "HOURS"]
    stations = [
        station
        for station in FORM_737_STATIONS
        if selected_region == "ALL" or station["region"] == selected_region
    ]
    options = [
        {"label": f"{s['name']} ({s['icao']} / {s['wmo']})", "value": s["icao"]} for s in stations
    ]
    return columns, records, compute_alert_styles(records, visible), options


@app.callback(
    Output("station-meteogram-chart", "figure"),
    Input("station-selector", "value"),
    Input("date-picker", "date"),
    Input("db-sync-trigger", "data"),
)
def update_station_meteogram(icao, selected_date, _sync):
    icao = icao or "HKNA"
    station = next(
        (item for item in FORM_737_STATIONS if item["icao"] == icao), FORM_737_STATIONS[5]
    )
    saved = fetch_date_observations(selected_date)
    selected = (
        saved[saved["icao_code"] == icao].set_index("obs_hour_utc")
        if not saved.empty
        else pd.DataFrame()
    )
    temps, dewpoints, winds = [], [], []
    for hour in HOURS_LIST:
        if not selected.empty and hour in selected.index:
            row = selected.loc[hour]
            temps.append(row["temp_dry_c"])
            dewpoints.append(row["dewpoint_c"])
            winds.append(row["wind_speed_kt"] if pd.notna(row["wind_speed_kt"]) else 0)
        else:
            temps.append(None)
            dewpoints.append(None)
            winds.append(0)
    figure = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        subplot_titles=(
            f"{station['name']} ({icao}) — Temperature and Dewpoint [{selected_date}]",
            "Wind Speed (kt) and Alert Threshold",
        ),
    )
    figure.add_trace(
        go.Scatter(x=HOURS_LIST, y=temps, name="Temperature (°C)", mode="lines+markers"),
        row=1,
        col=1,
    )
    figure.add_trace(
        go.Scatter(x=HOURS_LIST, y=dewpoints, name="Dewpoint (°C)", mode="lines+markers"),
        row=1,
        col=1,
    )
    figure.add_trace(go.Bar(x=HOURS_LIST, y=winds, name="Wind (kt)"), row=2, col=1)
    figure.add_hline(
        y=20, line_dash="dot", line_color="red", annotation_text="Alert (20 kt)", row=2, col=1
    )
    figure.update_layout(template="plotly_white", hovermode="x unified")
    return figure


if __name__ == "__main__":
    app.run(debug=True, use_reloader=False, port=8050)
