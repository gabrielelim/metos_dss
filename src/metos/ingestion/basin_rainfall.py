"""Basin rainfall from hourly gauges, separate from daily imported totals."""

import json
import math
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from pyproj import CRS, Transformer
from shapely.geometry import MultiPoint, Point, mapping
from shapely.ops import transform, unary_union, voronoi_diagram

from metos.ingestion.hydromet import load_boundaries
from metos.ingestion.hydromet_observations import valid_date
from metos.ingestion.storage import get_connection


def _catalogue(cursor, dialect, *, force=False):
    """Create a versioned basin catalogue without replacing observations."""
    ph = "%s" if dialect == "postgres" else "?"
    if dialect == "postgres":
        cursor.execute("SELECT pg_advisory_xact_lock(781920262)")
    cursor.execute("""CREATE TABLE IF NOT EXISTS basin_monitor_imports (
        import_id TEXT PRIMARY KEY
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS basin_monitor_basins (
        basin_id TEXT PRIMARY KEY, geojson TEXT NOT NULL, area_km2 DOUBLE PRECISION NOT NULL,
        yellow_mm DOUBLE PRECISION NOT NULL, orange_mm DOUBLE PRECISION NOT NULL,
        red_mm DOUBLE PRECISION NOT NULL
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS basin_monitor_gauges (
        basin_id TEXT NOT NULL REFERENCES basin_monitor_basins(basin_id),
        station_source TEXT NOT NULL, station_id TEXT NOT NULL,
        weight DOUBLE PRECISION NOT NULL CHECK (weight >= 0 AND weight <= 1),
        PRIMARY KEY (basin_id, station_source, station_id),
        FOREIGN KEY (station_source, station_id) REFERENCES hydromet_stations(source, station_id)
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS basin_hourly_rainfall (
        station_source TEXT NOT NULL, station_id TEXT NOT NULL, end_time_utc TEXT NOT NULL,
        rainfall_mm DOUBLE PRECISION NOT NULL CHECK (rainfall_mm >= 0), source TEXT NOT NULL,
        PRIMARY KEY (station_source, station_id, end_time_utc),
        FOREIGN KEY (station_source, station_id) REFERENCES hydromet_stations(source, station_id)
    )""")
    cursor.execute("""CREATE INDEX IF NOT EXISTS idx_basin_hourly_time
                      ON basin_hourly_rainfall(end_time_utc)""")
    cursor.execute(f"INSERT INTO basin_monitor_imports VALUES ({ph}) ON CONFLICT DO NOTHING",
                   ("basin-monitor-v1",))
    if cursor.rowcount == 0 and not force:
        return
    if force:
        cursor.execute("DELETE FROM basin_monitor_gauges")
    features = load_boundaries(Path("BASINS"))
    cursor.execute("""SELECT source, station_id, longitude, latitude FROM hydromet_stations
                      WHERE source = 'rainfall_csv' AND longitude IS NOT NULL
                      AND latitude IS NOT NULL""")
    stations = cursor.fetchall()
    for basin in ("Tana", "Mara", "Yala"):
        # Tana has a whole-basin layer in addition to its sub-basin layers.
        shapes = [geom for name, code, _, _, geom in features
                  if name == basin and (basin != "Tana" or not code)]
        geom = unary_union(shapes)
        center = geom.representative_point()
        crs = CRS.from_proj4(
            f"+proj=laea +lat_0={center.y} +lon_0={center.x} +datum=WGS84 +units=m"
        )
        project = Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform
        projected = transform(project, geom)
        members = [(src, sid, transform(project, Point(lon, lat)))
                   for src, sid, lon, lat in stations if geom.covers(Point(lon, lat))]
        coordinates = [(point.x, point.y) for _, _, point in members]
        if len(set(coordinates)) != len(coordinates):
            raise ValueError(f"{basin}: duplicate gauge coordinates require review.")
        cursor.execute(f"""INSERT INTO basin_monitor_basins VALUES ({','.join([ph] * 6)})
                       ON CONFLICT (basin_id) DO UPDATE SET
                       geojson = excluded.geojson, area_km2 = excluded.area_km2""",
                       (basin, json.dumps(mapping(geom)), projected.area / 1e6, 15, 30, 50))
        if len(members) == 1:
            weights = [1.0]
        elif members:
            cells = list(voronoi_diagram(MultiPoint([m[2] for m in members]),
                                         envelope=projected.envelope).geoms)
            weights = []
            for _, _, point in members:
                matching = [cell for cell in cells if cell.covers(point)]
                if len(matching) != 1:
                    raise ValueError(f"{basin}: could not assign a unique Thiessen cell.")
                weights.append(matching[0].intersection(projected).area / projected.area)
        else:
            weights = []
        cursor.executemany(
            f"INSERT INTO basin_monitor_gauges VALUES ({','.join([ph] * 4)})",
            [(basin, src, sid, weight) for (src, sid, _), weight in zip(members, weights)],
        )


def initialize_basin_monitor(*, force=False):
    conn, dialect = get_connection()
    try:
        with conn:
            if dialect == "sqlite":
                conn.execute("BEGIN IMMEDIATE")
            _catalogue(conn.cursor(), dialect, force=force)
    finally:
        conn.close()


def save_hourly(basin, source, station, day, clock, value, username):
    observed = valid_date(day)
    try:
        hour = datetime.strptime(clock, "%H:%M")
        if hour.strftime("%H:%M") != clock or hour.minute != 0:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("Enter an hour ending time in HH:00 UTC.") from None
    try:
        amount = float(value)
    except (TypeError, ValueError):
        raise ValueError("Enter a numeric rainfall amount.") from None
    if not math.isfinite(amount) or amount < 0:
        raise ValueError("Rainfall must be finite and non-negative.")
    # 00:00 ends the previous UTC day; select the next date for its entry.
    end = datetime.combine(observed, time(hour.hour), tzinfo=timezone.utc).isoformat()
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    try:
        with conn:
            cur = conn.cursor()
            cur.execute(f"""SELECT 1 FROM basin_monitor_gauges WHERE basin_id = {ph}
                AND station_source = {ph} AND station_id = {ph}""", (basin, source, station))
            if cur.fetchone() is None:
                raise ValueError("Choose a gauge mapped to the selected basin.")
            cur.execute(f"""INSERT INTO basin_hourly_rainfall VALUES ({','.join([ph] * 5)})
                ON CONFLICT DO NOTHING""", (source, station, end, amount, f"manual:{username}"))
            return cur.rowcount == 1
    finally:
        conn.close()


def snapshot(day):
    """Compute on read so external inserts cannot leave stale derived values."""
    start = datetime.combine(valid_date(day), time(), tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    try:
        cur = conn.cursor()
        cur.execute("""SELECT basin_id, geojson, area_km2, yellow_mm, orange_mm, red_mm
                       FROM basin_monitor_basins ORDER BY basin_id""")
        basins = {row[0]: {"id": row[0], "geometry": json.loads(row[1]),
                           "area": row[2], "thresholds": row[3:], "gauges": []}
                  for row in cur.fetchall()}
        cur.execute("""SELECT g.basin_id, g.station_source, g.station_id, g.weight,
                              s.name, s.latitude, s.longitude
                       FROM basin_monitor_gauges g JOIN hydromet_stations s
                       ON s.source = g.station_source AND s.station_id = g.station_id
                       ORDER BY s.name""")
        lookup = {}
        for basin, source, station, weight, name, lat, lon in cur.fetchall():
            gauge = {"source": source, "id": station, "weight": weight, "name": name,
                     "lat": lat, "lon": lon, "hours": {}}
            basins[basin]["gauges"].append(gauge)
            lookup.setdefault((source, station), []).append(gauge)
        cur.execute(f"""SELECT station_source, station_id, end_time_utc, rainfall_mm
                        FROM basin_hourly_rainfall
                        WHERE end_time_utc > {ph} AND end_time_utc <= {ph}""",
                    (start.isoformat(), end.isoformat()))
        expected = {(start + timedelta(hours=hour)).isoformat() for hour in range(1, 25)}
        for source, station, timestamp, amount in cur.fetchall():
            if timestamp not in expected or not math.isfinite(amount) or amount < 0:
                raise ValueError(f"Invalid hourly rainfall record for {source}/{station} at {timestamp}.")
            for gauge in lookup.get((source, station), []):
                gauge["hours"][timestamp] = amount
        for basin in basins.values():
            hourly = []
            for hour in range(1, 25):
                timestamp = (start + timedelta(hours=hour)).isoformat()
                available = [(g["weight"], g["hours"][timestamp]) for g in basin["gauges"]
                             if timestamp in g["hours"] and g["weight"] > 0]
                total_weight = sum(w for w, _ in available)
                hourly.append(sum(w * v for w, v in available) / total_weight
                              if total_weight else None)
            reporting = [g for g in basin["gauges"] if g["hours"]]
            basin.update(hourly=hourly, reporting=len(reporting),
                         complete=sum(len(g["hours"]) == 24 for g in reporting),
                         peak=max((sum(g["hours"].values()) for g in reporting), default=None),
                         total=sum(v for v in hourly if v is not None)
                         if any(v is not None for v in hourly) else None)
        return basins
    finally:
        conn.close()


if __name__ == "__main__":
    from metos.ingestion.hydromet import initialize_default

    initialize_default()
    initialize_basin_monitor(force=True)
    print("Basin geometry and Thiessen weights refreshed.")
