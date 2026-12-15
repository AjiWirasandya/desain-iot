from __future__ import annotations

import os
from typing import Any, Dict, Tuple

TOPIC_SENSORS = "pond/01/sensors"
TOPIC_STATUS = "pond/01/status"
TOPIC_AERATOR_SET = "pond/01/actuators/aerator/set"

PHYSICAL_TEMP_MIN = -10.0
PHYSICAL_TEMP_MAX = 85.0

DEFAULT_SETTINGS: Dict[str, Any] = {
    "mqtt_broker": os.environ.get("MQTT_BROKER", "127.0.0.1"),
    "mqtt_port": int(os.environ.get("MQTT_PORT", "1883")),
    "temp_high_c": 30.0,
    "temp_low_c": 28.5,
    "temp_confirm_samples": 2,
    "aerator_max_run_sec": 600,
    "aerator_cooldown_sec": 60,
    "sensor_stale_sec": 30,
    "anomaly_min_samples": 20,
    "anomaly_contamination": 0.05,
}

SETTING_SPECS: Dict[str, Tuple[type, Any, Any]] = {
    "mqtt_broker": (str, 1, 255),
    "mqtt_port": (int, 1, 65535),
    "temp_high_c": (float, 24.0, 40.0),
    "temp_low_c": (float, 20.0, 38.0),
    "temp_confirm_samples": (int, 1, 10),
    "aerator_max_run_sec": (int, 30, 3600),
    "aerator_cooldown_sec": (int, 10, 1800),
    "sensor_stale_sec": (int, 5, 300),
    "anomaly_min_samples": (int, 10, 100),
    "anomaly_contamination": (float, 0.01, 0.25),
}


def validate_settings_update(
    current: Dict[str, Any], updates: Dict[str, Any]
) -> Tuple[Dict[str, Any], list[str]]:
    merged = dict(current)
    errors: list[str] = []

    for key, raw_val in updates.items():
        if key not in SETTING_SPECS:
            continue
        expected_type, min_v, max_v = SETTING_SPECS[key]

        if expected_type is str:
            val = str(raw_val).strip()
            if not (min_v <= len(val) <= max_v):
                errors.append(f"{key} tidak boleh kosong.")
                continue
            merged[key] = val
        elif expected_type is int:
            try:
                val = int(float(raw_val))
            except (TypeError, ValueError):
                errors.append(f"{key} harus berupa bilangan bulat.")
                continue
            if not (min_v <= val <= max_v):
                errors.append(f"{key} harus di antara {min_v} dan {max_v}.")
                continue
            merged[key] = val
        elif expected_type is float:
            try:
                val = float(raw_val)
            except (TypeError, ValueError):
                errors.append(f"{key} harus berupa angka.")
                continue
            if not (min_v <= val <= max_v):
                errors.append(f"{key} harus di antara {min_v} dan {max_v}.")
                continue
            merged[key] = round(val, 4)

    if merged["temp_low_c"] >= merged["temp_high_c"] - 0.3:
        errors.append(
            "Suhu mati aktuator (histeresis) harus minimal 0.3 °C lebih rendah dari suhu nyala."
        )

    return merged, errors
