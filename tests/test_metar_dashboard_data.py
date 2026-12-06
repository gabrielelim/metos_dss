import sqlite3
import unittest
from unittest.mock import patch

from metos.ingestion.storage import fetch_metar_observations


class FetchMetarObservationsTests(unittest.TestCase):
    def test_filters_by_utc_date_and_station_in_timestamp_order(self):
        conn = sqlite3.connect(":memory:")
        conn.execute(
            """
            CREATE TABLE kmd_metar_obs (
                icao_code TEXT,
                observation_time_utc TEXT,
                raw_metar TEXT,
                temperature_c REAL,
                dewpoint_c REAL,
                wind_direction_deg REAL,
                wind_speed_kt REAL,
                pressure_hpa REAL,
                visibility_km REAL,
                cloud_amount TEXT,
                present_weather TEXT,
                source TEXT DEFAULT 'IEM ASOS/METAR'
            )
            """
        )
        conn.executemany(
            """
            INSERT INTO kmd_metar_obs (
                icao_code, observation_time_utc, raw_metar, temperature_c, dewpoint_c,
                wind_direction_deg, wind_speed_kt, pressure_hpa, visibility_km,
                cloud_amount, present_weather
            ) VALUES
                (?, ?, ?, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL)
            """,
            [
                ("HKNA", "2026-12-05T12:00:00+00:00", "later"),
                ("HKNA", "2026-12-05T00:00:00+00:00", "earlier"),
                ("HKNW", "2026-12-05T06:00:00+00:00", "other station"),
                ("HKNA", "2026-12-06T00:00:00+00:00", "next day"),
            ],
        )
        with patch("metos.ingestion.storage.get_connection", return_value=(conn, "sqlite")):
            reports = fetch_metar_observations("2026-12-05", "HKNA")

        self.assertEqual(reports["raw_metar"].tolist(), ["earlier", "later"])


if __name__ == "__main__":
    unittest.main()
