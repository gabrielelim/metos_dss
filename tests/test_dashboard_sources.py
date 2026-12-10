import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from import_kenya_metar_synop import import_metar
from metos.dashboard.app import update_wis2_save_status
from metos.dashboard.observations import prepare_observations
from metos.ingestion.storage import fetch_metar_observations, fetch_synop_observations, parse_raw_metar


class DashboardSourceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "observations.db"

    def connect(self):
        return sqlite3.connect(self.path), "sqlite"

    def test_import_converts_iem_pressure_and_visibility(self):
        csv = (
            "station,valid,tmpc,dwpc,alti,vsby,metar\n"
            "HKNA,2026-12-05 12:30,24,14,29.92,10,HKNA 051230Z\n"
        )
        with patch("import_kenya_metar_synop.get_connection", side_effect=self.connect), \
             patch("import_kenya_metar_synop.fetch_metar_csv", return_value=csv), \
             patch("metos.ingestion.storage.get_connection", side_effect=self.connect):
            import_metar(date(2026, 12, 5), date(2026, 12, 5), ["HKNA"])
            reports = fetch_metar_observations("2026-12-05", "HKNA")
        self.assertAlmostEqual(reports.iloc[0]["pressure_hpa"], 1013.207, places=2)
        self.assertAlmostEqual(reports.iloc[0]["visibility_km"], 16.09344)
        self.assertEqual(reports.iloc[0]["dewpoint_c"], 14)

    def test_synop_query_matches_wmo_without_icao_and_filters_date(self):
        with sqlite3.connect(self.path) as conn:
            conn.execute("""
                CREATE TABLE kmd_synop_obs (
                    icao_code TEXT, wmo_station_id TEXT, observation_time_utc TEXT,
                    raw_synop TEXT, temperature_c REAL, dewpoint_c REAL,
                    wind_direction_deg REAL, wind_speed_kt REAL, pressure_hpa REAL,
                    sea_level_pressure_hpa REAL, cloud_amount TEXT, present_weather TEXT,
                    source TEXT
                )
            """)
            conn.executemany(
                "INSERT INTO kmd_synop_obs VALUES (?, ?, ?, NULL, NULL, ?, NULL, NULL, NULL, NULL, NULL, NULL, ?)",
                [
                    (None, "63742", "2026-12-05T12:15:00+00:00", 13, "WIS2"),
                    (None, "63742", "2026-12-06T00:00:00+00:00", 14, "WIS2"),
                    (None, "63740", "2026-12-05T12:00:00+00:00", 15, "WIS2"),
                ],
            )
        with patch("metos.ingestion.storage.get_connection", side_effect=self.connect):
            reports = fetch_synop_observations("2026-12-05", "HKNW", "63742")
        self.assertEqual(reports["dewpoint_c"].tolist(), [13])

    def test_missing_import_tables_produce_empty_results(self):
        with patch("metos.ingestion.storage.get_connection", side_effect=self.connect):
            self.assertTrue(fetch_metar_observations("2026-12-05", "HKNA").empty)
            self.assertTrue(fetch_synop_observations("2026-12-05", "HKNA", "63740").empty)

    def test_pasted_metar_inches_of_mercury_convert_to_hpa(self):
        record = parse_raw_metar("HKNA 051230Z 09008KT 24/14 A2992", "2026-12-05")
        self.assertAlmostEqual(record["pressure_hpa"], 1013.207, places=2)

    def test_wis2_reports_are_identified_in_synop_views(self):
        reports = pd.DataFrame([
            {"icao_code": "HKNA", "wmo_station_id": "63740",
             "observation_time_utc": "2026-12-05T12:00:00+00:00", "source": source}
            for source in ("WIS2 BUFR", "WIS2 FM-12", "Technologist SYNOP", "Wyoming")
        ])
        result = prepare_observations("SYNOP", reports, pd.DataFrame(), [])
        self.assertCountEqual(result["display_source"].tolist(), [
            "WIS2 SYNOP", "WIS2 SYNOP", "Technologist SYNOP", "Imported SYNOP",
        ])

    def test_wis2_status_distinguishes_saved_pending_and_database_error(self):
        with patch("metos.dashboard.app.fetch_wis2_save_status", return_value=None):
            self.assertIn("no database save recorded", update_wis2_save_status(0).children)
        with patch("metos.dashboard.app.fetch_wis2_save_status",
                   return_value=("2026-12-05T12:00:00+00:00", 2)):
            self.assertEqual(
                update_wis2_save_status(1),
                "WIS2: saved 2 observation(s) to the database at 2026-12-05T12:00:00+00:00.",
            )
        with patch("metos.dashboard.app.fetch_wis2_save_status", side_effect=sqlite3.OperationalError):
            self.assertIn("unavailable", update_wis2_save_status(2).children)


if __name__ == "__main__":
    unittest.main()
