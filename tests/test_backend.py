from __future__ import annotations

import os
import tempfile
import unittest

from app import create_app
from backend.config import TOPIC_AERATOR_SET
from backend.controller import PondController
from backend.database import Database


class TestProteusBackend(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmpdir.name, "test_proteus.db")
        self.published = []

        def fake_publish(topic, payload):
            self.published.append((topic, payload))
            return True

        self.db = Database(db_path=self.db_path)
        self.ctrl = PondController(db=self.db, publish_fn=fake_publish)
        self.ctrl.handle_lwt_status("online", now=1000.0)

    def tearDown(self) -> None:
        self.db.close()
        self._tmpdir.cleanup()

    def test_aerator_confirmation_hysteresis_and_timeout(self) -> None:
        self.ctrl.handle_sensor_data({"temperature": 30.5, "valid": True}, now=1010.0)
        self.assertEqual(self.ctrl.aerator["state"], "OFF")

        self.ctrl.handle_sensor_data({"temperature": 30.8, "valid": True}, now=1015.0)
        self.assertEqual(self.ctrl.aerator["state"], "ON")
        self.assertEqual(self.published[-1][0], TOPIC_AERATOR_SET)
        self.assertEqual(self.published[-1][1]["state"], "ON")

        self.ctrl.handle_sensor_data({"temperature": 29.2, "valid": True}, now=1020.0)
        self.assertEqual(self.ctrl.aerator["state"], "ON")

        self.ctrl.handle_sensor_data({"temperature": 28.4, "valid": True}, now=1025.0)
        self.assertEqual(self.ctrl.aerator["state"], "OFF")

        self.ctrl.handle_sensor_data({"temperature": 30.5, "valid": True}, now=1030.0)
        self.ctrl.handle_sensor_data({"temperature": 30.6, "valid": True}, now=1035.0)
        self.assertEqual(self.ctrl.aerator["state"], "ON")

        self.ctrl.watchdog_tick(now=1640.0)
        self.assertEqual(self.ctrl.aerator["state"], "OFF")
        self.assertEqual(self.ctrl.aerator["source"], "SAFETY")
        self.assertIsNotNone(self.ctrl.aerator["cooldown_until"])

    def test_failsafe_invalid_sensor_and_anomaly_detection(self) -> None:
        t_now = 2000.0
        for i in range(22):
            temp = 27.5 + (i % 3) * 0.1
            self.ctrl.handle_sensor_data(
                {"temperature": temp, "valid": True}, now=t_now + i * 5
            )

        status_ai = self.ctrl.detector.get_status()
        if status_ai["sklearn_available"]:
            self.assertTrue(status_ai["model_ready"])

        snap = self.ctrl.handle_sensor_data(
            {"temperature": 38.0, "valid": True}, now=t_now + 200
        )
        self.assertTrue(snap["anomaly"]["is_anomaly"])

        self.ctrl.set_mode("MANUAL", now=t_now + 210)
        self.ctrl.manual_aerator("ON", now=t_now + 215)
        self.ctrl.set_mode("AUTO", now=t_now + 220)
        self.ctrl.handle_sensor_data({"temperature": -127.0, "valid": False}, now=t_now + 225)
        self.assertEqual(self.ctrl.aerator["state"], "OFF")
        self.assertEqual(self.ctrl.aerator["source"], "FAILSAFE")

    def test_manual_override_and_emergency_stop(self) -> None:
        ok, _ = self.ctrl.manual_aerator("ON", now=1000.0)
        self.assertFalse(ok)

        ok_mode, _ = self.ctrl.set_mode("MANUAL", now=1001.0)
        self.assertTrue(ok_mode)
        ok_on, _ = self.ctrl.manual_aerator("ON", now=1002.0)
        self.assertTrue(ok_on)
        self.assertEqual(self.ctrl.aerator["state"], "ON")

        ok_e, _ = self.ctrl.trigger_emergency_stop(now=1005.0)
        self.assertTrue(ok_e)
        self.assertTrue(self.ctrl.emergency_stop)
        self.assertEqual(self.ctrl.aerator["state"], "OFF")

        ok_auto, _ = self.ctrl.set_mode("AUTO", now=1006.0)
        self.assertFalse(ok_auto)

        self.ctrl.reset_emergency_stop(now=1007.0)
        ok_auto2, _ = self.ctrl.set_mode("AUTO", now=1008.0)
        self.assertTrue(ok_auto2)

    def test_flask_endpoints_and_csv_export(self) -> None:
        app = create_app(
            db_path=self.db_path, enable_mqtt=False, enable_watchdog=False
        )
        client = app.test_client()

        r_home = client.get("/")
        self.assertEqual(r_home.status_code, 200)
        self.assertIn(b"Kipas Pendingin + Aerator DC 5V", r_home.data)

        r_state = client.get("/api/state")
        self.assertEqual(r_state.status_code, 200)
        self.assertIn("aerator", r_state.get_json())

        r_mode = client.post("/api/control/mode", json={"mode": "MANUAL"})
        self.assertEqual(r_mode.status_code, 200)
        r_aer = client.post("/api/control/aerator", json={"state": "ON"})
        self.assertEqual(r_aer.status_code, 200)
        self.assertEqual(r_aer.get_json()["state"]["aerator"]["state"], "ON")

        r_bad = client.post(
            "/api/settings", json={"temp_high_c": 29.0, "temp_low_c": 29.0}
        )
        self.assertEqual(r_bad.status_code, 400)

        r_csv1 = client.get("/api/export/sensors.csv")
        self.assertEqual(r_csv1.status_code, 200)
        r_csv2 = client.get("/api/export/actuators.csv")
        self.assertEqual(r_csv2.status_code, 200)

        app.config["STOP_EVENT"].set()
        app.config["DB"].close()


if __name__ == "__main__":
    unittest.main()
