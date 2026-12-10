import pandas as pd

from metos.ingestion.stations import DASHBOARD_STATIONS, station_identifier

HOURS_LIST = [f"{hour:02d}00" for hour in range(24)]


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
    qnh = (
        f" {'Q' if pressure_kind == 'QNH' else 'P'}{round(pressure)}" if pd.notna(pressure) else ""
    )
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
            record["temperature_c"],
            record["dewpoint_c"],
            record["wind_direction_deg"],
            record["wind_speed_kt"],
            record["pressure_hpa"],
            record["present_weather"],
            record["pressure_kind"],
        )
        lookup.setdefault(key, []).append(
            f"{record['observation_time_utc'].strftime('%H:%M')} {record['display_source']}: {text}"
        )
    records = []
    for hour in HOURS_LIST:
        row_data = {"HOURS": hour}
        for station in DASHBOARD_STATIONS:
            identifier = station_identifier(station)
            row_data[identifier] = "\n".join(lookup.get((hour, identifier), [])) or "—"
        records.append(row_data)
    return records


def build_columns(selected_region: str):
    columns = [{"name": ["", "UTC", "HOUR"], "id": "HOURS"}]
    for station in DASHBOARD_STATIONS:
        if selected_region == "ALL" or station["region"] == selected_region:
            columns.append(
                {
                    "name": [
                        station["region"],
                        station["name"].upper(),
                        f"{station_identifier(station)} · {station['wmo']}",
                    ],
                    "id": station_identifier(station),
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
