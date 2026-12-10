"""Optional pywis-pubsub listener for dashboard SYNOP stations."""

import argparse
import hashlib
import logging
import os
import tempfile
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import paho.mqtt.client as mqtt
import yaml

from metos.ingestion import wis2_synop

LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class ListenerConfig:
    broker: str
    topics: tuple[str, ...]
    qos: int
    cache_host: str
    storage_path: Path

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as file:
            config = yaml.safe_load(file)
        if not isinstance(config, dict):
            raise ValueError("WIS2 configuration must be a mapping.")
        broker = config.get("broker")
        if not isinstance(broker, str):
            raise ValueError("WIS2 broker must be an mqtts URL.")
        parsed = urlsplit(broker)
        if (parsed.scheme != "mqtts" or not parsed.hostname or parsed.port != 8883
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            raise ValueError("WIS2 broker must be an mqtts URL on port 8883.")
        topics = config.get("topics")
        if not isinstance(topics, list) or not topics or any(
            not isinstance(topic, str) or not topic.strip() for topic in topics
        ):
            raise ValueError("WIS2 topics must be a non-empty list of topic strings.")
        qos = config.get("qos")
        if type(qos) is not int or qos != 1:
            raise ValueError("WIS2 qos must be 1.")
        cache_host = config.get("cache_host")
        if not isinstance(cache_host, str) or not cache_host or any(
            char in cache_host for char in "/:@?#"
        ):
            raise ValueError("WIS2 cache_host must be a hostname.")
        storage = config.get("storage")
        if not isinstance(storage, dict) or not isinstance(storage.get("path"), str) or not storage["path"].strip():
            raise ValueError("WIS2 storage.path must be a directory path.")
        return cls(broker, tuple(topics), qos, cache_host, Path(storage["path"]))


class StationListener:
    """Decode trusted cache files and persist matching dashboard stations."""

    def __init__(self, config, *, dry_run=False):
        self.config = config
        self.dry_run = dry_run
        self.notifications = 0
        self.matched = 0
        self.saved = 0
        self.stations = Counter()
        self.subscribed = set()
        self.pending = set()

    def on_connect(self, client, userdata, flags, reason, properties):
        if reason.is_failure:
            raise RuntimeError(f"WIS2 broker refused connection: {reason}")
        for topic in self.config.topics:
            result, mid = client.subscribe(topic, qos=self.config.qos)
            if result != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError(f"Could not subscribe to WIS2 topic {topic}: {result}")
            self.pending.add(mid)

    def on_subscribe(self, client, userdata, mid, reasons, properties):
        if mid not in self.pending or any(reason.is_failure for reason in reasons):
            raise RuntimeError(f"WIS2 subscription rejected: {reasons}")
        self.subscribed.add(mid)

    def on_message(self, client, userdata, message):
        self.notifications += 1
        try:
            source = wis2_synop.notification_source(message.payload, self.config.cache_host)
        except (ValueError, KeyError, TypeError) as exc:
            LOG.warning("Ignoring invalid or untrusted WIS2 notification: %s", exc)
            source = None
        if source:
            kind, data, url, timestamp = source
            if url:
                data = wis2_synop.download(url)
            records = wis2_synop.decode_notification_data(kind, data, timestamp)
            if records:
                self.matched += len(records)
                self.stations.update(record[1] for record in records)
                if not self.dry_run:
                    self.config.storage_path.mkdir(parents=True, exist_ok=True)
                    suffix = "bufr4" if kind == "bufr" else "txt"
                    filename = self.config.storage_path / f"{hashlib.sha256(data).hexdigest()}.{suffix}"
                    temporary = None
                    try:
                        with tempfile.NamedTemporaryFile(dir=self.config.storage_path, delete=False) as file:
                            temporary = Path(file.name)
                            file.write(data)
                        try:
                            os.link(temporary, filename)
                        except FileExistsError:
                            LOG.debug("WIS2 file already stored: %s", filename)
                    finally:
                        if temporary is not None:
                            temporary.unlink(missing_ok=True)
                    self.saved += wis2_synop.save_records(records)
                LOG.info("Received %d dashboard station observations", len(records))
        if message.qos:
            result = client.ack(message.mid, message.qos)
            if result != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError(f"Could not acknowledge WIS2 message: {result}")

    def run(self, duration_seconds=None, *, client_factory=None):
        if duration_seconds is not None and duration_seconds <= 0:
            raise ValueError("Listen duration must be positive.")
        if client_factory is None:
            from pywis_pubsub.mqtt import MQTTPubSubClient
            client_factory = MQTTPubSubClient

        client = client_factory(
            self.config.broker, {"verify_certs": True, "client_id": "metos-pywis-synop"},
        )
        client.conn.manual_ack_set(True)
        client.bind("on_connect", self.on_connect)
        client.bind("on_subscribe", self.on_subscribe)
        client.bind("on_message", self.on_message)
        deadline = time.monotonic() + duration_seconds if duration_seconds else None
        try:
            while deadline is None or time.monotonic() < deadline:
                result = client.conn.loop(timeout=1)
                if result != mqtt.MQTT_ERR_SUCCESS:
                    raise RuntimeError(f"WIS2 connection failed: {mqtt.error_string(result)}")
            if not self.pending or self.subscribed != self.pending:
                raise RuntimeError("WIS2 subscription was not confirmed.")
        finally:
            client.close()
        LOG.info("Notifications: %d; matching observations: %d; saved: %d",
                 self.notifications, self.matched, self.saved)
        LOG.info("Dashboard stations received: %s", dict(self.stations))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="wis2_synop.yml")
    parser.add_argument("--duration-seconds", type=int)
    parser.add_argument("--dry-run", action="store_true", help="Decode but do not save reports")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    StationListener(ListenerConfig.load(args.config), dry_run=args.dry_run).run(args.duration_seconds)


if __name__ == "__main__":
    main()
