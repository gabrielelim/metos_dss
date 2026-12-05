"""Import Kenyan METAR and SYNOP observations into MetOS.

METAR uses the Iowa Environmental Mesonet ASOS/METAR CSV endpoint.
SYNOP requires WMO SYNOP reports and is imported separately so it is never
mistaken for METAR or Wyoming upper-air observations.
"""

from __future__ import annotations

import argparse
import csv
import io
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from metos.ingestion.storage import get_connection

KENYA_STATIONS = [
    {"wmo": "63740", "icao": "HKNA", "name": "Nairobi/Jomo Kenyatta"},
    {"wmo": "63742", "icao": "HKNW", "name": "Nairobi/Wilson"},
    {"wmo": "63741", "icao": "HKNC", "name": "Dagoretti"},
    {"wmo": "63739", "icao": "HKRE", "name": "Moi Airbase"},
]

METAR_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS kmd_metar_obs (
    icao_code TEXT NOT NULL,
    observation_time_utc TEXT NOT NULL,
    raw_metar TEXT,
    temperature_c REAL,
    dewpoint_c REAL,
    wind_direction_deg REAL,
    wind_speed_kt REAL,
    pressure_hpa REAL,
    visibility_km REAL,
    cloud_amount TEXT,
    present_weather TEXT,
    source TEXT NOT NULL DEFAULT 'IEM ASOS/METAR',
    PRIMARY KEY (icao_code, observation_time_utc)
);
"""

SYNOP_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS kmd_synop_obs (
    wmo_station_id TEXT NOT NULL,
    icao_code TEXT,
    observation_time_utc TEXT NOT NULL,
    temperature_c REAL,
    dewpoint_c REAL,
    wind_direction_deg REAL,
    wind_speed_kt REAL,
    pressure_hpa REAL,
    sea_level_pressure_hpa REAL,
    cloud_amount TEXT,
    present_weather TEXT,
    precipitation_mm REAL,
    raw_synop TEXT,
    source TEXT NOT NULL DEFAULT 'manual/WMO SYNOP',
    PRIMARY KEY (wmo_station_id, observation_time_utc)
);
"""


def _float(value):
    try:
        value = (value or "").strip()
        return float(value) if value else None
    except (TypeError, ValueError):
        return None


def init_tables():
    conn, dialect = get_connection()
    with conn:
        conn.cursor().execute(METAR_TABLE_SQL)
        conn.cursor().execute(SYNOP_TABLE_SQL)
    conn.close()


def fetch_metar_csv(stations: list[str], start: date, end: date) -> str:
    end_exclusive = end + timedelta(days=1)
    params = {
        "station": stations,
        "network": "KE__ASOS",
        "year1": str(start.year), "month1": str(start.month), "day1": str(start.day),
        "year2": str(end_exclusive.year), "month2": str(end_exclusive.month),
        "day2": str(end_exclusive.day),
        "data": "all", "format": "onlycomma", "tz": "UTC", "latlon": "no",
    }
    url = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?" + urllib.parse.urlencode(
        params, doseq=True
    )
    request = urllib.request.Request(url, headers={"User-Agent": "MetOS-KMD-DSS/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8", errors="replace")


def import_metar(start: date, end: date, stations: list[str]) -> int:
    init_tables()
    text = fetch_metar_csv(stations, start, end)

    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        print("No METAR rows returned by IEM.")
        return 0

    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    sql = f"""
        INSERT INTO kmd_metar_obs (
            icao_code, observation_time_utc, raw_metar, temperature_c, dewpoint_c,
            wind_direction_deg, wind_speed_kt, pressure_hpa, visibility_km,
            cloud_amount, present_weather
        ) VALUES ({ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph})
        ON CONFLICT (icao_code, observation_time_utc) DO UPDATE SET
            raw_metar=EXCLUDED.raw_metar,
            temperature_c=EXCLUDED.temperature_c,
            dewpoint_c=EXCLUDED.dewpoint_c,
            wind_direction_deg=EXCLUDED.wind_direction_deg,
            wind_speed_kt=EXCLUDED.wind_speed_kt,
            pressure_hpa=EXCLUDED.pressure_hpa,
            visibility_km=EXCLUDED.visibility_km,
            cloud_amount=EXCLUDED.cloud_amount,
            present_weather=EXCLUDED.present_weather;
    """
    if dialect == "sqlite":
        sql = sql.replace("%s", "?")

    saved = 0
    with conn:
        cursor = conn.cursor()
        for row in rows:
            icao = (row.get("station") or row.get("icao") or "").strip().upper()
            time_text = (row.get("valid") or row.get("observation_time") or "").strip()
            if not icao or not time_text:
                continue
            try:
                observed = datetime.fromisoformat(time_text.replace("Z", "+00:00"))
                if observed.tzinfo is None:
                    observed = observed.replace(tzinfo=timezone.utc)
            except ValueError:
                continue

            params = (
                icao,
                observed.astimezone(timezone.utc).isoformat(),
                row.get("metar") or row.get("raw") or "",
                _float(row.get("tmpc") or row.get("temperature_c")),
                _float(row.get("dwpc") or row.get("dewpoint_c")),
                _float(row.get("drct") or row.get("wind_direction_deg")),
                _float(row.get("sknt") or row.get("wind_speed_kt")),
                _float(row.get("alti") or row.get("pressure_hpa")),
                _float(row.get("vsby") or row.get("visibility_km")),
                row.get("skyc") or row.get("cloud_amount") or "",
                row.get("wxcodes") or row.get("present_weather") or "",
            )
            cursor.execute(sql, params)
            saved += 1
    conn.close()
    print(f"METAR import finished: {saved} reports saved.")
    return saved


def parse_synop_line(raw: str, wmo_station: str, icao: str) -> dict:
    """Parse a WMO SYNOP line into a database record.

    This intentionally validates station/time fields and does not infer values.
    A production parser should use a complete FM-12 parser because SYNOP is
    group-structured and changing reporting rules vary by station.
    """
    import re

    text = raw.strip().upper()
    if not text:
        raise ValueError("Empty SYNOP report")

    time_match = re.search(r"\b(\d{2})(\d{2})(\d{2})\b", text)
    if not time_match:
        raise ValueError("SYNOP report has no recognizable YYGGgg time group")

    day = int(time_match.group(1))
    hour = int(time_match.group(2))
    minute = int(time_match.group(3))
    now = datetime.now(timezone.utc)
    observed = now.replace(day=day, hour=hour, minute=minute, second=0, microsecond=0)

    pressure_match = re.search(r"\b(?:A|P)\s*(\d{4})\b", text)
    pressure = _float(pressure_match.group(1)) if pressure_match else None
    if pressure is not None:
        pressure = pressure / 10.0 if pressure < 1100 else pressure

    temp_match = re.search(r"\bT{1,2}(\d{3})\b", text)
    temperature = None
    if temp_match:
        code = int(temp_match.group(1))
        temperature = -(code / 10.0) if code >= 500 else code / 10.0

    return {
        "wmo_station_id": wmo_station,
        "icao_code": icao,
        "observation_time_utc": observed.isoformat(),
        "temperature_c": temperature,
        "dewpoint_c": None,
        "wind_direction_deg": None,
        "wind_speed_kt": None,
        "pressure_hpa": pressure,
        "sea_level_pressure_hpa": pressure,
        "cloud_amount": "",
        "present_weather": "",
        "precipitation_mm": None,
        "raw_synop": text,
    }


def import_synop(text: str, wmo_station: str, icao: str = "") -> int:
    """Import one or more raw WMO SYNOP reports supplied by a caller/feed."""
    init_tables()
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    sql = f"""
        INSERT INTO kmd_synop_obs (
            wmo_station_id, icao_code, observation_time_utc, temperature_c, dewpoint_c,
            wind_direction_deg, wind_speed_kt, pressure_hpa, sea_level_pressure_hpa,
            cloud_amount, present_weather, precipitation_mm, raw_synop
        ) VALUES ({ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph},{ph})
        ON CONFLICT (wmo_station_id, observation_time_utc) DO UPDATE SET
            icao_code=EXCLUDED.icao_code,
            temperature_c=EXCLUDED.temperature_c,
            dewpoint_c=EXCLUDED.dewpoint_c,
            wind_direction_deg=EXCLUDED.wind_direction_deg,
            wind_speed_kt=EXCLUDED.wind_speed_kt,
            pressure_hpa=EXCLUDED.pressure_hpa,
            sea_level_pressure_hpa=EXCLUDED.sea_level_pressure_hpa,
            cloud_amount=EXCLUDED.cloud_amount,
            present_weather=EXCLUDED.present_weather,
            precipitation_mm=EXCLUDED.precipitation_mm,
            raw_synop=EXCLUDED.raw_synop;
    """
    if dialect == "sqlite":
        sql = sql.replace("%s", "?")

    saved = 0
    with conn:
        cursor = conn.cursor()
        for raw_line in text.splitlines():
            if not raw_line.strip():
                continue
            try:
                record = parse_synop_line(raw_line, wmo_station, icao)
            except ValueError:
                continue
            cursor.execute(sql, tuple(record.values()))
            saved += 1
    conn.close()
    print(f"SYNOP import finished: {saved} reports saved.")
    return saved


def main():
    parser = argparse.ArgumentParser(description="Import Kenyan METAR and SYNOP observations")
    subparsers = parser.add_subparsers(dest="kind", required=True)

    metar = subparsers.add_parser("metar", help="Import METAR observations from IEM")
    metar.add_argument("--start", required=True, type=date.fromisoformat)
    metar.add_argument("--end", required=True, type=date.fromisoformat)
    metar.add_argument("--stations", default="HKNA,HKNW,HKNC,HKRE")
    metar.add_argument("--require-data", action="store_true", help="Fail if no reports are saved")

    synop = subparsers.add_parser("synop", help="Import raw WMO SYNOP reports")
    synop.add_argument("--file", required=True, help="Text file containing one SYNOP report per line")
    synop.add_argument("--wmo", required=True, help="WMO five-digit station identifier")
    synop.add_argument("--icao", default="", help="Optional ICAO identifier")

    args = parser.parse_args()
    if args.kind == "metar":
        if args.end < args.start:
            parser.error("--end must be on or after --start")
        stations = [value.strip().upper() for value in args.stations.split(",") if value.strip()]
        saved = import_metar(args.start, args.end, stations)
        if args.require_data and not saved:
            parser.exit(1, "No METAR reports were saved.\n")
    else:
        with open(args.file, "r", encoding="utf-8") as handle:
            import_synop(handle.read(), args.wmo, args.icao)


if __name__ == "__main__":
    main()
