import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from metos.dashboard.app import (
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
from metos.ingestion.stations import DEFAULT_STATION_ICAO
from metos.ingestion.storage import METAR_TABLE_SQL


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
            "2026-12-03 12:00", "2026-12-03 12:15",
            "2026-12-04 12:00", "2026-12-04 12:15",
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
        self.assertTrue(traces[0].connectgaps)
        self.assertTrue(traces[1].connectgaps)
        self.assertEqual(traces[2].type, "bar")
        self.assertTrue(pd.isna(traces[2].y[0]))
        self.assertEqual(traces[2].y[1], 10.0)
        self.assertEqual(traces[0].x[0].minute, 30)
        self.assertAlmostEqual(traces[3].y[0], 1013.207, places=2)
        self.assertEqual(traces[3].y[1], 1014)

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
        self.assertEqual([row["Source"] for row in rows], ["Form 737", "Imported SYNOP"])
        self.assertEqual(rows[0]["QNH hPa"], "1015.0")
        self.assertEqual(rows[1]["QNH hPa"], "—")
        self.assertEqual(rows[1]["Station pressure hPa"], "850.0")
        self.assertEqual(rows[1]["Sea-level pressure hPa"], "1014.0")
        self.assertEqual(rows[1]["Dewpoint °C"], "12.0")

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
    def test_hydrologist_sidebar_includes_hydromet_and_active_weather(self):
        active, buttons, title = switch_sidebar_nav(
            0, 0, 0, 0, 0, 0, 0,
            {"username": "hydro", "role": "hydrologist"},
            "meteograms",
        )
        self.assertEqual(active, "hydromet")
        self.assertEqual(len(buttons), 2)
        self.assertIn("Hydromet", title)

    @patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="tech-session-store"))
    def test_aviation_role_includes_aviation_and_active_weather(self):
        active, buttons, title = switch_sidebar_nav(
            0, 0, 0, 0, 0, 0, 0,
            {"username": "aviation", "role": "aviation"},
            "meteograms",
        )
        self.assertEqual(active, "aviation")
        self.assertEqual(len(buttons), 2)
        self.assertIn("Aviation", title)

    @patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="tech-session-store"))
    def test_unknown_stored_role_is_restricted_to_default_view(self):
        active, buttons, _title = switch_sidebar_nav(
            0, 0, 0, 0, 0, 0, 0,
            {"username": "unknown", "role": "unexpected"},
            "hydromet",
        )
        self.assertEqual(active, "meteograms")
        self.assertEqual(len(buttons), 1)

    @patch("metos.dashboard.app.ctx", SimpleNamespace(triggered_id="nav-active-weather"))
    def test_active_weather_opens_from_sidebar(self):
        active, _buttons, title = switch_sidebar_nav(
            0, 0, 1, 0, 0, 0, 0, None, "meteograms",
        )
        self.assertEqual(active, "active-weather")
        self.assertIn("Active Weather", title)

    @patch("metos.dashboard.app.render_active_weather", return_value="active weather")
    @patch("metos.dashboard.app.fetch_synop_observations")
    def test_active_weather_tab_loads_all_synop_reports_for_the_date(self, fetch_synop, render):
        fetch_synop.return_value = pd.DataFrame(columns=[
            "icao_code", "wmo_station_id", "observation_time_utc", "raw_synop",
            "temperature_c", "dewpoint_c", "wind_direction_deg", "wind_speed_kt",
            "pressure_hpa", "sea_level_pressure_hpa", "cloud_amount", "present_weather",
            "source",
        ])
        result = render_main_section(
            "active-weather", "HKNC", "ALL", "2026-12-10", 0, "METAR",
        )
        self.assertEqual(result, "active weather")
        fetch_synop.assert_called_once_with("2026-12-10")
        render.assert_called_once()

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
        options, selected = filter_station_dropdown("COASTAL", "HKNW")
        self.assertEqual(selected, options[0]["value"])

    def test_national_synoptic_stations_are_selectable_by_wmo_id(self):
        options, selected = filter_station_dropdown("NATIONAL SYNOPTIC", "63686")
        self.assertIn({"label": "Eldoret (Kapsoya) (63686)", "value": "63686"}, options)
        self.assertEqual(selected, "63686")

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
