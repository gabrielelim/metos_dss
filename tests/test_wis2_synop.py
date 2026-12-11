import base64
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import eccodes

from metos.ingestion import storage, wis2_pending, wis2_synop
from metos.ingestion.stations import FORM_737_STATIONS


def bufr_fixture(compressed, station_numbers=(740, 741, 351)):
    handle = eccodes.codes_bufr_new_from_samples("BUFR4")
    try:
        eccodes.codes_set(handle, "numberOfSubsets", 3)
        eccodes.codes_set(handle, "compressedData", int(compressed))
        eccodes.codes_set_array(
            handle, "unexpandedDescriptors",
            [1001, 1002, 4001, 4002, 4003, 4004, 4005, 12101, 12103, 11001, 11002, 10004, 10051],
        )
        values = {
            "blockNumber": [63, 63, 60],
            "stationNumber": list(station_numbers),
            "year": [2026, 2026, 2026],
            "month": [12, 12, 12],
            "day": [6, 6, 6],
            "hour": [12, 12, 12],
            "minute": [0, 0, 0],
            "airTemperature": [297.15, 295.15, 288.15],
            "dewpointTemperature": [287.15, 285.15, 280.15],
            "windDirection": [180, 90, 0],
            "windSpeed": [5, 2, 1],
            "nonCoordinatePressure": [90000, 91000, 92000],
            "pressureReducedToMeanSeaLevel": [101200, 101000, 102000],
        }
        for key, items in values.items():
            if compressed:
                eccodes.codes_set_array(handle, key, items)
            else:
                for index, item in enumerate(items, 1):
                    eccodes.codes_set(handle, f"#{index}#{key}", item)
        eccodes.codes_set(handle, "pack", 1)
        return eccodes.codes_get_message(handle)
    finally:
        eccodes.codes_release(handle)


class Wis2SynopTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        env = patch.dict("os.environ", {"METOS_WIS2_PENDING_PATH": str(Path(directory.name) / "pending.db")})
        env.start()
        self.addCleanup(env.stop)

    def test_pending_queue_survives_failed_save_and_preserves_newer_updates(self):
        record = wis2_synop.decode_bufr(bufr_fixture(False))[0]
        wis2_pending.enqueue([record], record_detections=True)
        def fail_save(_records, *, record_detections):
            raise sqlite3.OperationalError("database unavailable")
        with self.assertRaises(wis2_pending.PendingSaveError):
            wis2_pending.retry(fail_save)
        self.assertEqual(wis2_pending.pending_records()[0][-1], record)

        replacement = list(record)
        replacement[3] = 27.0
        def save_while_updated(_records, *, record_detections):
            self.assertTrue(record_detections)
            wis2_pending.enqueue([tuple(replacement)], record_detections=True)
            return 1
        wis2_pending.retry(save_while_updated)
        self.assertEqual(wis2_pending.pending_records()[0][-1], tuple(replacement))
        wis2_pending.retry(lambda records, *, record_detections: len(records))
        self.assertEqual(wis2_pending.pending_records(), [])

    def test_listener_acknowledges_durable_queue_when_save_is_delayed(self):
        record = wis2_synop.decode_bufr(bufr_fixture(False))[0]
        client = MagicMock()
        client.ack.return_value = wis2_synop.mqtt.MQTT_ERR_SUCCESS
        message = SimpleNamespace(payload=b"notification", qos=1, mid=1, topic="test")
        def loop(timeout):
            client.on_subscribe(client, None, 1, [MagicMock(is_failure=False)], None)
            client.on_message(client, None, message)
            return wis2_synop.mqtt.MQTT_ERR_SUCCESS
        client.loop.side_effect = loop
        with patch.object(wis2_synop.mqtt, "Client", return_value=client), \
             patch.object(wis2_synop.time, "monotonic", side_effect=[0, 0, 0, 301]), \
             patch.object(wis2_synop, "notification_source", return_value=("bufr", b"x", None, None)), \
             patch.object(wis2_synop, "decode_notification_data", return_value=[record]), \
             patch.object(wis2_synop, "save_records", side_effect=sqlite3.OperationalError("offline")):
            wis2_synop.run("broker", wis2_synop.DEFAULT_CACHE_HOST, "client", duration_seconds=300)
        client.ack.assert_called_once_with(1, 1)
        self.assertEqual(wis2_pending.pending_records()[0][-1], record)

    def test_listener_does_not_acknowledge_when_cache_write_fails(self):
        record = wis2_synop.decode_bufr(bufr_fixture(False))[0]
        client = MagicMock()
        message = SimpleNamespace(payload=b"notification", qos=1, mid=1, topic="test")
        def loop(timeout):
            client.on_subscribe(client, None, 1, [MagicMock(is_failure=False)], None)
            client.on_message(client, None, message)
            return wis2_synop.mqtt.MQTT_ERR_SUCCESS
        client.loop.side_effect = loop
        with patch.object(wis2_synop.mqtt, "Client", return_value=client), \
             patch.object(wis2_synop.time, "monotonic", side_effect=[0, 0, 0]), \
             patch.object(wis2_synop, "notification_source", return_value=("bufr", b"x", None, None)), \
             patch.object(wis2_synop, "decode_notification_data", return_value=[record]), \
             patch.object(wis2_pending, "enqueue", side_effect=sqlite3.OperationalError("disk full")):
            with self.assertRaises(sqlite3.OperationalError):
                wis2_synop.run("broker", wis2_synop.DEFAULT_CACHE_HOST, "client", duration_seconds=300)
        client.ack.assert_not_called()

    @patch.object(wis2_synop, "fetch_wis2_save_status")
    def test_save_status_staleness_controls_automatic_listener_retry(self, fetch_status):
        now = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
        fetch_status.return_value = None
        self.assertTrue(wis2_synop.save_status_is_stale(5, now=now))
        fetch_status.return_value = (
            (now - timedelta(minutes=4, seconds=59)).isoformat(), 1
        )
        self.assertFalse(wis2_synop.save_status_is_stale(5, now=now))
        fetch_status.return_value = ((now - timedelta(minutes=5)).isoformat(), 1)
        self.assertTrue(wis2_synop.save_status_is_stale(5, now=now))
        fetch_status.return_value = ("2026-12-10T11:55:00", 1)
        with self.assertRaisesRegex(ValueError, "timezone"):
            wis2_synop.save_status_is_stale(5, now=now)
        with self.assertRaisesRegex(ValueError, "positive"):
            wis2_synop.save_status_is_stale(0, now=now)

    @patch.object(wis2_synop, "run")
    @patch.object(wis2_synop, "save_status_is_stale", return_value=False)
    def test_scheduled_retry_skips_listener_when_database_save_is_recent(self, stale, run):
        argv = [
            "wis2_synop", "--duration-seconds", "300", "--watchdog",
            "--only-if-save-stale-minutes", "5",
        ]
        with patch.object(sys, "argv", argv):
            wis2_synop.main()
        stale.assert_called_once_with(5)
        run.assert_not_called()

    def test_fm12_decodes_all_dashboard_stations(self):
        bulletin = "AAXX 10094 " + "".join(
            f"63{station['wmo'].zfill(3)} 42580 50906 10206 20140 38257 40149 84201="
            for station in FORM_737_STATIONS
        )
        records = wis2_synop.decode_fm12(bulletin.encode(), "2026-12-10T09:00:00Z")
        self.assertCountEqual(
            [(record[0], record[1]) for record in records],
            [(f"63{station['wmo'].zfill(3)}", station["icao"]) for station in FORM_737_STATIONS],
        )

    def test_inline_fm12_multistation_and_previous_day(self):
        bulletin = (
            b"SMKE01 HKNA 312300\nAAXX 31234 63741 42580 50906 10206 20140 38257 40149 84201="
            b"63740 42580 50906 10206 20140 38257 40149 84201="
            b"99999 42580 50906 10206 20140 38257 40149 84201="
        )
        payload = json.dumps({"properties": {
            "datetime": "2027-01-01T00:05:00Z",
            "content": {"value": base64.b64encode(bulletin).decode()},
        }})
        kind, data, url, timestamp = wis2_synop.notification_source(
            payload, wis2_synop.DEFAULT_CACHE_HOST
        )
        self.assertEqual((kind, url), ("fm12", None))
        records = wis2_synop.decode_fm12(data, timestamp)
        self.assertEqual([row[:3] for row in records], [
            ("63741", "HKNC", "2026-12-31T23:00:00+00:00"),
            ("63740", "HKNA", "2026-12-31T23:00:00+00:00"),
        ])
        self.assertEqual((records[0][3], records[0][4], records[0][-1]), (20.6, 14.0, "WIS2 FM-12"))
        self.assertTrue(records[0][-2].startswith("AAXX 31234 63741"))

    def test_national_station_without_icao_decodes_fm12(self):
        bulletin = b"AAXX 06124 63686 42580 50906 10206 20140 38257 40149 84201="
        records = wis2_synop.decode_fm12(bulletin, "2026-12-06T12:00:00Z")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0][:3], ("63686", None, "2026-12-06T12:00:00+00:00"))

    def test_fm12_requires_unambiguous_datetime_and_trusted_links(self):
        bulletin = b"AAXX 05124 63741 42580 50906 10206 20140 38257 40149 84201="
        with self.assertRaises(TypeError):
            wis2_synop.decode_fm12(bulletin, None)
        for timestamp in ("2026-12-05T12:00:00", "not a date"):
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                wis2_synop.decode_fm12(bulletin, timestamp)
        self.assertEqual(wis2_synop.decode_fm12(bulletin, "2026-12-08T12:00:00Z"), [])
        payload = json.dumps({
            "properties": {"datetime": "2026-12-05T12:00:00Z"},
            "links": [{"rel": "canonical", "type": "text/plain", "href": "https://example.org/a"}],
        })
        with self.assertRaises(ValueError):
            wis2_synop.notification_source(payload, wis2_synop.DEFAULT_CACHE_HOST)
        with self.assertRaises(ValueError):
            wis2_synop.notification_source(
                json.dumps({"properties": {"content": {"value": "!!"}}}),
                wis2_synop.DEFAULT_CACHE_HOST,
            )
        with patch.object(wis2_synop, "MAX_FILE_BYTES", 3), self.assertRaises(ValueError):
            wis2_synop.notification_source(
                json.dumps({"properties": {"content": {"value": "AAAAAA=="}}}),
                wis2_synop.DEFAULT_CACHE_HOST,
            )

    def test_empty_inline_content_falls_back_to_bufr_link(self):
        url = f"https://{wis2_synop.DEFAULT_CACHE_HOST}/report.bufr4"
        payload = json.dumps({
            "properties": {"content": {}},
            "links": [{"rel": "canonical", "type": "application/bufr", "href": url}],
        })
        self.assertEqual(
            wis2_synop.notification_source(payload, wis2_synop.DEFAULT_CACHE_HOST),
            ("bufr", None, url, None),
        )

    def test_listener_saves_fm12_without_overwriting_manual_synop(self):
        payload = json.dumps({
            "properties": {"datetime": "2026-12-05T12:00:00Z"},
            "links": [{
                "rel": "canonical", "type": "text/plain",
                "href": f"https://{wis2_synop.DEFAULT_CACHE_HOST}/report.txt",
            }],
        }).encode()
        bulletin = (
            b"AAXX 05124 63741 42580 50906 10206 20140 38257 40149 84201="
            b"63740 42580 50906 10206 20140 38257 40149 84201="
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            with sqlite3.connect(path) as conn:
                conn.execute(wis2_synop.SYNOP_TABLE_SQL)
                conn.execute(
                    "INSERT INTO kmd_synop_obs (wmo_station_id, observation_time_utc, temperature_c, source) "
                    "VALUES (?, ?, ?, ?)",
                    ("63741", "2026-12-05T12:00:00+00:00", 30, "Technologist SYNOP"),
                )
            client = MagicMock()
            client.ack.return_value = wis2_synop.mqtt.MQTT_ERR_SUCCESS
            message = SimpleNamespace(payload=payload, qos=1, mid=1, topic="test")
            def loop(timeout):
                client.on_subscribe(client, None, 1, [MagicMock(is_failure=False)], None)
                client.on_message(client, None, message)
                return wis2_synop.mqtt.MQTT_ERR_SUCCESS
            client.loop.side_effect = loop
            with patch.object(wis2_synop.mqtt, "Client", return_value=client), \
                 patch.object(wis2_synop.time, "monotonic", side_effect=[0, 0, 0, 301]), \
                 patch.object(wis2_synop, "download", return_value=bulletin), \
                 patch.object(wis2_synop, "get_connection",
                              side_effect=lambda: (sqlite3.connect(path), "sqlite")), \
                 patch.object(storage, "get_connection",
                              side_effect=lambda: (sqlite3.connect(path), "sqlite")):
                wis2_synop.run(
                    "broker", wis2_synop.DEFAULT_CACHE_HOST, "client",
                    duration_seconds=300, watchdog=True,
                )
            client.ack.assert_called_once_with(1, 1)
            with sqlite3.connect(path) as conn:
                rows = conn.execute(
                    "SELECT wmo_station_id, temperature_c, source FROM kmd_synop_obs ORDER BY wmo_station_id"
                ).fetchall()
                detected = conn.execute(
                    "SELECT wmo_station_id FROM wis2_detections ORDER BY id"
                ).fetchall()
                status = conn.execute("SELECT state FROM wis2_watchdog").fetchone()
            self.assertEqual(rows, [("63740", 20.6, "WIS2 FM-12"), ("63741", 30, "Technologist SYNOP")])
            self.assertEqual(detected, [("63741",), ("63740",)])
            self.assertEqual(status, ("finished",))

    def test_dashboard_tanzania_station_is_imported(self):
        records = wis2_synop.decode_bufr(bufr_fixture(False, (791, 741, 351)))
        self.assertEqual(records[0][:3], ("63791", "HTKJ", "2026-12-06T12:00:00+00:00"))

    def test_multi_subset_compressed_and_uncompressed(self):
        for compressed in (False, True):
            with self.subTest(compressed=compressed):
                records = wis2_synop.decode_bufr(bufr_fixture(compressed))
                self.assertEqual([row[:3] for row in records], [
                    ("63740", "HKNA", "2026-12-06T12:00:00+00:00"),
                    ("63741", "HKNC", "2026-12-06T12:00:00+00:00"),
                ])
                self.assertAlmostEqual(records[0][3], 24)
                self.assertAlmostEqual(records[0][4], 14)
                self.assertAlmostEqual(records[0][6], 9.71922246)
                self.assertEqual(records[0][7:9], (900, 1012))
                self.assertEqual(records[0][-1], "WIS2 BUFR")

    def test_wigos_identifier_and_missing_values(self):
        handle = eccodes.codes_bufr_new_from_samples("BUFR4")
        try:
            eccodes.codes_set(handle, "masterTablesVersionNumber", 35)
            eccodes.codes_set_array(
                handle, "unexpandedDescriptors",
                [1125, 1126, 1127, 1128, 4001, 4002, 4003, 4004, 4005, 12101],
            )
            for key, value in {
                "wigosIdentifierSeries": 0, "wigosIssuerOfIdentifier": 20000,
                "wigosIssueNumber": 0, "wigosLocalIdentifierCharacter": "63740",
                "year": 2026, "month": 6, "day": 6, "hour": 12, "minute": 0,
            }.items():
                eccodes.codes_set(handle, key, value)
            eccodes.codes_set(handle, "pack", 1)
            data = eccodes.codes_get_message(handle)
        finally:
            eccodes.codes_release(handle)
        records = wis2_synop.decode_bufr(data)
        self.assertEqual(records[0][:3], ("63740", "HKNA", "2026-06-06T12:00:00+00:00"))
        self.assertIsNone(records[0][3])

    def test_store_and_reimport_updates_same_report(self):
        records = wis2_synop.decode_bufr(bufr_fixture(False))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            with patch.object(wis2_synop, "get_connection",
                              side_effect=connect), \
                 patch.object(storage, "get_connection", side_effect=connect):
                wis2_synop.save_records(records)
                replacement = list(records[0])
                replacement[3] = 25.0
                wis2_synop.save_records([tuple(replacement)])
                observations = storage.fetch_date_observations("2026-12-06")
            with sqlite3.connect(path) as conn:
                rows = conn.execute(
                    "SELECT wmo_station_id, temperature_c, source FROM kmd_synop_obs "
                    "ORDER BY wmo_station_id"
                ).fetchall()
            self.assertEqual(
                observations[["icao_code", "temp_dry_c", "source"]].values.tolist(),
                [["HKNA", 25.0, "WIS2 BUFR"], ["HKNC", records[1][3], "WIS2 BUFR"]],
            )
            self.assertEqual(rows, [("63740", 25, "WIS2 BUFR"),
                                    ("63741", records[1][3], "WIS2 BUFR")])

    def test_wis2_projection_does_not_replace_form737_observation(self):
        records = wis2_synop.decode_bufr(bufr_fixture(False))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            with patch.object(wis2_synop, "get_connection", side_effect=connect), \
                 patch.object(storage, "get_connection", side_effect=connect):
                storage.save_observation({
                    "obs_date": "2026-12-06", "obs_hour_utc": "1200", "icao_code": "HKNA",
                    "temp_dry_c": 30, "present_wx_code": "RA",
                })
                wis2_synop.save_records([records[0]])
                observation = storage.fetch_date_observations("2026-12-06")
            row = observation.loc[observation["icao_code"] == "HKNA"].iloc[0]
            self.assertEqual((row["temp_dry_c"], row["source"]), (30, "Form 737"))

    def test_station_without_icao_does_not_block_saves_or_daily_backfill(self):
        records = wis2_synop.decode_bufr(bufr_fixture(False, (686, 741, 351)))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            with patch.object(wis2_synop, "get_connection", side_effect=connect), \
                 patch.object(storage, "get_connection", side_effect=connect):
                self.assertEqual(wis2_synop.save_records(records), 2)
                observations = storage.fetch_date_observations("2026-12-06")
                self.assertEqual(set(observations["icao_code"]), {"63686", "HKNC"})
                with sqlite3.connect(path) as conn:
                    conn.execute("DELETE FROM kmd_meteogram_obs")
                observations = storage.fetch_date_observations("2026-12-06")
                self.assertEqual(set(observations["icao_code"]), {"63686", "HKNC"})

    def test_save_status_tracks_only_successful_database_writes(self):
        records = wis2_synop.decode_bufr(bufr_fixture(False))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            with patch.object(wis2_synop, "get_connection", side_effect=connect), \
                 patch.object(storage, "get_connection", side_effect=connect):
                self.assertIsNone(storage.fetch_wis2_save_status())
                self.assertEqual(wis2_synop.save_records(records), 2)
                saved_at, count = storage.fetch_wis2_save_status()
                self.assertTrue(saved_at.endswith("+00:00"))
                self.assertEqual(count, 2)
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        "UPDATE kmd_synop_obs SET source = 'Technologist SYNOP' WHERE wmo_station_id = ?",
                        (records[0][0],),
                    )
                self.assertEqual(wis2_synop.save_records([records[0]]), 0)
                self.assertEqual(storage.fetch_wis2_save_status(), (saved_at, count))
                self.assertEqual(wis2_synop.save_records([records[1]]), 1)
                self.assertEqual(storage.fetch_wis2_save_status()[1], 1)

    def test_station_status_records_only_stations_saved_by_wis2(self):
        records = wis2_synop.decode_bufr(bufr_fixture(False))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            with patch.object(wis2_synop, "get_connection", side_effect=connect), \
                 patch.object(storage, "get_connection", side_effect=connect):
                self.assertEqual(storage.fetch_wis2_station_status(), [])
                wis2_synop.save_records([records[0]])
                (first,) = storage.fetch_wis2_station_status()
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        "UPDATE kmd_synop_obs SET source = 'Technologist SYNOP' WHERE wmo_station_id = ?",
                        (records[0][0],),
                    )
                wis2_synop.save_records([records[0], records[1]])
                rows = storage.fetch_wis2_station_status()
            self.assertEqual(rows[0], first)
            self.assertEqual([row[0] for row in rows], [records[0][0], records[1][0]])
            self.assertTrue(rows[1][3].endswith("+00:00"))

    def test_status_failure_rolls_back_observation(self):
        records = wis2_synop.decode_bufr(bufr_fixture(False))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            with sqlite3.connect(path) as conn:
                conn.execute(storage.WIS2_SAVE_STATUS_TABLE_SQL)
                conn.execute("""
                    CREATE TRIGGER reject_status BEFORE INSERT ON wis2_save_status
                    BEGIN SELECT RAISE(ABORT, 'status failed'); END
                """)
            with patch.object(wis2_synop, "get_connection",
                              side_effect=lambda: (sqlite3.connect(path), "sqlite")):
                with self.assertRaises(sqlite3.IntegrityError):
                    wis2_synop.save_records(records)
            with sqlite3.connect(path) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM kmd_synop_obs").fetchone()[0], 0)

    def test_watchdog_records_every_detection_even_if_technologist_report_is_preserved(self):
        records = wis2_synop.decode_bufr(bufr_fixture(False))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            with patch.object(wis2_synop, "get_connection", side_effect=connect), \
                 patch.object(storage, "get_connection", side_effect=connect):
                wis2_synop.update_watchdog("listening")
                self.assertEqual(storage.fetch_wis2_watchdog()[0], "listening")
                with sqlite3.connect(path) as conn:
                    conn.execute("UPDATE wis2_watchdog SET state = 'stale' WHERE id = 1")
                wis2_synop.save_records(records, record_detections=True)
                self.assertEqual(storage.fetch_wis2_watchdog()[0], "listening")
                with sqlite3.connect(path) as conn:
                    conn.execute(
                        "UPDATE kmd_synop_obs SET source = 'Technologist SYNOP' WHERE wmo_station_id = ?",
                        (records[0][0],),
                    )
                self.assertEqual(wis2_synop.save_records([records[0]], record_detections=True), 0)
                detections = storage.fetch_wis2_detections(0)
                self.assertEqual([row[0] for row in detections], [1, 2, 3])
                self.assertEqual([row[2] for row in detections], ["63740", "63741", "63740"])
                self.assertEqual([row[0] for row in storage.fetch_wis2_detections(1, 1)], [2])
            with sqlite3.connect(path) as conn:
                self.assertEqual(conn.execute(
                    "SELECT source FROM kmd_synop_obs WHERE wmo_station_id = '63740'"
                ).fetchone()[0], "Technologist SYNOP")

    def test_watchdog_is_marked_stale_after_five_minutes_without_a_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            connect = lambda: (sqlite3.connect(path), "sqlite")
            last_save = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
            with sqlite3.connect(path) as conn:
                conn.execute(storage.WIS2_WATCHDOG_TABLE_SQL)
                conn.execute(storage.WIS2_SAVE_STATUS_TABLE_SQL)
                conn.execute(
                    "INSERT INTO wis2_watchdog (id, state, updated_at_utc) VALUES (1, ?, ?)",
                    ("finished", last_save.isoformat()),
                )
                conn.execute(
                    "INSERT INTO wis2_save_status (id, saved_at_utc, observation_count) "
                    "VALUES (1, ?, 1)",
                    (last_save.isoformat(),),
                )

            with patch.object(storage, "get_connection", side_effect=connect):
                still_active = storage.refresh_wis2_watchdog(
                    now=last_save + timedelta(minutes=4, seconds=59)
                )
                self.assertEqual(still_active[0], "finished")
                stale = storage.refresh_wis2_watchdog(
                    now=last_save + timedelta(minutes=5)
                )
                self.assertEqual(stale[0], "stale")
                self.assertEqual(storage.fetch_wis2_watchdog()[0], "stale")

    def test_watchdog_detection_failure_rolls_back_batch(self):
        records = wis2_synop.decode_bufr(bufr_fixture(False))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.db"
            with sqlite3.connect(path) as conn:
                conn.execute(storage.WIS2_DETECTIONS_TABLE_SQL)
                conn.execute("""
                    CREATE TRIGGER reject_detection BEFORE INSERT ON wis2_detections
                    BEGIN SELECT RAISE(ABORT, 'detection failed'); END
                """)
            with patch.object(wis2_synop, "get_connection",
                              side_effect=lambda: (sqlite3.connect(path), "sqlite")):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "detection failed"):
                    wis2_synop.save_records(records, record_detections=True)
            with sqlite3.connect(path) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM wis2_detections").fetchone()[0], 0)

    def test_only_trusted_https_canonical_bufr_links_are_followed(self):
        def payload(url, content_type="application/bufr"):
            return json.dumps({"links": [{"rel": "canonical", "href": url, "type": content_type}]})

        host = wis2_synop.DEFAULT_CACHE_HOST
        url = f"https://{host}/example.bufr4"
        self.assertEqual(wis2_synop.notification_url(payload(url), host), url)
        self.assertIsNone(wis2_synop.notification_url(payload(url, "application/json"), host))
        for url in (f"http://{host}/file", f"https://{host}.example.org/file",
                    f"https://user@{host}/file", f"https://{host}:444/file"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                wis2_synop.notification_url(payload(url), host)

    def test_trusted_wis2_update_link_is_accepted(self):
        url = f"https://{wis2_synop.DEFAULT_CACHE_HOST}/corrected.bufr4"
        def payload(href):
            return json.dumps({"links": [{"rel": "update", "href": href, "type": "application/bufr"}]})
        self.assertEqual(wis2_synop.notification_url(payload(url), wis2_synop.DEFAULT_CACHE_HOST), url)
        with self.assertRaises(ValueError):
            wis2_synop.notification_url(payload("https://example.org/corrected.bufr4"), wis2_synop.DEFAULT_CACHE_HOST)

    def test_rejects_non_bufr(self):
        with self.assertRaises(ValueError):
            wis2_synop.decode_bufr(b"not a report")

    def test_timed_listener_stops_after_subscription(self):
        client = MagicMock()
        client.loop.return_value = wis2_synop.mqtt.MQTT_ERR_SUCCESS

        def loop(timeout):
            client.on_subscribe(client, None, 1, [MagicMock(is_failure=False)], None)
            return wis2_synop.mqtt.MQTT_ERR_SUCCESS

        client.loop.side_effect = loop
        with patch.object(wis2_synop.mqtt, "Client", return_value=client), \
             patch.object(wis2_synop.time, "monotonic", side_effect=[0, 0, 0, 301]):
            wis2_synop.run("broker", "cache", "client", duration_seconds=300)
        client.connect.assert_called_once_with("broker", 8883, keepalive=60)
        client.disconnect.assert_called_once()

    def test_timed_listener_fails_if_subscription_not_confirmed(self):
        client = MagicMock()
        client.loop.return_value = wis2_synop.mqtt.MQTT_ERR_SUCCESS
        with patch.object(wis2_synop.mqtt, "Client", return_value=client), \
             patch.object(wis2_synop.time, "monotonic", side_effect=[0, 0, 0, 301]):
            with self.assertRaisesRegex(RuntimeError, "subscription was not confirmed"):
                wis2_synop.run("broker", "cache", "client", duration_seconds=300)
        client.disconnect.assert_called_once()

    def test_watchdog_reports_subscription_and_completion_or_failure(self):
        client = MagicMock()
        client.loop.return_value = wis2_synop.mqtt.MQTT_ERR_SUCCESS

        def loop(timeout):
            client.on_subscribe(client, None, 1, [MagicMock(is_failure=False)], None)
            return wis2_synop.mqtt.MQTT_ERR_SUCCESS

        client.loop.side_effect = loop
        with patch.object(wis2_synop.mqtt, "Client", return_value=client), \
             patch.object(wis2_synop, "update_watchdog") as status, \
             patch.object(wis2_synop.time, "monotonic", side_effect=[0, 0, 0, 301]):
            wis2_synop.run("broker", "cache", "client", duration_seconds=300, watchdog=True)
            self.assertEqual([call.args[0] for call in status.call_args_list],
                             ["starting", "listening", "finished"])
        client.connect.side_effect = OSError("unreachable")
        with patch.object(wis2_synop.mqtt, "Client", return_value=client), \
             patch.object(wis2_synop, "update_watchdog") as status:
            with self.assertRaisesRegex(OSError, "unreachable"):
                wis2_synop.run("broker", "cache", "client", duration_seconds=300, watchdog=True)
            self.assertEqual([call.args[0] for call in status.call_args_list], ["starting", "failed"])


if __name__ == "__main__":
    unittest.main()
