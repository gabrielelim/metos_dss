import io
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import import_kenya_metar_synop as importer
from metos.ingestion import wyoming_surface
from metos.ingestion import storage


class SurfaceImportTests(unittest.TestCase):
    def test_iem_request_includes_last_day_and_each_station(self):
        response = io.BytesIO(b"station,valid\n")
        with patch.object(importer.urllib.request, "urlopen", return_value=response) as urlopen:
            importer.fetch_metar_csv(["HKNA", "HKNW"], date(2026, 12, 31), date(2026, 12, 31))
        query = parse_qs(urlparse(urlopen.call_args.args[0].full_url).query)
        self.assertEqual(query["network"], ["KE__ASOS"])
        self.assertEqual(query["station"], ["HKNA", "HKNW"])
        self.assertEqual((query["year2"], query["month2"], query["day2"]), (["2027"], ["1"], ["1"]))

    def test_metar_cli_fails_when_required_data_missing(self):
        args = ["importer", "metar", "--start", "2026-12-05", "--end", "2026-12-05", "--require-data"]
        with patch.object(sys, "argv", args), patch.object(importer, "import_metar", return_value=0):
            with self.assertRaises(SystemExit) as result:
                importer.main()
        self.assertEqual(result.exception.code, 1)

    @patch.object(wyoming_surface.time, "sleep")
    def test_strict_surface_failure_and_missing_synop(self, _sleep):
        with patch.object(wyoming_surface.urllib.request, "urlopen", side_effect=OSError("offline")):
            with self.assertRaisesRegex(RuntimeError, r"SYNOP fetch/import failed for HKNC \(63741\)") as result:
                wyoming_surface.fetch_wyoming_surface_day("2026-12-05", ["HKNC"], strict=True)
            self.assertIsInstance(result.exception.__cause__, OSError)
        with patch.object(wyoming_surface.urllib.request, "urlopen", side_effect=lambda *a, **k: io.BytesIO(b"")):
            with self.assertRaisesRegex(RuntimeError, "No Wyoming SYNOP"):
                wyoming_surface.fetch_wyoming_surface_day("2026-12-05", ["HKNC"], strict=True)

    @patch.object(wyoming_surface.time, "sleep")
    def test_strict_surface_saves_raw_synop_with_validated_timestamp(self, _sleep):
        replies = [io.BytesIO(b"AAXX 05121 63741 12345 10023="), io.BytesIO(b"")]
        with patch.object(wyoming_surface.urllib.request, "urlopen", side_effect=replies), \
             patch.object(wyoming_surface, "_save_raw_synop", return_value=1) as save:
            count = wyoming_surface.fetch_wyoming_surface_day("2026-12-05", ["HKNC"], strict=True)
        self.assertEqual(count, 1)
        self.assertEqual(save.call_args.args[:3], ("63741", "HKNC", "2026-12-05T12:00:00+00:00"))

    @patch.object(wyoming_surface.time, "sleep")
    def test_import_preserves_manual_and_existing_reports(self, _sleep):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.db"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            with patch.object(storage, "get_connection", side_effect=connect), \
                 patch.object(wyoming_surface, "get_connection", side_effect=connect):
                storage.save_observation({
                    "obs_date": "2026-12-05", "obs_hour_utc": "1200", "icao_code": "HKNC",
                    "temp_dry_c": 24, "dewpoint_c": 14, "pressure_hpa": 1015,
                })
                with sqlite3.connect(path) as conn:
                    conn.execute(storage.SYNOP_TABLE_SQL)
                    conn.execute(
                        """INSERT INTO kmd_synop_obs
                           (wmo_station_id, icao_code, observation_time_utc, temperature_c, source)
                           VALUES (?, ?, ?, ?, ?)""",
                        ("63741", "HKNC", "2026-12-05T12:00:00+00:00", 22, "WIS2 BUFR"),
                    )
                storage.save_metar_observations([(
                    "HKNC", "2026-12-05T12:30:00+00:00", "manual",
                    25, 15, 90, 8, 1015, None, "", "Technologist METAR",
                )])
                replies = [
                    io.BytesIO(b"AAXX 05121 63741 12345 10023="),
                    io.BytesIO(b"METAR HKNC 051230Z 09008KT 24/14 Q1014\n"
                               b"SPECI HKNC 051245Z 12010KT 25/15 Q1017"),
                ]
                with patch.object(wyoming_surface.urllib.request, "urlopen", side_effect=replies):
                    count = wyoming_surface.fetch_wyoming_surface_day(
                        "2026-12-05", ["HKNC"], strict=True,
                    )
                self.assertEqual(count, 1)
                with sqlite3.connect(path) as conn:
                    self.assertEqual(conn.execute(
                        "SELECT temp_dry_c, dewpoint_c, pressure_hpa FROM kmd_meteogram_obs"
                    ).fetchone(), (24, 14, 1015))
                    self.assertEqual(conn.execute(
                        "SELECT temperature_c, source FROM kmd_synop_obs"
                    ).fetchone(), (22, "WIS2 BUFR"))
                    self.assertEqual(conn.execute(
                        "SELECT observation_time_utc, raw_metar, source FROM kmd_metar_obs "
                        "ORDER BY observation_time_utc"
                    ).fetchall(), [
                        ("2026-12-05T12:30:00+00:00", "manual", "Technologist METAR"),
                        ("2026-12-05T12:45:00+00:00",
                         "SPECI HKNC 051245Z 12010KT 25/15 Q1017", "Wyoming METAR"),
                    ])

    def test_iem_does_not_replace_technologist_metar(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.db"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            with patch.object(storage, "get_connection", side_effect=connect), \
                 patch.object(importer, "get_connection", side_effect=connect):
                storage.save_metar_observations([(
                    "HKNA", "2026-12-05T12:30:00+00:00", "manual",
                    25, 15, 90, 8, 1015, None, "", "Technologist METAR",
                )])
                data = "station,valid,tmpc,dwpc,metar\nHKNA,2026-12-05 12:30,20,10,IEM\n"
                with patch.object(importer, "fetch_metar_csv", return_value=data):
                    self.assertEqual(importer.import_metar(
                        date(2026, 12, 5), date(2026, 12, 5), ["HKNA"],
                    ), 1)
                with sqlite3.connect(path) as conn:
                    self.assertEqual(conn.execute(
                        "SELECT raw_metar, temperature_c, source FROM kmd_metar_obs"
                    ).fetchone(), ("manual", 25, "Technologist METAR"))

    @patch.object(wyoming_surface.time, "sleep")
    def test_new_synop_is_raw_only_and_bad_date_fails(self, _sleep):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.db"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            replies = [io.BytesIO(b"AAXX 05121 63741 12345 10023="), io.BytesIO(b"")]
            with patch.object(wyoming_surface, "get_connection", side_effect=connect), \
                 patch.object(wyoming_surface.urllib.request, "urlopen", side_effect=replies):
                self.assertEqual(wyoming_surface.fetch_wyoming_surface_day(
                    "2026-12-05", ["HKNC"], strict=True,
                ), 1)
            with sqlite3.connect(path) as conn:
                self.assertEqual(conn.execute(
                    "SELECT observation_time_utc, raw_synop, temperature_c, dewpoint_c, source "
                    "FROM kmd_synop_obs"
                ).fetchone(), (
                    "2026-12-05T12:00:00+00:00", "AAXX 05121 63741 12345 10023",
                    None, None, "Wyoming SYNOP (raw)",
                ))
            with patch.object(wyoming_surface.urllib.request, "urlopen",
                              return_value=io.BytesIO(b"AAXX 06121 63741 12345=")):
                with self.assertRaisesRegex(RuntimeError, "SYNOP fetch/import failed"):
                    wyoming_surface.fetch_wyoming_surface_day("2026-12-05", ["HKNC"], strict=True)


if __name__ == "__main__":
    unittest.main()
