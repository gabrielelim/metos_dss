import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import yaml

from metos.ingestion import wis2_synop
from metos.ingestion.pywis_synop import ListenerConfig, StationListener
from metos.ingestion.stations import (
    DASHBOARD_STATIONS,
    FORM_737_STATIONS,
    WIS2_SYNOPTIC_STATIONS,
    station_wmo_id,
)
from test_wis2_synop import bufr_fixture


class PywisListenerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)
        self.config = ListenerConfig(
            "mqtts://everyone:everyone@broker.example:8883",
            ("cache/a/wis2/+/data/core/weather/surface-based-observations/synop/#",),
            1, "wis2globalcache.s3.amazonaws.com", self.path / "reports",
        )
        self.message = SimpleNamespace(
            payload=json.dumps({"links": [{
                "rel": "canonical", "type": "application/bufr",
                "href": "https://wis2globalcache.s3.amazonaws.com/example.bufr4",
            }]}).encode(),
            qos=1, mid=1,
        )
        self.client = MagicMock()
        self.client.ack.return_value = 0

    def test_configuration_rejects_insecure_broker_and_missing_topics(self):
        data = {
            "broker": self.config.broker, "topics": list(self.config.topics), "qos": 1,
            "cache_host": self.config.cache_host, "storage": {"path": str(self.config.storage_path)},
        }
        file = self.path / "config.yml"
        file.write_text(yaml.safe_dump(data))
        self.assertEqual(ListenerConfig.load(file), self.config)
        for field, invalid in (("broker", "mqtt://broker.example:1883"), ("topics", [])):
            invalid_data = {**data, field: invalid}
            file.write_text(yaml.safe_dump(invalid_data))
            with self.assertRaises(ValueError):
                ListenerConfig.load(file)

    def test_every_dashboard_station_is_supported(self):
        for station in FORM_737_STATIONS:
            wmo = f"63{station['wmo'].zfill(3)}"
            sample = bufr_fixture(False, (int(station["wmo"]), 741, 351))
            decoded = wis2_synop.decode_bufr(sample)
            self.assertIn((wmo, station["icao"]), [(record[0], record[1]) for record in decoded])

    def test_national_synoptic_stations_are_supported(self):
        dashboard_wmo_ids = {station_wmo_id(station) for station in DASHBOARD_STATIONS}
        dashboard_icao_by_wmo = {
            station_wmo_id(station): station["icao"] for station in FORM_737_STATIONS
        }
        self.assertLessEqual(set(WIS2_SYNOPTIC_STATIONS), dashboard_wmo_ids)
        for wmo, icao in WIS2_SYNOPTIC_STATIONS.items():
            with self.subTest(wmo=wmo):
                self.assertIn(wmo, wis2_synop.STATIONS)
                self.assertEqual(wis2_synop.STATIONS[wmo], dashboard_icao_by_wmo.get(wmo, icao))
                sample = bufr_fixture(False, (int(wmo[-3:]), 741, 351))
                decoded = wis2_synop.decode_bufr(sample)
                self.assertIn(
                    (wmo, wis2_synop.STATIONS[wmo]),
                    [(record[0], record[1]) for record in decoded],
                )

    def test_wigos_aws_local_identifier_resolves_to_wmo_reference(self):
        values = {
            "wigosIdentifierSeries": 0,
            "wigosIssuerOfIdentifier": 404,
            "wigosIssueNumber": 300,
            "wigosLocalIdentifierCharacter": "392181085AS63660",
        }
        with patch.object(wis2_synop, "_value", side_effect=lambda _handle, key: values.get(key)):
            self.assertEqual(wis2_synop._station_id(object()), "63660")

    @patch("metos.ingestion.wis2_synop.download")
    def test_decode_saves_bufr_and_database_without_replacing_manual_entries(self, download):
        download.return_value = bufr_fixture(False, (791, 741, 351))
        db = self.path / "observations.db"
        connect = lambda: (sqlite3.connect(db), "sqlite")
        with sqlite3.connect(db) as conn:
            conn.execute(wis2_synop.SYNOP_TABLE_SQL)
            conn.execute(
                "INSERT INTO kmd_synop_obs (wmo_station_id, observation_time_utc, temperature_c, source) "
                "VALUES (?, ?, ?, ?)",
                ("63741", "2026-12-06T12:00:00+00:00", 30, "Technologist SYNOP"),
            )
        listener = StationListener(self.config)
        with patch.object(wis2_synop, "get_connection", side_effect=connect):
            listener.on_message(self.client, None, self.message)
            listener.on_message(self.client, None, self.message)
        self.assertEqual(listener.matched, 4)
        self.assertEqual(listener.saved, 2)
        self.assertEqual(len(list(self.config.storage_path.glob("*.bufr4"))), 1)
        self.assertEqual(self.client.ack.call_count, 2)
        with sqlite3.connect(db) as conn:
            rows = conn.execute(
                "SELECT wmo_station_id, icao_code, temperature_c, source FROM kmd_synop_obs "
                "ORDER BY wmo_station_id"
            ).fetchall()
        self.assertEqual(rows[0], ("63741", None, 30, "Technologist SYNOP"))
        self.assertEqual((rows[1][0], rows[1][1], rows[1][3]), ("63791", "HTKJ", "WIS2 BUFR"))

    @patch("metos.ingestion.wis2_synop.download")
    @patch("metos.ingestion.wis2_synop.save_records")
    def test_dry_run_never_saves(self, save, download):
        download.return_value = bufr_fixture(False)
        listener = StationListener(self.config, dry_run=True)
        listener.on_message(self.client, None, self.message)
        self.assertEqual(listener.matched, 2)
        save.assert_not_called()
        self.assertFalse(self.config.storage_path.exists())

    @patch("metos.ingestion.wis2_synop.download")
    def test_storage_errors_are_not_acknowledged(self, download):
        download.return_value = bufr_fixture(False)
        self.config.storage_path.write_text("not a directory")
        with self.assertRaises(OSError):
            StationListener(self.config).on_message(self.client, None, self.message)
        self.client.ack.assert_not_called()

    @patch("metos.ingestion.wis2_synop.download")
    def test_text_notification_is_saved_as_fm12(self, download):
        download.return_value = b"AAXX 05124 63741 42580 50906 10206 20140 38257 40149 84201="
        self.message.payload = json.dumps({
            "properties": {"datetime": "2026-12-05T12:00:00Z"},
            "links": [{
                "rel": "canonical", "type": "text/plain",
                "href": "https://wis2globalcache.s3.amazonaws.com/report.txt",
            }],
        }).encode()
        listener = StationListener(self.config)
        with patch.object(wis2_synop, "get_connection",
                          side_effect=lambda: (sqlite3.connect(self.path / "obs.db"), "sqlite")):
            listener.on_message(self.client, None, self.message)
        self.assertEqual((listener.notifications, listener.matched, listener.saved), (1, 1, 1))
        self.assertEqual(len(list(self.config.storage_path.glob("*.txt"))), 1)
        self.client.ack.assert_called_once_with(1, 1)
        with sqlite3.connect(self.path / "obs.db") as conn:
            self.assertEqual(conn.execute(
                "SELECT icao_code, temperature_c, source FROM kmd_synop_obs"
            ).fetchone(), ("HKNC", 20.6, "WIS2 FM-12"))

    @patch("metos.ingestion.wis2_synop.download")
    def test_invalid_fm12_timestamp_is_logged_and_acknowledged(self, download):
        download.return_value = b"AAXX 05124 63741 42580 50906 10206 20140 38257 40149 84201="
        self.message.payload = json.dumps({"links": [{
            "rel": "canonical", "type": "text/plain",
            "href": "https://wis2globalcache.s3.amazonaws.com/report.txt",
        }]}).encode()
        listener = StationListener(self.config)
        with self.assertLogs("metos.ingestion.wis2_synop", level="WARNING"):
            listener.on_message(self.client, None, self.message)
        self.assertEqual((listener.matched, listener.saved), (0, 0))
        self.client.ack.assert_called_once_with(1, 1)

    def test_listener_subscribes_and_requires_confirmation(self):
        wrapper = MagicMock()
        callbacks = {}
        wrapper.bind.side_effect = lambda name, callback: callbacks.update({name: callback})
        wrapper.conn.subscribe.return_value = (0, 7)
        wrapper.conn.loop.side_effect = lambda timeout: (
            callbacks["on_connect"](wrapper.conn, None, None, SimpleNamespace(is_failure=False), None),
            callbacks["on_subscribe"](wrapper.conn, None, 7, [SimpleNamespace(is_failure=False)], None),
            0,
        )[-1]
        make_client = MagicMock(return_value=wrapper)
        with patch("metos.ingestion.pywis_synop.time.monotonic", side_effect=[0, 0, 2]):
            StationListener(self.config, dry_run=True).run(1, client_factory=make_client)
        self.assertTrue(make_client.call_args.args[1]["verify_certs"])
        wrapper.conn.manual_ack_set.assert_called_once_with(True)
        wrapper.conn.subscribe.assert_called_once_with(self.config.topics[0], qos=1)
        wrapper.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
