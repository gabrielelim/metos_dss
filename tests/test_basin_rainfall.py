import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import fsspec
from flask import session
import numpy as np
import xarray as xr

from metos.dashboard.app import (
    basin_figures, basin_monitor_layout, basin_writer, save_basin_entry, server,
    update_basin_monitor,
)
from metos.ingestion.basin_rainfall import (
    ImergSyncError,
    _read_imerg_half_hours,
    _weighted_grid_mean,
    initialize_basin_monitor,
    save_hourly,
    save_tana_discharge,
    snapshot,
    sync_imerg,
)
from metos.ingestion.hydromet import initialize


ROOT = Path(__file__).resolve().parents[1]


def find_component(component, component_id):
    if getattr(component, "id", None) == component_id:
        return component
    children = getattr(component, "children", None)
    if isinstance(children, (list, tuple)):
        for child in children:
            match = find_component(child, component_id)
            if match is not None:
                return match
    if children is not None:
        return find_component(children, component_id)
    return None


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
                CREATE TABLE basin_imerg_3hourly
                  (basin_id TEXT, end_time_utc TEXT, rainfall_mm REAL,
                   product TEXT, updated_at TEXT, PRIMARY KEY(basin_id, end_time_utc));
                CREATE TABLE basin_discharge
                  (basin_id TEXT, gauge_id TEXT, observation_time_utc TEXT,
                   discharge_m3s REAL, source TEXT,
                   PRIMARY KEY(basin_id, gauge_id, observation_time_utc));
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

    def test_hydromet_overview_has_chart_advisory_and_map_panels(self):
        layout = basin_monitor_layout()
        for component_id in ("basin-hyetograph", "basin-advisories", "basin-map"):
            with self.subTest(component_id=component_id):
                self.assertIsNotNone(find_component(layout, component_id))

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

    def test_dashboard_cards_show_missing_sources_and_partial_rainfall(self):
        with patch("metos.dashboard.app.basin_snapshot", side_effect=snapshot):
            cards, advisories, _, _ = update_basin_monitor("Tana", "2026-01-01", 0, 0)
            self.assertEqual([card.children[0].children for card in cards], [
                "Areal rainfall · UTC day", "IMERG rainfall · UTC day",
                "Outlet stage", "Tana discharge · Q",
                "Flood status", "Flood warning", "Gauge coverage",
            ])
            self.assertIn("No active rainfall-threshold advisories", advisories.children)
            self.assertEqual([card.children[1].children for card in cards],
                             ["—", "—", "—", "—", "NO DATA", "—", "0/2"])
            save_hourly("Tana", "csv", "a", "2026-01-01", "01:00", 31, "user")
            cards, advisories, _, _ = update_basin_monitor("Tana", "2026-01-01", 1, 0)
            self.assertEqual(cards[0].children[1].children, "31.0 mm")
            self.assertIn("peak gauge 31.0 mm", cards[0].children[2].children)
            self.assertEqual(cards[4].children[1].children, "WARNING")
            self.assertIn("incomplete rainfall", cards[4].children[2].children)
            self.assertIn("stage not assessed", cards[4].children[2].children)
            self.assertEqual(cards[6].children[1].children, "1/2")
            self.assertEqual(
                advisories.children[0].children[1].children[0].children,
                "Warning: Tana",
            )

    def test_tana_discharge_latest_day_duplicate_and_validation(self):
        self.assertTrue(save_tana_discharge("Tana", "Gauge A", "2026-01-01",
                                            "09:15", 10.5, "hydro"))
        self.assertTrue(save_tana_discharge("Tana", "Gauge B", "2026-01-01",
                                            "13:45", 0, "hydro"))
        self.assertFalse(save_tana_discharge("Tana", "Gauge B", "2026-01-01",
                                             "13:45", 999, "hydro"))
        self.assertTrue(save_tana_discharge("Tana", "Gauge C", "2026-01-02",
                                            "00:00", 23, "hydro"))
        record = snapshot("2026-01-01")["Tana"]["discharge"]
        self.assertEqual(record, {"gauge": "Gauge B", "time": "2026-01-01T13:45:00+00:00",
                                  "value": 0.0, "source": "manual:hydro"})
        with patch("metos.dashboard.app.basin_snapshot", side_effect=snapshot):
            cards, _, _, _ = update_basin_monitor("Tana", "2026-01-01", 0, 0)
            self.assertEqual(cards[3].children[1].children, "0.0 m³/s")
            self.assertIn("Gauge B · 13:45 UTC", cards[3].children[2].children)
            self.assertIn("outlet unverified", cards[3].children[2].children)
        for basin, gauge, clock, amount in [
            ("Mara", "Gauge", "01:00", 2), ("Tana", "", "01:00", 2),
            ("Tana", "Gauge", "25:00", 2), ("Tana", "Gauge", "1:00", 2),
            ("Tana", "Gauge", "01:00", -1), ("Tana", "Gauge", "01:00", float("inf")),
        ]:
            with self.subTest(basin=basin, gauge=gauge, clock=clock, amount=amount):
                with self.assertRaises(ValueError):
                    save_tana_discharge(basin, gauge, "2026-01-01", clock, amount, "hydro")

    def test_discharge_callback_requires_authorized_user_and_refreshes(self):
        args = (0, 0, 0, 1, "Tana", None, None, None, "2026-01-01",
                "Gauge A", "09:15", 10.5, None, 2)
        with patch("metos.dashboard.app.ctx") as context, \
                patch("metos.dashboard.app.basin_writer") as writer:
            context.triggered_id = "tana-discharge-save"
            writer.return_value = None
            message, _ = save_basin_entry(*args)
            self.assertIn("Sign in", message)
            self.assertIsNone(snapshot("2026-01-01")["Tana"]["discharge"])
            writer.return_value = "hydro"
            message, revision = save_basin_entry(*args)
            self.assertEqual((message, revision), ("Tana discharge saved.", 3))
            self.assertEqual(snapshot("2026-01-01")["Tana"]["discharge"]["value"], 10.5)
            message, _ = save_basin_entry(*args)
            self.assertIn("already exists", message)

    def test_weighted_imerg_grid_ignores_outside_cells(self):
        from shapely.geometry import box

        basin = box(0, 0, 1, 1)
        mean = _weighted_grid_mean(
            np.array([[2.0, 100.0], [4.0, 100.0]]),
            np.array([0.25, 0.75]), np.array([0.25, 1.25]), basin,
        )
        self.assertAlmostEqual(mean, 3.0, places=2)
        self.assertIsNone(_weighted_grid_mean(
            np.full((1, 1), np.nan), np.array([0.5]), np.array([0.5]), basin,
        ))

    def test_reads_subset_from_earthaccess_stream(self):
        from shapely.geometry import box

        path = Path(self.directory.name) / "imerg.nc4"
        xr.Dataset(
            {"precipitation": (("time", "lon", "lat"),
                               np.array([[[2.0, 4.0], [100.0, 100.0]]]))},
            coords={"time": [np.datetime64("2026-01-01T00:00")],
                    "lat": [0.25, 0.75], "lon": [0.25, 1.25]},
        ).to_netcdf(path, group="Grid", engine="h5netcdf")
        with patch("earthaccess.open", return_value=[fsspec.open(path, mode="rb")]):
            readings = _read_imerg_half_hours([object()], box(0, 0, 1, 1), (0, 0, 1, 1))
        self.assertEqual(len(readings), 1)
        self.assertEqual(readings[0][0].isoformat(), "2026-01-01T00:00:00+00:00")
        self.assertAlmostEqual(readings[0][1], 3.0, places=2)

    def test_sync_aggregates_six_half_hours_and_keeps_cache_on_incomplete_data(self):
        import earthaccess

        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        observations = [
            (start + timedelta(minutes=30 * index), None if index == 12 else 2.0)
            for index in range(48)
        ]
        with patch.dict("os.environ", {"EARTHDATA_TOKEN": "test-token"}):
            with patch.object(earthaccess, "login") as login, \
                    patch.object(earthaccess, "search_data", return_value=[object()]) as search, \
                    patch("metos.ingestion.basin_rainfall._read_imerg_half_hours",
                          return_value=observations):
                login.return_value.authenticated = True
                available = sync_imerg("Tana", "2026-01-01")
        self.assertEqual(available, 7)
        login.assert_called_once_with(strategy="environment")
        search.assert_called_once()
        satellite = snapshot("2026-01-01")["Tana"]["imerg"]
        self.assertEqual(len(satellite), 8)
        self.assertEqual(satellite[0]["rainfall"], 6)
        self.assertIsNone(satellite[2]["rainfall"])
        with patch("metos.dashboard.app.basin_snapshot", side_effect=snapshot):
            cards, _, _, _ = update_basin_monitor("Tana", "2026-01-01", 1, 0)
            self.assertEqual(cards[1].children[1].children, "42.0 mm")
            self.assertEqual(cards[1].children[2].children, "7/8 three-hour periods · partial")
        self.assertEqual(len(basin_figures(
            {"Tana": snapshot("2026-01-01")["Tana"]}, "Tana", "2026-01-01"
        )[1].data), 3)

        with patch.dict("os.environ", {"EARTHDATA_TOKEN": "test-token"}):
            with patch.object(earthaccess, "login") as login, \
                    patch.object(earthaccess, "search_data", return_value=[object()]), \
                    patch("metos.ingestion.basin_rainfall._read_imerg_half_hours",
                          return_value=observations[:6]):
                login.return_value.authenticated = True
                self.assertEqual(sync_imerg("Tana", "2026-01-01"), 1)
        self.assertEqual(snapshot("2026-01-01")["Tana"]["imerg"], satellite)

        with patch.dict("os.environ", {"EARTHDATA_TOKEN": "test-token"}):
            with patch.object(earthaccess, "login") as login, \
                    patch.object(earthaccess, "search_data", return_value=[object()]), \
                    patch("metos.ingestion.basin_rainfall._read_imerg_half_hours",
                          return_value=[observations[0], observations[0]]):
                login.return_value.authenticated = True
                with self.assertRaisesRegex(ImergSyncError, "duplicate or irregular"):
                    sync_imerg("Tana", "2026-01-01")
        self.assertEqual(snapshot("2026-01-01")["Tana"]["imerg"], satellite)

    def test_sync_requires_server_side_earthdata_credentials(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(ImergSyncError, "EARTHDATA_TOKEN"):
                sync_imerg("Tana", "2026-01-01")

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
