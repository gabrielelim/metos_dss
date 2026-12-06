"""Continuously import dashboard stations' WIS2 SYNOP observations."""

import argparse
import json
import logging
import ssl
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import eccodes
import paho.mqtt.client as mqtt

from metos.ingestion.stations import FORM_737_STATIONS
from metos.ingestion.storage import SYNOP_TABLE_SQL, get_connection

LOG = logging.getLogger(__name__)
TOPIC = "cache/a/wis2/+/data/core/weather/surface-based-observations/synop/#"
MAX_FILE_BYTES = 10 * 1024 * 1024
DEFAULT_CACHE_HOST = "wis2globalcache.s3.amazonaws.com"
STATIONS = {
    f"63{station['wmo'].zfill(3)}": station["icao"]
    for station in FORM_737_STATIONS
    if station["icao"].startswith("HK")
}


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
    if (series, issuer, issue) == (0, 20000, 0) and local:
        return str(local).strip()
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


def save_records(records):
    if not records:
        return 0
    conn, dialect = get_connection()
    try:
        placeholder = "%s" if dialect == "postgres" else "?"
        placeholders = ",".join([placeholder] * 14)
        with conn:
            cursor = conn.cursor()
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
            return cursor.rowcount
    finally:
        conn.close()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def notification_url(payload, cache_host):
    message = json.loads(payload)
    links = [link for link in message["links"] if link.get("rel") in ("canonical", "update")]
    if len(links) != 1:
        raise ValueError("WIS2 notification must contain one canonical or update link")
    link = links[0]
    if link.get("type") not in ("application/bufr", "application/x-bufr"):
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
        raise ValueError("WIS2 BUFR file exceeds size limit")
    return data


def run(broker, cache_host, client_id, duration_seconds=None):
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

    def on_message(client, userdata, message):
        try:
            try:
                url = notification_url(message.payload, cache_host)
            except (ValueError, KeyError, TypeError) as exc:
                LOG.warning("Ignoring invalid or untrusted WIS2 notification: %s", exc)
                url = None
            if url:
                records = decode_bufr(download(url))
                saved = save_records(records)
                if records:
                    LOG.info("Received %d station observations; saved %d (existing technologist reports are preserved)",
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
    if duration_seconds is None:
        client.connect_async(broker, 8883, keepalive=60)
        client.loop_forever(retry_first_connection=True)
        return

    client.connect(broker, 8883, keepalive=60)
    deadline = time.monotonic() + duration_seconds
    try:
        while time.monotonic() < deadline:
            result = client.loop(timeout=min(1, max(0, deadline - time.monotonic())))
            if result != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError(f"WIS2 connection failed: {mqtt.error_string(result)}")
        if not subscribed:
            raise RuntimeError("WIS2 subscription was not confirmed")
        LOG.info("Finished listening for WIS2 notifications")
    finally:
        client.disconnect()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--broker", default="wis2cache.globaldata.nws.noaa.gov")
    parser.add_argument("--cache-host", default=DEFAULT_CACHE_HOST)
    parser.add_argument("--client-id", default="metos-wis2-synop")
    parser.add_argument("--duration-seconds", type=int, help="Stop after this many seconds")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    run(args.broker, args.cache_host, args.client_id, args.duration_seconds)


if __name__ == "__main__":
    main()
