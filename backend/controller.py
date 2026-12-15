from __future__ import annotations

import logging
import math
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

from backend.anomaly import AnomalyDetector
from backend.config import (
    PHYSICAL_TEMP_MAX,
    PHYSICAL_TEMP_MIN,
    TOPIC_AERATOR_SET,
    validate_settings_update,
)
from backend.database import Database

logger = logging.getLogger("proteus.controller")

PublishFn = Callable[[str, Dict[str, Any]], bool]


class PondController:
    def __init__(
        self,
        db: Database,
        publish_fn: Optional[PublishFn] = None,
    ) -> None:
        self.db = db
        self._publish_fn: Optional[PublishFn] = publish_fn
        self._lock = threading.RLock()

        self.settings: Dict[str, Any] = self.db.get_settings()

        self.node_online: Optional[bool] = None
        self.last_lwt_ts: Optional[float] = None

        self.last_sensor: Dict[str, Any] = {
            "temperature": None,
            "valid": False,
            "reason": "Menunggu data sensor DS18B20...",
            "ts": None,
        }
        self._stale_alert_raised: bool = False

        self.mode: str = "AUTO"
        self.emergency_stop: bool = False

        self.aerator: Dict[str, Any] = {
            "state": "OFF",
            "source": "INIT",
            "started_at": None,
            "cooldown_until": None,
        }
        self._high_temp_streak: int = 0

        self.detector = AnomalyDetector(
            min_samples=int(self.settings["anomaly_min_samples"]),
            contamination=float(self.settings["anomaly_contamination"]),
        )
        history_rows = self.db.get_recent_readings(limit=200)
        if history_rows:
            self.detector.seed_from_history(history_rows)

        self.last_anomaly: Dict[str, Any] = self.detector.get_status()
        self.last_anomaly.update(
            {
                "is_anomaly": False,
                "score": 0.0,
                "method": "-",
                "reason": "Belum ada sampel baru",
            }
        )

    def set_publisher(self, publish_fn: PublishFn) -> None:
        with self._lock:
            self._publish_fn = publish_fn

    def _publish(self, topic: str, payload: Dict[str, Any]) -> bool:
        if self._publish_fn is None:
            return False
        try:
            return bool(self._publish_fn(topic, payload))
        except Exception as exc:
            logger.warning("Gagal publish ke %s: %s", topic, exc)
            return False

    def handle_lwt_status(self, raw_status: str, now: Optional[float] = None) -> None:
        ts = now if now is not None else time.time()
        status_clean = raw_status.strip().lower()
        with self._lock:
            self.last_lwt_ts = ts
            if status_clean == "online":
                was_offline = self.node_online is False
                self.node_online = True
                if was_offline:
                    self.db.insert_alert(
                        ts, "INFO", "NODE", "Node sensor & relay Raspberry Pi kembali online."
                    )
            elif status_clean == "offline":
                self.node_online = False
                self.db.insert_alert(
                    ts,
                    "CRITICAL",
                    "NODE",
                    "Node Raspberry Pi offline (LWT). Kipas + aerator ditandai OFF.",
                )
                if self.aerator["state"] == "ON":
                    self._set_aerator_state(
                        "OFF", "FAILSAFE", ts, "Node offline (LWT)", publish=False
                    )

    def handle_sensor_data(
        self, payload: Dict[str, Any], now: Optional[float] = None
    ) -> Dict[str, Any]:
        ts = now if now is not None else time.time()
        with self._lock:
            if self.node_online is None:
                self.node_online = True

            valid_flag = payload.get("valid", True)
            temp_valid_flag = payload.get("temp_valid", True)
            raw_temp = payload.get("temperature")

            temp_val: Optional[float] = None
            reasons = []

            try:
                if raw_temp is not None:
                    temp_val = round(float(raw_temp), 2)
                    if math.isnan(temp_val) or math.isinf(temp_val):
                        temp_val = None
                        reasons.append("suhu NaN/Inf")
                else:
                    reasons.append("field temperature kosong")
            except (TypeError, ValueError):
                reasons.append("suhu bukan angka")

            if not bool(valid_flag) or not bool(temp_valid_flag):
                reasons.append("flag valid=false dari node")

            if temp_val is not None and not (PHYSICAL_TEMP_MIN < temp_val < PHYSICAL_TEMP_MAX):
                reasons.append(f"suhu di luar rentang fisik ({temp_val}°C)")

            is_valid = temp_val is not None and len(reasons) == 0
            reason_text = "OK" if is_valid else "; ".join(reasons)

            self.last_sensor = {
                "temperature": temp_val,
                "valid": is_valid,
                "reason": reason_text,
                "ts": ts,
            }
            self._stale_alert_raised = False

            if not is_valid:
                self._high_temp_streak = 0
                self.db.insert_sensor_reading(
                    ts=ts,
                    temperature=temp_val,
                    ph=None,
                    valid=False,
                    anomaly_flag=False,
                    note=reason_text,
                )
                self.db.insert_alert(
                    ts,
                    "WARNING",
                    "SENSOR",
                    f"Pembacaan DS18B20 tidak valid: {reason_text}. Fail-safe aktif.",
                )
                if self.aerator["state"] == "ON" and self.mode == "AUTO":
                    self._set_aerator_state(
                        "OFF",
                        "FAILSAFE",
                        ts,
                        f"Sensor invalid ({reason_text})",
                        publish=True,
                    )
                return self.get_snapshot()

            assert temp_val is not None
            anom = self.detector.evaluate(temp_val)
            self.last_anomaly = anom.to_dict()
            self.last_anomaly["active_engine"] = self.detector.get_status()["active_engine"]

            self.db.insert_sensor_reading(
                ts=ts,
                temperature=temp_val,
                ph=None,
                valid=True,
                anomaly_flag=anom.is_anomaly,
                anomaly_score=anom.score,
                anomaly_method=anom.method,
                note=anom.reason,
            )

            if anom.is_anomaly:
                self.db.insert_alert(
                    ts,
                    "WARNING",
                    "AI_ANOMALY",
                    f"Anomali suhu terdeteksi ({anom.method}): {anom.reason}",
                )

            if self.emergency_stop:
                return self.get_snapshot()

            if self.mode == "AUTO":
                self._evaluate_aerator_rule(temp_val, ts)

            return self.get_snapshot()

    def _evaluate_aerator_rule(self, temp: float, now: float) -> None:
        t_high = float(self.settings["temp_high_c"])
        t_low = float(self.settings["temp_low_c"])
        confirm_n = int(self.settings["temp_confirm_samples"])

        if self.aerator["state"] == "OFF":
            if temp >= t_high:
                self._high_temp_streak += 1
                cd_until = self.aerator.get("cooldown_until")
                if cd_until is not None and now < cd_until:
                    return
                if self._high_temp_streak >= confirm_n:
                    self._set_aerator_state(
                        "ON",
                        "AUTO",
                        now,
                        f"Suhu {temp:.2f}°C >= {t_high:.2f}°C ({confirm_n} sampel)",
                        publish=True,
                    )
            else:
                self._high_temp_streak = 0
        else:
            if temp <= t_low:
                self._high_temp_streak = 0
                self._set_aerator_state(
                    "OFF",
                    "AUTO",
                    now,
                    f"Suhu turun {temp:.2f}°C <= {t_low:.2f}°C (histeresis)",
                    publish=True,
                )

    def _set_aerator_state(
        self,
        new_state: str,
        source: str,
        now: float,
        reason: str,
        publish: bool = True,
        apply_cooldown: bool = False,
    ) -> None:
        new_state = new_state.upper()
        max_run = int(self.settings["aerator_max_run_sec"])
        cd_sec = int(self.settings["aerator_cooldown_sec"])

        if new_state == "ON":
            self.aerator["state"] = "ON"
            self.aerator["source"] = source
            self.aerator["started_at"] = now
            self.aerator["cooldown_until"] = None
            payload = {"state": "ON", "duration_sec": max_run, "source": source}
            ok = self._publish(TOPIC_AERATOR_SET, payload) if publish else True
            self.db.insert_actuator_log(
                ts=now,
                actuator="AERATOR",
                action="ON",
                source=source,
                duration_sec=float(max_run),
                reason=reason,
                status="SENT" if ok else "QUEUED_OFFLINE",
            )
        else:
            started = self.aerator.get("started_at")
            elapsed = round(max(0.0, now - started), 1) if started else 0.0
            self.aerator["state"] = "OFF"
            self.aerator["source"] = source
            self.aerator["started_at"] = None
            if apply_cooldown:
                self.aerator["cooldown_until"] = now + cd_sec
            payload = {"state": "OFF", "duration_sec": 0, "source": source}
            ok = self._publish(TOPIC_AERATOR_SET, payload) if publish else True
            self.db.insert_actuator_log(
                ts=now,
                actuator="AERATOR",
                action="OFF",
                source=source,
                duration_sec=elapsed,
                reason=reason,
                status="SENT" if ok else "QUEUED_OFFLINE",
            )

    def watchdog_tick(self, now: Optional[float] = None) -> None:
        ts = now if now is not None else time.time()
        with self._lock:
            if self.aerator["state"] == "ON" and self.aerator.get("started_at") is not None:
                max_run = int(self.settings["aerator_max_run_sec"])
                if ts - float(self.aerator["started_at"]) >= max_run:
                    self._set_aerator_state(
                        "OFF",
                        "SAFETY",
                        ts,
                        f"Batas nyala maksimum {max_run} dtk tercapai (cooldown {self.settings['aerator_cooldown_sec']} dtk)",
                        publish=True,
                        apply_cooldown=True,
                    )
                    self.db.insert_alert(
                        ts,
                        "WARNING",
                        "SAFETY",
                        "Kipas + aerator dimatikan otomatis karena mencapai durasi maksimum.",
                    )

            last_ts = self.last_sensor.get("ts")
            stale_sec = int(self.settings["sensor_stale_sec"])
            if last_ts is not None and (ts - float(last_ts)) > stale_sec:
                if not self._stale_alert_raised:
                    self._stale_alert_raised = True
                    self.db.insert_alert(
                        ts,
                        "WARNING",
                        "STALE",
                        f"Data DS18B20 tidak diperbarui > {stale_sec} detik.",
                    )
                if self.aerator["state"] == "ON" and self.mode == "AUTO":
                    self._set_aerator_state(
                        "OFF",
                        "FAILSAFE",
                        ts,
                        f"Sensor stale > {stale_sec} dtk",
                        publish=True,
                    )

    def set_mode(self, new_mode: str, now: Optional[float] = None) -> Tuple[bool, str]:
        ts = now if now is not None else time.time()
        clean = new_mode.strip().upper()
        if clean not in ("AUTO", "MANUAL"):
            return False, "Mode harus AUTO atau MANUAL."
        with self._lock:
            if self.emergency_stop and clean == "AUTO":
                return False, "Reset Emergency Stop terlebih dahulu sebelum kembali ke AUTO."
            self.mode = clean
            self._high_temp_streak = 0
            self.db.insert_alert(ts, "INFO", "MODE", f"Mode operasi diubah menjadi {clean}.")
            return True, f"Mode diubah ke {clean}."

    def manual_aerator(self, state: str, now: Optional[float] = None) -> Tuple[bool, str]:
        ts = now if now is not None else time.time()
        clean = state.strip().upper()
        if clean not in ("ON", "OFF"):
            return False, "State kipas + aerator harus ON atau OFF."
        with self._lock:
            if self.emergency_stop:
                return False, "Emergency Stop aktif. Reset terlebih dahulu."
            if self.mode != "MANUAL":
                return False, "Aktifkan mode MANUAL terlebih dahulu untuk kontrol manual."
            self._set_aerator_state(
                clean, "MANUAL", ts, f"Perintah manual dashboard: {clean}", publish=True
            )
            return True, f"Kipas + aerator diperintahkan {clean} (Manual)."

    def trigger_emergency_stop(self, now: Optional[float] = None) -> Tuple[bool, str]:
        ts = now if now is not None else time.time()
        with self._lock:
            self.emergency_stop = True
            self.mode = "MANUAL"
            self._high_temp_streak = 0
            self._set_aerator_state(
                "OFF", "ESTOP", ts, "Emergency Stop ditekan operator", publish=True
            )
            self.db.insert_alert(
                ts,
                "CRITICAL",
                "ESTOP",
                "EMERGENCY STOP AKTIF: Kipas + aerator dimatikan paksa.",
            )
            return True, "EMERGENCY STOP aktif! Kipas + aerator dimatikan."

    def reset_emergency_stop(self, now: Optional[float] = None) -> Tuple[bool, str]:
        ts = now if now is not None else time.time()
        with self._lock:
            self.emergency_stop = False
            self.db.insert_alert(
                ts,
                "INFO",
                "ESTOP",
                "Emergency Stop direset. Sistem siap (mode MANUAL).",
            )
            return True, "Emergency Stop direset. Pilih mode AUTO jika ingin otomatisasi aktif."

    def update_settings(
        self, updates: Dict[str, Any], now: Optional[float] = None
    ) -> Tuple[bool, Dict[str, Any], list[str], bool]:
        ts = now if now is not None else time.time()
        with self._lock:
            old_broker = self.settings.get("mqtt_broker")
            old_port = self.settings.get("mqtt_port")

            merged, errors = validate_settings_update(self.settings, updates)
            if errors:
                return False, dict(self.settings), errors, False

            self.settings = self.db.save_settings(merged)
            self.detector.update_params(
                min_samples=int(self.settings["anomaly_min_samples"]),
                contamination=float(self.settings["anomaly_contamination"]),
            )
            mqtt_changed = (
                self.settings.get("mqtt_broker") != old_broker
                or int(self.settings.get("mqtt_port", 1883)) != int(old_port or 1883)
            )
            self.db.insert_alert(ts, "INFO", "SETTINGS", "Pengaturan sistem & batas aman diperbarui.")
            return True, dict(self.settings), [], mqtt_changed

    def reset_settings(self, now: Optional[float] = None) -> Dict[str, Any]:
        ts = now if now is not None else time.time()
        with self._lock:
            self.settings = self.db.reset_settings(preserve_mqtt=True)
            self.detector.update_params(
                min_samples=int(self.settings["anomaly_min_samples"]),
                contamination=float(self.settings["anomaly_contamination"]),
            )
            self.db.insert_alert(ts, "INFO", "SETTINGS", "Pengaturan dikembalikan ke nilai default.")
            return dict(self.settings)

    def get_snapshot(
        self, mqtt_status: Optional[Dict[str, Any]] = None, now: Optional[float] = None
    ) -> Dict[str, Any]:
        ts = now if now is not None else time.time()
        with self._lock:
            last_ts = self.last_sensor.get("ts")
            age_sec = round(ts - float(last_ts), 1) if last_ts is not None else None
            stale = age_sec is not None and age_sec > int(self.settings["sensor_stale_sec"])

            aer_run = 0.0
            if self.aerator["state"] == "ON" and self.aerator.get("started_at") is not None:
                aer_run = round(max(0.0, ts - float(self.aerator["started_at"])), 1)

            aer_cd = 0.0
            if self.aerator.get("cooldown_until") is not None:
                aer_cd = round(max(0.0, float(self.aerator["cooldown_until"]) - ts), 1)

            return {
                "server_ts": ts,
                "mode": self.mode,
                "emergency_stop": self.emergency_stop,
                "node_online": self.node_online,
                "sensor": {
                    "temperature": self.last_sensor["temperature"],
                    "valid": self.last_sensor["valid"],
                    "reason": self.last_sensor["reason"],
                    "ts": last_ts,
                    "age_sec": age_sec,
                    "stale": stale,
                },
                "anomaly": dict(self.last_anomaly),
                "aerator": {
                    "state": self.aerator["state"],
                    "source": self.aerator["source"],
                    "run_sec": aer_run,
                    "max_run_sec": int(self.settings["aerator_max_run_sec"]),
                    "cooldown_remaining_sec": aer_cd,
                },
                "settings": dict(self.settings),
                "mqtt": mqtt_status or {"connected": False},
            }
