import unittest

import pandas as pd

from metos.dashboard.active_weather import (
    build_active_weather_rows,
    parse_weather_group,
    past_weather_interval,
    present_weather_description,
)


class ActiveWeatherTests(unittest.TestCase):
    def test_present_and_past_weather_are_extracted_from_synop_group(self):
        raw = "AAXX 10094 63686 41580 70123 333 55002"
        self.assertEqual(parse_weather_group(raw), ("01", "2", "3"))
        self.assertEqual(present_weather_description("01"), "Clouds dissolving or becoming less developed")

    def test_weather_descriptions_and_reporting_periods(self):
        self.assertEqual(present_weather_description(4), "Smoke reducing visibility")
        self.assertEqual(present_weather_description(56), "Freezing drizzle")
        self.assertEqual(present_weather_description(85), "Snow showers")
        self.assertEqual(past_weather_interval(pd.Timestamp("2026-12-10T12:00Z")), 6)
        self.assertEqual(past_weather_interval(pd.Timestamp("2026-12-10T09:00Z")), 3)
        self.assertIsNone(past_weather_interval(pd.Timestamp("2026-12-10T10:00Z")))

    def test_station_row_uses_latest_observation_and_wmo_identifier(self):
        reports = pd.DataFrame([
            {
                "icao_code": "63686",
                "observation_time_utc": pd.Timestamp("2026-12-10T09:00Z"),
                "raw_report": "AAXX 10094 63686 41580 70000",
                "present_weather": None,
                "display_source": "WIS2 SYNOP",
            },
            {
                "icao_code": "63686",
                "observation_time_utc": pd.Timestamp("2026-12-10T12:00Z"),
                "raw_report": "AAXX 10124 63686 41580 70123",
                "present_weather": None,
                "display_source": "Imported SYNOP",
            },
        ])
        station = {
            "icao": None, "wmo": "686", "name": "Eldoret (Kapsoya)",
        }

        (row,) = build_active_weather_rows(reports, [station])

        self.assertEqual(row["identifier"], "63686")
        self.assertEqual(row["observed"], "2026-12-10 12:00 UTC")
        self.assertEqual(
            row["present_weather"],
            "01: Clouds dissolving or becoming less developed",
        )
        self.assertIn("W1 2: Cloud cover above half throughout", row["past_weather"])
        self.assertIn("W2 3: Sandstorm, duststorm, or blowing snow", row["past_weather"])
        self.assertIn("preceding 6 h", row["past_weather"])
        self.assertEqual(row["source"], "Imported SYNOP")

    def test_stations_without_a_report_are_explicit(self):
        station = {"icao": None, "wmo": "686", "name": "Eldoret (Kapsoya)"}
        (row,) = build_active_weather_rows(pd.DataFrame(), [station])
        self.assertEqual(row["observed"], "No report")
        self.assertEqual(row["present_weather"], "Not reported")
        self.assertEqual(row["past_weather"], "Not reported")


if __name__ == "__main__":
    unittest.main()
