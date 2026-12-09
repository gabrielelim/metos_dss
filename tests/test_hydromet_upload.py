import base64
import csv
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dash import no_update

from metos.dashboard.app import import_technologist_spreadsheet
from metos.ingestion.hydromet import import_standardized_upload

ROOT = Path(__file__).resolve().parents[1]


class HydrometUploadTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Path(self.directory.name) / "upload.db"
        self.patch = patch(
            "metos.ingestion.hydromet.get_connection",
            side_effect=lambda: (sqlite3.connect(self.db), "sqlite"),
        )
        self.patch.start()
        self.addCleanup(self.patch.stop)

    @staticmethod
    def csv_upload(rows):
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerows(rows)
        encoded = base64.b64encode(output.getvalue().encode()).decode()
        return f"data:text/csv;base64,{encoded}"

    def test_persists_uploaded_stations_mappings_and_daily_rainfall_without_overwrite(self):
        contents = self.csv_upload([
            ["station", "lat", "lon", "Day1", "Day2"],
            ["Uploaded Yala", "0.155", "34.93", "0", "12.5"],
        ])

        result = import_standardized_upload(contents, "stations.csv", 2026)
        self.assertEqual(result["stations"], 1)
        self.assertEqual(result["rainfall_imported"], 2)

        with sqlite3.connect(self.db) as conn:
            station = conn.execute(
                "SELECT name, latitude, longitude FROM hydromet_stations "
                "WHERE source = 'spreadsheet' AND station_id = 'uploaded yala'"
            ).fetchone()
            mappings = conn.execute(
                "SELECT basin FROM hydromet_station_basins "
                "WHERE station_source = 'spreadsheet' AND station_id = 'uploaded yala'"
            ).fetchall()
            rainfall = conn.execute(
                "SELECT observation_date, rainfall_mm FROM hydromet_rainfall "
                "WHERE station_source = 'spreadsheet' AND station_id = 'uploaded yala' "
                "ORDER BY observation_date"
            ).fetchall()
        self.assertEqual(station, ("Uploaded Yala", 0.155, 34.93))
        self.assertIn(("Yala",), mappings)
        self.assertEqual(rainfall, [("2026-01-01", 0.0), ("2026-01-02", 12.5)])

        changed = self.csv_upload([
            ["station", "lat", "lon", "Day1", "Day2"],
            ["Uploaded Yala", "0.16", "34.94", "99", "99"],
        ])
        repeated = import_standardized_upload(changed, "stations.csv", 2026)
        self.assertEqual(repeated["rainfall_imported"], 0)
        self.assertEqual(repeated["rainfall_existing"], 2)
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT latitude FROM hydromet_stations "
                    "WHERE source = 'spreadsheet' AND station_id = 'uploaded yala'"
                ).fetchone(),
                (0.16,),
            )
            self.assertEqual(
                conn.execute(
                    "SELECT rainfall_mm FROM hydromet_rainfall "
                    "WHERE station_source = 'spreadsheet' AND station_id = 'uploaded yala' "
                    "AND observation_date = '2026-01-02'"
                ).fetchone(),
                (12.5,),
            )

    def test_rejects_bad_schema_coordinates_and_file_type(self):
        with self.assertRaisesRegex(ValueError, "Required columns"):
            import_standardized_upload(
                self.csv_upload([["station", "lat", "Day1"], ["A", 0, 1]]),
                "stations.csv",
                2026,
            )
        with self.assertRaisesRegex(ValueError, "out of range"):
            import_standardized_upload(
                self.csv_upload([
                    ["station", "lat", "lon", "Day1"],
                    ["A", 91, 0, 1],
                ]),
                "stations.csv",
                2026,
            )
        with self.assertRaisesRegex(ValueError, "CSV or XLSX"):
            import_standardized_upload("data:text/csv;base64,QQ==", "stations.xls", 2026)
        with self.assertRaisesRegex(TypeError, "filename"):
            import_standardized_upload("data:text/csv;base64,QQ==", None, 2026)

    def test_imports_xlsx(self):
        import pandas as pd

        output = io.BytesIO()
        pd.DataFrame([{
            "station": "Uploaded Excel",
            "lat": 0.60,
            "lon": 34.77,
            "Day1": 4.5,
        }]).to_excel(output, index=False)
        encoded = base64.b64encode(output.getvalue()).decode()

        result = import_standardized_upload(
            f"data:application/vnd.openxmlformats-officedocument.spreadsheetml.sheet;base64,{encoded}",
            "stations.xlsx",
            2026,
        )
        self.assertEqual(result["rainfall_imported"], 1)
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT rainfall_mm FROM hydromet_rainfall "
                    "WHERE station_source = 'spreadsheet' AND station_id = 'uploaded excel'"
                ).fetchone(),
                (4.5,),
            )

    def test_dashboard_upload_requires_technologist_and_refreshes_after_import(self):
        message, revision = import_technologist_spreadsheet(
            "data:text/csv;base64,QQ==",
            "stations.csv",
            "2026-01-01",
            {"role": "hydrologist"},
            4,
        )
        self.assertIn("technologist", message)
        self.assertIs(revision, no_update)

        with (
            patch("metos.dashboard.app.technologist_writer", return_value="tech"),
            patch(
                "metos.dashboard.app.import_standardized_upload",
                return_value={
                    "stations": 2,
                    "mapped": 1,
                    "rainfall_imported": 4,
                    "rainfall_existing": 1,
                },
            ) as importer,
        ):
            message, revision = import_technologist_spreadsheet(
                "data:text/csv;base64,QQ==",
                "stations.csv",
                "2026-01-01",
                {"role": "technologist"},
                4,
            )
        importer.assert_called_once_with("data:text/csv;base64,QQ==", "stations.csv", 2026)
        self.assertIn("saved 4 daily readings", message)
        self.assertEqual(revision, 5)


if __name__ == "__main__":
    unittest.main()
