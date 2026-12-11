import sqlite3
import tempfile
import unittest
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import dash
import pandas as pd

from import_kenya_metar_synop import import_metar
from metos.dashboard.app import (
    _check_wis2_watchdog,
    _synoptic_check_slot,
    request_wis2_import,
    render_main_section,
    start_wis2_listener,
    start_wis2_watchdog,
    update_wis2_detection_alert,
    update_wis2_save_status,
    update_wis2_watchdog,
)
from metos.dashboard.observations import prepare_observations
from metos.ingestion.storage import (
    SYNOP_TABLE_SQL,
    WIS2_DETECTIONS_TABLE_SQL,
    fetch_date_observations,
    fetch_metar_observations,
    fetch_synop_observations,
    fetch_wis2_detections,
    init_db,
    parse_raw_metar,
    save_observation,
)
from metos.ingestion.stations import DASHBOARD_STATIONS


class DashboardSourceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        env = patch.dict("os.environ", {
            "METOS_WIS2_PENDING_PATH": str(Path(self.directory.name) / "pending.db"),
        })
        env.start()
        self.addCleanup(env.stop)
        self.path = Path(self.directory.name) / "observations.db"

    def connect(self):
        return sqlite3.connect(self.path), "sqlite"

    def test_wis2_import_button_requires_server_session_and_refreshes_on_success(self):
        with patch("metos.dashboard.app.ctx") as context, \
             patch("metos.dashboard.app.has_request_context", return_value=False), \
             patch("metos.dashboard.app.start_wis2_listener") as start:
            context.triggered_id = "wis2-import-button"
            message, revision, disabled, ticks = request_wis2_import(1, 0, 4)
        self.assertIn("Sign in", message)
        self.assertIs(revision, dash.no_update)
        self.assertEqual((disabled, ticks), (False, 0))
        start.assert_not_called()

        with patch("metos.dashboard.app.ctx") as context, \
             patch("metos.dashboard.app.has_request_context", return_value=True), \
             patch("metos.dashboard.app.server_session", {"role": "technologist"}), \
             patch("metos.dashboard.app.start_wis2_listener", return_value=True) as start:
            context.triggered_id = "wis2-import-button"
            message, revision, disabled, ticks = request_wis2_import(1, 0, 4)
            context.triggered_id = "wis2-import-expiry"
            expired = request_wis2_import(1, 1, revision)
        self.assertIn("listener started", message)
        self.assertEqual(revision, 5)
        self.assertEqual((disabled, ticks), (False, 0))
        self.assertEqual(expired, ("", dash.no_update, True, dash.no_update))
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

    def test_forecasters_refreshes_station_hours_for_wis2_without_icao(self):
        with sqlite3.connect(self.path) as conn:
            conn.execute(SYNOP_TABLE_SQL)
            conn.execute(
                """INSERT INTO kmd_synop_obs (
                    wmo_station_id, icao_code, observation_time_utc, temperature_c, source
                ) VALUES (?, ?, ?, ?, ?)""",
                ("63686", None, "2026-12-05T12:00:00+00:00", 24, "WIS2 BUFR"),
            )
        with patch("metos.ingestion.storage.get_connection", side_effect=self.connect):
            view = render_main_section(
                "forecasters", "HKNA", "NATIONAL SYNOPTIC", "2026-12-05", 0,
            )
        self.assertEqual(view.children[0].children[2].children[1].children, "1")
        cell = view.children[1].children[1].data[12]["63686"]
        self.assertIn("WIS2 SYNOP", cell)
        self.assertEqual(cell.count("WIS2 SYNOP"), 1)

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

    def test_synop_without_icao_uses_wmo_as_dashboard_identifier(self):
        imported = pd.DataFrame([{
            "icao_code": None, "wmo_station_id": "63686",
            "observation_time_utc": "2026-12-05T12:00:00+00:00",
            "temperature_c": 24, "source": "WIS2 BUFR",
        }])
        result = prepare_observations("SYNOP", imported, pd.DataFrame(), DASHBOARD_STATIONS)
        self.assertEqual(result.iloc[0]["icao_code"], "63686")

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

    def test_wis2_status_lists_observed_stations_and_hides_errors(self):
        with patch("metos.dashboard.app.fetch_wis2_station_status", return_value=[]):
            self.assertEqual(update_wis2_save_status(0), "")
        now = datetime.now(UTC)
        rows = [
            ("63740", "HKNA", "", (now - timedelta(seconds=119)).isoformat()),
            ("63741", "HKNC", "", (now - timedelta(seconds=121)).isoformat()),
        ]
        with patch("metos.dashboard.app.fetch_wis2_station_status", return_value=rows):
            self.assertEqual(update_wis2_save_status(1), "WIS2 saved: 1 station(s).")
        with patch("metos.dashboard.app.fetch_wis2_station_status", side_effect=sqlite3.OperationalError):
            self.assertEqual(update_wis2_save_status(2), "")

    def test_watchdog_callback_starts_background_monitor_without_displaying_status(self):
        with patch("metos.dashboard.app.start_wis2_watchdog") as start:
            self.assertEqual(update_wis2_watchdog(0), "")
        start.assert_called_once_with()
        with patch("metos.dashboard.app.start_wis2_watchdog", side_effect=RuntimeError):
            self.assertEqual(update_wis2_watchdog(1), "")

    def test_background_watchdog_restarts_listener_when_status_is_missing_stale_or_failed(self):
        now = datetime(2026, 12, 10, 10, 30, tzinfo=UTC)
        with patch("metos.dashboard.app.refresh_wis2_watchdog", return_value=None), \
             patch("metos.dashboard.app.start_wis2_listener") as start:
            _check_wis2_watchdog(now)
            start.assert_called_once_with()

        with patch("metos.dashboard.app.refresh_wis2_watchdog") as refresh, \
             patch("metos.dashboard.app.start_wis2_listener") as start:
            for state in ("stale", "failed"):
                refresh.return_value = (state, "2026-12-10T10:00:00+00:00")
                _check_wis2_watchdog(now)
            self.assertEqual(start.call_count, 2)

            refresh.return_value = ("listening", "2026-12-10T10:00:00+00:00")
            _check_wis2_watchdog(now)
            self.assertEqual(start.call_count, 2)

    def test_background_watchdog_retries_finished_runs_only_when_no_recent_save_exists(self):
        now = datetime(2026, 12, 10, 10, 30, tzinfo=UTC)
        with patch(
            "metos.dashboard.app.refresh_wis2_watchdog",
            return_value=("finished", "2026-12-10T10:00:00+00:00"),
        ), patch("metos.dashboard.app.wis2_synop.save_status_is_stale", return_value=True), \
             patch("metos.dashboard.app.start_wis2_listener") as start:
            _check_wis2_watchdog(now)
            start.assert_called_once_with()

        with patch(
            "metos.dashboard.app.refresh_wis2_watchdog",
            return_value=("finished", "2026-12-10T10:00:00+00:00"),
        ), patch("metos.dashboard.app.wis2_synop.save_status_is_stale", return_value=False), \
             patch("metos.dashboard.app.start_wis2_listener") as start:
            _check_wis2_watchdog(now)
            start.assert_not_called()

    def test_background_watchdog_retries_pending_reports(self):
        with patch("metos.dashboard.app.wis2_pending.retry") as retry, \
             patch("metos.dashboard.app.refresh_wis2_watchdog", return_value=("listening", "")):
            _check_wis2_watchdog(datetime(2026, 12, 10, 10, 30, tzinfo=UTC))
        retry.assert_called_once()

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
        fetch.side_effect = lambda dismissed, since: [row for row in rows if row[0] > dismissed]
        context.triggered_id = "observation-refresh"
        details, style, visible, _, disabled = update_wis2_detection_alert(0, 0, 0, 0)
        self.assertEqual(details, "WIS2: 2 recent SYNOP detection(s).")
        self.assertEqual((visible, disabled), (2, False))
        self.assertNotEqual(style.get("display"), "none")
        rows.append((3, "2026-12-10T11:02:00+00:00", "63742", "HKNW",
                     "2026-12-10T09:00:00+00:00", "WIS2 BUFR"))
        context.triggered_id = "wis2-dismiss-alerts"
        details, _, visible, dismissed, disabled = update_wis2_detection_alert(0, 1, 0, visible)
        self.assertEqual((visible, dismissed, disabled), (3, 2, False))
        self.assertEqual(details, "WIS2: 1 recent SYNOP detection(s).")

    @patch("metos.dashboard.app.fetch_wis2_detections")
    @patch("metos.dashboard.app.ctx")
    def test_alert_stays_dismissed_per_viewer_and_surfaces_database_errors(self, context, fetch):
        context.triggered_id = "observation-refresh"
        fetch.return_value = []
        _, style, _, _, disabled = update_wis2_detection_alert(0, 0, 7, 0)
        self.assertEqual(fetch.call_args.args, (7,))
        self.assertIn("since", fetch.call_args.kwargs)
        self.assertEqual(style["display"], "none")
        self.assertTrue(disabled)
        fetch.side_effect = sqlite3.OperationalError("unavailable")
        context.triggered_id = "wis2-dismiss-alerts"
        details, style, _, dismissed, disabled = update_wis2_detection_alert(0, 1, 7, 8)
        self.assertIn("unavailable", details)
        self.assertNotEqual(style.get("display"), "none")
        self.assertIs(dismissed, dash.no_update)
        self.assertTrue(disabled)

    def test_recent_detection_query_skips_backlog_before_limiting(self):
        now = datetime.now(UTC)
        with sqlite3.connect(self.path) as conn:
            conn.execute(WIS2_DETECTIONS_TABLE_SQL)
            conn.executemany(
                "INSERT INTO wis2_detections VALUES (?, ?, '63740', 'HKNA', ?, 'WIS2 BUFR')",
                [(i, (now - timedelta(minutes=5)).isoformat(), now.isoformat())
                 for i in range(1, 61)]
                + [(61, now.isoformat(), now.isoformat())],
            )
        with patch("metos.ingestion.storage.get_connection", side_effect=self.connect):
            self.assertEqual(
                [row[0] for row in fetch_wis2_detections(0, since=now - timedelta(minutes=2))],
                [61],
            )


if __name__ == "__main__":
    unittest.main()
