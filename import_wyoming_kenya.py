"""Import Kenya upper-air soundings available from the University of Wyoming archive.

The Wyoming archive currently documents Nairobi/Dagoretti (WMO 63741) as the
Kenyan sounding site. This imports every reported pressure level into a separate
table; it does not fetch METAR/SYNOP bulletins. Set DB_DSN to use PostgreSQL;
otherwise the project's local SQLite database is used.

Example:
    python import_wyoming_kenya.py --start 2026-12-01 --end 2026-12-05
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta, timezone

import pandas as pd
from siphon.simplewebservice.wyoming import WyomingUpperAir

from metos.ingestion.storage import get_connection

# Kenya sounding station present in the University of Wyoming archive.
# ICAO HKNC is Dagoretti; WMO identifier is 63741.
KENYA_WYOMING_STATIONS = [
    {"wmo": "63741", "icao": "HKNC", "name": "Nairobi / Dagoretti"},
]

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS kmd_upper_air_obs (
    wmo_station_id       TEXT NOT NULL,
    icao_code            TEXT NOT NULL,
    station_name         TEXT NOT NULL,
    observation_time_utc TEXT NOT NULL,
    pressure_hpa         REAL NOT NULL,
    height_m             REAL,
    temperature_c        REAL,
    dewpoint_c           REAL,
    wind_direction_deg   REAL,
    wind_speed_kt        REAL,
    latitude             REAL,
    longitude            REAL,
    station_elevation_m  REAL,
    source               TEXT NOT NULL DEFAULT 'University of Wyoming',
    PRIMARY KEY (wmo_station_id, observation_time_utc, pressure_hpa)
);
"""


def _nullable_float(value):
    """Convert pandas/numpy numeric values to Python floats or SQL NULL."""
    if pd.isna(value):
        return None
    return float(value)


def save_sounding(station: dict, observed_at: datetime, levels: pd.DataFrame) -> int:
    """Upsert all pressure levels from a Siphon WyomingUpperAir result."""
    if levels.empty:
        return 0

    conn, dialect = get_connection()
    placeholder = "%s" if dialect == "postgres" else "?"
    insert_sql = f"""
        INSERT INTO kmd_upper_air_obs (
            wmo_station_id, icao_code, station_name, observation_time_utc,
            pressure_hpa, height_m, temperature_c, dewpoint_c,
            wind_direction_deg, wind_speed_kt, latitude, longitude,
            station_elevation_m, source
        ) VALUES (
            {placeholder}, {placeholder}, {placeholder}, {placeholder},
            {placeholder}, {placeholder}, {placeholder}, {placeholder},
            {placeholder}, {placeholder}, {placeholder}, {placeholder},
            {placeholder}, {placeholder}
        )
        ON CONFLICT (wmo_station_id, observation_time_utc, pressure_hpa)
        DO UPDATE SET
            icao_code = EXCLUDED.icao_code,
            station_name = EXCLUDED.station_name,
            height_m = EXCLUDED.height_m,
            temperature_c = EXCLUDED.temperature_c,
            dewpoint_c = EXCLUDED.dewpoint_c,
            wind_direction_deg = EXCLUDED.wind_direction_deg,
            wind_speed_kt = EXCLUDED.wind_speed_kt,
            latitude = EXCLUDED.latitude,
            longitude = EXCLUDED.longitude,
            station_elevation_m = EXCLUDED.station_elevation_m,
            source = EXCLUDED.source;
    """
    if dialect == "sqlite":
        insert_sql = insert_sql.replace("%s", "?")

    saved = 0
    try:
        with conn:
            conn.cursor().execute(CREATE_TABLE_SQL)
            cursor = conn.cursor()
            for _, row in levels.iterrows():
                pressure = _nullable_float(row.get("pressure"))
                if pressure is None:
                    continue
                params = (
                    station["wmo"],
                    station["icao"],
                    station["name"],
                    observed_at.replace(tzinfo=timezone.utc).isoformat(),
                    pressure,
                    _nullable_float(row.get("height")),
                    _nullable_float(row.get("temperature")),
                    _nullable_float(row.get("dewpoint")),
                    _nullable_float(row.get("direction")),
                    _nullable_float(row.get("speed")),
                    _nullable_float(row.get("latitude")),
                    _nullable_float(row.get("longitude")),
                    _nullable_float(row.get("elevation")),
                    "University of Wyoming",
                )
                cursor.execute(insert_sql, params)
                saved += 1
    finally:
        conn.close()
    return saved


def import_date_range(start: date, end: date, hours: list[int]) -> None:
    if end < start:
        raise ValueError("End date must be on or after start date.")

    total_levels = 0
    current = start
    while current <= end:
        for hour in hours:
            observed_at = datetime.combine(current, time(hour=hour))
            for station in KENYA_WYOMING_STATIONS:
                print(
                    f"Requesting {station['name']} WMO {station['wmo']} "
                    f"at {observed_at:%Y-%m-%d %H}Z..."
                )
                try:
                    levels = WyomingUpperAir.request_data(observed_at, station["wmo"])
                    count = save_sounding(station, observed_at, levels)
                    total_levels += count
                    print(f"  Saved {count} pressure levels.")
                except Exception as exc:
                    # Missing archive times are common; report and continue.
                    print(f"  Skipped: {exc}")
            # Be polite to the public archive, especially over date ranges.
            if end > start:
                import time as time_module

                time_module.sleep(1)
        current += timedelta(days=1)

    print(f"Import finished: {total_levels} upper-air levels saved.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Import Kenyan upper-air soundings from the Wyoming archive."
    )
    parser.add_argument("--start", required=True, type=date.fromisoformat, help="Start date YYYY-MM-DD")
    parser.add_argument("--end", required=True, type=date.fromisoformat, help="End date YYYY-MM-DD")
    parser.add_argument(
        "--hours",
        default="00,12",
        help="UTC launch hours, comma-separated (default: 00,12)",
    )
    args = parser.parse_args()

    try:
        hours = [int(part) for part in args.hours.split(",")]
    except ValueError as exc:
        parser.error(f"Invalid --hours value: {exc}")
    if not hours or any(hour not in (0, 12) for hour in hours):
        parser.error("--hours must contain 00 and/or 12 (e.g. --hours 00,12).")

    import_date_range(args.start, args.end, hours)


if __name__ == "__main__":
    main()
