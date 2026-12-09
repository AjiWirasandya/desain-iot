#include <WiFi.h>
#include <PubSubClient.h>
#include <OneWire.h>
#include <DallasTemperature.h>
#include <ArduinoJson.h>

const char* WIFI_SSID     = "Wokwi-GUEST";
const char* WIFI_PASSWORD = "";

const char* MQTT_BROKER   = "broker.hivemq.com";
const int   MQTT_PORT     = 1883;

const char* TOPIC_SENSORS     = "pond/01/sensors";
const char* TOPIC_STATUS      = "pond/01/status";
const char* TOPIC_AERATOR_SET = "pond/01/actuators/aerator/set";

const int PIN_DS18B20 = 4;
const int PIN_RELAY   = 26;

const unsigned long SENSOR_INTERVAL_MS = 2000UL;
const unsigned long MAX_LOCAL_PUMP_MS  = 600000UL;
const float TEMP_THRESHOLD_HIGH        = 30.0f;
const float TEMP_THRESHOLD_LOW         = 28.5f;

OneWire oneWire(PIN_DS18B20);
DallasTemperature ds18b20(&oneWire);

WiFiClient espClient;
PubSubClient mqtt(espClient);

bool pumpOn = false;
bool manualOverride = false;
unsigned long pumpOffAtMs = 0;
unsigned long lastSensorSendMs = 0;

void setAeratorPump(bool on, unsigned long durationMs) {
  if (on) {
    unsigned long dur = durationMs;
    if (dur == 0 || dur > MAX_LOCAL_PUMP_MS) dur = MAX_LOCAL_PUMP_MS;
    digitalWrite(PIN_RELAY, HIGH);
    pumpOn = true;
    pumpOffAtMs = millis() + dur;
    Serial.printf("[ACTUATOR] Pompa Aerator ON (%lu detik)\n", dur / 1000UL);
  } else {
    digitalWrite(PIN_RELAY, LOW);
    pumpOn = false;
    pumpOffAtMs = 0;
    Serial.println("[ACTUATOR] Pompa Aerator OFF");
  }
}

void mqttCallback(char* topic, byte* payload, unsigned int length) {
  String msg;
  msg.reserve(length + 1);
  for (unsigned int i = 0; i < length; i++) msg += (char)payload[i];
  Serial.printf("[MQTT RX] %s -> %s\n", topic, msg.c_str());

  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, msg);
  if (err) {
    Serial.print("[ERR] JSON tidak valid: ");
    Serial.println(err.c_str());
    return;
  }

  if (strcmp(topic, TOPIC_AERATOR_SET) == 0) {
    const char* state = doc["state"] | "OFF";
    unsigned long durSec = doc["duration_sec"] | 600;
    if (strcasecmp(state, "AUTO") == 0) {
      manualOverride = false;
      Serial.println("[MODE] Kembali ke kontrol otomatis suhu");
    } else if (strcasecmp(state, "ON") == 0) {
      manualOverride = true;
      setAeratorPump(true, durSec * 1000UL);
    } else {
      manualOverride = true;
      setAeratorPump(false, 0);
    }
  }
}

void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;
  Serial.printf("[WIFI] Menghubungkan ke %s", WIFI_SSID);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  while (WiFi.status() != WL_CONNECTED) {
    delay(300);
    Serial.print(".");
  }
  Serial.print("\n[WIFI] Terhubung! IP: ");
  Serial.println(WiFi.localIP());
}

void connectMQTT() {
  while (!mqtt.connected()) {
    String clientId = "proteus-esp32-" + String((uint32_t)ESP.getEfuseMac(), HEX);
    Serial.printf("[MQTT] Menghubungkan ke %s:%d...\n", MQTT_BROKER, MQTT_PORT);
    if (mqtt.connect(clientId.c_str(), TOPIC_STATUS, 1, true, "offline")) {
      Serial.println("[MQTT] Terhubung!");
      mqtt.publish(TOPIC_STATUS, "online", true);
      mqtt.subscribe(TOPIC_AERATOR_SET, 1);
    } else {
      Serial.printf("[MQTT] Gagal (rc=%d), coba lagi 3 detik...\n", mqtt.state());
      delay(3000);
    }
  }
}

void updateLocalSafetyTimers() {
  if (pumpOn && (long)(millis() - pumpOffAtMs) >= 0) {
    Serial.println("[SAFETY] Timeout pompa tercapai -> OFF");
    setAeratorPump(false, 0);
  }
}

void sendSensorReading() {
  ds18b20.requestTemperatures();
  float tempC = ds18b20.getTempCByIndex(0);
  bool tempOk = (tempC != DEVICE_DISCONNECTED_C && tempC > -10.0f && tempC < 85.0f);

  if (tempOk && !manualOverride) {
    if (!pumpOn && tempC >= TEMP_THRESHOLD_HIGH) {
      setAeratorPump(true, MAX_LOCAL_PUMP_MS);
    } else if (pumpOn && tempC <= TEMP_THRESHOLD_LOW) {
      setAeratorPump(false, 0);
    }
  } else if (!tempOk && pumpOn) {
    setAeratorPump(false, 0);
  }

  JsonDocument doc;
  doc["temperature"] = tempOk ? roundf(tempC * 100.0f) / 100.0f : -127.0f;
  doc["valid"]       = tempOk;
  doc["aerator_on"]  = pumpOn;

  char out[128];
  serializeJson(doc, out, sizeof(out));
  mqtt.publish(TOPIC_SENSORS, out);
  Serial.printf("[MQTT TX] %s -> %s\n", TOPIC_SENSORS, out);
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_RELAY, OUTPUT);
  digitalWrite(PIN_RELAY, LOW);

  ds18b20.begin();
  connectWiFi();

  mqtt.setServer(MQTT_BROKER, MQTT_PORT);
  mqtt.setCallback(mqttCallback);
}

void loop() {
  connectWiFi();
  connectMQTT();
  mqtt.loop();
  updateLocalSafetyTimers();

  unsigned long now = millis();
  if (now - lastSensorSendMs >= SENSOR_INTERVAL_MS) {
    lastSensorSendMs = now;
    sendSensorReading();
  }
}
