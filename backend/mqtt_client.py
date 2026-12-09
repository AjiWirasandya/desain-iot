from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Dict, Optional

import paho.mqtt.client as mqtt

from backend.config import TOPIC_SENSORS, TOPIC_STATUS
from backend.controller import PondController

logger = logging.getLogger("proteus.mqtt")


class MQTTBridge:
    def __init__(
        self,
        controller: PondController,
        broker: str = "127.0.0.1",
        port: int = 1883,
    ) -> None:
        self.controller = controller
        self.broker = broker
        self.port = int(port)
        self._lock = threading.RLock()
        self._client: Optional[mqtt.Client] = None
        self._connected: bool = False
        self._last_error: str = ""
        self._messages_rx: int = 0
        self._messages_tx: int = 0
        self._last_rx_ts: Optional[float] = None
        self.controller.set_publisher(self.publish_json)

    def _build_client(self) -> mqtt.Client:
        client_id = f"proteus-raspi-{int(time.time()) % 100000}"
        if hasattr(mqtt, "CallbackAPIVersion"):
            client = mqtt.Client(
                callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                client_id=client_id,
            )
            client.on_connect = self._on_connect_v2
            client.on_disconnect = self._on_disconnect_v2
        else:
            client = mqtt.Client(client_id=client_id)
            client.on_connect = self._on_connect_v1
            client.on_disconnect = self._on_disconnect_v1

        client.on_message = self._on_message
        client.reconnect_delay_set(min_delay=2, max_delay=15)
        return client

    def start(self) -> None:
        with self._lock:
            self.stop()
            self._client = self._build_client()
            try:
                self._client.connect_async(self.broker, self.port, keepalive=30)
                self._client.loop_start()
                self._last_error = ""
                logger.info("MQTT client dimulai menuju %s:%s", self.broker, self.port)
            except Exception as exc:
                self._connected = False
                self._last_error = str(exc)
                logger.warning("Gagal inisialisasi MQTT (%s:%s): %s", self.broker, self.port, exc)

    def stop(self) -> None:
        with self._lock:
            if self._client is not None:
                try:
                    self._client.loop_stop()
                    self._client.disconnect()
                except Exception:
                    pass
                self._client = None
            self._connected = False

    def reconnect(self, broker: str, port: int) -> None:
        with self._lock:
            self.broker = broker
            self.port = int(port)
            self.start()

    def _handle_connected(self, client: mqtt.Client, rc_ok: bool, rc_desc: str) -> None:
        with self._lock:
            if rc_ok:
                self._connected = True
                self._last_error = ""
                client.subscribe([(TOPIC_SENSORS, 1), (TOPIC_STATUS, 1)])
                logger.info(
                    "Terhubung ke MQTT broker %s:%s, subscribed %s & %s",
                    self.broker,
                    self.port,
                    TOPIC_SENSORS,
                    TOPIC_STATUS,
                )
            else:
                self._connected = False
                self._last_error = f"Koneksi ditolak ({rc_desc})"

    def _on_connect_v1(self, client, userdata, flags, rc):
        self._handle_connected(client, rc == 0, str(rc))

    def _on_connect_v2(self, client, userdata, flags, reason_code, properties):
        is_ok = (reason_code == 0) if isinstance(reason_code, int) else (not reason_code.is_failure)
        self._handle_connected(client, is_ok, str(reason_code))

    def _on_disconnect_v1(self, client, userdata, rc):
        with self._lock:
            self._connected = False
            if rc != 0:
                self._last_error = f"Terputus (rc={rc}), mencoba reconnect..."

    def _on_disconnect_v2(self, client, userdata, disconnect_flags, reason_code, properties):
        with self._lock:
            self._connected = False
            is_ok = (reason_code == 0) if isinstance(reason_code, int) else (not reason_code.is_failure)
            if not is_ok:
                self._last_error = f"Terputus ({reason_code}), mencoba reconnect..."

    def _on_message(self, client, userdata, msg):
        topic = msg.topic
        raw_text = msg.payload.decode("utf-8", errors="replace").strip()
        with self._lock:
            self._messages_rx += 1
            self._last_rx_ts = time.time()

        try:
            if topic == TOPIC_STATUS:
                status_str = raw_text
                if raw_text.startswith("{"):
                    parsed = json.loads(raw_text)
                    status_str = str(parsed.get("status", ""))
                self.controller.handle_lwt_status(status_str)
            elif topic == TOPIC_SENSORS:
                parsed = json.loads(raw_text)
                self.controller.handle_sensor_data(parsed)
        except Exception as exc:
            logger.warning("Gagal memproses pesan MQTT pada topik %s: %s", topic, exc)

    def publish_json(self, topic: str, payload: Dict[str, Any], qos: int = 1) -> bool:
        with self._lock:
            if not self._connected or self._client is None:
                return False
            try:
                encoded = json.dumps(payload, separators=(",", ":"))
                info = self._client.publish(topic, encoded, qos=qos, retain=False)
                if info.rc == mqtt.MQTT_ERR_SUCCESS:
                    self._messages_tx += 1
                    return True
                return False
            except Exception as exc:
                self._last_error = str(exc)
                return False

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "connected": self._connected,
                "broker": self.broker,
                "port": self.port,
                "last_error": self._last_error,
                "messages_rx": self._messages_rx,
                "messages_tx": self._messages_tx,
                "last_rx_ts": self._last_rx_ts,
            }
