import sqlite3
import tempfile
import unittest
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

import dash
import pandas as pd

from import_kenya_metar_synop import import_metar
from metos.dashboard.app import (
    _check_wis2_watchdog,
    _synoptic_check_slot,
    request_wis2_import,
    start_wis2_listener,
    start_wis2_watchdog,
    update_wis2_detection_alert,
    update_wis2_save_status,
    update_wis2_watchdog,
)
from metos.dashboard.observations import prepare_observations
from metos.ingestion.storage import (
    SYNOP_TABLE_SQL,
    fetch_date_observations,
    fetch_metar_observations,
    fetch_synop_observations,
    init_db,
    parse_raw_metar,
    save_observation,
)


class DashboardSourceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "observations.db"

    def connect(self):
        return sqlite3.connect(self.path), "sqlite"

    def test_wis2_import_button_requires_server_session_and_refreshes_on_success(self):
        with patch("metos.dashboard.app.has_request_context", return_value=False), \
             patch("metos.dashboard.app.start_wis2_listener") as start:
            message, revision = request_wis2_import(1, 4)
        self.assertIn("Sign in", message)
        self.assertIs(revision, dash.no_update)
        start.assert_not_called()

        with patch("metos.dashboard.app.has_request_context", return_value=True), \
             patch("metos.dashboard.app.server_session", {"role": "technologist"}), \
             patch("metos.dashboard.app.start_wis2_listener", return_value=True) as start:
            message, revision = request_wis2_import(1, 4)
        self.assertIn("listener started", message)
        self.assertEqual(revision, 5)
        start.assert_called_once_with()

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

    def test_existing_observation_table_gets_source_column(self):
        with sqlite3.connect(self.path) as conn:
            conn.execute("""
                CREATE TABLE kmd_meteogram_obs (
                    obs_date TEXT NOT NULL, obs_hour_utc TEXT NOT NULL,
                    icao_code TEXT NOT NULL, temp_dry_c REAL, dewpoint_c REAL,
                    wind_dir_deg INTEGER, wind_speed_kt REAL, pressure_hpa REAL,
                    cloud_oktas INTEGER, present_wx_code TEXT, updated_at TEXT,
                    PRIMARY KEY (obs_date, obs_hour_utc, icao_code)
                )
            """)
        with patch("metos.ingestion.storage.get_connection", side_effect=self.connect):
            init_db()
            save_observation({
                "obs_date": "2026-12-05", "obs_hour_utc": "1200",
                "icao_code": "HKNA", "temp_dry_c": 24,
            })
            observations = fetch_date_observations("2026-12-05")
        self.assertEqual(observations.iloc[0]["source"], "Form 737")

    def test_fetching_observation_table_backfills_saved_wis2_reports(self):
        with sqlite3.connect(self.path) as conn:
            conn.execute(SYNOP_TABLE_SQL)
            conn.execute(
                """INSERT INTO kmd_synop_obs (
                    wmo_station_id, icao_code, observation_time_utc,
                    temperature_c, pressure_hpa, source
                ) VALUES (?, ?, ?, ?, ?, ?)""",
                ("63740", "HKNA", "2026-12-05T12:00:00+00:00", 24, 900, "WIS2 BUFR"),
            )
        with patch("metos.ingestion.storage.get_connection", side_effect=self.connect):
            observations = fetch_date_observations("2026-12-05")
        self.assertEqual(
            observations[["icao_code", "temp_dry_c", "source"]].values.tolist(),
            [["HKNA", 24.0, "WIS2 BUFR"]],
        )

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

    def test_projected_wis2_rows_are_labeled_and_not_duplicated(self):
        imported = pd.DataFrame([{
            "icao_code": "HKNA", "wmo_station_id": "63740",
            "observation_time_utc": "2026-12-05T12:00:00+00:00",
            "temperature_c": 24, "pressure_hpa": 900, "source": "WIS2 BUFR",
        }])
        manual = pd.DataFrame([
            {
                "icao_code": "HKNA", "obs_date": "2026-12-05", "obs_hour_utc": "1200",
                "temp_dry_c": 24, "pressure_hpa": 900, "cloud_oktas": None,
                "source": "WIS2 BUFR",
            },
            {
                "icao_code": "HKNA", "obs_date": "2026-12-05", "obs_hour_utc": "1300",
                "temp_dry_c": 25, "pressure_hpa": 1013, "cloud_oktas": None,
                "source": "Form 737",
            },
        ])
        result = prepare_observations("SYNOP", imported, manual, [])
        self.assertEqual(result["display_source"].tolist(), ["WIS2 SYNOP", "Form 737"])
        self.assertEqual(result.iloc[0]["pressure_kind"], "Station pressure")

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

    def test_watchdog_callback_starts_background_monitor_and_reads_status(self):
        with patch("metos.dashboard.app.start_wis2_watchdog") as start, \
             patch("metos.dashboard.app.fetch_wis2_watchdog", return_value=None), \
             patch("metos.dashboard.app.refresh_wis2_watchdog") as refresh:
            status = update_wis2_watchdog(0)
        self.assertIn("starting listener automatically in the background", status.children)
        start.assert_called_once_with()
        refresh.assert_not_called()

    def test_background_watchdog_restarts_listener_when_status_is_missing_stale_or_failed(self):
        with patch("metos.dashboard.app.refresh_wis2_watchdog", return_value=None), \
             patch("metos.dashboard.app.start_wis2_listener") as start:
            _check_wis2_watchdog()
            start.assert_called_once_with()

        with patch("metos.dashboard.app.refresh_wis2_watchdog") as refresh, \
             patch("metos.dashboard.app.start_wis2_listener") as start:
            for state in ("stale", "failed"):
                refresh.return_value = (state, "2026-12-10T10:00:00+00:00")
                _check_wis2_watchdog()
            self.assertEqual(start.call_count, 2)

            refresh.return_value = ("listening", "2026-12-10T10:00:00+00:00")
            _check_wis2_watchdog()
            self.assertEqual(start.call_count, 2)

    def test_background_watchdog_retries_finished_runs_only_when_no_recent_save_exists(self):
        with patch(
            "metos.dashboard.app.refresh_wis2_watchdog",
            return_value=("finished", "2026-12-10T10:00:00+00:00"),
        ), patch("metos.dashboard.app.wis2_synop.save_status_is_stale", return_value=True), \
             patch("metos.dashboard.app.start_wis2_listener") as start:
            _check_wis2_watchdog()
            start.assert_called_once_with()

        with patch(
            "metos.dashboard.app.refresh_wis2_watchdog",
            return_value=("finished", "2026-12-10T10:00:00+00:00"),
        ), patch("metos.dashboard.app.wis2_synop.save_status_is_stale", return_value=False), \
             patch("metos.dashboard.app.start_wis2_listener") as start:
            _check_wis2_watchdog()
            start.assert_not_called()

    def test_background_watchdog_starts_listener_at_listed_synoptic_hours_utc(self):
        for hour in (0, 3, 6, 9, 12, 15, 18):
            now = datetime(2026, 12, 10, hour, 0, 30, tzinfo=UTC)
            self.assertEqual(
                _synoptic_check_slot(now, None),
                now.replace(minute=0, second=0, microsecond=0),
            )
        self.assertIsNone(
            _synoptic_check_slot(datetime(2026, 12, 10, 21, 0, tzinfo=UTC), None)
        )

        now = datetime(2026, 12, 10, 12, 0, 30, tzinfo=UTC)
        last_check = now.replace(minute=59, hour=11, second=30)
        with patch(
            "metos.dashboard.app.refresh_wis2_watchdog",
            return_value=("listening", "2026-12-10T11:59:00+00:00"),
        ), patch("metos.dashboard.app.start_wis2_listener") as start:
            _check_wis2_watchdog(now, last_check)
            start.assert_called_once_with()
            start.reset_mock()
            _check_wis2_watchdog(now.replace(second=45), now)
            start.assert_not_called()

    def test_watchdog_reports_stale_failed_and_missing_states(self):
        with patch("metos.dashboard.app.start_wis2_watchdog"), \
             patch("metos.dashboard.app.fetch_wis2_watchdog", return_value=None):
            self.assertIn("starting listener automatically", update_wis2_watchdog(0).children)

        with patch("metos.dashboard.app.start_wis2_watchdog"), \
             patch("metos.dashboard.app.fetch_wis2_watchdog") as fetch:
            fetch.return_value = ("stale", "2026-12-10T10:00:00+00:00")
            status = update_wis2_watchdog(0)
            self.assertIn("no observation saved in 5 minutes", status.children)
            self.assertIn("retrying", status.children)
            self.assertEqual(status.style["color"], "#b91c1c")
            fetch.return_value = ("failed", "2026-12-10T10:59:00+00:00")
            self.assertIn("background watchdog will retry", update_wis2_watchdog(0).children)
            fetch.return_value = ("listening", "2026-12-10T10:59:00+00:00")
            self.assertIn("listening", update_wis2_watchdog(0).children)

    def test_wis2_listener_starts_in_a_background_thread(self):
        with patch("metos.dashboard.app.threading.Thread") as thread_factory:
            thread_factory.return_value.is_alive.return_value = False
            self.assertTrue(start_wis2_listener())
        thread_factory.assert_called_once()
        thread_factory.return_value.start.assert_called_once_with()

    def test_wis2_watchdog_starts_in_a_background_thread(self):
        with patch("metos.dashboard.app.threading.Thread") as thread_factory:
            thread_factory.return_value.is_alive.return_value = False
            self.assertTrue(start_wis2_watchdog())
        thread_factory.assert_called_once()
        thread_factory.return_value.start.assert_called_once_with()

    @patch("metos.dashboard.app.fetch_wis2_detections")
    @patch("metos.dashboard.app.ctx")
    def test_alert_dismisses_only_what_the_viewer_saw(self, context, fetch):
        rows = [
            (1, "2026-12-10T11:00:00+00:00", "63741", "HKNC",
             "2026-12-10T09:00:00+00:00", "WIS2 BUFR"),
            (2, "2026-12-10T11:01:00+00:00", "63740", "HKNA",
             "2026-12-10T09:00:00+00:00", "WIS2 FM-12"),
        ]
        fetch.side_effect = lambda dismissed: [row for row in rows if row[0] > dismissed]
        context.triggered_id = "observation-refresh"
        details, style, visible, _, disabled = update_wis2_detection_alert(0, 0, 0, 0)
        self.assertIn("HKNC", details[1].children[0].children)
        self.assertEqual((visible, disabled), (2, False))
        self.assertNotEqual(style.get("display"), "none")
        rows.append((3, "2026-12-10T11:02:00+00:00", "63742", "HKNW",
                     "2026-12-10T09:00:00+00:00", "WIS2 BUFR"))
        context.triggered_id = "wis2-dismiss-alerts"
        details, _, visible, dismissed, disabled = update_wis2_detection_alert(0, 1, 0, visible)
        self.assertEqual((visible, dismissed, disabled), (3, 2, False))
        self.assertIn("HKNW", details[1].children[0].children)
        self.assertEqual(len(details[1].children), 1)

    @patch("metos.dashboard.app.fetch_wis2_detections")
    @patch("metos.dashboard.app.ctx")
    def test_alert_stays_dismissed_per_viewer_and_surfaces_database_errors(self, context, fetch):
        context.triggered_id = "observation-refresh"
        fetch.return_value = []
        _, style, _, _, disabled = update_wis2_detection_alert(0, 0, 7, 0)
        fetch.assert_called_once_with(7)
        self.assertEqual(style["display"], "none")
        self.assertTrue(disabled)
        fetch.side_effect = sqlite3.OperationalError("unavailable")
        context.triggered_id = "wis2-dismiss-alerts"
        details, style, _, dismissed, disabled = update_wis2_detection_alert(0, 1, 7, 8)
        self.assertIn("unavailable", details)
        self.assertNotEqual(style.get("display"), "none")
        self.assertIs(dismissed, dash.no_update)
        self.assertTrue(disabled)


if __name__ == "__main__":
    unittest.main()
