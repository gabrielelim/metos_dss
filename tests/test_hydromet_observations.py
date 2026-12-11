import csv
import json
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from flask import session

from metos.dashboard.app import (
    hydromet_writer,
    save_hydromet_entry,
    server,
    show_hydromet_measurements,
    update_hydromet_station_dropdown,
)
from metos.ingestion.hydromet import initialize
from metos.ingestion.hydromet_observations import (
    fetch_observations,
    read_rainfall,
    recent_station_activity,
    save_observation,
)


ROOT = Path(__file__).resolve().parents[1]


class HydrometObservationsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Path(self.directory.name) / "test.db"
        self.patch = patch("metos.ingestion.hydromet_observations.get_connection",
                           side_effect=lambda: (sqlite3.connect(self.db), "sqlite"))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        with sqlite3.connect(self.db) as conn:
            initialize(conn, "sqlite", ROOT / "data/Year2026.csv", ROOT / "BASINS")

    def test_import_date_missing_values_and_zero(self):
        path = Path(self.directory.name) / "rain.csv"
        with path.open("w", newline="") as file:
            csv.writer(file).writerows([
                ["station", "Day1", "Day2", "Day3", "Day4", "Day5"],
                ["Test", "0", "9999", "-", "", "12.5"],
            ])
        self.assertEqual(read_rainfall(path, 2026), [
            ("rainfall_csv", "Test", "2026-01-01", 0.0, "rain.csv"),
            ("rainfall_csv", "Test", "2026-01-05", 12.5, "rain.csv"),
        ])

    def test_recent_station_activity_uses_seven_day_window(self):
        now = datetime(2026, 12, 11, 6, tzinfo=UTC)
        with sqlite3.connect(self.db) as conn:
            conn.execute(
                "DELETE FROM hydromet_rainfall WHERE station_source = ? AND station_id = ? "
                "AND observation_date IN (?, ?)",
                ("rainfall_csv", "EMBU", "2026-12-04", "2026-12-03"),
            )
            conn.executemany(
                "INSERT INTO hydromet_rainfall VALUES (?, ?, ?, ?, ?)",
                [
                    ("rainfall_csv", "EMBU", "2026-12-04", 5, "test"),
                    ("rainfall_csv", "EMBU", "2026-12-03", 4, "test"),
                ],
            )
            conn.executemany(
                "INSERT INTO hydromet_water_level VALUES (?, ?, ?, ?, ?, ?)",
                [
                    ("dashboard", "HKNC", "2026-12-04T06:00:00+00:00", 1, "datum", "test"),
                    ("dashboard", "HKNC", "2026-12-11T05:30:00+00:00", 2, "datum", "test"),
                    ("dashboard", "HKNA", "2026-12-04T05:59:00+00:00", 1, "datum", "test"),
                ],
            )
        activity = recent_station_activity(now=now)
        self.assertEqual(activity[("rainfall_csv", "EMBU")], "2026-12-04")
        self.assertEqual(
            activity[("dashboard", "HKNC")], "2026-12-11T05:30:00+00:00",
        )
        self.assertNotIn(("dashboard", "HKNA"), activity)

    @patch("metos.dashboard.app.recent_hydromet_station_activity")
    @patch("metos.dashboard.app.list_hydromet_stations")
    def test_hydromet_dropdown_promotes_recent_stations_and_keeps_catalogue(
        self, stations, activity,
    ):
        stations.return_value = [
            ("rainfall_csv", "EMBU", "Embu"),
            ("dashboard", "HKNC", "Dagoretti Corner"),
        ]
        activity.return_value = {("dashboard", "HKNC"): "2026-12-11"}
        options, selected = update_hydromet_station_dropdown("hydromet", 1, None)
        self.assertEqual(json.loads(options[0]["value"]), ["dashboard", "HKNC"])
        self.assertIn("updated 2026-12-11", options[0]["label"])
        self.assertEqual(len(options), 2)
        self.assertEqual(selected, options[0]["value"])

    def test_automatic_initialization_once_and_refresh_preserves_manual_data(self):
        with sqlite3.connect(self.db) as conn:
            self.assertIsNone(initialize(conn, "sqlite", Path("missing.csv"), Path("missing")))
        self.assertTrue(save_observation(
            "rainfall_csv", "EMBU", "water_level", "2026-01-01", -0.5,
            "14:30", "Gauge zero", "hydro",
        ))
        self.assertFalse(save_observation(
            "rainfall_csv", "EMBU", "rainfall", "2026-01-01", 99,
            None, None, "hydro",
        ))
        with sqlite3.connect(self.db) as conn:
            _, _, _, added, existing = initialize(
                conn, "sqlite", ROOT / "data/Year2026.csv", ROOT / "BASINS", force=True
            )
        self.assertEqual(added, 0)
        self.assertGreater(existing, 0)
        rain, levels = fetch_observations("rainfall_csv", "EMBU", "2026-01-01")
        self.assertEqual(rain, (0.0, "Year2026.csv"))
        self.assertEqual(levels, [("2026-01-01T14:30:00+00:00", -0.5, "Gauge zero", "manual:hydro")])
        shown = show_hydromet_measurements(json.dumps(["rainfall_csv", "EMBU"]), "2026-01-01", 0)
        self.assertIn("0 mm", shown.children[1].children)
        self.assertIn("-0.5 m", shown.children[3].children[0].children)

    def test_manual_validation_and_duplicates(self):
        for kind, value, clock, reference in [
            ("rainfall", -1, None, None), ("rainfall", float("nan"), None, None),
            ("water_level", 1, "25:00", "gauge"), ("water_level", 1, "12:00", ""),
        ]:
            with self.subTest(kind=kind, value=value, clock=clock, reference=reference):
                with self.assertRaises(ValueError):
                    save_observation("rainfall_csv", "EMBU", kind, "2026-01-01",
                                     value, clock, reference, "hydro")
        with self.assertRaises(ValueError):
            save_observation("rainfall_csv", "unknown", "rainfall", "2026-01-01",
                             1, None, None, "hydro")
        args = ("rainfall_csv", "EMBU", "water_level", "2026-01-02", 1.2, "12:00", "gauge", "hydro")
        self.assertTrue(save_observation(*args))
        self.assertFalse(save_observation(*args))

    def test_failed_initialization_does_not_mark_import_complete(self):
        with sqlite3.connect(":memory:") as conn:
            with self.assertRaises(FileNotFoundError):
                initialize(conn, "sqlite", Path("missing.csv"), ROOT / "BASINS")
            self.assertEqual(conn.execute(
                "SELECT COUNT(*) FROM sqlite_master WHERE name='hydromet_imports'"
            ).fetchone()[0], 0)

    def test_writes_require_signed_active_hydrologist_session(self):
        original_key = server.secret_key
        server.secret_key = "test-key-not-for-production"
        self.addCleanup(setattr, server, "secret_key", original_key)
        with sqlite3.connect(self.db) as conn:
            conn.execute("CREATE TABLE metos_users (username TEXT, role TEXT, is_active INTEGER)")
            conn.executemany("INSERT INTO metos_users VALUES (?, ?, ?)", [
                ("hydro", "hydrologist", 1), ("disabled", "hydrologist", 0),
                ("tech", "technologist", 1),
            ])
        with patch("metos.dashboard.app.get_connection",
                   side_effect=lambda: (sqlite3.connect(self.db), "sqlite")):
            with server.test_request_context("/"):
                self.assertIsNone(hydromet_writer())
                message, _ = save_hydromet_entry(
                    1, json.dumps(["rainfall_csv", "EMBU"]), "2026-01-03",
                    "water_level", 1, "12:00", "gauge", 0,
                )
                self.assertIn("Sign in", message)
                for user in ("disabled", "tech"):
                    session["hydromet_user"] = user
                    self.assertIsNone(hydromet_writer())
                session["hydromet_user"] = "hydro"
                message, _ = save_hydromet_entry(
                    1, json.dumps(["rainfall_csv", "EMBU"]), "2026-01-03",
                    "water_level", 1, "12:00", "gauge", 0,
                )
                self.assertEqual(message, "Observation saved.")


if __name__ == "__main__":
    unittest.main()
