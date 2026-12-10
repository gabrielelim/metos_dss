"""Interpret SYNOP present and past weather groups for the dashboard."""

import re

import pandas as pd

from metos.ingestion.stations import DASHBOARD_STATIONS, station_identifier, station_wmo_id

PAST_WEATHER_DESCRIPTIONS = {
    0: "Cloud cover at or below half",
    1: "Cloud cover crossed half",
    2: "Cloud cover above half throughout",
    3: "Sandstorm, duststorm, or blowing snow",
    4: "Fog or thick haze",
    5: "Drizzle",
    6: "Rain (non-showery)",
    7: "Snow or mixed rain and snow",
    8: "Showers",
    9: "Thunderstorms",
}


def parse_weather_group(raw_synop):
    """Return ww, W1, W2 from the SYNOP 7wwW1W2 group, if present."""
    if not isinstance(raw_synop, str):
        return None, None, None
    for group in raw_synop.upper().split():
        if re.fullmatch(r"7[0-9/]{4}", group):
            codes = group[1:]
            return tuple(code if code.isdigit() else None for code in (
                codes[:2], codes[2], codes[3],
            ))
    return None, None, None


def present_weather_description(value):
    if value is None or pd.isna(value):
        return "Not reported"
    text = str(value).strip()
    if not re.fullmatch(r"\d{1,2}", text):
        return text or "Not reported"
    code = int(text)
    if not 0 <= code <= 99:
        return f"Unknown WMO code {text}"
    if code <= 3:
        return (
            "Cloud development not observed"
            if code == 0 else
            "Clouds dissolving or becoming less developed"
            if code == 1 else
            "Sky unchanged"
            if code == 2 else
            "Clouds forming or developing"
        )
    if code == 4:
        return "Smoke reducing visibility"
    if code == 5:
        return "Haze"
    if code == 6:
        return "Dust suspended in the air"
    if code in (7, 8, 9):
        return ("Wind-raised dust or sand" if code == 7 else
                "Dust or sand whirl(s)" if code == 8 else "Duststorm or sandstorm in sight")
    if code == 10:
        return "Mist"
    if code in (11, 12, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49):
        return "Fog or ice fog at station; visibility below 1 km"
    if code == 13:
        return "Lightning visible; no thunder heard"
    if code in (14, 15, 16):
        return "Precipitation in sight"
    if code == 17:
        return "Thunderstorm; no precipitation at station"
    if code == 18:
        return "Squalls"
    if code == 19:
        return "Funnel cloud(s)"
    if 20 <= code <= 29:
        return {
            20: "Drizzle or snow grains ended within the past hour",
            21: "Non-showery rain ended within the past hour",
            22: "Snow ended within the past hour",
            23: "Rain and snow or ice pellets ended within the past hour",
            24: "Freezing drizzle or rain ended within the past hour",
            25: "Rain showers ended within the past hour",
            26: "Snow showers ended within the past hour",
            27: "Hail showers ended within the past hour",
            28: "Fog or ice fog ended within the past hour",
            29: "Thunderstorm ended within the past hour",
        }[code]
    if 30 <= code <= 35:
        severity = "slight or moderate" if code <= 32 else "severe"
        return f"{severity.capitalize()} duststorm or sandstorm"
    if 36 <= code <= 39:
        return "Blowing snow"
    if 50 <= code <= 59:
        return "Freezing drizzle" if code in (56, 57) else "Drizzle"
    if 60 <= code <= 69:
        return "Stratiform rain"
    if 70 <= code <= 79:
        return "Snow or other solid precipitation"
    if 80 <= code <= 82:
        return "Rain showers"
    if code in (83, 84):
        return "Rain and snow mixed showers"
    if code in (85, 86):
        return "Snow showers"
    if 87 <= code <= 90:
        return "Hail or small-hail showers"
    if 91 <= code <= 94:
        return "Thunderstorm in the past hour; precipitation now"
    return "Thunderstorm active now"


def past_weather_interval(observation_time):
    hour = observation_time.hour
    if hour in (0, 6, 12, 18):
        return 6
    if hour in (3, 9, 15, 21):
        return 3
    return None


def _past_weather_description(w1, w2, observation_time):
    if w1 is None and w2 is None:
        return "Not reported"
    parts = [
        f"W{number} {code}: {PAST_WEATHER_DESCRIPTIONS[int(code)]}"
        for number, code in ((1, w1), (2, w2))
        if code is not None
    ]
    interval = past_weather_interval(observation_time)
    period = f"preceding {interval} h" if interval else "preceding period"
    return f"{'; '.join(parts)} · {period}"


def build_active_weather_rows(reports, stations=DASHBOARD_STATIONS):
    """Build the latest selected-date SYNOP weather row for each station."""
    latest = {}
    if not reports.empty:
        sorted_reports = reports.sort_values("observation_time_utc")
        for _, report in sorted_reports.drop_duplicates("icao_code", keep="last").iterrows():
            latest[report["icao_code"]] = report

    rows = []
    for station in stations:
        identifier = station_identifier(station)
        report = latest.get(identifier)
        if report is None:
            rows.append({
                "station": station["name"],
                "identifier": identifier,
                "wmo": station_wmo_id(station),
                "observed": "No report",
                "present_weather": "Not reported",
                "past_weather": "Not reported",
                "source": "—",
            })
            continue

        observed = report["observation_time_utc"]
        present_code, w1, w2 = parse_weather_group(report.get("raw_report"))
        if present_code is None:
            raw_present = report.get("present_weather")
            if raw_present is not None and not pd.isna(raw_present):
                present_text = str(raw_present).strip()
                present_code = present_text if re.fullmatch(r"\d{1,2}", present_text) else None
                present_description = present_weather_description(raw_present)
            else:
                present_description = "Not reported"
        else:
            present_description = present_weather_description(present_code)
        present = (
            f"{int(present_code):02d}: {present_description}"
            if present_code is not None else present_description
        )
        rows.append({
            "station": station["name"],
            "identifier": identifier,
            "wmo": station_wmo_id(station),
            "observed": observed.strftime("%Y-%m-%d %H:%M UTC"),
            "present_weather": present,
            "past_weather": _past_weather_description(w1, w2, observed),
            "source": report["display_source"] if pd.notna(report["display_source"]) else "—",
        })
    return rows
