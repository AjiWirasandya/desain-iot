# Project Proteus — Monitoring Suhu Kolam Ikan Berbasis IoT

Sistem IoT untuk memantau suhu air kolam dengan sensor **DS18B20** dan menyalakan **pompa aerator DC 5V** secara otomatis melalui relay ketika suhu melewati ambang batas. Seluruh sistem berjalan di satu **Raspberry Pi 5**: node sensor, broker MQTT, backend, dan web dashboard.

## Fitur

- Pembacaan suhu real-time setiap 2 detik melalui MQTT
- Kontrol aerator otomatis dengan konfirmasi 2 sampel dan histeresis (default ON ≥ 30,0 °C, OFF ≤ 28,5 °C)
- Mode manual dan Emergency Stop dari dashboard
- Safety interlock: batas durasi nyala, deteksi sensor stale, fail-safe saat node offline (LWT)
- Deteksi anomali suhu dengan Isolation Forest (scikit-learn) dan fallback statistik
- Riwayat data di SQLite, grafik, dan ekspor CSV

## Arsitektur

```
DS18B20 ──▶ raspi_node.py ──MQTT──▶ Mosquitto ──▶ app.py (Flask + Rule Engine + AI + SQLite)
                 ▲                                         │
Relay + Aerator ◀┘◀───────── perintah aerator ─────────────┘
                                                           ▼
                                           Dashboard web (http://<pi>:5000)
```

## Perangkat Keras

| Komponen | Pin Raspberry Pi 5 |
| --- | --- |
| DS18B20 VCC / GND / DATA | Pin 1 (3.3V) / Pin 6 (GND) / Pin 7 (GPIO4) + pull-up 4.7 kΩ |
| Modul relay VCC / GND / IN | Pin 4 (5V) / Pin 9 (GND) / Pin 11 (GPIO17) |
| Pompa aerator DC 5V | Terminal relay COM + NO, catu daya adaptor 5V terpisah |

> **Catatan relay:** modul relay 5V aktif-LOW tidak bisa dimatikan oleh logika HIGH 3.3V dari GPIO. Karena itu `raspi_node.py` mengendalikan relay dengan `pinctrl`: ON = pin ditarik LOW, OFF = pin dilepas (input tanpa pull).

## Instalasi (Raspberry Pi OS Lite 64-bit)

```bash
# Aktifkan 1-Wire untuk DS18B20, lalu reboot
echo "dtoverlay=w1-gpio" | sudo tee -a /boot/firmware/config.txt

# Dependensi
sudo apt update
sudo apt install -y mosquitto mosquitto-clients python3-flask python3-paho-mqtt python3-sklearn python3-numpy

# Konfigurasi broker
sudo cp deploy/proteus-mosquitto.conf /etc/mosquitto/conf.d/proteus.conf
sudo systemctl enable --now mosquitto
```

## Menjalankan

Sebagai service (otomatis jalan saat boot). Sesuaikan `WorkingDirectory` dan `User` di file service bila path atau username berbeda:

```bash
sudo cp deploy/proteus-*.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now proteus-backend proteus-node
```

Atau manual untuk pengujian (dua terminal):

```bash
python3 app.py
python3 raspi_node.py
```

Dashboard: `http://<hostname-pi>.local:5000`

## Topik MQTT

| Arah | Topik | Payload |
| --- | --- | --- |
| Node → Backend | `pond/01/sensors` | `{"temperature": 29.4, "valid": true}` |
| Node → Backend | `pond/01/status` | `online` / `offline` (LWT) |
| Backend → Node | `pond/01/actuators/aerator/set` | `{"state": "ON", "duration_sec": 600, "source": "AUTO"}` |

## Struktur Folder

```
app.py              Entry point backend Flask + REST API
raspi_node.py       Node sensor DS18B20 + relay aerator
backend/            config, database, controller (rule engine), anomaly (AI), mqtt_client
templates/, static/ Dashboard web
tests/              Pengujian unit & integrasi
deploy/             Konfigurasi Mosquitto dan service systemd
wokwi/              Simulasi node pada ESP32 (Wokwi)
```

## Pengujian

```bash
python3 -m unittest tests.test_backend -v
```

## Konfigurasi

Ambang suhu, durasi maksimum aerator, dan parameter AI diatur dari tab **Pengaturan & Ambang** di dashboard dan tersimpan di SQLite. Tanpa konfigurasi tambahan, sistem memakai nilai default di `backend/config.py`. File `.env.example` hanya contoh dan tidak dibaca otomatis oleh program.
