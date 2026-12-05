import io
import sys
import unittest
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import import_kenya_metar_synop as importer
from metos.ingestion import wyoming_surface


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
    @patch.object(wyoming_surface, "init_db")
    def test_strict_surface_failure_and_missing_synop(self, _init, _sleep):
        with patch.object(wyoming_surface.urllib.request, "urlopen", side_effect=OSError("offline")):
            with self.assertRaisesRegex(RuntimeError, r"SYNOP fetch/import failed for HKNC \(63741\)") as result:
                wyoming_surface.fetch_wyoming_surface_day("2026-12-05", ["HKNC"], strict=True)
            self.assertIsInstance(result.exception.__cause__, OSError)
        with patch.object(wyoming_surface.urllib.request, "urlopen", side_effect=lambda *a, **k: io.BytesIO(b"")):
            with self.assertRaisesRegex(RuntimeError, "No Wyoming SYNOP"):
                wyoming_surface.fetch_wyoming_surface_day("2026-12-05", ["HKNC"], strict=True)

    @patch.object(wyoming_surface.time, "sleep")
    @patch.object(wyoming_surface, "init_db")
    def test_strict_surface_saves_synop(self, _init, _sleep):
        replies = [io.BytesIO(b"05121 63741 12345 10023="), io.BytesIO(b"")]
        with patch.object(wyoming_surface.urllib.request, "urlopen", side_effect=replies), \
             patch.object(wyoming_surface, "save_observation") as save:
            count = wyoming_surface.fetch_wyoming_surface_day("2026-12-05", ["HKNC"], strict=True)
        self.assertEqual(count, 1)
        save.assert_called_once()


if __name__ == "__main__":
    unittest.main()
