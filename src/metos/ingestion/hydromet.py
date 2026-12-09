"""Build a station-to-basin catalogue from the supplied spatial data."""

import argparse
import base64
import binascii
import csv
import io
import math
import re
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import shapefile
from openpyxl.utils.exceptions import InvalidFileException
from shapely.geometry import Point, shape

from metos.ingestion.hydromet_observations import (
    create_observation_tables,
    insert_rainfall,
    read_rainfall,
)
from metos.ingestion.stations import FORM_737_STATIONS
from metos.ingestion.storage import get_connection

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_UPLOAD_ROWS = 10_000
UPLOAD_SOURCE = "spreadsheet"


def load_stations(path):
    stations = []
    names = {}
    with path.open(newline="", encoding="utf-8-sig") as file:
        for line, row in enumerate(csv.DictReader(file), start=2):
            name = row["station"].strip()
            if not name:
                if row["lat"].strip() or row["lon"].strip():
                    raise ValueError(f"{path}:{line}: coordinates without a station name")
                continue
            key = name.casefold()
            if key in names:
                raise ValueError(f"{path}:{line}: duplicate station name {name!r}")
            try:
                lat, lon = float(row["lat"]), float(row["lon"])
            except ValueError as exc:
                raise ValueError(f"{path}:{line}: invalid coordinates for {name!r}") from exc
            if not (math.isfinite(lat) and math.isfinite(lon) and
                    -90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError(f"{path}:{line}: coordinates out of range for {name!r}")
            station = ("rainfall_csv", name, name, None, None, lat, lon, "CSV")
            stations.append(station)
            names[key] = station

    for station in FORM_737_STATIONS:
        match = names.get(station["name"].strip().casefold())
        stations.append((
            "dashboard", station["icao"], station["name"], station["icao"], station["wmo"],
            match[5] if match else None, match[6] if match else None,
            "unverified exact-name CSV match" if match else None,
        ))
    return stations


def load_features(path, basin, id_field, names=None):
    features = []
    with shapefile.Reader(str(path)) as reader:
        for record in reader.iterShapeRecords():
            attributes = record.record.as_dict()
            code = str(attributes[id_field]).strip() if id_field else ""
            if id_field and not code:
                raise ValueError(f"{path}: missing {id_field}")
            geometry = shape(record.shape.__geo_interface__)
            if geometry.is_empty or not geometry.is_valid:
                raise ValueError(f"{path}: invalid or empty geometry for {code!r}")
            features.append((basin, code, (names or {}).get(code), path.name, geometry))
    return features


def load_boundaries(directory):
    mara_names = {}
    for filename, name in (
        ("UpperMara_Basin.shp", "Upper Mara"),
        ("LowerMara_Basin.shp", "Lower Mara"),
        ("Talek_BASIN.shp", "Talek"),
    ):
        for _, code, _, _, _ in load_features(directory / filename, "Mara", "HYBAS_ID"):
            if code in mara_names and mara_names[code] != name:
                raise ValueError(f"{filename}: conflicting Mara sub-basin name for {code}")
            mara_names[code] = name
    features = []
    features += load_features(directory / "Tana Basin.shp", "Tana", None)
    features += load_features(directory / "River Tana sub basins.shp", "Tana", "BASIN_2")
    features += load_features(
        directory / "MaraBasin_Boundaries.shp", "Mara", "HYBAS_ID", mara_names,
    )
    features += load_features(directory / "Yala_Basin.shp", "Yala", "BASIN_1")
    return features


def station_matches(station, features):
    if station[5] is None or station[6] is None:
        return []
    point = Point(station[6], station[5])
    matches = [(basin, code, name, source) for basin, code, name, source, polygon in features
               if polygon.covers(point)]
    # Keep a basin-only Tana match only when no Tana sub-basin matched.
    if any(basin == "Tana" and code for basin, code, _, _ in matches):
        matches = [match for match in matches if match[:2] != ("Tana", "")]
    return matches


def rebuild(conn, dialect, stations, features):
    """Refresh station metadata and generated mappings without deleting station records."""
    with conn:
        return _rebuild(conn.cursor(), dialect, stations, features)


def _rebuild(cursor, dialect, stations, features):
    placeholder = "%s" if dialect == "postgres" else "?"
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS hydromet_stations (
            source TEXT NOT NULL, station_id TEXT NOT NULL, name TEXT NOT NULL,
            icao_code TEXT, wmo TEXT, latitude DOUBLE PRECISION, longitude DOUBLE PRECISION,
            coordinate_source TEXT, PRIMARY KEY (source, station_id)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS hydromet_station_basins (
            station_source TEXT NOT NULL, station_id TEXT NOT NULL,
            basin TEXT NOT NULL, subbasin_code TEXT NOT NULL,
            subbasin_name TEXT, boundary_source TEXT NOT NULL,
            PRIMARY KEY (station_source, station_id, basin, subbasin_code),
            FOREIGN KEY (station_source, station_id)
                REFERENCES hydromet_stations (source, station_id)
        )
    """)
    cursor.execute("DELETE FROM hydromet_station_basins")
    cursor.executemany(
        f"""INSERT INTO hydromet_stations VALUES ({','.join([placeholder] * 8)})
            ON CONFLICT (source, station_id) DO UPDATE SET
                name = excluded.name, icao_code = excluded.icao_code, wmo = excluded.wmo,
                latitude = excluded.latitude, longitude = excluded.longitude,
                coordinate_source = excluded.coordinate_source""", stations
    )
    mappings = [
        (station[0], station[1], *match)
        for station in stations for match in station_matches(station, features)
    ]
    cursor.executemany(
        f"INSERT INTO hydromet_station_basins VALUES ({','.join([placeholder] * 6)})",
        mappings,
    )
    return mappings


def initialize(conn, dialect, station_file, basin_dir, *, force=False):
    """Run the initial import once per database, or explicitly refresh the catalogue."""
    ph = "%s" if dialect == "postgres" else "?"
    with conn:
        cursor = conn.cursor()
        if dialect == "postgres":
            cursor.execute("SELECT pg_advisory_xact_lock(781920261)")
        else:
            cursor.execute("BEGIN IMMEDIATE")
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS hydromet_imports (
                import_id TEXT PRIMARY KEY
            )
        """)
        cursor.execute(
            f"INSERT INTO hydromet_imports VALUES ({ph}) ON CONFLICT DO NOTHING",
            ("initial-2026",),
        )
        if cursor.rowcount == 0 and not force:
            return None
        stations = load_stations(station_file)
        features = load_boundaries(basin_dir)
        observations = read_rainfall(station_file, 2026)
        mappings = _rebuild(cursor, dialect, stations, features)
        create_observation_tables(cursor)
        imported, existing = insert_rainfall(cursor, dialect, observations)
        mapped = len({(mapping[0], mapping[1]) for mapping in mappings})
        return len(stations), mapped, len(mappings), imported, existing


def initialize_default():
    conn, dialect = get_connection()
    try:
        return initialize(conn, dialect, Path("data/Year2026.csv"), Path("BASINS"))
    finally:
        conn.close()


def import_standardized_upload(contents, filename, year):
    """Persist a standardized station/rainfall sheet and refresh its basin mappings."""
    if not isinstance(filename, str):
        raise TypeError("The uploaded filename must be text.")
    safe_filename = Path(filename.replace("\\", "/")).name
    suffix = Path(safe_filename).suffix.lower()
    if not safe_filename or len(safe_filename) > 255 or suffix not in {".csv", ".xlsx"}:
        raise ValueError("Upload a CSV or XLSX file.")
    if not isinstance(contents, str) or "," not in contents:
        raise ValueError("The uploaded file is empty or invalid.")
    header, encoded = contents.split(",", 1)
    if ";base64" not in header or len(encoded) > ((MAX_UPLOAD_BYTES + 2) // 3) * 4:
        raise ValueError("The upload must be a base64-encoded file no larger than 10 MB.")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("The uploaded file is not valid base64 data.") from None
    if not raw or len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("The uploaded file must be between 1 byte and 10 MB.")

    try:
        selected_year = int(year)
        last_day = (date(selected_year + 1, 1, 1) - date(selected_year, 1, 1)).days
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Choose a valid year from the selected UTC date.") from None

    try:
        frame = (
            pd.read_csv(io.BytesIO(raw), nrows=MAX_UPLOAD_ROWS + 1)
            if suffix == ".csv"
            else pd.read_excel(io.BytesIO(raw), engine="openpyxl")
        )
    except (
        InvalidFileException,
        pd.errors.ParserError,
        UnicodeDecodeError,
        ValueError,
        zipfile.BadZipFile,
    ) as exc:
        raise ValueError("Could not read the uploaded spreadsheet.") from exc
    if len(frame) > MAX_UPLOAD_ROWS or len(frame.columns) > 400:
        raise ValueError("The spreadsheet exceeds the 10,000-row or 400-column limit.")

    columns = [str(column).strip().lower() for column in frame.columns]
    if len(columns) != len(set(columns)):
        raise ValueError("The spreadsheet contains duplicate column names.")
    frame.columns = columns
    if not {"station", "lat", "lon"}.issubset(frame.columns):
        raise ValueError("Required columns are station, lat, and lon.")
    day_columns = []
    for column in columns:
        match = re.fullmatch(r"day(\d+)", column)
        if match:
            day_columns.append((int(match.group(1)), column))
    day_columns.sort()
    days = [day for day, _ in day_columns]
    if not day_columns or len(days) != len(set(days)):
        raise ValueError("Include unique daily rainfall columns named Day1, Day2, and so on.")
    if any(day < 1 or day > last_day for day in days):
        raise ValueError(f"Day columns must be between Day1 and Day{last_day} for {selected_year}.")

    stations, observations = [], []
    seen_names = set()
    for line, (_, row) in enumerate(frame.iterrows(), start=2):
        raw_name = row["station"]
        if pd.isna(raw_name) or not str(raw_name).strip():
            if any(not pd.isna(row[field]) for field in ("lat", "lon")):
                raise ValueError(f"Row {line}: coordinates require a station name.")
            continue
        name = str(raw_name).strip()
        key = name.casefold()
        if key in seen_names:
            raise ValueError(f"Row {line}: duplicate station name {name!r}.")
        seen_names.add(key)
        try:
            latitude, longitude = float(row["lat"]), float(row["lon"])
        except (TypeError, ValueError):
            raise ValueError(f"Row {line}: invalid coordinates for {name!r}.") from None
        if not (
            math.isfinite(latitude)
            and math.isfinite(longitude)
            and -90 <= latitude <= 90
            and -180 <= longitude <= 180
        ):
            raise ValueError(f"Row {line}: coordinates out of range for {name!r}.")

        station_id = key
        stations.append(
            (UPLOAD_SOURCE, station_id, name, None, None, latitude, longitude, "standardized upload")
        )
        for day_number, column in day_columns:
            cell = row[column]
            if pd.isna(cell) or str(cell).strip() in ("", "-", "9999"):
                continue
            try:
                amount = float(cell)
            except (TypeError, ValueError):
                raise ValueError(f"Row {line}: invalid rainfall in {column}.") from None
            if amount == 9999:
                continue
            if not math.isfinite(amount) or amount < 0:
                raise ValueError(f"Row {line}: rainfall in {column} must be finite and nonnegative.")
            observed = date(selected_year, 1, 1) + timedelta(days=day_number - 1)
            observations.append(
                (UPLOAD_SOURCE, station_id, observed.isoformat(), amount, f"upload:{safe_filename}")
            )
    if not stations:
        raise ValueError("The spreadsheet contains no stations.")

    features = load_boundaries(Path("BASINS"))
    initialize_default()
    conn, dialect = get_connection()
    placeholder = "%s" if dialect == "postgres" else "?"
    try:
        with conn:
            cursor = conn.cursor()
            cursor.executemany(
                f"""INSERT INTO hydromet_stations VALUES ({','.join([placeholder] * 8)})
                    ON CONFLICT (source, station_id) DO UPDATE SET
                    name = excluded.name, icao_code = excluded.icao_code, wmo = excluded.wmo,
                    latitude = excluded.latitude, longitude = excluded.longitude,
                    coordinate_source = excluded.coordinate_source""",
                stations,
            )
            mappings = []
            for station in stations:
                cursor.execute(
                    f"DELETE FROM hydromet_station_basins WHERE station_source = {placeholder} "
                    f"AND station_id = {placeholder}",
                    (station[0], station[1]),
                )
                mappings.extend(
                    (station[0], station[1], *match)
                    for match in station_matches(station, features)
                )
            if mappings:
                cursor.executemany(
                    f"INSERT INTO hydromet_station_basins VALUES "
                    f"({','.join([placeholder] * 6)})",
                    mappings,
                )
            imported, existing = insert_rainfall(cursor, dialect, observations)
        return {
            "stations": len(stations),
            "mapped": len({(row[0], row[1]) for row in mappings}),
            "rainfall_imported": imported,
            "rainfall_existing": existing,
        }
    finally:
        conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stations", type=Path, default=Path("data/Year2026.csv"))
    parser.add_argument("--basins", type=Path, default=Path("BASINS"))
    args = parser.parse_args()
    conn, dialect = get_connection()
    try:
        total, mapped, matches, imported, existing = initialize(
            conn, dialect, args.stations, args.basins, force=True
        )
    finally:
        conn.close()
    print(f"Imported {total} station records; {mapped} mapped, "
          f"{total - mapped} unmapped; {matches} polygon matches.")
    print(f"Imported {imported} daily rainfall observations; {existing} already existed.")


if __name__ == "__main__":
    main()
