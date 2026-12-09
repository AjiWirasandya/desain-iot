from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from backend.config import DEFAULT_SETTINGS


class Database:
    def __init__(self, db_path: str = "data/proteus.db") -> None:
        self.db_path = db_path
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self.init_db()

    def init_db(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS sensor_readings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    temperature REAL,
                    ph REAL,
                    valid INTEGER NOT NULL DEFAULT 1,
                    anomaly_flag INTEGER NOT NULL DEFAULT 0,
                    anomaly_score REAL,
                    anomaly_method TEXT,
                    note TEXT
                )
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_sensor_ts ON sensor_readings(ts DESC)")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS actuator_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    actuator TEXT NOT NULL,
                    action TEXT NOT NULL,
                    source TEXT NOT NULL,
                    volume_ml REAL DEFAULT 0.0,
                    duration_sec REAL DEFAULT 0.0,
                    reason TEXT,
                    status TEXT NOT NULL DEFAULT 'SENT'
                )
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_actuator_ts ON actuator_logs(ts DESC)")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    level TEXT NOT NULL,
                    category TEXT NOT NULL,
                    message TEXT NOT NULL
                )
                """
            )
            cur.execute("CREATE INDEX IF NOT EXISTS idx_alerts_ts ON alerts(ts DESC)")

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )

            for k, v in DEFAULT_SETTINGS.items():
                cur.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (k, json.dumps(v)),
                )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def get_settings(self) -> Dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
            result = dict(DEFAULT_SETTINGS)
            for row in rows:
                try:
                    result[row["key"]] = json.loads(row["value"])
                except json.JSONDecodeError:
                    result[row["key"]] = row["value"]
            return result

    def save_settings(self, settings: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            cur = self._conn.cursor()
            for k, v in settings.items():
                if k in DEFAULT_SETTINGS:
                    cur.execute(
                        "INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)",
                        (k, json.dumps(v)),
                    )
            self._conn.commit()
            return self.get_settings()

    def reset_settings(self, preserve_mqtt: bool = True) -> Dict[str, Any]:
        current = self.get_settings()
        new_cfg = dict(DEFAULT_SETTINGS)
        if preserve_mqtt:
            new_cfg["mqtt_broker"] = current.get("mqtt_broker", DEFAULT_SETTINGS["mqtt_broker"])
            new_cfg["mqtt_port"] = current.get("mqtt_port", DEFAULT_SETTINGS["mqtt_port"])
        return self.save_settings(new_cfg)

    def insert_sensor_reading(
        self,
        ts: float,
        temperature: Optional[float],
        ph: Optional[float],
        valid: bool,
        anomaly_flag: bool = False,
        anomaly_score: Optional[float] = None,
        anomaly_method: str = "",
        note: str = "",
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO sensor_readings
                (ts, temperature, ph, valid, anomaly_flag, anomaly_score, anomaly_method, note)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    temperature,
                    ph,
                    1 if valid else 0,
                    1 if anomaly_flag else 0,
                    anomaly_score,
                    anomaly_method,
                    note,
                ),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_recent_readings(self, limit: int = 120) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, ts, temperature, ph, valid, anomaly_flag, anomaly_score, anomaly_method, note
                FROM sensor_readings
                ORDER BY ts DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def get_valid_readings_for_ai(self, limit: int = 200) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT ts, temperature, ph, anomaly_flag
                FROM sensor_readings
                WHERE valid = 1 AND temperature IS NOT NULL AND ph IS NOT NULL
                ORDER BY ts DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def insert_actuator_log(
        self,
        ts: float,
        actuator: str,
        action: str,
        source: str,
        volume_ml: float = 0.0,
        duration_sec: float = 0.0,
        reason: str = "",
        status: str = "SENT",
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO actuator_logs
                (ts, actuator, action, source, volume_ml, duration_sec, reason, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ts, actuator, action, source, volume_ml, duration_sec, reason, status),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_recent_actuator_logs(self, limit: int = 80) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, ts, actuator, action, source, volume_ml, duration_sec, reason, status
                FROM actuator_logs
                ORDER BY ts DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_daily_dosed_ml(self, reset_ts: float = 0.0, now: Optional[float] = None) -> float:
        now_ts = now if now is not None else time.time()
        try:
            dt = datetime.fromtimestamp(now_ts)
            midnight_ts = datetime(dt.year, dt.month, dt.day).timestamp()
        except (OSError, OverflowError, ValueError):
            midnight_ts = 0.0
        window_start = max(midnight_ts, float(reset_ts or 0.0))

        with self._lock:
            row = self._conn.execute(
                """
                SELECT COALESCE(SUM(volume_ml), 0.0) AS total_ml
                FROM actuator_logs
                WHERE actuator = 'dosing'
                  AND action = 'DOSE'
                  AND status IN ('SENT', 'QUEUED')
                  AND ts >= ?
                """,
                (window_start,),
            ).fetchone()
            return round(float(row["total_ml"]), 3) if row else 0.0

    def insert_alert(
        self, ts: Optional[float], level: str, category: str, message: str
    ) -> int:
        ts_val = ts if ts is not None else time.time()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO alerts (ts, level, category, message)
                VALUES (?, ?, ?, ?)
                """,
                (ts_val, level, category, message),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def get_recent_alerts(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id, ts, level, category, message
                FROM alerts
                ORDER BY ts DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def export_sensors_csv(self, limit: int = 5000) -> str:
        rows = self.get_recent_readings(limit=limit)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            ["id", "timestamp_iso", "temperature_c", "ph", "valid", "anomaly_flag", "anomaly_score", "anomaly_method", "note"]
        )
        for r in rows:
            iso = datetime.fromtimestamp(r["ts"]).isoformat(timespec="seconds")
            writer.writerow(
                [
                    r["id"], iso, r["temperature"], r["ph"], r["valid"],
                    r["anomaly_flag"], r["anomaly_score"], r["anomaly_method"], r["note"],
                ]
            )
        return buf.getvalue()

    def export_actuators_csv(self, limit: int = 5000) -> str:
        rows = self.get_recent_actuator_logs(limit=limit)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            ["id", "timestamp_iso", "actuator", "action", "source", "volume_ml", "duration_sec", "reason", "status"]
        )
        for r in rows:
            iso = datetime.fromtimestamp(r["ts"]).isoformat(timespec="seconds")
            writer.writerow(
                [
                    r["id"], iso, r["actuator"], r["action"], r["source"],
                    r["volume_ml"], r["duration_sec"], r["reason"], r["status"],
                ]
            )
        return buf.getvalue()
