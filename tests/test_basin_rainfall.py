import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import session

from metos.dashboard.app import basin_figures, basin_writer, server
from metos.ingestion.basin_rainfall import initialize_basin_monitor, save_hourly, snapshot
from metos.ingestion.hydromet import initialize


ROOT = Path(__file__).resolve().parents[1]


class BasinRainfallTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "basin.db"
        geometry = {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1],
                                                            [0, 1], [0, 0]]]}
        with sqlite3.connect(self.path) as conn:
            conn.executescript("""
                CREATE TABLE basin_monitor_basins
                  (basin_id TEXT, geojson TEXT, area_km2 REAL, yellow_mm REAL,
                   orange_mm REAL, red_mm REAL);
                CREATE TABLE hydromet_stations
                  (source TEXT, station_id TEXT, name TEXT, latitude REAL, longitude REAL);
                CREATE TABLE basin_monitor_gauges
                  (basin_id TEXT, station_source TEXT, station_id TEXT, weight REAL);
                CREATE TABLE basin_hourly_rainfall
                  (station_source TEXT, station_id TEXT, end_time_utc TEXT,
                   rainfall_mm REAL, source TEXT,
                   PRIMARY KEY(station_source, station_id, end_time_utc));
            """)
            conn.execute("INSERT INTO basin_monitor_basins VALUES (?, ?, 1, 15, 30, 50)",
                         ("Tana", json.dumps(geometry)))
            conn.executemany("INSERT INTO hydromet_stations VALUES (?, ?, ?, ?, ?)", [
                ("csv", "a", "A", 0.1, 0.1), ("csv", "b", "B", 0.2, 0.2),
            ])
            conn.executemany("INSERT INTO basin_monitor_gauges VALUES (?, ?, ?, ?)", [
                ("Tana", "csv", "a", 0.25), ("Tana", "csv", "b", 0.75),
            ])
        self.connection = patch("metos.ingestion.basin_rainfall.get_connection",
                                side_effect=lambda: (sqlite3.connect(self.path), "sqlite"))
        self.connection.start()
        self.addCleanup(self.connection.stop)

    def test_weighted_hours_missing_zero_and_day_boundary(self):
        self.assertTrue(save_hourly("Tana", "csv", "a", "2026-01-01", "01:00", 4, "user"))
        self.assertTrue(save_hourly("Tana", "csv", "b", "2026-01-01", "01:00", 8, "user"))
        self.assertTrue(save_hourly("Tana", "csv", "a", "2026-01-01", "02:00", 0, "user"))
        self.assertTrue(save_hourly("Tana", "csv", "b", "2026-01-02", "00:00", 2, "user"))
        self.assertFalse(save_hourly("Tana", "csv", "a", "2026-01-01", "01:00", 99, "user"))
        basin = snapshot("2026-01-01")["Tana"]
        self.assertEqual(basin["hourly"][:3], [7, 0, None])
        self.assertEqual(basin["hourly"][-1], 2)
        self.assertEqual(basin["total"], 9)
        self.assertEqual(basin["peak"], 10)
        self.assertEqual((basin["reporting"], basin["complete"]), (2, 0))
        self.assertIsNone(snapshot("2026-01-02")["Tana"]["total"])
        map_figure, chart = basin_figures({"Tana": basin}, "Tana", "2026-01-01")
        self.assertEqual(list(chart.data[0].y)[:3], [7, 0, None])
        self.assertEqual(map_figure.data[0].locations[0], "Tana")

    def test_validates_gauge_hour_and_amount(self):
        for basin, station, clock, value in [
            ("Tana", "unknown", "01:00", 1), ("Tana", "a", "01:30", 1),
            ("Tana", "a", "1:00", 1), ("Tana", "a", "01:00", -1),
            ("Tana", "a", "01:00", float("inf")),
        ]:
            with self.subTest(station=station, clock=clock, value=value):
                with self.assertRaises(ValueError):
                    save_hourly(basin, "csv", station, "2026-01-01", clock, value, "user")

    def test_reads_new_database_records_and_rejects_bad_timestamp(self):
        self.assertIsNone(snapshot("2026-01-01")["Tana"]["total"])
        with sqlite3.connect(self.path) as conn:
            conn.execute("INSERT INTO basin_hourly_rainfall VALUES (?, ?, ?, ?, ?)",
                         ("csv", "a", "2026-01-01T01:00:00+00:00", 3, "external"))
        self.assertEqual(snapshot("2026-01-01")["Tana"]["total"], 3)
        with sqlite3.connect(self.path) as conn:
            conn.execute("INSERT INTO basin_hourly_rainfall VALUES (?, ?, ?, ?, ?)",
                         ("csv", "b", "2026-01-01T01:30:00+00:00", 2, "external"))
        with self.assertRaisesRegex(ValueError, "Invalid hourly rainfall"):
            snapshot("2026-01-01")

    def test_signed_active_writer_roles(self):
        with sqlite3.connect(self.path) as conn:
            conn.execute("CREATE TABLE metos_users (username TEXT, role TEXT, is_active INTEGER)")
            conn.executemany("INSERT INTO metos_users VALUES (?, ?, ?)", [
                ("hydro", "hydrologist", 1), ("tech", "technologist", 1),
                ("disabled", "technologist", 0), ("forecast", "forecaster", 1),
            ])
        original_key = server.secret_key
        server.secret_key = "test-key-not-for-production"
        self.addCleanup(setattr, server, "secret_key", original_key)
        with patch("metos.dashboard.app.get_connection",
                   side_effect=lambda: (sqlite3.connect(self.path), "sqlite")):
            with server.test_request_context("/"):
                for user, expected in [("hydro", "hydro"), ("tech", "tech"),
                                       ("disabled", None), ("forecast", None)]:
                    session["basin_user"] = user
                    self.assertEqual(basin_writer(), expected)


class BasinCatalogueTests(unittest.TestCase):
    def test_rebuild_preserves_readings_and_thresholds(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "basin.db"
            with sqlite3.connect(path) as conn:
                initialize(conn, "sqlite", ROOT / "data/Year2026.csv", ROOT / "BASINS")
            with patch("metos.ingestion.basin_rainfall.get_connection",
                       side_effect=lambda: (sqlite3.connect(path), "sqlite")):
                initialize_basin_monitor()
                before = snapshot("2026-01-01")
                for basin in before.values():
                    self.assertAlmostEqual(sum(g["weight"] for g in basin["gauges"]), 1.0)
                gauge = before["Tana"]["gauges"][0]
                save_hourly("Tana", gauge["source"], gauge["id"], "2026-01-01",
                            "01:00", 3, "user")
                with sqlite3.connect(path) as conn:
                    conn.execute("UPDATE basin_monitor_basins SET yellow_mm = 12 WHERE basin_id = 'Tana'")
                initialize_basin_monitor(force=True)
                after = snapshot("2026-01-01")["Tana"]
                self.assertEqual(after["thresholds"][0], 12)
                self.assertEqual(after["total"], 3)


if __name__ == "__main__":
    unittest.main()
