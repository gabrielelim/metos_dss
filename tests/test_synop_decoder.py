import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from metos.dashboard.app import handle_synop_entry
from metos.dashboard.observations import prepare_observations
from metos.ingestion.stations import FORM_737_STATIONS
from metos.ingestion.storage import SYNOP_TABLE_SQL, SynopRepository
from metos.ingestion.synop_decoder import SynopDecoder
from metos.ingestion.wis2_synop import save_records

REPORT = "AAXX 05124 63741 42580 50906 10206 20140 38257 40149 84201="
STATION_REPORT = "63741 42580 50105 10204 20156 38253 48546 85201\n333 58003 85821=="


class SynopDecoderTests(unittest.TestCase):
    def test_decodes_synop_without_confusing_station_and_time(self):
        report = SynopDecoder().decode(REPORT, "2026-12-05")
        self.assertEqual((report.icao_code, report.wmo_station_id), ("HKNC", "63741"))
        self.assertEqual(report.observation_time_utc, "2026-12-05T12:00:00+00:00")
        self.assertEqual((report.temperature_c, report.dewpoint_c), (20.6, 14.0))
        self.assertEqual((report.wind_direction_deg, report.wind_speed_kt), (90, 6))
        self.assertEqual((report.pressure_hpa, report.sea_level_pressure_hpa), (825.7, 1014.9))

    def test_infers_synop_utc_day_from_report_using_selected_month_and_year(self):
        report = SynopDecoder().decode(REPORT, "2026-12-10")
        self.assertEqual(report.observation_time_utc, "2026-12-05T12:00:00+00:00")

    def test_wind_metres_per_second_is_converted_to_knots(self):
        report = SynopDecoder().decode(REPORT.replace("05124", "05121"), "2026-12-05")
        self.assertAlmostEqual(report.wind_speed_kt, 6 * 1.943844492)

    def test_headerless_station_report_uses_explicit_time_and_wind_indicator(self):
        report = SynopDecoder().decode(STATION_REPORT, "2026-12-10", 12, "4")
        self.assertEqual((report.icao_code, report.wmo_station_id), ("HKNC", "63741"))
        self.assertEqual(report.observation_time_utc, "2026-12-10T12:00:00+00:00")
        self.assertEqual((report.temperature_c, report.dewpoint_c), (20.4, 15.6))
        self.assertEqual((report.wind_direction_deg, report.wind_speed_kt), (10, 5))
        self.assertEqual((report.pressure_hpa, report.sea_level_pressure_hpa), (825.3, None))
        self.assertTrue(report.raw_synop.startswith("AAXX 10124 63741"))
        metres = SynopDecoder().decode(STATION_REPORT, "2026-12-10", 0, "1")
        self.assertAlmostEqual(metres.wind_speed_kt, 5 * 1.943844492)

    def test_headerless_report_requires_valid_explicit_metadata(self):
        for hour, indicator in ((None, "4"), (24, "4"), (-1, "4"), (12, None), (12, "2")):
            with self.subTest(hour=hour, indicator=indicator), self.assertRaises(ValueError):
                SynopDecoder().decode(STATION_REPORT, "2026-12-10", hour, indicator)

    def test_invalid_identity_date_and_multiple_reports_are_rejected(self):
        for raw, day in (
            (REPORT.replace("63741", "99999"), "2026-12-05"),
            (REPORT.replace("05124", "32244"), "2026-12-05"),
            (REPORT + " " + REPORT, "2026-12-05"),
            ("63741 05124 42580 50906 10206", "2026-12-05"),
            (REPORT.replace("10206", "15206"), "2026-12-05"),
        ):
            with self.subTest(raw=raw, day=day), self.assertRaises(ValueError):
                SynopDecoder().decode(raw, day)

    def test_save_preserves_existing_reports_and_wis2_preserves_manual_report(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "observations.db"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            report = SynopDecoder().decode(REPORT, "2026-12-05")
            with patch("metos.ingestion.storage.get_connection", side_effect=connect), \
                 patch("metos.ingestion.wis2_synop.get_connection", side_effect=connect):
                self.assertTrue(SynopRepository().save(report))
                self.assertFalse(SynopRepository().save(report))
                saved = save_records([(
                    report.wmo_station_id, report.icao_code, report.observation_time_utc,
                    99, None, None, None, None, None, None, None, None, None, "WIS2 BUFR",
                )])
                self.assertEqual(saved, 0)
                with sqlite3.connect(path) as conn:
                    row = conn.execute(
                        "SELECT temperature_c, raw_synop, source FROM kmd_synop_obs"
                    ).fetchone()
                self.assertEqual(row, (20.6, REPORT.rstrip("="), "Technologist SYNOP"))

    def test_wis2_record_is_not_overwritten_by_technologist(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "observations.db"
            with sqlite3.connect(path) as conn:
                conn.execute(SYNOP_TABLE_SQL)
                conn.execute(
                    "INSERT INTO kmd_synop_obs (wmo_station_id, icao_code, observation_time_utc, source) "
                    "VALUES (?, ?, ?, ?)",
                    ("63741", "HKNC", "2026-12-05T12:00:00+00:00", "WIS2 BUFR"),
                )
            with patch("metos.ingestion.storage.get_connection",
                       side_effect=lambda: (sqlite3.connect(path), "sqlite")):
                self.assertFalse(SynopRepository().save(SynopDecoder().decode(REPORT, "2026-12-05")))

    def test_technologist_source_is_visible_in_dashboard(self):
        imported = pd.DataFrame([{
            "icao_code": "HKNC", "wmo_station_id": "63741",
            "observation_time_utc": "2026-12-05T12:00:00+00:00",
            "source": "Technologist SYNOP", "raw_synop": REPORT,
        }])
        reports = prepare_observations("SYNOP", imported, pd.DataFrame(), FORM_737_STATIONS)
        self.assertEqual(reports.iloc[0]["display_source"], "Technologist SYNOP")

    @patch("metos.dashboard.app.SynopRepository")
    def test_preview_required_and_input_change_invalidates_preview(self, repository):
        session = {"role": "technologist"}
        with patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="save-synop-btn")):
            _, _, message, _ = handle_synop_entry(0, 1, REPORT, "2026-12-05", session, None, 0)
            self.assertIn("before saving", message)
            _, _, message, _ = handle_synop_entry(
                1, 1, REPORT + " ", "2026-12-05", session,
                {"raw": REPORT, "date": "2026-12-05"}, 0,
            )
            self.assertIn("before saving", message)
        repository.assert_not_called()

    @patch("metos.dashboard.app.SynopRepository")
    def test_reviewed_report_is_saved_and_refreshes(self, repository):
        session = {"role": "technologist"}
        with patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="preview-synop-btn")):
            _, preview, _, _ = handle_synop_entry(1, 0, REPORT, "2026-12-05", session, None, 2)
        repository.return_value.save.return_value = True
        with patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="save-synop-btn")):
            _, _, message, sync = handle_synop_entry(1, 1, REPORT, "2026-12-05", session, preview, 2)
        self.assertEqual(message, "SYNOP observation saved.")
        self.assertEqual(sync, 3)
        self.assertEqual(repository.return_value.save.call_args.args[0].dewpoint_c, 14.0)

    @patch("metos.dashboard.app.SynopRepository")
    def test_changing_headerless_metadata_requires_a_new_preview(self, repository):
        session = {"role": "technologist"}
        with patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="preview-synop-btn")):
            _, preview, _, _ = handle_synop_entry(
                1, 0, STATION_REPORT, "2026-12-10", session, None, 0, 12, "4",
            )
        with patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="save-synop-btn")):
            _, _, message, _ = handle_synop_entry(
                1, 1, STATION_REPORT, "2026-12-10", session, preview, 0, 13, "4",
            )
            self.assertIn("before saving", message)
            _, _, message, _ = handle_synop_entry(
                1, 1, STATION_REPORT, "2026-12-10", session, preview, 0, 12, "1",
            )
            self.assertIn("before saving", message)
        repository.assert_not_called()

    @patch("metos.dashboard.app.SynopRepository")
    def test_reviewed_headerless_report_saves_selected_time_and_units(self, repository):
        session = {"role": "technologist"}
        with patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="preview-synop-btn")):
            _, preview, _, _ = handle_synop_entry(
                1, 0, STATION_REPORT, "2026-12-10", session, None, 0, 12, "1",
            )
        repository.return_value.save.return_value = True
        with patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="save-synop-btn")):
            _, _, message, sync = handle_synop_entry(
                1, 1, STATION_REPORT, "2026-12-10", session, preview, 0, 12, "1",
            )
        self.assertEqual((message, sync), ("SYNOP observation saved.", 1))
        report = repository.return_value.save.call_args.args[0]
        self.assertEqual(report.observation_time_utc, "2026-12-10T12:00:00+00:00")
        self.assertAlmostEqual(report.wind_speed_kt, 5 * 1.943844492)


if __name__ == "__main__":
    unittest.main()
