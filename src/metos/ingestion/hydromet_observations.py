"""Import and store measured hydrometeorological observations."""

import csv
import math
import re
from datetime import UTC, date, datetime, timedelta, timezone

from metos.ingestion.storage import get_connection


def create_observation_tables(cursor):
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS hydromet_rainfall (
            station_source TEXT NOT NULL, station_id TEXT NOT NULL,
            observation_date TEXT NOT NULL, rainfall_mm DOUBLE PRECISION NOT NULL,
            source TEXT NOT NULL,
            PRIMARY KEY (station_source, station_id, observation_date),
            FOREIGN KEY (station_source, station_id)
                REFERENCES hydromet_stations (source, station_id)
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS hydromet_water_level (
            station_source TEXT NOT NULL, station_id TEXT NOT NULL,
            observation_time_utc TEXT NOT NULL, water_level_m DOUBLE PRECISION NOT NULL,
            gauge_reference TEXT NOT NULL, source TEXT NOT NULL,
            PRIMARY KEY (station_source, station_id, observation_time_utc),
            FOREIGN KEY (station_source, station_id)
                REFERENCES hydromet_stations (source, station_id)
        )
    """)


def read_rainfall(path, year):
    observations = []
    with path.open(newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        days = [key for key in reader.fieldnames or [] if re.fullmatch(r"Day\d+", key)]
        if not days:
            raise ValueError(f"{path}: no daily rainfall columns")
        for line, row in enumerate(reader, start=2):
            name = row["station"].strip()
            if not name:
                continue
            for column in days:
                value = row[column].strip()
                if value in ("", "-", "9999"):
                    continue
                day = int(column[3:])
                observed = date(year, 1, 1) + timedelta(days=day - 1)
                if day < 1 or observed.year != year:
                    raise ValueError(f"{path}:{line}: invalid day {column}")
                try:
                    amount = float(value)
                except ValueError as exc:
                    raise ValueError(f"{path}:{line}: invalid rainfall {value!r}") from exc
                if amount == 9999:
                    continue
                if not math.isfinite(amount) or amount < 0:
                    raise ValueError(f"{path}:{line}: invalid rainfall {value!r}")
                observations.append(
                    ("rainfall_csv", name, observed.isoformat(), amount, path.name)
                )
    return observations


def insert_rainfall(cursor, dialect, observations):
    ph = "%s" if dialect == "postgres" else "?"
    added = 0
    for offset in range(0, len(observations), 100):
        batch = observations[offset:offset + 100]
        rows = ",".join([f"({','.join([ph] * 5)})"] * len(batch))
        cursor.execute(
            f"""INSERT INTO hydromet_rainfall VALUES {rows}
                ON CONFLICT (station_source, station_id, observation_date) DO NOTHING""",
            tuple(value for record in batch for value in record),
        )
        added += cursor.rowcount
    return added, len(observations) - added


def list_stations():
    conn, _ = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT source, station_id, name FROM hydromet_stations ORDER BY name, source")
        return cursor.fetchall()
    finally:
        conn.close()


def recent_station_activity(days=7, *, now=None):
    if days <= 0:
        raise ValueError("Activity window must be positive")
    now = now or datetime.now(UTC)
    if now.utcoffset() is None:
        raise ValueError("Activity timestamp must include a timezone")
    now = now.astimezone(UTC)
    since = now - timedelta(days=days)
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"""SELECT station_source, station_id, MAX(observed)
                FROM (
                    SELECT station_source, station_id, observation_date AS observed
                    FROM hydromet_rainfall
                    WHERE observation_date >= {ph} AND observation_date <= {ph}
                    UNION ALL
                    SELECT station_source, station_id, observation_time_utc AS observed
                    FROM hydromet_water_level
                    WHERE observation_time_utc >= {ph} AND observation_time_utc <= {ph}
                ) activity
                GROUP BY station_source, station_id""",
            (
                since.date().isoformat(), now.date().isoformat(),
                since.isoformat(), now.isoformat(),
            ),
        )
        return {
            (source, station_id): observed
            for source, station_id, observed in cursor.fetchall()
        }
    finally:
        conn.close()


def valid_date(value):
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError("Enter a valid observation date.") from None
    if parsed.isoformat() != value:
        raise ValueError("Enter a valid observation date.")
    return parsed


def save_observation(source, station_id, kind, day, value, clock, reference, username):
    observed_date = valid_date(day)
    try:
        amount = float(value)
    except (ValueError, TypeError):
        raise ValueError("Enter a numeric observation.") from None
    if not math.isfinite(amount) or (kind == "rainfall" and amount < 0):
        raise ValueError("Enter a finite value; rainfall cannot be negative.")
    if kind == "rainfall":
        table, timestamp, values = "hydromet_rainfall", observed_date.isoformat(), (amount,)
    elif kind == "water_level":
        if not isinstance(clock, str) or not re.fullmatch(r"\d{2}:\d{2}", clock):
            raise ValueError("Enter the water-level time as HH:MM UTC.")
        try:
            timestamp = datetime.strptime(f"{day} {clock}", "%Y-%m-%d %H:%M").replace(
                tzinfo=timezone.utc
            ).isoformat()
        except ValueError:
            raise ValueError("Enter a valid water-level time.") from None
        if not isinstance(reference, str) or not reference.strip() or len(reference.strip()) > 200:
            raise ValueError("Enter a gauge reference or datum (maximum 200 characters).")
        table, values = "hydromet_water_level", (amount, reference.strip())
    else:
        raise ValueError("Choose rainfall or water level.")
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    try:
        with conn:
            cursor = conn.cursor()
            cursor.execute(
                f"SELECT 1 FROM hydromet_stations WHERE source = {ph} AND station_id = {ph}",
                (source, station_id),
            )
            if cursor.fetchone() is None:
                raise ValueError("Choose a station from the catalogue.")
            record = (source, station_id, timestamp, *values, f"manual:{username}")
            cursor.execute(
                f"INSERT INTO {table} VALUES ({','.join([ph] * len(record))}) "
                "ON CONFLICT DO NOTHING", record,
            )
            return cursor.rowcount == 1
    finally:
        conn.close()


def fetch_observations(source, station_id, day):
    observed = valid_date(day)
    end = (observed + timedelta(days=1)).isoformat()
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"""SELECT rainfall_mm, source FROM hydromet_rainfall
                WHERE station_source = {ph} AND station_id = {ph} AND observation_date = {ph}""",
            (source, station_id, day),
        )
        rain = cursor.fetchone()
        cursor.execute(
            f"""SELECT observation_time_utc, water_level_m, gauge_reference, source
                FROM hydromet_water_level WHERE station_source = {ph} AND station_id = {ph}
                AND observation_time_utc >= {ph} AND observation_time_utc < {ph}
                ORDER BY observation_time_utc""",
            (source, station_id, day, end),
        )
        return rain, cursor.fetchall()
    finally:
        conn.close()


def fetch_basins(source, station_id):
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    try:
        cursor = conn.cursor()
        cursor.execute(
            f"""SELECT basin, subbasin_code, subbasin_name FROM hydromet_station_basins
                WHERE station_source = {ph} AND station_id = {ph}
                ORDER BY basin, subbasin_code""",
            (source, station_id),
        )
        return cursor.fetchall()
    finally:
        conn.close()
