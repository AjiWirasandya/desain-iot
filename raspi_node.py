from __future__ import annotations

import glob
import json
import logging
import os
import shutil
import signal
import subprocess
import threading
import time
from typing import Optional

import paho.mqtt.client as mqtt

from backend.config import TOPIC_AERATOR_SET, TOPIC_SENSORS, TOPIC_STATUS

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("proteus.raspi_node")

MQTT_BROKER = os.environ.get("MQTT_BROKER", "127.0.0.1")
MQTT_PORT = int(os.environ.get("MQTT_PORT", "1883"))
RELAY_GPIO = int(os.environ.get("RELAY_GPIO", "17"))
RELAY_ACTIVE_HIGH = os.environ.get("RELAY_ACTIVE_HIGH", "0") == "1"
SAMPLE_INTERVAL_SEC = float(os.environ.get("SAMPLE_INTERVAL_SEC", "2.0"))
ACTUATOR_DRIVER = os.environ.get("ACTUATOR_DRIVER", "both").strip().lower()
FAN_USB_HUBS = [h.strip() for h in os.environ.get("FAN_USB_HUBS", "2,4").split(",") if h.strip()]
W1_BASE_DIR = "/sys/bus/w1/devices/"


class RelayDriver:
    def __init__(self, gpio_pin: int, active_high: bool) -> None:
        self.gpio_pin = gpio_pin
        self.active_high = active_high
        self._state = False
        self._hw = shutil.which("pinctrl") is not None
        if self._hw:
            logger.info("Relay siap pada GPIO %d via pinctrl (active_high=%s)", gpio_pin, active_high)
        else:
            logger.warning("pinctrl tidak ditemukan. Berjalan dalam mode simulasi log.")
        self.set_on(False)

    def _pinctrl(self, *args: str) -> None:
        subprocess.run(
            ["pinctrl", "set", str(self.gpio_pin), *args], check=True, timeout=5
        )

    def set_on(self, on: bool) -> None:
        self._state = on
        if self._hw:
            try:
                if self.active_high:
                    self._pinctrl("op", "dh" if on else "dl")
                elif on:
                    self._pinctrl("op", "dl")
                else:
                    self._pinctrl("ip", "pn")
            except Exception as exc:
                logger.error("Gagal mengatur relay via pinctrl: %s", exc)
        logger.info("Relay Aerator -> %s", "ON" if on else "OFF")

    def close(self) -> None:
        try:
            self.set_on(False)
        except Exception:
            pass


class UsbFanDriver:
    """Kipas pendingin USB 5V. ON/OFF dengan memutus daya port USB Pi 5 via uhubctl.

    Port USB Pi 5 terhubung jadi satu (ganged): saat kipas OFF, semua port USB ikut mati.
    """

    def __init__(self, hubs: list[str]) -> None:
        self.hubs = hubs
        self._state = False
        self._hw = shutil.which("uhubctl") is not None
        if self._hw:
            logger.info("Kipas USB siap via uhubctl (hub %s)", ",".join(hubs))
        else:
            logger.warning("uhubctl tidak ditemukan. Berjalan dalam mode simulasi log.")
        self.set_on(False)

    def set_on(self, on: bool) -> None:
        self._state = on
        if self._hw:
            aksi = "1" if on else "0"
            for hub in self.hubs:
                try:
                    hasil = subprocess.run(
                        ["sudo", "-n", "uhubctl", "-l", hub, "-a", aksi],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    if hasil.returncode != 0:
                        logger.error(
                            "uhubctl hub %s gagal (kode %d): %s",
                            hub,
                            hasil.returncode,
                            (hasil.stderr or hasil.stdout).strip(),
                        )
                except Exception as exc:
                    logger.error("Gagal menjalankan uhubctl hub %s: %s", hub, exc)
        logger.info("Kipas Pendingin USB -> %s", "ON" if on else "OFF")

    def close(self) -> None:
        try:
            self.set_on(False)
        except Exception:
            pass


class CombinedDriver:
    """Menggerakkan beberapa aktuator sekaligus (aerator via relay + kipas via USB)."""

    def __init__(self, drivers: list) -> None:
        self.drivers = drivers

    def set_on(self, on: bool) -> None:
        for drv in self.drivers:
            try:
                drv.set_on(on)
            except Exception as exc:
                logger.error("Gagal mengatur %s: %s", type(drv).__name__, exc)

    def close(self) -> None:
        for drv in self.drivers:
            drv.close()


def read_ds18b20_temp() -> Optional[float]:
    devices = glob.glob(os.path.join(W1_BASE_DIR, "28-*"))
    if not devices:
        return None
    slave_file = os.path.join(devices[0], "w1_slave")
    try:
        with open(slave_file, "r", encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) < 2 or not lines[0].strip().endswith("YES"):
            return None
        pos = lines[1].find("t=")
        if pos == -1:
            return None
        temp_c = float(lines[1][pos + 2 :].strip()) / 1000.0
        return round(temp_c, 2)
    except Exception as exc:
        logger.warning("Gagal membaca DS18B20 (%s): %s", slave_file, exc)
        return None


class RaspiNode:
    def __init__(self) -> None:
        if ACTUATOR_DRIVER == "relay":
            self.relay = RelayDriver(RELAY_GPIO, RELAY_ACTIVE_HIGH)
        elif ACTUATOR_DRIVER == "usb":
            self.relay = UsbFanDriver(FAN_USB_HUBS)
        else:
            self.relay = CombinedDriver(
                [RelayDriver(RELAY_GPIO, RELAY_ACTIVE_HIGH), UsbFanDriver(FAN_USB_HUBS)]
            )
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._fan_off_at: Optional[float] = None
        self._client = self._build_mqtt_client()

    def _build_mqtt_client(self) -> mqtt.Client:
        client_id = f"proteus-raspi5-node-{int(time.time()) % 10000}"
        if hasattr(mqtt, "CallbackAPIVersion"):
            client = mqtt.Client(
                callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                client_id=client_id,
            )
            client.on_connect = self._on_connect_v2
        else:
            client = mqtt.Client(client_id=client_id)
            client.on_connect = self._on_connect_v1

        client.will_set(TOPIC_STATUS, payload="offline", qos=1, retain=True)
        client.on_message = self._on_message
        client.reconnect_delay_set(min_delay=2, max_delay=15)
        return client

    def _on_connect_common(self, client: mqtt.Client, ok: bool) -> None:
        if ok:
            logger.info("Terhubung ke MQTT broker %s:%d", MQTT_BROKER, MQTT_PORT)
            client.subscribe(TOPIC_AERATOR_SET, qos=1)
            client.publish(TOPIC_STATUS, "online", qos=1, retain=True)
        else:
            logger.error("Koneksi MQTT ditolak.")

    def _on_connect_v1(self, client, userdata, flags, rc):
        self._on_connect_common(client, rc == 0)

    def _on_connect_v2(self, client, userdata, flags, reason_code, properties):
        ok = (
            reason_code == 0
            if isinstance(reason_code, int)
            else (not reason_code.is_failure)
        )
        self._on_connect_common(client, ok)

    def _on_message(self, client, userdata, msg) -> None:
        if msg.topic != TOPIC_AERATOR_SET:
            return
        raw = msg.payload.decode("utf-8", errors="replace").strip()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("Payload bukan JSON valid: %s", raw)
            return

        state = str(data.get("state", "OFF")).upper()
        dur_sec = float(data.get("duration_sec", 600))
        with self._lock:
            if state == "ON":
                self.relay.set_on(True)
                self._fan_off_at = time.time() + max(5.0, min(dur_sec, 3600.0))
            else:
                self.relay.set_on(False)
                self._fan_off_at = None

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        self._client.connect_async(MQTT_BROKER, MQTT_PORT, keepalive=30)
        self._client.loop_start()

        try:
            while not self._stop.is_set():
                now = time.time()
                with self._lock:
                    if self._fan_off_at is not None and now >= self._fan_off_at:
                        logger.warning("Timeout lokal aktuator tercapai -> kipas + aerator OFF")
                        self.relay.set_on(False)
                        self._fan_off_at = None

                temp_c = read_ds18b20_temp()
                if temp_c is None:
                    payload = {"temperature": -127.0, "valid": False}
                else:
                    payload = {"temperature": temp_c, "valid": True}

                self._client.publish(TOPIC_SENSORS, json.dumps(payload), qos=1)
                logger.info("Publish %s -> %s", TOPIC_SENSORS, payload)
                self._stop.wait(SAMPLE_INTERVAL_SEC)
        finally:
            try:
                self._client.publish(TOPIC_STATUS, "offline", qos=1, retain=True)
                time.sleep(0.2)
            except Exception:
                pass
            self._client.loop_stop()
            self._client.disconnect()
            self.relay.close()


def main() -> None:
    node = RaspiNode()

    def _handle_sig(signum, frame):
        logger.info("Menghentikan raspi_node...")
        node.stop()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)
    node.run()


if __name__ == "__main__":
    main()
