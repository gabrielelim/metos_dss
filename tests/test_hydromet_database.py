import csv
import sqlite3
import tempfile
import unittest
from pathlib import Path

from shapely.geometry import box

from metos.ingestion.hydromet import load_boundaries, load_stations, rebuild, station_matches


ROOT = Path(__file__).resolve().parents[1]


class HydrometDatabaseTests(unittest.TestCase):
    def test_existing_data_and_repeat_import(self):
        stations = load_stations(ROOT / "data/Year2026.csv")
        features = load_boundaries(ROOT / "BASINS")
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        rebuild(conn, "sqlite", stations, features)
        rebuild(conn, "sqlite", stations, features)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM hydromet_stations").fetchone()[0], len(stations)
        )
        self.assertEqual(conn.execute("""
            SELECT basin, subbasin_code, coordinate_source
            FROM hydromet_stations s JOIN hydromet_station_basins b
            ON s.source = b.station_source AND s.station_id = b.station_id
            WHERE s.source = 'dashboard' AND s.station_id = 'HKEM'
        """).fetchone(), ("Tana", "D", "unverified exact-name CSV match"))
        self.assertEqual(conn.execute("""
            SELECT basin, subbasin_code, subbasin_name FROM hydromet_station_basins
            WHERE station_source = 'rainfall_csv' AND station_id = 'Irbaan Primary'
        """).fetchone(), ("Mara", "1071176680", "Talek"))
        self.assertEqual(conn.execute("""
            SELECT basin, subbasin_code FROM hydromet_station_basins
            WHERE station_source = 'rainfall_csv' AND station_id = 'KAIMOSI'
        """).fetchone(), ("Yala", "1FE"))
        self.assertEqual(conn.execute("""
            SELECT latitude, longitude FROM hydromet_stations
            WHERE source = 'dashboard' AND station_id = 'HTAR'
        """).fetchone(), (None, None))
        self.assertEqual(conn.execute("""
            SELECT COUNT(*) FROM hydromet_station_basins
            WHERE station_source = 'dashboard' AND station_id = 'HTAR'
        """).fetchone()[0], 0)

    def test_boundary_and_overlapping_subbasins_are_retained(self):
        station = ("rainfall_csv", "A", "A", None, None, 1, 1, "CSV")
        features = [
            ("Tana", "", None, "basin.shp", box(0, 0, 2, 2)),
            ("Tana", "A", None, "sub.shp", box(0, 0, 1, 2)),
            ("Tana", "B", None, "sub.shp", box(1, 0, 2, 2)),
        ]
        self.assertEqual(
            station_matches(station, features),
            [("Tana", "A", None, "sub.shp"), ("Tana", "B", None, "sub.shp")],
        )
        self.assertEqual(station_matches(station, features[:1]), [("Tana", "", None, "basin.shp")])

    def test_bad_station_data_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "stations.csv"
            with path.open("w", newline="") as file:
                writer = csv.writer(file)
                writer.writerows([["station", "lat", "lon"], ["A", 0, 1], ["a", 0, 2]])
            with self.assertRaisesRegex(ValueError, "duplicate station name"):
                load_stations(path)

    def test_failed_rebuild_rolls_back_previous_data(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        station = ("rainfall_csv", "A", "A", None, None, 0, 0, "CSV")
        rebuild(conn, "sqlite", [station], [])
        feature = ("Yala", "1FA", None, "Yala.shp", box(-1, -1, 1, 1))
        with self.assertRaises(sqlite3.IntegrityError):
            rebuild(conn, "sqlite", [station], [feature, feature])
        self.assertEqual(conn.execute("SELECT name FROM hydromet_stations").fetchall(), [("A",)])


if __name__ == "__main__":
    unittest.main()
