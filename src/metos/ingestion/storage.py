import logging
import os
import re
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta, timezone
import pandas as pd

DB_PATH = Path("data/metos_form737.db")
LOG = logging.getLogger(__name__)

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
WIS2_SAVE_STATUS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS wis2_save_status (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    saved_at_utc TEXT NOT NULL,
    observation_count INTEGER NOT NULL
);
"""
WIS2_WATCHDOG_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS wis2_watchdog (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    state TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    last_detection_id INTEGER NOT NULL DEFAULT 0
);
"""
WIS2_STATION_STATUS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS wis2_station_status (
    wmo_station_id TEXT PRIMARY KEY,
    icao_code TEXT,
    observation_time_utc TEXT NOT NULL,
    saved_at_utc TEXT NOT NULL
);
"""
WIS2_DETECTIONS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS wis2_detections (
    id INTEGER PRIMARY KEY,
    detected_at_utc TEXT NOT NULL,
    wmo_station_id TEXT NOT NULL,
    icao_code TEXT,
    observation_time_utc TEXT NOT NULL,
    source TEXT NOT NULL
);
"""

def get_connection():
    """Connects to PostgreSQL (if DB_DSN is configured) or local SQLite fallback."""
    db_dsn = os.getenv("DB_DSN")
    if db_dsn:
        import psycopg2
        return psycopg2.connect(db_dsn), "postgres"
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(DB_PATH), "sqlite"


def init_db():
    """Create or migrate the dashboard observation table."""
    conn, dialect = get_connection()
    sql = """
        CREATE TABLE IF NOT EXISTS kmd_meteogram_obs (
            obs_date        TEXT NOT NULL,
            obs_hour_utc    TEXT NOT NULL,
            icao_code       TEXT NOT NULL,
            temp_dry_c      REAL,
            dewpoint_c      REAL,
            wind_dir_deg    INTEGER,
            wind_speed_kt   REAL,
            pressure_hpa    REAL,
            cloud_oktas     INTEGER,
            present_wx_code TEXT,
            updated_at      TEXT,
            source          TEXT NOT NULL DEFAULT 'Form 737',
            PRIMARY KEY (obs_date, obs_hour_utc, icao_code)
        );
    """
    with conn:
        cursor = conn.cursor()
        cursor.execute(sql)
        if dialect == "postgres":
            cursor.execute(
                "ALTER TABLE kmd_meteogram_obs "
                "ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'Form 737'"
            )
        else:
            cursor.execute("PRAGMA table_info(kmd_meteogram_obs)")
            if "source" not in {row[1] for row in cursor.fetchall()}:
                cursor.execute(
                    "ALTER TABLE kmd_meteogram_obs "
                    "ADD COLUMN source TEXT NOT NULL DEFAULT 'Form 737'"
                )
    conn.close()


def save_observation(record: dict):
    """Upserts a single hourly station observation into the database."""
    init_db()
    conn, dialect = get_connection()
    now_iso = datetime.now(timezone.utc).isoformat()
    params = (
        record["obs_date"],
        record["obs_hour_utc"],
        record["icao_code"],
        record.get("temp_dry_c"),
        record.get("dewpoint_c"),
        record.get("wind_dir_deg"),
        record.get("wind_speed_kt"),
        record.get("pressure_hpa"),
        record.get("cloud_oktas"),
        record.get("present_wx_code", ""),
        now_iso,
        record.get("source", "Form 737"),
    )
    sql = """
        INSERT INTO kmd_meteogram_obs (
            obs_date, obs_hour_utc, icao_code, temp_dry_c, dewpoint_c,
            wind_dir_deg, wind_speed_kt, pressure_hpa, cloud_oktas, present_wx_code,
            updated_at, source
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (obs_date, obs_hour_utc, icao_code) DO UPDATE SET
            temp_dry_c = EXCLUDED.temp_dry_c,
            dewpoint_c = EXCLUDED.dewpoint_c,
            wind_dir_deg = EXCLUDED.wind_dir_deg,
            wind_speed_kt = EXCLUDED.wind_speed_kt,
            pressure_hpa = EXCLUDED.pressure_hpa,
            cloud_oktas = EXCLUDED.cloud_oktas,
            present_wx_code = EXCLUDED.present_wx_code,
            updated_at = EXCLUDED.updated_at,
            source = EXCLUDED.source;
    """
    if dialect == "sqlite":
        sql = sql.replace("%s", "?")

    with conn:
        conn.cursor().execute(sql, params)
    conn.close()


def save_wis2_observations(records):
    """Mirror saved WIS2 SYNOP records into the dashboard observation table."""
    if not records:
        return 0
    init_db()
    conn, dialect = get_connection()
    placeholder = "%s" if dialect == "postgres" else "?"
    now_iso = datetime.now(timezone.utc).isoformat()
    saved = 0
    try:
        with conn:
            cursor = conn.cursor()
            for record in records:
                cursor.execute(
                    f"""SELECT source FROM kmd_synop_obs
                        WHERE wmo_station_id = {placeholder}
                          AND observation_time_utc = {placeholder}""",
                    (record[0], record[2]),
                )
                persisted = cursor.fetchone()
                if persisted is None or persisted[0] not in {"WIS2 BUFR", "WIS2 FM-12"}:
                    continue
                observed_at = datetime.fromisoformat(record[2])
                if observed_at.utcoffset() is None:
                    raise ValueError("WIS2 observation timestamps must include a timezone")
                observed_at = observed_at.astimezone(timezone.utc)
                cursor.execute(
                    f"""INSERT INTO kmd_meteogram_obs (
                        obs_date, obs_hour_utc, icao_code, temp_dry_c, dewpoint_c,
                        wind_dir_deg, wind_speed_kt, pressure_hpa, cloud_oktas,
                        present_wx_code, updated_at, source
                    ) VALUES ({','.join([placeholder] * 12)})
                    ON CONFLICT (obs_date, obs_hour_utc, icao_code) DO UPDATE SET
                        temp_dry_c = EXCLUDED.temp_dry_c,
                        dewpoint_c = EXCLUDED.dewpoint_c,
                        wind_dir_deg = EXCLUDED.wind_dir_deg,
                        wind_speed_kt = EXCLUDED.wind_speed_kt,
                        pressure_hpa = EXCLUDED.pressure_hpa,
                        cloud_oktas = EXCLUDED.cloud_oktas,
                        present_wx_code = EXCLUDED.present_wx_code,
                        updated_at = EXCLUDED.updated_at,
                        source = EXCLUDED.source
                    WHERE kmd_meteogram_obs.source <> 'Form 737'
                      AND (
                        kmd_meteogram_obs.temp_dry_c IS DISTINCT FROM EXCLUDED.temp_dry_c
                        OR kmd_meteogram_obs.dewpoint_c IS DISTINCT FROM EXCLUDED.dewpoint_c
                        OR kmd_meteogram_obs.wind_dir_deg IS DISTINCT FROM EXCLUDED.wind_dir_deg
                        OR kmd_meteogram_obs.wind_speed_kt IS DISTINCT FROM EXCLUDED.wind_speed_kt
                        OR kmd_meteogram_obs.pressure_hpa IS DISTINCT FROM EXCLUDED.pressure_hpa
                        OR kmd_meteogram_obs.cloud_oktas IS DISTINCT FROM EXCLUDED.cloud_oktas
                        OR kmd_meteogram_obs.present_wx_code IS DISTINCT FROM EXCLUDED.present_wx_code
                        OR kmd_meteogram_obs.source IS DISTINCT FROM EXCLUDED.source
                      )""",
                    (
                        observed_at.date().isoformat(),
                        observed_at.strftime("%H%M"),
                        record[1] or record[0],
                        record[3],
                        record[4],
                        record[5],
                        record[6],
                        record[7],
                        None,
                        record[10] or "",
                        now_iso,
                        record[13],
                    ),
                )
                saved += cursor.rowcount
        return saved
    finally:
        conn.close()


def sync_wis2_observations(obs_date: str):
    """Backfill saved WIS2 SYNOP reports for a day into the dashboard observation table."""
    start = datetime.fromisoformat(obs_date).date()
    end = start + timedelta(days=1)
    conn, dialect = get_connection()
    placeholder = "%s" if dialect == "postgres" else "?"
    try:
        if not _table_exists(conn, dialect, "kmd_synop_obs"):
            return 0
        cursor = conn.cursor()
        cursor.execute(
            f"""SELECT wmo_station_id, icao_code, observation_time_utc, temperature_c,
                       dewpoint_c, wind_direction_deg, wind_speed_kt, pressure_hpa,
                       sea_level_pressure_hpa, cloud_amount, present_weather,
                       precipitation_mm, raw_synop, source
                FROM kmd_synop_obs
                WHERE observation_time_utc >= {placeholder}
                  AND observation_time_utc < {placeholder}
                  AND source IN ({placeholder}, {placeholder})""",
            (start.isoformat(), end.isoformat(), "WIS2 BUFR", "WIS2 FM-12"),
        )
        records = cursor.fetchall()
    finally:
        conn.close()
    return save_wis2_observations(records)


def fetch_date_observations(obs_date: str) -> pd.DataFrame:
    """Loads all saved observations for a given synoptic date (YYYY-MM-DD)."""
    sync_wis2_observations(obs_date)
    init_db()
    conn, dialect = get_connection()
    placeholder = "%s" if dialect == "postgres" else "?"
    query = f"SELECT * FROM kmd_meteogram_obs WHERE obs_date = {placeholder}"
    df = pd.read_sql_query(query, conn, params=(obs_date,))
    conn.close()
    return df


def fetch_metar_observations(obs_date: str, icao_code: str | None = None) -> pd.DataFrame:
    """Load imported METAR reports for a UTC date and optionally a station."""
    start = datetime.fromisoformat(obs_date).date()
    end = start + timedelta(days=1)
    conn, dialect = get_connection()
    placeholder = "%s" if dialect == "postgres" else "?"
    columns = [
        "icao_code", "observation_time_utc", "raw_metar", "temperature_c", "dewpoint_c",
        "wind_direction_deg", "wind_speed_kt", "pressure_hpa", "visibility_km",
        "cloud_amount", "present_weather", "source",
    ]
    try:
        if not _table_exists(conn, dialect, "kmd_metar_obs"):
            LOG.info("METAR table is not present; no reports have been imported.")
            return pd.DataFrame(columns=columns)
        query = f"""
            SELECT icao_code, observation_time_utc, raw_metar, temperature_c, dewpoint_c,
                   wind_direction_deg, wind_speed_kt, pressure_hpa, visibility_km,
                   cloud_amount, present_weather, source
            FROM kmd_metar_obs
            WHERE observation_time_utc >= {placeholder}
              AND observation_time_utc < {placeholder}
              {f'AND icao_code = {placeholder}' if icao_code else ''}
            ORDER BY observation_time_utc
        """
        params = (start.isoformat(), end.isoformat())
        if icao_code:
            params += (icao_code,)
        return pd.read_sql_query(query, conn, params=params)
    finally:
        conn.close()


def save_metar_observations(records, *, overwrite=True):
    """Atomically save METARs, optionally leaving existing reports unchanged."""
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    values = ",".join([ph] * 11)
    try:
        with conn:
            cursor = conn.cursor()
            cursor.execute(METAR_TABLE_SQL)
            conflict = """
                DO UPDATE SET
                    raw_metar=EXCLUDED.raw_metar,
                    temperature_c=EXCLUDED.temperature_c,
                    dewpoint_c=EXCLUDED.dewpoint_c,
                    wind_direction_deg=EXCLUDED.wind_direction_deg,
                    wind_speed_kt=EXCLUDED.wind_speed_kt,
                    pressure_hpa=EXCLUDED.pressure_hpa,
                    visibility_km=EXCLUDED.visibility_km,
                    cloud_amount=EXCLUDED.cloud_amount,
                    present_weather=EXCLUDED.present_weather,
                    source=EXCLUDED.source
            """ if overwrite else "DO NOTHING"
            cursor.executemany(f"""
                INSERT INTO kmd_metar_obs (
                    icao_code, observation_time_utc, raw_metar, temperature_c,
                    dewpoint_c, wind_direction_deg, wind_speed_kt, pressure_hpa,
                    cloud_amount, present_weather, source
                ) VALUES ({values})
                ON CONFLICT (icao_code, observation_time_utc) {conflict}
            """, records)
            return cursor.rowcount
    finally:
        conn.close()


class SynopRepository:
    """Persist reviewed SYNOP reports without replacing existing observations."""

    def save(self, report, source="Technologist SYNOP"):
        conn, dialect = get_connection()
        ph = "%s" if dialect == "postgres" else "?"
        try:
            with conn:
                cursor = conn.cursor()
                cursor.execute(SYNOP_TABLE_SQL)
                cursor.execute(f"""
                    INSERT INTO kmd_synop_obs (
                        wmo_station_id, icao_code, observation_time_utc,
                        temperature_c, dewpoint_c, wind_direction_deg, wind_speed_kt,
                        pressure_hpa, sea_level_pressure_hpa, cloud_amount,
                        present_weather, raw_synop, source
                    ) VALUES ({','.join([ph] * 13)})
                    ON CONFLICT (wmo_station_id, observation_time_utc) DO NOTHING
                """, (
                    report.wmo_station_id, report.icao_code, report.observation_time_utc,
                    report.temperature_c, report.dewpoint_c, report.wind_direction_deg,
                    report.wind_speed_kt, report.pressure_hpa, report.sea_level_pressure_hpa,
                    report.cloud_amount, report.present_weather, report.raw_synop,
                    source,
                ))
                return cursor.rowcount == 1
        finally:
            conn.close()


def _table_exists(conn, dialect, table):
    cursor = conn.cursor()
    if dialect == "postgres":
        cursor.execute("SELECT to_regclass(%s)", (table,))
    else:
        cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?", (table,))
    row = cursor.fetchone()
    return bool(row and row[0])


def fetch_wis2_save_status():
    """Return the latest recorded WIS2 save, or None if none has been recorded."""
    conn, dialect = get_connection()
    try:
        if not _table_exists(conn, dialect, "wis2_save_status"):
            return None
        cursor = conn.cursor()
        cursor.execute("SELECT saved_at_utc, observation_count FROM wis2_save_status WHERE id = 1")
        return cursor.fetchone()
    finally:
        conn.close()


def fetch_wis2_station_status():
    """Return (WMO id, ICAO, observation time, database save time) per observed station."""
    conn, dialect = get_connection()
    try:
        if not _table_exists(conn, dialect, "wis2_station_status"):
            return []
        cursor = conn.cursor()
        cursor.execute(
            """SELECT wmo_station_id, icao_code, observation_time_utc, saved_at_utc
               FROM wis2_station_status ORDER BY wmo_station_id"""
        )
        return cursor.fetchall()
    finally:
        conn.close()


def fetch_wis2_watchdog():
    """Return the listener's last reported state and UTC timestamp."""
    conn, dialect = get_connection()
    try:
        if not _table_exists(conn, dialect, "wis2_watchdog"):
            return None
        cursor = conn.cursor()
        cursor.execute("SELECT state, updated_at_utc FROM wis2_watchdog WHERE id = 1")
        return cursor.fetchone()
    finally:
        conn.close()


def refresh_wis2_watchdog(max_save_age_minutes=5, *, now=None):
    """Mark the watchdog stale when no WIS2 observation has been saved recently."""
    if max_save_age_minutes <= 0:
        raise ValueError("Maximum save age must be positive")
    conn, dialect = get_connection()
    try:
        if not _table_exists(conn, dialect, "wis2_watchdog"):
            return None
        with conn:
            cursor = conn.cursor()
            cursor.execute("SELECT state, updated_at_utc FROM wis2_watchdog WHERE id = 1")
            status = cursor.fetchone()
            if status is None:
                return None

            last_activity = status[1]
            if _table_exists(conn, dialect, "wis2_save_status"):
                cursor.execute("SELECT saved_at_utc FROM wis2_save_status WHERE id = 1")
                saved_at = cursor.fetchone()
                if saved_at is not None:
                    last_activity = saved_at[0]

            last_activity = (
                last_activity
                if isinstance(last_activity, datetime)
                else datetime.fromisoformat(last_activity)
            )
            now = now or datetime.now(timezone.utc)
            if last_activity.utcoffset() is None or now.utcoffset() is None:
                raise ValueError("WIS2 watchdog timestamps must include a timezone")
            age = now.astimezone(timezone.utc) - last_activity.astimezone(timezone.utc)
            if age >= timedelta(minutes=max_save_age_minutes) and status[0] != "stale":
                cursor.execute(
                    "UPDATE wis2_watchdog SET state = 'stale' WHERE id = 1 AND state <> 'stale'"
                )
                cursor.execute("SELECT state, updated_at_utc FROM wis2_watchdog WHERE id = 1")
                status = cursor.fetchone()
            return status
    finally:
        conn.close()


def fetch_wis2_detections(after_id, limit=50, since=None):
    """Return the next page of detections after a viewer's dismissed cursor."""
    conn, dialect = get_connection()
    try:
        if not _table_exists(conn, dialect, "wis2_detections"):
            return []
        ph = "%s" if dialect == "postgres" else "?"
        cursor = conn.cursor()
        if since is None:
            cursor.execute(
                f"""SELECT id, detected_at_utc, wmo_station_id, icao_code,
                           observation_time_utc, source
                    FROM wis2_detections WHERE id > {ph} ORDER BY id LIMIT {ph}""",
                (after_id, limit),
            )
            return cursor.fetchall()
        cursor.execute(
            f"""SELECT id, detected_at_utc, wmo_station_id, icao_code,
                       observation_time_utc, source
                FROM wis2_detections
                WHERE id > {ph} AND detected_at_utc > {ph}
                ORDER BY id DESC LIMIT {ph}""",
            (after_id, since.isoformat(), limit),
        )
        return list(reversed(cursor.fetchall()))
    finally:
        conn.close()


def fetch_synop_observations(
    obs_date: str, icao_code: str | None = None, wmo_station_id: str | None = None,
) -> pd.DataFrame:
    """Load imported SYNOP reports for a UTC date and optionally a station."""
    start = datetime.fromisoformat(obs_date).date()
    end = start + timedelta(days=1)
    conn, dialect = get_connection()
    columns = [
        "icao_code", "wmo_station_id", "observation_time_utc", "raw_synop", "temperature_c", "dewpoint_c",
        "wind_direction_deg", "wind_speed_kt", "pressure_hpa", "sea_level_pressure_hpa",
        "cloud_amount", "present_weather", "source",
    ]
    try:
        if not _table_exists(conn, dialect, "kmd_synop_obs"):
            LOG.info("SYNOP table is not present; no reports have been imported.")
            return pd.DataFrame(columns=columns)
        ph = "%s" if dialect == "postgres" else "?"
        query = f"""
            SELECT {', '.join(columns)}
            FROM kmd_synop_obs
            WHERE observation_time_utc >= {ph} AND observation_time_utc < {ph}
              {f'AND (wmo_station_id = {ph} OR icao_code = {ph})' if icao_code else ''}
            ORDER BY observation_time_utc
        """
        params = (start.isoformat(), end.isoformat())
        if icao_code:
            params += (wmo_station_id, icao_code)
        return pd.read_sql_query(
            query, conn, params=params,
        )
    finally:
        conn.close()


def parse_raw_metar(raw_text: str, default_date: str) -> dict:
    """Parses a raw METAR line (e.g., HKNA 051200Z 06015KT 24/14 Q1016 RA) into a record dict."""
    tokens = raw_text.strip().upper().split()
    if not tokens:
        raise ValueError("Empty METAR string.")
    icao = tokens[0] if tokens[0] != "METAR" else tokens[1]

    time_match = re.search(r"\b(\d{2})(\d{2})\d{2}Z\b", raw_text.upper())
    hour_utc = f"{int(time_match.group(2)):02d}00" if time_match else "1200"

    wind_match = re.search(r"\b(\d{3}|VRB)(\d{2,3})(?:G\d{2,3})?KT\b", raw_text.upper())
    wind_dir = int(wind_match.group(1)) if (wind_match and wind_match.group(1).isdigit()) else None
    wind_kt = float(wind_match.group(2)) if wind_match else None

    temp_match = re.search(r"\b(M?\d{2})/(M?\d{2})\b", raw_text.upper())
    def _t(s):
        return -float(s[1:]) if s.startswith("M") else float(s)
    temp_c = _t(temp_match.group(1)) if temp_match else None
    dew_c = _t(temp_match.group(2)) if temp_match else None

    qnh_match = re.search(r"\bQ(\d{4})\b", raw_text.upper())
    altimeter_match = re.search(r"\bA(\d{4})\b", raw_text.upper())
    qnh = float(qnh_match.group(1)) if qnh_match else (
        float(altimeter_match.group(1)) / 100 * 33.8638866667 if altimeter_match else None
    )

    wx_matches = re.findall(r"\b(?:\+|-|VC)?(?:TS|RA|DZ|FG|BR|SH|GR)+\b", raw_text.upper())
    wx = " ".join(wx_matches) if wx_matches else ""

    oktas_map = {"SKC": 0, "CAVOK": 0, "FEW": 2, "SCT": 4, "BKN": 6, "OVC": 8}
    oktas = None
    for code, val in oktas_map.items():
        if re.search(rf"\b{code}", raw_text.upper()):
            oktas = max(oktas or 0, val)

    return {
        "obs_date": default_date,
        "obs_hour_utc": hour_utc,
        "icao_code": icao,
        "temp_dry_c": temp_c,
        "dewpoint_c": dew_c,
        "wind_dir_deg": wind_dir,
        "wind_speed_kt": wind_kt,
        "pressure_hpa": qnh,
        "cloud_oktas": oktas,
        "present_wx_code": wx,
    }
