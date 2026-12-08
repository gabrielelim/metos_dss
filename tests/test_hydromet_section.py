import unittest

import pandas as pd

from metos.dashboard.app import render_hydromet


class HydrometSectionTests(unittest.TestCase):
    def test_displays_selected_station_metadata_and_basin(self):
        station = {
            "name": "Nairobi (JKIA)",
            "icao": "HKNA",
            "wmo": "740",
            "region": "HIGHLANDS & NAIROBI",
            "elev_ft": 5330,
            "basin": "Athi Upper",
        }

        section = render_hydromet(station, pd.DataFrame(), "2026-12-08")
        cards = section.children[0].children

        self.assertEqual(cards[0].children[1].children, "Athi Upper")
        self.assertEqual(cards[1].children[0].children, "Reference station")
        self.assertEqual(cards[1].children[1].children, "Nairobi (JKIA)")
        self.assertEqual(
            cards[1].children[2].children,
            "HKNA · WMO 740 · HIGHLANDS & NAIROBI · 5,330 ft",
        )


if __name__ == "__main__":
    unittest.main()
