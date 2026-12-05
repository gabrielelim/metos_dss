import dash
from dash import dcc, html, dash_table, Input, Output
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import pandas as pd
import numpy as np

app = dash.Dash(__name__, title="MetOS - Digital Form 737 Meteogram")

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

def load_synop_matrix(obs_date_str: str):
    hours = [f"{h:02d}00" for h in range(24)]
    matrix_rows = []
    alert_styles = []
    np.random.seed(42)

    for row_idx, hr in enumerate(hours):
        row_data = {"HOURS": hr}
        for st in FORM_737_STATIONS:
            icao = st["icao"]
            t_dry = int(np.random.normal(23 if "HK" in icao else 26, 3))
            t_dew = t_dry - np.random.randint(4, 11)
            w_spd = np.random.randint(4, 22)
            wx = "TS" if (w_spd >= 20 and 13 <= row_idx <= 17) else ("RA" if w_spd >= 15 else "")
            row_data[icao] = f"{t_dry}/{t_dew} | {w_spd}kt {wx}".strip()

            if wx == "TS" or w_spd >= 20:
                alert_styles.append({
                    "if": {"row_index": row_idx, "column_id": icao},
                    "backgroundColor": "#f8d7da", "color": "#842029", "fontWeight": "bold"
                })
            elif wx == "RA" or w_spd >= 15:
                alert_styles.append({
                    "if": {"row_index": row_idx, "column_id": icao},
                    "backgroundColor": "#d1e7dd", "color": "#0f5132", "fontWeight": "bold"
                })
        matrix_rows.append(row_data)

    return pd.DataFrame(matrix_rows), alert_styles

columns = [{"name": ["", "SYNOPTIC", "HOURS (UTC)"], "id": "HOURS"}]
for st in FORM_737_STATIONS:
    columns.append({
        "name": [st["region"], st["name"], f"{st['icao']} ({st['wmo']})"],
        "id": st["icao"]
    })

app.layout = html.Div(style={"fontFamily": "Inter, Arial, sans-serif", "padding": "16px"}, children=[
    html.Div(style={"display": "flex", "justifyContent": "space-between", "alignItems": "center"}, children=[
        html.Div([
            html.H3("MINISTRY OF ENVIRONMENT AND FORESTRY — KENYA METEOROLOGICAL DEPARTMENT", style={"margin": 0}),
            html.P("MetOS Digital Synoptic Meteogram (Form No. 737 Rev. 11/98 P2)", style={"color": "#555", "margin": "4px 0"})
        ]),
        html.Div([
            html.Label("Synoptic Date (UTC): ", style={"fontWeight": "bold", "marginRight": "8px"}),
            dcc.DatePickerSingle(id="date-picker", date="2026-12-02", display_format="DD/MM/YYYY")
        ])
    ]),
    html.Hr(),
    dash_table.DataTable(
        id="form737-table",
        columns=columns,
        merge_duplicate_headers=True,
        fixed_columns={"headers": True, "data": 1},
        style_table={"overflowX": "auto", "maxHeight": "520px", "overflowY": "auto", "border": "1px solid #ccc"},
        style_header={
            "backgroundColor": "#1e293b", "color": "white", "fontWeight": "bold",
            "textAlign": "center", "fontSize": "11px", "border": "1px solid #475569"
        },
        style_cell={
            "minWidth": "95px", "width": "105px", "maxWidth": "120px",
            "textAlign": "center", "fontSize": "11px", "padding": "4px", "border": "1px solid #e2e8f0"
        },
        style_cell_conditional=[
            {"if": {"column_id": "HOURS"}, "backgroundColor": "#f1f5f9", "fontWeight": "bold", "minWidth": "80px"}
        ],
        active_cell={"row": 12, "column": 6, "column_id": "HKNA"}
    ),
    html.Br(),
    dcc.Graph(id="station-meteogram-chart", style={"height": "420px"})
])

@app.callback(
    Output("form737-table", "data"),
    Output("form737-table", "style_data_conditional"),
    Input("date-picker", "date")
)
def update_matrix(selected_date):
    df, alert_styles = load_synop_matrix(selected_date)
    base_styles = [{"if": {"column_id": "HOURS"}, "backgroundColor": "#f1f5f9", "fontWeight": "bold"}]
    return df.to_dict("records"), base_styles + alert_styles

@app.callback(
    Output("station-meteogram-chart", "figure"),
    Input("form737-table", "active_cell"),
    Input("date-picker", "date")
)
def update_station_meteogram(active_cell, selected_date):
    icao = active_cell["column_id"] if (active_cell and active_cell["column_id"] != "HOURS") else "HKNA"
    st_info = next((s for s in FORM_737_STATIONS if s["icao"] == icao), FORM_737_STATIONS[5])

    hours = [f"{h:02d}:00" for h in range(24)]
    obs_temp = 18 + 8 * np.sin(np.linspace(-1.5, 4.5, 24)) + np.random.normal(0, 0.4, 24)
    wrf_temp = obs_temp + 1.1
    obs_wind = np.random.uniform(5, 21, 24)

    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.1,
                        subplot_titles=(f"{st_info['name']} ({icao} / {st_info['wmo']}) — Temperature (°C): Synoptic Obs vs. WRF 4km",
                                        "10m Wind Speed (kt) & Operational Thresholds"))
    fig.add_trace(go.Scatter(x=hours, y=obs_temp, name="KMD Synoptic Temp", mode="lines+markers", line=dict(color="#dc2626", width=2.5)), row=1, col=1)
    fig.add_trace(go.Scatter(x=hours, y=wrf_temp, name="WRF 4km Forecast", mode="lines", line=dict(color="#2563eb", dash="dash")), row=1, col=1)
    fig.add_trace(go.Bar(x=hours, y=obs_wind, name="Wind Speed (kt)", marker_color="#0d9488"), row=2, col=1)
    fig.add_hline(y=20, line_dash="dot", line_color="red", annotation_text="Red Alert (20 kt)", row=2, col=1)

    fig.update_layout(template="plotly_white", margin=dict(l=40, r=20, t=50, b=30), hovermode="x unified")
    return fig

if __name__ == "__main__":
    app.run(debug=True, port=8050)
