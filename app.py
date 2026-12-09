from __future__ import annotations

import logging
import os
import threading

from flask import Flask, Response, jsonify, render_template, request

from backend.config import TOPIC_AERATOR_SET, TOPIC_SENSORS, TOPIC_STATUS
from backend.controller import PondController
from backend.database import Database
from backend.mqtt_client import MQTTBridge

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("proteus.app")


def create_app(
    db_path: str | None = None,
    enable_mqtt: bool = True,
    enable_watchdog: bool = True,
) -> Flask:
    app = Flask(__name__, template_folder="templates", static_folder="static")

    resolved_db = db_path or os.environ.get("DB_PATH", "data/proteus.db")
    db = Database(db_path=resolved_db)
    controller = PondController(db=db)

    cfg = db.get_settings()
    mqtt_bridge = MQTTBridge(
        controller=controller,
        broker=str(cfg["mqtt_broker"]),
        port=int(cfg["mqtt_port"]),
    )
    if enable_mqtt:
        mqtt_bridge.start()

    stop_event = threading.Event()
    if enable_watchdog:

        def _watchdog_loop() -> None:
            while not stop_event.is_set():
                try:
                    controller.watchdog_tick()
                except Exception as exc:
                    logger.exception("Watchdog error: %s", exc)
                stop_event.wait(1.0)

        t = threading.Thread(target=_watchdog_loop, name="proteus-watchdog", daemon=True)
        t.start()

    app.config["DB"] = db
    app.config["CONTROLLER"] = controller
    app.config["MQTT_BRIDGE"] = mqtt_bridge
    app.config["STOP_EVENT"] = stop_event

    @app.get("/")
    def index():
        return render_template(
            "index.html",
            topics={
                "sensors": TOPIC_SENSORS,
                "status": TOPIC_STATUS,
                "aerator_set": TOPIC_AERATOR_SET,
            },
        )

    @app.get("/api/state")
    def api_state():
        snap = controller.get_snapshot(mqtt_status=mqtt_bridge.get_status())
        snap["alerts"] = db.get_recent_alerts(limit=30)
        return jsonify(snap)

    @app.get("/api/history")
    def api_history():
        limit = min(500, max(10, request.args.get("limit", default=80, type=int)))
        return jsonify(
            {
                "readings": db.get_recent_readings(limit=limit),
                "actuators": db.get_recent_actuator_logs(limit=60),
                "alerts": db.get_recent_alerts(limit=50),
            }
        )

    @app.post("/api/control/mode")
    def api_control_mode():
        data = request.get_json(silent=True) or {}
        ok, msg = controller.set_mode(str(data.get("mode", "")))
        return jsonify(
            {
                "ok": ok,
                "message": msg,
                "state": controller.get_snapshot(mqtt_status=mqtt_bridge.get_status()),
            }
        ), (200 if ok else 400)

    @app.post("/api/control/aerator")
    def api_control_aerator():
        data = request.get_json(silent=True) or {}
        ok, msg = controller.manual_aerator(str(data.get("state", "")))
        return jsonify(
            {
                "ok": ok,
                "message": msg,
                "state": controller.get_snapshot(mqtt_status=mqtt_bridge.get_status()),
            }
        ), (200 if ok else 400)

    @app.post("/api/control/emergency-stop")
    def api_emergency_stop():
        ok, msg = controller.trigger_emergency_stop()
        return jsonify(
            {
                "ok": ok,
                "message": msg,
                "state": controller.get_snapshot(mqtt_status=mqtt_bridge.get_status()),
            }
        )

    @app.post("/api/control/emergency-reset")
    def api_emergency_reset():
        ok, msg = controller.reset_emergency_stop()
        return jsonify(
            {
                "ok": ok,
                "message": msg,
                "state": controller.get_snapshot(mqtt_status=mqtt_bridge.get_status()),
            }
        )

    @app.get("/api/settings")
    def api_get_settings():
        return jsonify({"ok": True, "settings": db.get_settings()})

    @app.post("/api/settings")
    def api_save_settings():
        data = request.get_json(silent=True) or {}
        ok, saved, errors, mqtt_changed = controller.update_settings(data)
        if ok and mqtt_changed and enable_mqtt:
            mqtt_bridge.reconnect(str(saved["mqtt_broker"]), int(saved["mqtt_port"]))
        return jsonify(
            {
                "ok": ok,
                "settings": saved,
                "errors": errors,
                "message": (
                    "Pengaturan berhasil disimpan."
                    if ok
                    else "Gagal menyimpan pengaturan: " + " | ".join(errors)
                ),
            }
        ), (200 if ok else 400)

    @app.post("/api/settings/reset")
    def api_reset_settings():
        saved = controller.reset_settings()
        return jsonify(
            {
                "ok": True,
                "settings": saved,
                "message": "Pengaturan dikembalikan ke default (alamat MQTT dipertahankan).",
            }
        )

    @app.get("/api/export/sensors.csv")
    def api_export_sensors_csv():
        csv_data = db.export_sensors_csv()
        return Response(
            csv_data,
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=proteus_sensors.csv"},
        )

    @app.get("/api/export/actuators.csv")
    def api_export_actuators_csv():
        csv_data = db.export_actuators_csv()
        return Response(
            csv_data,
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=proteus_actuators.csv"},
        )

    return app


if __name__ == "__main__":
    flask_app = create_app()
    port = int(os.environ.get("PORT", "5000"))
    logger.info("Project Proteus Dashboard aktif pada http://0.0.0.0:%d", port)
    try:
        flask_app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)
    finally:
        flask_app.config["STOP_EVENT"].set()
        flask_app.config["MQTT_BRIDGE"].stop()
        flask_app.config["DB"].close()
