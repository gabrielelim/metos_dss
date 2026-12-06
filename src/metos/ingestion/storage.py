import os
import re
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta, timezone
import pandas as pd

DB_PATH = Path("data/metos_form737.db")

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


def get_connection():
    """Connects to PostgreSQL (if DB_DSN is configured) or local SQLite fallback."""
    db_dsn = os.getenv("DB_DSN")
    if db_dsn:
        import psycopg2
        return psycopg2.connect(db_dsn), "postgres"
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(DB_PATH), "sqlite"


def init_db():
    """Creates the kmd_meteogram_obs table if it does not exist."""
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
            PRIMARY KEY (obs_date, obs_hour_utc, icao_code)
        );
    """
    with conn:
        conn.cursor().execute(sql)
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
    )
    sql = """
        INSERT INTO kmd_meteogram_obs (
            obs_date, obs_hour_utc, icao_code, temp_dry_c, dewpoint_c,
            wind_dir_deg, wind_speed_kt, pressure_hpa, cloud_oktas,
            present_wx_code, updated_at
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (obs_date, obs_hour_utc, icao_code) DO UPDATE SET
            temp_dry_c = EXCLUDED.temp_dry_c,
            dewpoint_c = EXCLUDED.dewpoint_c,
            wind_dir_deg = EXCLUDED.wind_dir_deg,
            wind_speed_kt = EXCLUDED.wind_speed_kt,
            pressure_hpa = EXCLUDED.pressure_hpa,
            cloud_oktas = EXCLUDED.cloud_oktas,
            present_wx_code = EXCLUDED.present_wx_code,
            updated_at = EXCLUDED.updated_at;
    """
    if dialect == "sqlite":
        sql = sql.replace("%s", "?")

    with conn:
        conn.cursor().execute(sql, params)
    conn.close()


def fetch_date_observations(obs_date: str) -> pd.DataFrame:
    """Loads all saved observations for a given synoptic date (YYYY-MM-DD)."""
    init_db()
    conn, dialect = get_connection()
    placeholder = "%s" if dialect == "postgres" else "?"
    query = f"SELECT * FROM kmd_meteogram_obs WHERE obs_date = {placeholder}"
    df = pd.read_sql_query(query, conn, params=(obs_date,))
    conn.close()
    return df


def fetch_metar_observations(obs_date: str, icao_code: str) -> pd.DataFrame:
    """Load imported raw METAR reports for one station and UTC date."""
    start = datetime.fromisoformat(obs_date).date()
    end = start + timedelta(days=1)
    conn, dialect = get_connection()
    placeholder = "%s" if dialect == "postgres" else "?"
    query = f"""
        SELECT observation_time_utc, raw_metar, temperature_c, dewpoint_c,
               wind_direction_deg, wind_speed_kt, pressure_hpa, visibility_km,
               cloud_amount, present_weather
        FROM kmd_metar_obs
        WHERE observation_time_utc >= {placeholder}
          AND observation_time_utc < {placeholder}
          AND icao_code = {placeholder}
        ORDER BY observation_time_utc
    """
    df = pd.read_sql_query(
        query,
        conn,
        params=(start.isoformat(), end.isoformat(), icao_code),
    )
    conn.close()
    return df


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
    wind_kt = float(wind_match.group(2)) if wind_match else 0.0

    temp_match = re.search(r"\b(M?\d{2})/(M?\d{2})\b", raw_text.upper())
    def _t(s):
        return -float(s[1:]) if s.startswith("M") else float(s)
    temp_c = _t(temp_match.group(1)) if temp_match else None
    dew_c = _t(temp_match.group(2)) if temp_match else None

    qnh_match = re.search(r"\bQ(\d{4})\b", raw_text.upper())
    qnh = float(qnh_match.group(1)) if qnh_match else None

    wx_matches = re.findall(r"\b(?:\+|-|VC)?(?:TS|RA|DZ|FG|BR|SH|GR)+\b", raw_text.upper())
    wx = " ".join(wx_matches) if wx_matches else ""

    oktas_map = {"SKC": 0, "CAVOK": 0, "FEW": 2, "SCT": 4, "BKN": 6, "OVC": 8}
    oktas = 0
    for code, val in oktas_map.items():
        if re.search(rf"\b{code}", raw_text.upper()):
            oktas = max(oktas, val)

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
