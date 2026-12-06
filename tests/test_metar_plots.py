import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from metos.dashboard.app import FORM_737_STATIONS, render_main_section, render_metar_plot


class MetarPlotTests(unittest.TestCase):
    def setUp(self):
        self.station = next(item for item in FORM_737_STATIONS if item["icao"] == "HKNW")
        self.reports = pd.DataFrame(
            [
                {
                    "observation_time_utc": "2026-12-04T11:30:00+00:00",
                    "temperature_c": 24.0,
                    "dewpoint_c": 13.0,
                    "wind_speed_kt": None,
                },
                {
                    "observation_time_utc": "2026-12-04T11:45:00+00:00",
                    "temperature_c": 25.0,
                    "dewpoint_c": 14.0,
                    "wind_speed_kt": 10.0,
                },
            ]
        )

    def test_plot_uses_report_timestamps_and_values_without_hourly_aggregation(self):
        graph = render_metar_plot(self.station, "2026-12-04", self.reports).children[1]
        traces = graph.figure.data
        self.assertEqual(list(traces[0].x), self.reports["observation_time_utc"].tolist())
        self.assertEqual(list(traces[0].y), [24.0, 25.0])
        self.assertEqual(list(traces[1].y), [13.0, 14.0])
        self.assertTrue(pd.isna(traces[2].y[0]))
        self.assertEqual(traces[2].y[1], 10.0)

    def test_empty_reports_show_message(self):
        component = render_metar_plot(self.station, "2026-12-04", pd.DataFrame())
        self.assertIn("No imported METAR", component.children[1].children)

    @patch("metos.dashboard.app.fetch_date_observations", return_value=pd.DataFrame())
    @patch("metos.dashboard.app.fetch_metar_observations")
    def test_meteogram_fetches_selected_station_and_date(self, fetch_metars, _fetch_synoptic):
        fetch_metars.return_value = self.reports
        component = render_main_section("meteograms", "HKNW", "ALL", "2026-12-04", 0)
        fetch_metars.assert_called_once_with("2026-12-04", "HKNW")
        self.assertEqual(list(component.children[0].children[1].figure.data[0].y), [24.0, 25.0])

    def test_meteogram_plots_rows_from_database(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metar.sqlite"
            with sqlite3.connect(path) as conn:
                conn.execute(
                    """CREATE TABLE kmd_metar_obs (
                        icao_code TEXT, observation_time_utc TEXT, raw_metar TEXT,
                        temperature_c REAL, dewpoint_c REAL, wind_direction_deg REAL,
                        wind_speed_kt REAL, pressure_hpa REAL, visibility_km REAL,
                        cloud_amount TEXT, present_weather TEXT
                    )"""
                )
                conn.execute(
                    "INSERT INTO kmd_metar_obs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("HKNW", "2026-12-04T11:30:00+00:00", "report",
                     24.0, 13.0, 90, 8.0, None, None, "", ""),
                )
            with patch("metos.dashboard.app.fetch_date_observations", return_value=pd.DataFrame()), \
                 patch("metos.ingestion.storage.get_connection",
                       side_effect=lambda: (sqlite3.connect(path), "sqlite")):
                component = render_main_section("meteograms", "HKNW", "ALL", "2026-12-04", 0)
            trace = component.children[0].children[1].figure.data[0]
            self.assertEqual(list(trace.x), ["2026-12-04T11:30:00+00:00"])
            self.assertEqual(list(trace.y), [24.0])


if __name__ == "__main__":
    unittest.main()
