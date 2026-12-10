import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from metos.ingestion.seed_dagoretti_synop import REPORTS, seed_dagoretti_synop


class DagorettiSynopSeedTests(unittest.TestCase):
    def test_reports_are_decoded_and_seeded_idempotently(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "observations.db"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            with patch("metos.ingestion.storage.get_connection", side_effect=connect):
                self.assertEqual(seed_dagoretti_synop(), (len(REPORTS), 0))
                self.assertEqual(seed_dagoretti_synop(), (0, len(REPORTS)))
                with sqlite3.connect(path) as conn:
                    rows = conn.execute(
                        "SELECT wmo_station_id, icao_code, source FROM kmd_synop_obs"
                    ).fetchall()
        self.assertEqual(len(rows), len(REPORTS))
        self.assertTrue(all(row == ("63741", "HKNC", "User-supplied SYNOP") for row in rows))


if __name__ == "__main__":
    unittest.main()
