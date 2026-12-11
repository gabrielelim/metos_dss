import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from metos.dashboard.app import (
    DASHBOARD_STATIONS,
    FORM_737_STATIONS,
    filter_station_dropdown,
    handle_data_entry,
    process_modal_auth,
    render_main_section,
    render_technologist_entry,
    switch_sidebar_nav,
)
from metos.dashboard.app import (
    app as dashboard_app,
)
from metos.dashboard.views import meteogram_line
from metos.ingestion import wis2_pending, wis2_synop
from metos.ingestion.stations import DEFAULT_STATION_ICAO
from metos.ingestion.storage import METAR_TABLE_SQL, SYNOP_TABLE_SQL, save_observation


def find_component(component, component_id):
    if getattr(component, "id", None) == component_id:
        return component
    children = getattr(component, "children", None)
    if isinstance(children, (list, tuple)):
        for child in children:
            match = find_component(child, component_id)
            if match is not None:
                return match
    if children is not None:
        return find_component(children, component_id)
    return None


class ObservationDashboardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict("os.environ", {"METOS_WIS2_PENDING_PATH": str(Path(directory.name) / "pending.db")})
        env.start()
        self.addCleanup(env.stop)
        self.station = next(item for item in FORM_737_STATIONS if item["icao"] == "HKNW")
        self.reports = pd.DataFrame([
            {
                "icao_code": "HKNW", "observation_time_utc": "2026-12-04T11:30:00+00:00",
                "temperature_c": 24.0, "dewpoint_c": 13.0, "wind_speed_kt": None,
                "wind_direction_deg": None, "pressure_hpa": 29.92,
                "source": "IEM ASOS/METAR", "raw_metar": "report", "present_weather": "",
            },
            {
                "icao_code": "HKNW", "observation_time_utc": "2026-12-04T11:45:00+00:00",
                "temperature_c": 25.0, "dewpoint_c": 14.0, "wind_speed_kt": 10.0,
                "wind_direction_deg": 90, "pressure_hpa": 1014.0,
                "source": "Technologist METAR", "raw_metar": "report", "present_weather": "",
            },
        ])

    @patch("metos.dashboard.app.datetime")
    @patch("metos.dashboard.app.fetch_metar_observations")
    def test_meteogram_rolling_window_filters_all_outputs(self, fetch_metars, clock):
        clock.now.return_value = datetime(2026, 12, 10, 10, 30, tzinfo=UTC)
        clock.fromisoformat.side_effect = datetime.fromisoformat
        records = []
        for timestamp, temperature in (
            ("2026-12-09T10:29:00+00:00", 99),
            ("2026-12-09T10:30:00+00:00", 20),
            ("2026-12-10T09:00:00+00:00", 25),
            ("2026-12-10T10:30:00+00:00", 98),
        ):
            record = self.reports.iloc[1].to_dict()
            record.update(observation_time_utc=timestamp, temperature_c=temperature)
            records.append(record)
        fetch_metars.side_effect = lambda date, _icao: pd.DataFrame(
            [record for record in records if record["observation_time_utc"].startswith(date)]
        )

        component = render_main_section("meteograms", "HKNW", "ALL", "2026-12-10", 0, "METAR")
        self.assertEqual([call.args[0] for call in fetch_metars.call_args_list],
                         ["2026-12-09", "2026-12-10"])
        figure = component.children[1].children[1].figure
        self.assertEqual(list(figure.data[0].y), [20, 25])
        self.assertEqual(figure.layout.xaxis.range, (
            datetime(2026, 12, 9, 10, 30, tzinfo=UTC),
            datetime(2026, 12, 10, 10, 30, tzinfo=UTC),
        ))
        self.assertEqual(component.children[0].children[0].children[1].children,
                         "25.0° / 20.0 °C")
        self.assertEqual(len(component.children[-1].children[1].data), 2)

        fetch_metars.reset_mock()
        component = render_main_section(
            "meteograms", "HKNW", "ALL", "2026-12-10", 0, "METAR", 0, 6,
        )
        fetch_metars.assert_called_once_with("2026-12-10", "HKNW")
        self.assertEqual(list(component.children[1].children[1].figure.data[0].y), [25])

    @patch("metos.dashboard.app.fetch_metar_observations")
    def test_meteogram_observation_window_uses_latest_24_reports(self, fetch_metars):
        times = pd.date_range(end="2026-12-10T23:00Z", periods=30, freq="4h")
        records = []
        for index, timestamp in enumerate(times):
            record = self.reports.iloc[1].to_dict()
            record.update(
                observation_time_utc=timestamp.isoformat(),
                temperature_c=float(index),
            )
            records.append(record)
        fetch_metars.side_effect = lambda date, _icao: pd.DataFrame(
            [record for record in records if record["observation_time_utc"].startswith(date)]
        )

        component = render_main_section(
            "meteograms", "HKNW", "ALL", "2026-12-10", 0, "METAR",
            meteogram_hours="24-observations",
        )
        self.assertEqual([call.args[0] for call in fetch_metars.call_args_list],
                         [f"2026-12-{day:02d}" for day in range(4, 11)])
        figure = component.children[1].children[1].figure
        self.assertEqual(list(figure.data[0].y), list(map(float, range(6, 30))))
        self.assertEqual(
            figure.layout.xaxis.range,
            (times[6].to_pydatetime(), datetime(2026, 12, 11, tzinfo=UTC)),
        )
        self.assertEqual(len(component.children[-1].children[1].data), 24)

    @patch("metos.dashboard.app.fetch_date_observations")
    @patch("metos.dashboard.app.fetch_synop_observations")
    def test_historical_meteogram_includes_imported_and_manual_previous_days(
        self, fetch_synop, fetch_manual,
    ):
        fetch_synop.side_effect = lambda date, _icao, _wmo: pd.DataFrame([{
            "icao_code": "HKNW", "wmo_station_id": "63742",
            "observation_time_utc": f"{date}T12:15:00+00:00",
            "temperature_c": 22.0, "dewpoint_c": 12.0, "wind_speed_kt": 4.0,
            "pressure_hpa": 850.0, "sea_level_pressure_hpa": 1014.0,
        }])
        fetch_manual.side_effect = lambda date: pd.DataFrame([{
            "icao_code": "HKNW", "obs_date": date, "obs_hour_utc": "1200",
            "temp_dry_c": 24.0, "dewpoint_c": 14.0, "wind_speed_kt": 5.0,
            "wind_dir_deg": 180, "pressure_hpa": 1015.0, "present_wx_code": "", "cloud_oktas": 2,
        }])
        component = render_main_section(
            "meteograms", "HKNW", "ALL", "2026-12-04", 0, meteogram_hours=48,
        )
        self.assertEqual([call.args[0] for call in fetch_synop.call_args_list],
                         ["2026-12-03", "2026-12-04"])
        self.assertEqual([call.args[0] for call in fetch_manual.call_args_list],
                         ["2026-12-03", "2026-12-04"])
        rows = component.children[-1].children[1].data
        self.assertEqual([row["UTC"] for row in rows], [
            "2026-12-04 12:15", "2026-12-04 12:00",
            "2026-12-03 12:15", "2026-12-03 12:00",
        ])
        self.assertEqual({row["Source"] for row in rows}, {"Form 737", "Imported SYNOP"})

    @patch("metos.dashboard.app.fetch_synop_observations")
    @patch("metos.dashboard.app.fetch_date_observations", return_value=pd.DataFrame())
    @patch("metos.dashboard.app.fetch_metar_observations")
    def test_selected_metar_plots_actual_times_dewpoint_and_qnh(
        self, fetch_metars, fetch_manual, fetch_synop,
    ):
        fetch_metars.return_value = self.reports
        component = render_main_section("meteograms", "HKNW", "ALL", "2026-12-04", 0, "METAR")
        fetch_metars.assert_called_once_with("2026-12-04", "HKNW")
        fetch_manual.assert_not_called()
        fetch_synop.assert_not_called()
        traces = component.children[1].children[1].figure.data
        self.assertEqual(list(traces[0].y), [24, 25])
        self.assertEqual(list(traces[1].y), [13, 14])
        self.assertEqual(traces[0].mode, "markers")
        self.assertEqual(traces[1].mode, "markers")
        self.assertEqual(traces[2].type, "bar")
        self.assertTrue(pd.isna(traces[2].y[0]))
        self.assertEqual(traces[2].y[1], 10.0)
        self.assertEqual(traces[0].x[0].minute, 30)
        self.assertAlmostEqual(traces[3].y[0], 1013.207, places=2)
        self.assertEqual(traces[3].y[1], 1014)

    def test_interpolation_respects_gap_boundaries_and_irregular_endpoints(self):
        times = pd.to_datetime([
            "2026-12-10T12:05Z", "2026-12-10T13:05Z",
            "2026-12-10T19:10Z", "2026-12-10T20:10Z",
        ])
        values = pd.Series([20.0, 22.0, 10.0, 12.0])
        for mode in ("pchip", "spline", "linear"):
            with self.subTest(mode=mode):
                x, y = meteogram_line(times, values, mode, 3)
                self.assertEqual(y.count(None), 1)
                self.assertIn(times[1], x)
                self.assertIn(times[2], x)
                self.assertEqual(y[x.index(times[-1])], 12.0)
                _, bridged = meteogram_line(times, values, mode, 7)
                self.assertNotIn(None, bridged)
        x, y = meteogram_line(times[:1], values[:1], "pchip", 3)
        self.assertEqual((len(x), y), (1, [20.0]))

    def test_pchip_segments_do_not_influence_each_other(self):
        times = pd.to_datetime([
            "2026-12-10T12:00Z", "2026-12-10T13:00Z",
            "2026-12-10T19:00Z", "2026-12-10T20:00Z",
        ])
        _, y = meteogram_line(times, pd.Series([20, 22, 10, 12]), "pchip", 3)
        _, changed = meteogram_line(times, pd.Series([20, 22, 100, 120]), "pchip", 3)
        self.assertEqual(y[:y.index(None)], changed[:changed.index(None)])
        _, bridged = meteogram_line(times, pd.Series([20, 22, 10, 12]), "pchip", 6)
        self.assertNotIn(None, bridged)
        self.assertEqual(meteogram_line(times, pd.Series([None] * 4), "pchip", 3), ([], []))

    @patch("metos.dashboard.app.fetch_date_observations")
    @patch("metos.dashboard.app.fetch_synop_observations")
    def test_meteogram_keeps_source_and_pressure_lines_separate(self, fetch_synop, fetch_manual):
        fetch_synop.return_value = pd.DataFrame([{
            "icao_code": "HKNW", "wmo_station_id": "63742",
            "observation_time_utc": "2026-12-04T12:15:00+00:00",
            "temperature_c": 22.0, "dewpoint_c": 12.0, "wind_speed_kt": 4.0,
            "pressure_hpa": 850.0, "sea_level_pressure_hpa": 1014.0,
        }])
        fetch_manual.return_value = pd.DataFrame([{
            "icao_code": "HKNW", "obs_date": "2026-12-04", "obs_hour_utc": "1200",
            "temp_dry_c": 24.0, "dewpoint_c": 14.0, "wind_speed_kt": 5.0,
            "pressure_hpa": 1015.0, "cloud_oktas": 2,
        }])
        view = render_main_section("meteograms", "HKNW", "ALL", "2026-12-04", 0)
        traces = view.children[1].children[1].figure.data
        lines = {trace.name: list(trace.y) for trace in traces if getattr(trace, "mode", None) == "lines"}
        self.assertEqual(lines["Imported SYNOP Station pressure · PCHIP"], [850.0])
        self.assertEqual(lines["Imported SYNOP sea-level pressure · PCHIP"], [1014.0])
        self.assertEqual(lines["Form 737 QNH · PCHIP"], [1015.0])

    @patch("metos.dashboard.app.fetch_date_observations", return_value=pd.DataFrame())
    @patch("metos.dashboard.app.fetch_synop_observations")
    def test_synop_sources_share_auto_scaled_chart_with_distinct_smoothed_traces(
        self, fetch_synop, _fetch_manual,
    ):
        records = []
        for source, values in (("WIS2 BUFR", (20, 24)), ("Technologist SYNOP", (21, 23))):
            for hour, temperature in zip((12, 14), values):
                records.append({
                    "icao_code": "HKNW", "wmo_station_id": "63742",
                    "observation_time_utc": f"2026-12-04T{hour:02d}:00:00+00:00",
                    "temperature_c": temperature, "source": source,
                })
        fetch_synop.return_value = pd.DataFrame(records)
        view = render_main_section("meteograms", "HKNW", "ALL", "2026-12-04", 0)
        figure = view.children[1].children[1].figure
        traces = {trace.name: trace for trace in figure.data}
        self.assertEqual(traces["WIS2 SYNOP Temperature"].marker.symbol, "circle")
        self.assertEqual(traces["Technologist SYNOP Temperature"].marker.symbol, "diamond")
        for label in ("WIS2 SYNOP", "Technologist SYNOP"):
            self.assertEqual(len(traces[f"{label} Temperature · PCHIP"].y), 5)
        self.assertEqual(traces["Technologist SYNOP Temperature · PCHIP"].line.dash, "dot")
        self.assertIsNone(figure.layout.uirevision)
        self.assertEqual(len(view.children[-1].children[1].data), 4)

    @patch("metos.dashboard.app.fetch_metar_observations")
    def test_smoothing_controls_change_lines_without_changing_observations(self, fetch_metars):
        records = []
        for hour, temperature in ((12, 20.0), (13, 22.0), (19, 10.0), (20, 12.0)):
            record = self.reports.iloc[1].to_dict()
            record.update(
                observation_time_utc=f"2026-12-04T{hour:02d}:05:00+00:00",
                temperature_c=temperature,
            )
            records.append(record)
        fetch_metars.return_value = pd.DataFrame(records)
        for mode in ("pchip", "spline", "linear"):
            with self.subTest(mode=mode):
                view = render_main_section(
                    "meteograms", "HKNW", "ALL", "2026-12-04", 0, "METAR", 0, 24,
                    mode, 3,
                )
                figure = view.children[1].children[1].figure
                self.assertEqual(list(figure.data[0].y), [20, 22, 10, 12])
                line = next(t for t in figure.data if t.name.endswith(f"Temperature · {mode.upper()}"))
                self.assertIn(None, line.y)
                self.assertFalse(line.connectgaps)
                self.assertEqual(line.line.shape, "spline" if mode == "spline" else None)
                self.assertEqual(len(view.children[-1].children[1].data), 4)
                self.assertEqual(view.children[0].children[0].children[1].children, "22.0° / 10.0 °C")

    @patch("metos.dashboard.app.fetch_metar_observations")
    @patch("metos.dashboard.app.fetch_date_observations")
    @patch("metos.dashboard.app.fetch_synop_observations")
    def test_synop_keeps_imported_and_manual_reports_distinct(
        self, fetch_synop, fetch_manual, fetch_metars,
    ):
        fetch_synop.return_value = pd.DataFrame([{
            "icao_code": None, "wmo_station_id": "63742",
            "observation_time_utc": "2026-12-04T12:15:00+00:00",
            "temperature_c": 22.0, "dewpoint_c": 12.0, "wind_speed_kt": 4.0,
            "pressure_hpa": 850.0, "sea_level_pressure_hpa": 1014.0,
            "raw_synop": None, "present_weather": "",
        }])
        fetch_manual.return_value = pd.DataFrame([{
            "icao_code": "HKNW", "obs_date": "2026-12-04", "obs_hour_utc": "1200",
            "temp_dry_c": 24.0, "dewpoint_c": 14.0, "wind_speed_kt": 5.0,
            "wind_dir_deg": 180, "pressure_hpa": 1015.0, "present_wx_code": "", "cloud_oktas": 2,
        }])
        component = render_main_section("aviation", "HKNW", "ALL", "2026-12-04", 0, "SYNOP")
        fetch_synop.assert_called_once_with("2026-12-04", "HKNW", "63742")
        fetch_metars.assert_not_called()
        rows = component.children[-1].children[1].data
        self.assertEqual([row["Source"] for row in rows], ["Imported SYNOP", "Form 737"])
        self.assertEqual(rows[1]["QNH hPa"], "1015.0")
        self.assertEqual(rows[0]["QNH hPa"], "—")
        self.assertEqual(rows[0]["Station pressure hPa"], "850.0")
        self.assertEqual(rows[0]["Sea-level pressure hPa"], "1014.0")
        self.assertEqual(rows[0]["Dewpoint °C"], "12.0")

    @patch("metos.dashboard.app.datetime")
    def test_saved_0500_reports_appear_on_first_page(self, clock):
        clock.now.return_value = datetime(2026, 12, 10, 5, 55, tzinfo=UTC)
        clock.fromisoformat.side_effect = datetime.fromisoformat
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "observations.sqlite"
            with patch("metos.ingestion.storage.get_connection",
                       side_effect=lambda: (sqlite3.connect(path), "sqlite")):
                for day, hours in (("2026-12-09", range(6, 24)), ("2026-12-10", range(6))):
                    for hour in hours:
                        save_observation({
                            "obs_date": day, "obs_hour_utc": f"{hour:02d}00",
                            "icao_code": "HKNW", "temp_dry_c": hour,
                        })
                with sqlite3.connect(path) as conn:
                    conn.execute(SYNOP_TABLE_SQL)
                    conn.execute(
                        """INSERT INTO kmd_synop_obs
                           (wmo_station_id, icao_code, observation_time_utc, temperature_c, source)
                           VALUES (?, ?, ?, ?, ?)""",
                        ("63742", "HKNW", "2026-12-10T05:00:00+00:00", 15, "WIS2 BUFR"),
                    )
                component = render_main_section(
                    "meteograms", "HKNW", "ALL", "2026-12-10", 1, "SYNOP",
                )
            table = component.children[-1].children[1]
            self.assertEqual(len(table.data), 25)
            self.assertEqual(table.page_size, 20)
            self.assertEqual(
                [(row["UTC"], row["Source"], row["Temperature °C"]) for row in table.data[:2]],
                [("2026-12-10 05:00", "Form 737", "5.0"),
                 ("2026-12-10 05:00", "WIS2 SYNOP", "15.0")],
            )
            trace = component.children[1].children[1].figure.data[0]
            self.assertLess(trace.x[0], trace.x[-1])

    @patch("metos.dashboard.app.datetime")
    def test_pending_report_is_visible_until_database_retry_succeeds(self, clock):
        clock.now.return_value = datetime(2026, 12, 10, 5, 55, tzinfo=UTC)
        clock.fromisoformat.side_effect = datetime.fromisoformat
        record = (
            "63742", "HKNW", "2026-12-10T05:00:00+00:00", 21, 14, 90, 8,
            900, 1012, None, None, None, None, "WIS2 BUFR",
        )
        wis2_pending.enqueue([record], record_detections=True)
        with patch("metos.dashboard.app.fetch_synop_observations",
                   side_effect=sqlite3.OperationalError("database unavailable")):
            component = render_main_section("meteograms", "HKNW", "ALL", "2026-12-10", 0)
        self.assertIn("database error", component.children[0].children)
        row = component.children[1].children[-1].children[1].data[0]
        self.assertEqual((row["UTC"], row["Source"], row["Temperature °C"]),
                         ("2026-12-10 05:00", "WIS2 SYNOP · pending save", "21.0"))

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "observations.db"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            with sqlite3.connect(path) as conn:
                conn.execute(SYNOP_TABLE_SQL)
                conn.execute(
                    """INSERT INTO kmd_synop_obs
                       (wmo_station_id, icao_code, observation_time_utc, temperature_c, source)
                       VALUES (?, ?, ?, ?, ?)""",
                    ("63742", "HKNW", "2026-12-10T05:00:00+00:00", 18, "WIS2 BUFR"),
                )
            with patch("metos.ingestion.storage.get_connection", side_effect=connect), \
                 patch("metos.ingestion.wis2_synop.get_connection", side_effect=connect):
                component = render_main_section("meteograms", "HKNW", "ALL", "2026-12-10", 0)
                rows = component.children[-1].children[1].data
                self.assertEqual([(row["Source"], row["Temperature °C"]) for row in rows],
                                 [("WIS2 SYNOP · pending save", "21.0")])
                wis2_pending.retry(wis2_synop.save_records)
                component = render_main_section("meteograms", "HKNW", "ALL", "2026-12-10", 1)
            self.assertEqual(wis2_pending.pending_records(), [])
            rows = component.children[-1].children[1].data
            self.assertEqual([(row["UTC"], row["Source"]) for row in rows],
                             [("2026-12-10 05:00", "WIS2 SYNOP")])

    def test_metar_data_can_be_rendered_from_database(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "metar.sqlite"
            with sqlite3.connect(path) as conn:
                conn.execute(METAR_TABLE_SQL)
                conn.execute(
                    """INSERT INTO kmd_metar_obs
                       (icao_code, observation_time_utc, raw_metar, temperature_c,
                        dewpoint_c, wind_direction_deg, wind_speed_kt)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    ("HKNW", "2026-12-04T11:30:00+00:00", "report", 24, 13, 90, 8),
                )
            with patch("metos.ingestion.storage.get_connection",
                       side_effect=lambda: (sqlite3.connect(path), "sqlite")):
                component = render_main_section("meteograms", "HKNW", "ALL", "2026-12-04", 0, "METAR")
            trace = component.children[1].children[1].figure.data[0]
            self.assertEqual(trace.x[0].minute, 30)
            self.assertEqual(list(trace.y), [24.0])

    @patch("metos.dashboard.app.fetch_metar_observations")
    def test_meteogram_cards_and_wind_thresholds_use_observed_values(self, fetch_metars):
        fetch_metars.return_value = self.reports
        component = render_main_section("meteograms", "HKNW", "ALL", "2026-12-04", 0, "METAR")
        cards = component.children[0].children
        self.assertEqual(cards[0].children[1].children, "25.0° / 24.0 °C")
        self.assertEqual(cards[1].children[1].children, "11.0 °C")
        self.assertEqual(cards[2].children[1].children, "10 kt")
        self.assertEqual(cards[3].children[1].children, "1014.0 hPa")
        self.assertIn("QNH · 11:45 UTC", cards[3].children[2].children)
        figure = component.children[1].children[1].figure
        self.assertEqual(figure.layout.barmode, "group")
        self.assertEqual(figure.data[2].type, "bar")
        self.assertEqual([shape.y0 for shape in figure.layout.shapes], [15, 20])
        self.assertTrue(all(shape.yref == "y2" for shape in figure.layout.shapes))

    @patch("metos.dashboard.app.fetch_date_observations", return_value=pd.DataFrame())
    @patch("metos.dashboard.app.fetch_synop_observations")
    def test_meteogram_handles_missing_measurements_and_sea_level_pressure(self, fetch_synop, _manual):
        fetch_synop.return_value = pd.DataFrame([{
            "icao_code": "HKNW", "wmo_station_id": "63742",
            "observation_time_utc": "2026-12-04T12:15:00+00:00",
            "temperature_c": None, "dewpoint_c": None, "wind_speed_kt": None,
            "pressure_hpa": None, "sea_level_pressure_hpa": 1014.0,
        }])
        component = render_main_section("meteograms", "HKNW", "ALL", "2026-12-04", 0, "SYNOP")
        cards = component.children[0].children
        self.assertEqual([card.children[1].children for card in cards], ["—", "—", "—", "1014.0 hPa"])
        self.assertIn("Sea-level pressure · 12:15 UTC", cards[3].children[2].children)

    def test_metos_logo_is_served_on_all_branding_surfaces(self):
        def find_logos(component):
            found = [component] if getattr(component, "alt", None) == "MetOS logo" else []
            children = getattr(component, "children", None)
            if not isinstance(children, (list, tuple)):
                children = [children]
            for child in children:
                if child is not None:
                    found.extend(find_logos(child))
            return found

        logos = find_logos(dashboard_app.layout())
        self.assertEqual(len(logos), 3)
        self.assertEqual(len({logo.src for logo in logos}), 1)
        response = dashboard_app.server.test_client().get(logos[0].src)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        source = Path(__file__).resolve().parents[1] / "assets" / "metOS_Logo.png"
        self.assertEqual(response.data, source.read_bytes())
        response.close()

    def test_gears_poster_is_served(self):
        response = dashboard_app.server.test_client().get(
            dashboard_app.get_asset_url("gears_poster.jpeg")
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/jpeg")
        source = Path(__file__).resolve().parents[1] / "assets" / "Gears Poster.jpeg"
        self.assertEqual(response.data, source.read_bytes())
        response.close()

    @patch("metos.dashboard.app.fetch_metar_observations", return_value=pd.DataFrame())
    def test_empty_source_is_explicit(self, _fetch):
        component = render_main_section("aviation", "HKNW", "ALL", "2026-12-04", 0, "METAR")
        self.assertIn("No METAR observations", component.children[1].children)

    def test_entry_only_shows_in_technologist_section(self):
        session = {"username": "tech", "role": "technologist"}
        self.assertIsNone(render_technologist_entry(session, "meteograms", "HKNW"))
        panel = render_technologist_entry(session, "technologist", "HKNW")
        self.assertIn("Technologist Synoptic", panel.children[0].children[0].children)
        prompt = render_technologist_entry(None, "technologist", "HKNW")
        self.assertIn("Sign in", prompt.children[1].children)

    @patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="tech-session-store"))
    def test_hydrologist_sidebar_is_limited_to_hydromet(self):
        active, buttons, title = switch_sidebar_nav(
            0, 0, 0, 0, 0, 0,
            {"username": "hydro", "role": "hydrologist"},
            "meteograms",
        )
        self.assertEqual(active, "hydromet")
        self.assertEqual(len(buttons), 1)
        self.assertIn("Hydromet", title)

    @patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="tech-session-store"))
    def test_aviation_role_opens_aviation_workspace_only(self):
        active, buttons, title = switch_sidebar_nav(
            0, 0, 0, 0, 0, 0,
            {"username": "aviation", "role": "aviation"},
            "meteograms",
        )
        self.assertEqual(active, "aviation")
        self.assertEqual(len(buttons), 1)
        self.assertIn("Aviation", title)

    @patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="tech-session-store"))
    def test_unknown_stored_role_is_restricted_to_default_view(self):
        active, buttons, _title = switch_sidebar_nav(
            0, 0, 0, 0, 0, 0,
            {"username": "unknown", "role": "unexpected"},
            "hydromet",
        )
        self.assertEqual(active, "meteograms")
        self.assertEqual(len(buttons), 1)

    @patch("metos.dashboard.app.authenticate_user")
    @patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="modal-signin-submit"))
    def test_hydrologist_sign_in_is_accepted(self, authenticate):
        authenticate.return_value = {"username": "hydro", "role": "hydrologist"}
        session, feedback, _style = process_modal_auth(
            1, 0, "hydro", "Hydro@2026", None, None, None, None
        )
        self.assertEqual(session["role"], "hydrologist")
        self.assertEqual(feedback, "")

    @patch("metos.dashboard.app.authenticate_user")
    @patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="modal-signin-submit"))
    def test_aviation_sign_in_is_accepted(self, authenticate):
        authenticate.return_value = {"username": "aviation", "role": "aviation"}
        session, feedback, _style = process_modal_auth(
            1, 0, "aviation", "AviationPassword", None, None, None, None
        )
        self.assertEqual(session["role"], "aviation")
        self.assertEqual(feedback, "")

    def test_region_change_updates_invalid_station_selection(self):
        options, selected = filter_station_dropdown("COASTAL", 0, "HKNW")
        self.assertEqual(selected, options[0]["value"])

    def test_national_synoptic_stations_are_selectable_by_wmo_id(self):
        options, selected = filter_station_dropdown("NATIONAL SYNOPTIC", 0, "63686")
        self.assertIn({"label": "Eldoret (Kapsoya) (63686)", "value": "63686"}, options)
        self.assertEqual(selected, "63686")

    @patch("metos.dashboard.app.fetch_wis2_station_status")
    def test_recent_wis2_stations_are_promoted_without_removing_catalogue(self, status):
        now = datetime.now(UTC)
        status.return_value = [
            ("63741", "HKNC", now.isoformat(), now.isoformat()),
            ("63742", "HKNW", "2020-01-01T00:00:00+00:00", now.isoformat()),
        ]
        options, selected = filter_station_dropdown(
            "HIGHLANDS & NAIROBI", 1, "HKNC",
        )
        self.assertEqual(options[0]["value"], "HKNC")
        self.assertIn("WIS2", options[0]["label"])
        self.assertNotIn("WIS2", next(option["label"] for option in options
                                      if option["value"] == "HKNW"))
        self.assertEqual(len(options), sum(
            station["region"] == "HIGHLANDS & NAIROBI" for station in DASHBOARD_STATIONS
        ))
        self.assertEqual(selected, "HKNC")

    def test_signup_and_dagoretti_are_the_login_defaults(self):
        layout = dashboard_app.layout
        if callable(layout):
            layout = layout()
        self.assertEqual(find_component(layout, "auth-modal-tabs").value, "signup")
        self.assertTrue(
            find_component(layout, "login-gears-logo").src.endswith("gears_poster.jpeg")
        )
        role_options = find_component(layout, "modal-signup-role").options
        self.assertEqual(
            [option["value"] for option in role_options],
            ["technologist", "hydrologist", "forecaster"],
        )
        self.assertEqual(find_component(layout, "station-selector").value, DEFAULT_STATION_ICAO)
        self.assertEqual(find_component(layout, "meteogram-hours").value, 24)
        self.assertEqual(find_component(layout, "meteogram-smoothing").value, "pchip")
        self.assertEqual(find_component(layout, "meteogram-max-gap").value, 3)
        self.assertEqual(find_component(layout, "observation-source").value, "SYNOP")
        station = next(item for item in FORM_737_STATIONS if item["icao"] == DEFAULT_STATION_ICAO)
        self.assertEqual(station["name"], "Dagoretti Corner")

    @patch("metos.dashboard.app.save_observation")
    @patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="submit-obs-btn"))
    def test_inserting_form_does_not_save_without_click(self, save):
        handle_data_entry(
            0, 0, {"role": "technologist"}, 0, "2026-12-05", "HKNA", "1200",
            None, None, None, None, None, None, "", None,
        )
        save.assert_not_called()

    @patch("metos.dashboard.app.save_metar_observations")
    @patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="submit-metar-btn"))
    def test_pasted_metar_saves_selected_date_and_actual_minute(self, save):
        handle_data_entry(
            0, 1, {"role": "technologist"}, 0, "2026-12-05", "HKNA", "1200",
            None, None, None, None, None, None, "", "HKNA 051230Z 09008KT 24/14 Q1015",
        )
        record = save.call_args.args[0][0]
        self.assertEqual(record[1], "2026-12-05T12:30:00+00:00")
        self.assertEqual(record[4], 14)
        self.assertEqual(record[7], 1015)

    @patch("metos.dashboard.app.save_metar_observations")
    @patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="submit-metar-btn"))
    def test_pasted_metar_infers_day_from_utc_report_time(self, save):
        handle_data_entry(
            0, 1, {"role": "technologist"}, 0, "2026-12-10", "HKNA", "1200",
            None, None, None, None, None, None, "", "HKNA 051230Z 09008KT 24/14 Q1015",
        )
        self.assertEqual(save.call_args.args[0][0][1], "2026-12-05T12:30:00+00:00")

    @patch("metos.dashboard.app.save_metar_observations")
    @patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="submit-metar-btn"))
    def test_invalid_metar_batch_does_not_save_any_reports(self, save):
        _, message = handle_data_entry(
            0, 1, {"role": "technologist"}, 0, "2026-12-05", "HKNA", "1200",
            None, None, None, None, None, None, "",
            "HKNA 051230Z 09008KT 24/14 Q1015\nHKNA 321230Z 09008KT 24/14 Q1015",
        )
        self.assertIn("Invalid METAR date or time", message)
        save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
