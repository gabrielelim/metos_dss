"""Continuously import dashboard stations' WIS2 SYNOP observations."""

import argparse
import base64
import binascii
import json
import logging
import re
import ssl
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import eccodes
import paho.mqtt.client as mqtt

from metos.ingestion import wis2_pending
from metos.ingestion.stations import DASHBOARD_STATIONS, FORM_737_STATIONS, WIS2_SYNOPTIC_STATIONS
from metos.ingestion.storage import (
    SYNOP_TABLE_SQL,
    WIS2_DETECTIONS_TABLE_SQL,
    WIS2_SAVE_STATUS_TABLE_SQL,
    WIS2_STATION_STATUS_TABLE_SQL,
    WIS2_WATCHDOG_TABLE_SQL,
    fetch_wis2_save_status,
    get_connection,
    save_wis2_observations,
)
from metos.ingestion.synop_decoder import SynopDecoder

LOG = logging.getLogger(__name__)
TOPIC = "cache/a/wis2/+/data/core/weather/surface-based-observations/synop/#"
MAX_FILE_BYTES = 10 * 1024 * 1024
DEFAULT_CACHE_HOST = "wis2globalcache.s3.amazonaws.com"
DEFAULT_BROKER = "wis2cache.globaldata.nws.noaa.gov"
STATIONS = {
    f"63{station['wmo'].zfill(3)}": station["icao"]
    for station in FORM_737_STATIONS
}
# Form 737 identifiers remain canonical where a national SYNOP entry overlaps.
for station_id in WIS2_SYNOPTIC_STATIONS:
    STATIONS.setdefault(station_id, WIS2_SYNOPTIC_STATIONS[station_id])


def save_status_is_stale(max_age_minutes, *, now=None):
    """Return whether no WIS2 database save occurred within the given interval."""
    if max_age_minutes <= 0:
        raise ValueError("Maximum save age must be positive")
    status = fetch_wis2_save_status()
    if status is None:
        return True
    saved_at = datetime.fromisoformat(status[0])
    now = now or datetime.now(timezone.utc)
    if saved_at.utcoffset() is None or now.utcoffset() is None:
        raise ValueError("WIS2 save and comparison timestamps must include a timezone")
    age = now.astimezone(timezone.utc) - saved_at.astimezone(timezone.utc)
    return age >= timedelta(minutes=max_age_minutes)


def _value(handle, *keys):
    for key in keys:
        if eccodes.codes_is_defined(handle, key) and not eccodes.codes_is_missing(handle, key):
            return eccodes.codes_get(handle, key)
    return None


def _station_id(handle):
    block = _value(handle, "blockNumber")
    station = _value(handle, "stationNumber")
    if block is not None and station is not None:
        return f"{block:02d}{station:03d}"
    series = _value(handle, "wigosIdentifierSeries")
    issuer = _value(handle, "wigosIssuerOfIdentifier")
    issue = _value(handle, "wigosIssueNumber")
    local = _value(handle, "wigosLocalIdentifierCharacter")
    if series == 0 and issuer in (20000, 404) and issue in (0, 300) and local:
        match = re.search(r"(\d{5})$", str(local).strip())
        if match:
            return match.group(1)
    return None


def _record(handle):
    station_id = _station_id(handle)
    if station_id not in STATIONS:
        return None
    parts = [_value(handle, key) for key in ("year", "month", "day", "hour", "minute")]
    if any(part is None for part in parts):
        raise ValueError(f"Missing observation time for station {station_id}")
    observed = datetime(*parts, tzinfo=timezone.utc)
    temperature = _value(handle, "airTemperatureAt2M", "airTemperature")
    dewpoint = _value(handle, "dewpointTemperatureAt2M", "dewpointTemperature")
    speed = _value(handle, "windSpeed")
    pressure = _value(handle, "nonCoordinatePressure")
    sea_pressure = _value(handle, "pressureReducedToMeanSeaLevel")
    cloud = _value(handle, "cloudCoverTotal")
    weather = _value(handle, "presentWeather")
    return (
        station_id, STATIONS[station_id], observed.isoformat(),
        temperature - 273.15 if temperature is not None else None,
        dewpoint - 273.15 if dewpoint is not None else None,
        _value(handle, "windDirection"),
        speed * 1.943844492 if speed is not None else None,
        pressure / 100 if pressure is not None else None,
        sea_pressure / 100 if sea_pressure is not None else None,
        f"{cloud}%" if cloud is not None else None,
        str(weather) if weather is not None else None,
        None, None, "WIS2 BUFR",
    )


def decode_bufr(data):
    if b"BUFR" not in data:
        raise ValueError("Downloaded content is not a BUFR file")
    records = []
    messages = 0
    with tempfile.TemporaryFile() as stream:
        stream.write(data)
        stream.seek(0)
        while True:
            handle = eccodes.codes_bufr_new_from_file(stream)
            if handle is None:
                break
            messages += 1
            try:
                count = eccodes.codes_get(handle, "numberOfSubsets")
                for subset in range(1, count + 1):
                    clone = eccodes.codes_clone(handle)
                    try:
                        eccodes.codes_set(clone, "unpack", 1)
                        eccodes.codes_set(clone, "extractSubset", subset)
                        eccodes.codes_set(clone, "doExtractSubsets", 1)
                        single = eccodes.codes_new_from_message(eccodes.codes_get_message(clone))
                        try:
                            eccodes.codes_set(single, "unpack", 1)
                            record = _record(single)
                            if record is not None:
                                records.append(record)
                        finally:
                            eccodes.codes_release(single)
                    finally:
                        eccodes.codes_release(clone)
            finally:
                eccodes.codes_release(handle)
    if not messages:
        raise ValueError("Downloaded content contains no valid BUFR messages")
    return records


def update_watchdog(state):
    """Record the scheduled subscriber's last known state."""
    conn, dialect = get_connection()
    ph = "%s" if dialect == "postgres" else "?"
    try:
        with conn:
            cursor = conn.cursor()
            cursor.execute(WIS2_WATCHDOG_TABLE_SQL)
            cursor.execute(
                f"""INSERT INTO wis2_watchdog (id, state, updated_at_utc)
                    VALUES (1, {ph}, {ph})
                    ON CONFLICT (id) DO UPDATE SET
                        state = EXCLUDED.state, updated_at_utc = EXCLUDED.updated_at_utc""",
                (state, datetime.now(timezone.utc).isoformat()),
            )
    finally:
        conn.close()


def save_records(records, *, record_detections=False):
    if not records:
        return 0
    conn, dialect = get_connection()
    try:
        placeholder = "%s" if dialect == "postgres" else "?"
        placeholders = ",".join([placeholder] * 14)
        with conn:
            cursor = conn.cursor()
            if record_detections:
                detected_at = datetime.now(timezone.utc).isoformat()
                cursor.execute(WIS2_WATCHDOG_TABLE_SQL)
                cursor.execute(WIS2_DETECTIONS_TABLE_SQL)
                cursor.execute(
                    f"""INSERT INTO wis2_watchdog (id, state, updated_at_utc)
                        VALUES (1, 'unknown', {placeholder}) ON CONFLICT (id) DO NOTHING""",
                    (detected_at,),
                )
                # The singleton row serializes ID allocation until the transaction commits.
                cursor.execute(
                    f"""UPDATE wis2_watchdog SET last_detection_id = last_detection_id + {placeholder}
                        WHERE id = 1 RETURNING last_detection_id""",
                    (len(records),),
                )
                last_id = cursor.fetchone()[0]
                cursor.executemany(
                    f"""INSERT INTO wis2_detections
                        (id, detected_at_utc, wmo_station_id, icao_code, observation_time_utc, source)
                        VALUES ({','.join([placeholder] * 6)})""",
                    [
                        (last_id - len(records) + index + 1, detected_at,
                         record[0], record[1], record[2], record[-1])
                        for index, record in enumerate(records)
                    ],
                )
            cursor.execute(SYNOP_TABLE_SQL)
            cursor.executemany(
                f"""
                INSERT INTO kmd_synop_obs (
                    wmo_station_id, icao_code, observation_time_utc, temperature_c,
                    dewpoint_c, wind_direction_deg, wind_speed_kt, pressure_hpa,
                    sea_level_pressure_hpa, cloud_amount, present_weather,
                    precipitation_mm, raw_synop, source
                ) VALUES ({placeholders})
                ON CONFLICT (wmo_station_id, observation_time_utc) DO UPDATE SET
                    icao_code=EXCLUDED.icao_code,
                    temperature_c=EXCLUDED.temperature_c,
                    dewpoint_c=EXCLUDED.dewpoint_c,
                    wind_direction_deg=EXCLUDED.wind_direction_deg,
                    wind_speed_kt=EXCLUDED.wind_speed_kt,
                    pressure_hpa=EXCLUDED.pressure_hpa,
                    sea_level_pressure_hpa=EXCLUDED.sea_level_pressure_hpa,
                    cloud_amount=EXCLUDED.cloud_amount,
                    present_weather=EXCLUDED.present_weather,
                    precipitation_mm=COALESCE(EXCLUDED.precipitation_mm, kmd_synop_obs.precipitation_mm),
                    raw_synop=COALESCE(EXCLUDED.raw_synop, kmd_synop_obs.raw_synop),
                    source=EXCLUDED.source
                WHERE kmd_synop_obs.source <> 'Technologist SYNOP'
                """,
                records,
            )
            saved = cursor.rowcount
            if saved:
                cursor.execute(WIS2_SAVE_STATUS_TABLE_SQL)
                saved_at = datetime.now(timezone.utc).isoformat()
                cursor.execute(
                    f"""
                    INSERT INTO wis2_save_status (id, saved_at_utc, observation_count)
                    VALUES (1, {placeholder}, {placeholder})
                    ON CONFLICT (id) DO UPDATE SET
                        saved_at_utc=EXCLUDED.saved_at_utc,
                        observation_count=EXCLUDED.observation_count
                    WHERE wis2_save_status.saved_at_utc <= EXCLUDED.saved_at_utc
                    """,
                    (saved_at, saved),
                )
                cursor.execute(WIS2_STATION_STATUS_TABLE_SQL)
                for record in records:
                    cursor.execute(
                        f"""SELECT source FROM kmd_synop_obs
                            WHERE wmo_station_id = {placeholder}
                              AND observation_time_utc = {placeholder}""",
                        (record[0], record[2]),
                    )
                    stored = cursor.fetchone()
                    if stored is None or stored[0] != record[-1]:
                        continue
                    cursor.execute(
                        f"""INSERT INTO wis2_station_status
                            (wmo_station_id, icao_code, observation_time_utc, saved_at_utc)
                            VALUES ({','.join([placeholder] * 4)})
                            ON CONFLICT (wmo_station_id) DO UPDATE SET
                                icao_code=EXCLUDED.icao_code,
                                observation_time_utc=EXCLUDED.observation_time_utc,
                                saved_at_utc=EXCLUDED.saved_at_utc
                            WHERE wis2_station_status.observation_time_utc
                                  <= EXCLUDED.observation_time_utc""",
                        (record[0], record[1], record[2], saved_at),
                    )
                cursor.execute(WIS2_WATCHDOG_TABLE_SQL)
                cursor.execute(
                    f"""UPDATE wis2_watchdog
                        SET state = 'listening', updated_at_utc = {placeholder}
                        WHERE id = 1 AND state = 'stale'""",
                    (saved_at,),
                )
    finally:
        conn.close()
    save_wis2_observations(records)
    return saved


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def notification_url(payload, cache_host, *, content_types=("application/bufr", "application/x-bufr")):
    message = json.loads(payload)
    if not isinstance(message, dict) or not isinstance(message.get("links"), list):
        raise ValueError("WIS2 notification links must be a list")
    if any(not isinstance(link, dict) for link in message["links"]):
        raise ValueError("WIS2 notification links must be objects")
    links = [link for link in message["links"] if link.get("rel") in ("canonical", "update")]
    if len(links) != 1:
        raise ValueError("WIS2 notification must contain one canonical or update link")
    link = links[0]
    if link.get("type") not in content_types:
        return None
    url = link["href"]
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != "https" or parsed.hostname != cache_host
            or parsed.username is not None or parsed.password is not None
            or parsed.port not in (None, 443)):
        raise ValueError("WIS2 link is not on the configured HTTPS cache host")
    return url


def download(url):
    request = urllib.request.Request(url, headers={"User-Agent": "MetOS-WIS2/1.0"})
    with urllib.request.build_opener(_NoRedirect).open(request, timeout=30) as response:
        data = response.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("WIS2 file exceeds size limit")
    return data


def notification_source(payload, cache_host):
    """Return the format, inline data or trusted URL, and notification time."""
    message = json.loads(payload)
    if not isinstance(message, dict):
        raise TypeError("WIS2 notification must be an object")
    properties = message.get("properties", {})
    if not isinstance(properties, dict):
        raise TypeError("WIS2 notification properties must be an object")
    content = properties.get("content")
    if content is not None and not isinstance(content, dict):
        raise ValueError("WIS2 inline content must be an object")
    if content and content.get("value") not in (None, ""):
        if not isinstance(content["value"], str):
            raise ValueError("WIS2 inline content must contain a string value")
        value = content["value"]
        if len(value) > 4 * ((MAX_FILE_BYTES + 2) // 3):
            raise ValueError("WIS2 inline content exceeds size limit")
        encoding = content.get("encoding", "base64")
        if not isinstance(encoding, str):
            raise ValueError("Invalid WIS2 inline content encoding")
        if encoding.lower() == "base64":
            try:
                data = base64.b64decode(value, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError("Invalid base64 WIS2 inline content") from exc
        elif encoding.lower() in ("utf-8", "utf8"):
            data = value.encode("utf-8")
        else:
            raise ValueError("Unsupported WIS2 inline content encoding")
        if len(data) > MAX_FILE_BYTES:
            raise ValueError("WIS2 inline content exceeds size limit")
        if b"BUFR" in data[:1024]:
            kind = "bufr"
        elif re.search(rb"\bAAXX\s+\d{4}[0134]\b", data, re.IGNORECASE):
            kind = "fm12"
        else:
            raise ValueError("Unsupported WIS2 inline content")
        return kind, data, None, properties.get("datetime")

    content_types = ("application/bufr", "application/x-bufr", "text/plain")
    url = notification_url(payload, cache_host, content_types=content_types)
    if url is None:
        return None
    link = next(link for link in message["links"] if link.get("rel") in ("canonical", "update"))
    kind = "fm12" if link["type"] == "text/plain" else "bufr"
    return kind, None, url, properties.get("datetime")


def decode_fm12(data, timestamp):
    """Decode land reports with the same or previous UTC day as their notification."""
    if not isinstance(timestamp, str):
        raise TypeError("FM-12 notification requires a UTC observation datetime")
    try:
        published = datetime.fromisoformat(timestamp)
        if published.utcoffset() is None:
            raise ValueError("datetime has no timezone")
        reference = published.astimezone(timezone.utc).date()
        text = data.decode("utf-8", errors="strict").upper()
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f"Invalid FM-12 notification: {exc}") from exc

    decoder = SynopDecoder(DASHBOARD_STATIONS)
    records = []
    header = None
    for part in text.split("="):
        match = re.search(r"\bAAXX\s+(\d{4}[0134])\b", part)
        if match:
            header = match.group(1)
            part = part[match.end():]
        if header is None:
            continue
        groups = part.split()
        if not groups or groups[0] not in STATIONS:
            continue
        dates = (reference, reference - timedelta(days=1))
        date = next((day for day in dates if day.day == int(header[:2])), None)
        if date is None:
            LOG.warning("Skipping FM-12 report for %s: report day differs from notification", groups[0])
            continue
        try:
            report = decoder.decode(f"AAXX {header} {' '.join(groups)}", date.isoformat())
        except ValueError as exc:
            LOG.warning("Skipping invalid FM-12 report for %s: %s", groups[0], exc)
            continue
        records.append((
            report.wmo_station_id, report.icao_code, report.observation_time_utc,
            report.temperature_c, report.dewpoint_c, report.wind_direction_deg,
            report.wind_speed_kt, report.pressure_hpa, report.sea_level_pressure_hpa,
            report.cloud_amount, report.present_weather, None, report.raw_synop, "WIS2 FM-12",
        ))
    return records


def decode_notification_data(kind, data, timestamp):
    if kind == "bufr":
        return decode_bufr(data)
    try:
        return decode_fm12(data, timestamp)
    except (TypeError, ValueError) as exc:
        LOG.warning("Ignoring invalid FM-12 bulletin: %s", exc)
        return []


def run(broker, cache_host, client_id, duration_seconds=None, *, watchdog=False):
    if duration_seconds is not None and duration_seconds <= 0:
        raise ValueError("Listen duration must be positive")
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
        clean_session=False, manual_ack=True,
    )
    client.username_pw_set("everyone", "everyone")
    client.tls_set(cert_reqs=ssl.CERT_REQUIRED)
    subscribed = False

    def on_connect(client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            raise RuntimeError(f"WIS2 broker refused connection: {reason_code}")
        result, _ = client.subscribe(TOPIC, qos=1)
        if result != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"Could not subscribe to WIS2: {result}")
        LOG.info("Connected to WIS2 broker; requesting subscription to %s", TOPIC)

    def on_subscribe(client, userdata, mid, reason_code_list, properties):
        nonlocal subscribed
        if any(reason.is_failure for reason in reason_code_list):
            raise RuntimeError(f"WIS2 subscription rejected: {reason_code_list}")
        subscribed = True
        LOG.info("Subscribed to %s", TOPIC)
        if watchdog:
            update_watchdog("listening")

    def on_message(client, userdata, message):
        try:
            try:
                source = notification_source(message.payload, cache_host)
            except (ValueError, KeyError, TypeError) as exc:
                LOG.warning("Ignoring invalid or untrusted WIS2 notification: %s", exc)
                source = None
            if source:
                kind, data, url, timestamp = source
                if url:
                    data = download(url)
                records = decode_notification_data(kind, data, timestamp)
                wis2_pending.enqueue(records, record_detections=watchdog)
                try:
                    saved = wis2_pending.retry(save_records)
                except wis2_pending.PendingSaveError:
                    LOG.exception("WIS2 observations queued pending database save")
                    saved = 0
                if records:
                    LOG.info("Received %d station observations; saved %d queued observations "
                             "(existing technologist reports are preserved)",
                             len(records), saved)
            if message.qos:
                result = client.ack(message.mid, message.qos)
                if result != mqtt.MQTT_ERR_SUCCESS:
                    raise RuntimeError(f"Could not acknowledge WIS2 message: {result}")
        except Exception:
            LOG.exception("Failed to process WIS2 notification on %s", message.topic)
            raise

    client.on_connect = on_connect
    client.on_subscribe = on_subscribe
    client.on_message = on_message
    if watchdog:
        update_watchdog("starting")
    try:
        if duration_seconds is None:
            client.connect_async(broker, 8883, keepalive=60)
            client.loop_forever(retry_first_connection=True)
            if watchdog:
                update_watchdog("finished")
            return

        client.connect(broker, 8883, keepalive=60)
        deadline = time.monotonic() + duration_seconds
        while time.monotonic() < deadline:
            result = client.loop(timeout=min(1, max(0, deadline - time.monotonic())))
            if result != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError(f"WIS2 connection failed: {mqtt.error_string(result)}")
        if not subscribed:
            raise RuntimeError("WIS2 subscription was not confirmed")
        LOG.info("Finished listening for WIS2 notifications")
        if watchdog:
            update_watchdog("finished")
    except Exception:
        if watchdog:
            update_watchdog("failed")
        raise
    finally:
        client.disconnect()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--broker", default=DEFAULT_BROKER)
    parser.add_argument("--cache-host", default=DEFAULT_CACHE_HOST)
    parser.add_argument("--client-id", default="metos-wis2-synop")
    parser.add_argument("--duration-seconds", type=int, help="Stop after this many seconds")
    parser.add_argument("--watchdog", action="store_true", help="Record listener status and detections")
    parser.add_argument(
        "--only-if-save-stale-minutes",
        type=int,
        help="Skip listening unless the last WIS2 database save is this old",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.only_if_save_stale_minutes is not None and not save_status_is_stale(
        args.only_if_save_stale_minutes
    ):
        LOG.info("Skipping WIS2 listener: a database save is still recent")
        return
    run(args.broker, args.cache_host, args.client_id, args.duration_seconds, watchdog=args.watchdog)


if __name__ == "__main__":
    main()
