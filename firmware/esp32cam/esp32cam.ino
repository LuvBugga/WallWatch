/*
 * WallWatch ESP32-CAM firmware
 * Board: AI Thinker ESP32-CAM / OV2640
 * Sensors: DHT22 (GPIO15), MPU6050 (SDA GPIO13, SCL GPIO14)
 *
 * Cloud mode is deliberately disabled in secrets.example.h until the API is
 * reachable through HTTPS with a trusted CA certificate. Never use
 * WiFiClientSecure::setInsecure() for WallWatch device authentication.
 */

#include <Arduino.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <Wire.h>
#include <DHT.h>
#include <esp_camera.h>
#include <esp_system.h>
#include <esp_heap_caps.h>
#include <time.h>
#include <math.h>
#include <string.h>

#if __has_include(<esp_arduino_version.h>)
  #include <esp_arduino_version.h>
#endif

#include "secrets.h"

// ---------------------------- Hardware ----------------------------
static constexpr int DHT_PIN = 15;       // ESP32 strapping pin: cold-boot test required
static constexpr int I2C_SDA_PIN = 13;
static constexpr int I2C_SCL_PIN = 14;
static constexpr uint32_t DHT_INTERVAL_MS = 2500;
static constexpr uint32_t MPU_POLL_INTERVAL_MS = 100;   // 10 Hz firmware polling
static constexpr uint32_t MPU_INIT_RETRY_INTERVAL_MS = 5000;
static constexpr uint32_t TELEMETRY_INTERVAL_MS = 10000;
static constexpr uint32_t WIFI_RETRY_INTERVAL_MS = 5000;
static constexpr uint32_t HTTP_TIMEOUT_MS = 15000;
static constexpr uint32_t IMAGE_HTTP_TIMEOUT_MS = 30000;
static constexpr size_t MAX_IMAGE_BYTES = 10UL * 1024UL * 1024UL;

static const char *FIRMWARE_VERSION = "0.1.0";

DHT dht(DHT_PIN, DHT22);

bool mpuAvailable = false;
bool dhtHasValidReading = false;
bool mpuHasValidReading = false;

float temperatureC = NAN;
float humidityPercent = NAN;
float accelX = NAN, accelY = NAN, accelZ = NAN;
float gyroX = NAN, gyroY = NAN, gyroZ = NAN;

String dhtMeasuredAt;
String mpuMeasuredAt;
String pendingTelemetryId;
String pendingTelemetryBody;
String apiBase;

uint32_t lastDhtPoll = 0;
uint32_t lastMpuPoll = 0;
uint32_t lastMpuInitAttempt = 0;
uint32_t lastTelemetryAttempt = 0;
uint32_t lastWifiAttempt = 0;
uint32_t lastIdentityAttempt = 0;
bool clockIsSynced = false;
bool ntpConfigured = false;
bool deviceAuthenticated = false;
String authenticatedDeviceUid;

// ---------------------------- Camera pins ----------------------------
// AI Thinker ESP32-CAM OV2640 pin map.
static camera_config_t makeCameraConfig() {
  camera_config_t config = {};
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = 5;
  config.pin_d1 = 18;
  config.pin_d2 = 19;
  config.pin_d3 = 21;
  config.pin_d4 = 36;
  config.pin_d5 = 39;
  config.pin_d6 = 34;
  config.pin_d7 = 35;
  config.pin_xclk = 0;
  config.pin_pclk = 22;
  config.pin_vsync = 25;
  config.pin_href = 23;
#if defined(ESP_ARDUINO_VERSION_MAJOR) && ESP_ARDUINO_VERSION_MAJOR >= 3
  config.pin_sccb_sda = 26;
  config.pin_sccb_scl = 27;
#else
  // ESP32 Arduino core 2.x used the historical "sscb" spelling.
  config.pin_sscb_sda = 26;
  config.pin_sscb_scl = 27;
#endif
  config.pin_pwdn = 32;
  config.pin_reset = -1;
  config.xclk_freq_hz = 20000000;
  config.pixel_format = PIXFORMAT_JPEG;
  config.frame_size = psramFound() ? FRAMESIZE_SVGA : FRAMESIZE_VGA;
  config.jpeg_quality = 12;
  config.fb_count = 1;
  return config;
}

// ---------------------------- Common helpers ----------------------------
static bool timeReady() {
  return time(nullptr) > 1700000000;
}

static bool utcTimestamp(String &out) {
  time_t now = time(nullptr);
  if (now <= 1700000000) return false;
  struct tm utcInfo;
  if (gmtime_r(&now, &utcInfo) == nullptr) return false;
  char buffer[25];
  if (strftime(buffer, sizeof(buffer), "%Y-%m-%dT%H:%M:%SZ", &utcInfo) == 0) return false;
  out = buffer;
  return true;
}

static String makeUuid() {
  uint8_t b[16];
  esp_fill_random(b, sizeof(b));
  b[6] = (b[6] & 0x0F) | 0x40; // UUID v4
  b[8] = (b[8] & 0x3F) | 0x80;
  char s[37];
  snprintf(s, sizeof(s),
    "%02x%02x%02x%02x-%02x%02x-%02x%02x-%02x%02x-%02x%02x%02x%02x%02x%02x",
    b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7],
    b[8], b[9], b[10], b[11], b[12], b[13], b[14], b[15]);
  return String(s);
}

static bool finite6(float a, float b, float c, float d, float e, float f) {
  return isfinite(a) && isfinite(b) && isfinite(c) &&
         isfinite(d) && isfinite(e) && isfinite(f);
}

static void printTlsMemory(const char *label) {
  Serial.printf("%s internal_free=%u internal_largest=%u psram_free=%u\n",
                label,
                heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT),
                heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT),
                psramFound() ? heap_caps_get_free_size(MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT) : 0);
}

static bool cloudConfigured() {
#if WALLWATCH_CLOUD_ENABLED
  return strlen(WALLWATCH_WIFI_SSID) > 0 &&
         strlen(WALLWATCH_WIFI_PASSWORD) > 0 &&
         strlen(WALLWATCH_API_BASE_URL) > 8 &&
         strlen(WALLWATCH_DEVICE_TOKEN) >= 32;
#else
  return false;
#endif
}

static String apiUrl(const char *path) {
  return apiBase + path;
}

static bool beginVerifiedHttp(HTTPClient &http, WiFiClientSecure &tls,
                              const String &url, uint32_t timeoutMs) {
  // Verify HTTPS using the ESP32 Arduino core's built-in Mozilla CA bundle.
  // This validates the server certificate chain; there is intentionally no insecure fallback.
  tls.useBuiltinCACertBundle();
  http.setConnectTimeout(10000);
  http.setTimeout(timeoutMs);
  http.setReuse(false);
  if (!http.begin(tls, url)) {
    Serial.println("HTTP begin failed");
    return false;
  }
  http.addHeader("Authorization", String("Bearer ") + WALLWATCH_DEVICE_TOKEN);
  return true;
}

static void setCommonHeaders(HTTPClient &http) {
  http.addHeader("Accept", "application/json");
}

// ---------------------------- MPU6050 low-level I2C driver ----------------------------
// Avoid Adafruit Unified Sensor here: esp_camera.h also declares a global
// type named sensor_t, which conflicts with Adafruit Unified Sensor's sensor_t.
// Register-level access keeps the firmware small and avoids that namespace collision.
static uint8_t mpuAddress = 0x68;

static bool mpuWriteRegister(uint8_t reg, uint8_t value) {
  Wire.beginTransmission(mpuAddress);
  Wire.write(reg);
  Wire.write(value);
  return Wire.endTransmission() == 0;
}

static bool mpuReadRegisters(uint8_t startReg, uint8_t *buffer, size_t length) {
  if (buffer == nullptr || length == 0 || length > 32) return false;

  Wire.beginTransmission(mpuAddress);
  Wire.write(startReg);
  if (Wire.endTransmission(false) != 0) return false;

  const uint8_t received = Wire.requestFrom(
      static_cast<uint8_t>(mpuAddress),
      static_cast<uint8_t>(length),
      static_cast<uint8_t>(true));
  if (received != length) {
    while (Wire.available()) (void)Wire.read();
    return false;
  }

  for (size_t i = 0; i < length; ++i) {
    if (!Wire.available()) return false;
    buffer[i] = static_cast<uint8_t>(Wire.read());
  }
  return true;
}

static int16_t readSigned16(const uint8_t highByte, const uint8_t lowByte) {
  return static_cast<int16_t>((static_cast<uint16_t>(highByte) << 8) | lowByte);
}

// ---------------------------- Sensors ----------------------------
static bool initMpu6050() {
  // Typical GY-521 boards use AD0=LOW (0x68). Also allow AD0=HIGH (0x69).
  const uint8_t addresses[] = { 0x68, 0x69 };
  bool found = false;
  for (size_t i = 0; i < sizeof(addresses); ++i) {
    mpuAddress = addresses[i];
    uint8_t identity = 0;
    if (mpuReadRegisters(0x75, &identity, 1) && identity == 0x68) {
      found = true;
      break;
    }
  }

  if (!found) {
    Serial.println("WARNING: MPU6050 not detected at 0x68 or 0x69; telemetry will report unavailable");
    return false;
  }

  // Wake device and select the X-gyro PLL clock.
  bool configured = mpuWriteRegister(0x6B, 0x01);
  delay(100);
  // DLPF_CFG=4: approximately 20/21 Hz low-pass bandwidth; with DLPF
  // enabled the internal sample-rate base is 1 kHz.
  configured = configured && mpuWriteRegister(0x1A, 0x04);
  // 1 kHz / (1 + 9) = 100 Hz configured sensor output data rate.
  configured = configured && mpuWriteRegister(0x19, 9);
  // Gyroscope full scale: +/-500 degrees/second.
  configured = configured && mpuWriteRegister(0x1B, 0x08);
  // Accelerometer full scale: +/-8 g.
  configured = configured && mpuWriteRegister(0x1C, 0x10);
  // Disable FIFO and interrupts; firmware polls the data registers directly.
  configured = configured && mpuWriteRegister(0x23, 0x00);
  configured = configured && mpuWriteRegister(0x38, 0x00);

  if (configured) {
    Serial.printf("MPU6050 detected at 0x%02X; configured ODR 100 Hz; firmware poll 10 Hz\n", mpuAddress);
  } else {
    Serial.println("WARNING: MPU6050 detected but register configuration failed");
  }
  return configured;
}

static void initSensors() {
  dht.begin();
  Serial.printf("DHT22 initialized on GPIO%d; sample interval %lu ms\n",
                DHT_PIN, static_cast<unsigned long>(DHT_INTERVAL_MS));

  Wire.begin(I2C_SDA_PIN, I2C_SCL_PIN);
  Wire.setClock(100000);
  lastMpuInitAttempt = millis();
  mpuAvailable = initMpu6050();
}

static void pollDht(uint32_t nowMs) {
  if (nowMs - lastDhtPoll < DHT_INTERVAL_MS) return;
  lastDhtPoll = nowMs;

  float t = dht.readTemperature();
  float h = dht.readHumidity();
  if (isfinite(t) && isfinite(h) && t >= -40.0f && t <= 80.0f && h >= 0.0f && h <= 100.0f) {
    temperatureC = t;
    humidityPercent = h;
    dhtHasValidReading = true;
    String stamp;
    dhtMeasuredAt = utcTimestamp(stamp) ? stamp : String();
  } else {
    // Do not reuse the previous sample after a read failure.
    temperatureC = NAN;
    humidityPercent = NAN;
    dhtHasValidReading = false;
    dhtMeasuredAt = "";
    Serial.println("DHT22 read_error");
  }
}

static void pollMpu(uint32_t nowMs) {
  if (nowMs - lastMpuPoll < MPU_POLL_INTERVAL_MS) return;
  lastMpuPoll = nowMs;

  if (!mpuAvailable) {
    if (nowMs - lastMpuInitAttempt >= MPU_INIT_RETRY_INTERVAL_MS) {
      lastMpuInitAttempt = nowMs;
      mpuAvailable = initMpu6050();
    }
    if (!mpuAvailable) {
      mpuHasValidReading = false;
      return;
    }
  }

  uint8_t raw[14];
  if (!mpuReadRegisters(0x3B, raw, sizeof(raw))) {
    accelX = accelY = accelZ = gyroX = gyroY = gyroZ = NAN;
    mpuHasValidReading = false;
    mpuMeasuredAt = "";
    Serial.println("MPU6050 read_error: I2C register read failed");
    return;
  }

  const int16_t rawAx = readSigned16(raw[0], raw[1]);
  const int16_t rawAy = readSigned16(raw[2], raw[3]);
  const int16_t rawAz = readSigned16(raw[4], raw[5]);
  const int16_t rawGx = readSigned16(raw[8], raw[9]);
  const int16_t rawGy = readSigned16(raw[10], raw[11]);
  const int16_t rawGz = readSigned16(raw[12], raw[13]);

  // +/-8 g range: 4096 LSB/g. Convert g to m/s^2.
  constexpr float ACCEL_MPS2_PER_LSB = 9.80665f / 4096.0f;
  // +/-500 degrees/s range: 65.5 LSB/(degree/s). Convert to rad/s.
  constexpr float GYRO_RAD_S_PER_LSB = 0.017453292519943295f / 65.5f;
  const float ax = rawAx * ACCEL_MPS2_PER_LSB;
  const float ay = rawAy * ACCEL_MPS2_PER_LSB;
  const float az = rawAz * ACCEL_MPS2_PER_LSB;
  const float gx = rawGx * GYRO_RAD_S_PER_LSB;
  const float gy = rawGy * GYRO_RAD_S_PER_LSB;
  const float gz = rawGz * GYRO_RAD_S_PER_LSB;

  if (!finite6(ax, ay, az, gx, gy, gz)) {
    accelX = accelY = accelZ = gyroX = gyroY = gyroZ = NAN;
    mpuHasValidReading = false;
    mpuMeasuredAt = "";
    return;
  }

  accelX = ax; accelY = ay; accelZ = az;
  gyroX = gx; gyroY = gy; gyroZ = gz;
  mpuHasValidReading = true;
  String stamp;
  mpuMeasuredAt = utcTimestamp(stamp) ? stamp : String();
}

static void printSensorStatus() {
  Serial.println("\n--- WallWatch sensor status ---");
  if (dhtHasValidReading) {
    Serial.printf("DHT22: ok | %.2f C | %.2f %% RH | %s\n",
                  temperatureC, humidityPercent,
                  dhtMeasuredAt.length() ? dhtMeasuredAt.c_str() : "clock-not-synced");
  } else {
    Serial.println("DHT22: read_error / no valid sample yet");
  }

  if (mpuHasValidReading) {
    Serial.printf("MPU6050: ok | accel %.3f, %.3f, %.3f m/s^2 | gyro %.4f, %.4f, %.4f rad/s | %s\n",
      accelX, accelY, accelZ, gyroX, gyroY, gyroZ,
      mpuMeasuredAt.length() ? mpuMeasuredAt.c_str() : "clock-not-synced");
  } else {
    Serial.printf("MPU6050: %s\n", mpuAvailable ? "read_error / no valid sample yet" : "unavailable");
  }
  Serial.printf("PSRAM: %s | free heap: %u bytes\n", psramFound() ? "present" : "not found", ESP.getFreeHeap());
  Serial.printf("Wi-Fi: %s\n", WiFi.isConnected() ? "connected" : "disconnected");
  Serial.printf(
    "Clock: %s | Epoch: %lld\n",
    timeReady() ? "trusted" : "not synchronized",
    static_cast<long long>(time(nullptr))
  );

  Serial.printf(
    "Device authentication: %s\n",
    deviceAuthenticated
      ? authenticatedDeviceUid.c_str()
      : "not authenticated"
  );
  Serial.println("------------------------------\n");
}

// ---------------------------- Wi-Fi and device identity ----------------------------
static void startWifi() {
  if (!cloudConfigured()) {
    Serial.println("Cloud mode disabled. Running local hardware diagnostics only.");
    return;
  }
  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WALLWATCH_WIFI_SSID, WALLWATCH_WIFI_PASSWORD);
  lastWifiAttempt = millis();
  Serial.print("Connecting to Wi-Fi");
}

static void maintainWifi(uint32_t nowMs) {
  if (!cloudConfigured()) return;
  if (WiFi.status() == WL_CONNECTED) return;
  if (nowMs - lastWifiAttempt >= WIFI_RETRY_INTERVAL_MS) {
    lastWifiAttempt = nowMs;
    Serial.println("Wi-Fi reconnect attempt");
    WiFi.disconnect();
    WiFi.begin(WALLWATCH_WIFI_SSID, WALLWATCH_WIFI_PASSWORD);
  }
}

static bool syncClock() {
  if (!cloudConfigured() || WiFi.status() != WL_CONNECTED) {
    return false;
  }

  if (timeReady()) {
    if (!clockIsSynced) {
      clockIsSynced = true;

      time_t now = time(nullptr);
      struct tm utcInfo;

      if (gmtime_r(&now, &utcInfo)) {
        char buffer[32];
        strftime(buffer, sizeof(buffer),
                 "%Y-%m-%d %H:%M:%S", &utcInfo);

        Serial.printf("NTP synchronized: %s UTC\n", buffer);
      }
    }

    return true;
  }

  if (!ntpConfigured) {
    Serial.println("Requesting NTP time synchronization...");

    configTime(
      0, 0,
      "pool.ntp.org",
      "time.google.com",
      "time.cloudflare.com"
    );

    ntpConfigured = true;
  }

  return false;
}

static String apiHostname() {
  String host = apiBase;
  if (host.startsWith("https://")) host.remove(0, 8);
  else if (host.startsWith("http://")) host.remove(0, 7);
  const int slash = host.indexOf('/');
  if (slash >= 0) host = host.substring(0, slash);
  const int colon = host.indexOf(':');
  if (colon >= 0) host = host.substring(0, colon);
  return host;
}

static void tlsTestHost(const char *host) {
  WiFiClientSecure client;

  client.useBuiltinCACertBundle();
  client.setHandshakeTimeout(20);
  client.setTimeout(10000);

  Serial.printf("\n--- TLS test: %s ---\n", host);
  printTlsMemory("before_tls");

  const bool connected = client.connect(host, 443);

  if (!connected) {
    char error[192] = {0};
    int code = client.lastError(error, sizeof(error));

    Serial.printf(
      "TLS FAIL: %s | code=%d | %s\n",
      host,
      code,
      error
    );
    printTlsMemory("after_tls_fail");

    client.stop();
    return;
  }

  Serial.printf("TLS PASS: %s\n", host);
  printTlsMemory("after_tls_pass");

  client.stop();
}

static void runTlsMatrix() {
  tlsTestHost("example.com");
  tlsTestHost("www.cloudflare.com");

  String tunnelHost = apiHostname();
  tlsTestHost(tunnelHost.c_str());

  Serial.println("\nTLS diagnostic tests completed.");
}


static void diagnoseApiTransport() {
  const String host = apiHostname();
  Serial.printf("Transport diagnostic: host=%s WiFi_RSSI=%d dBm local_IP=%s\n",
                host.c_str(), WiFi.RSSI(), WiFi.localIP().toString().c_str());

  IPAddress resolved;
  const int dnsResult = WiFi.hostByName(host.c_str(), resolved);
  if (dnsResult != 1) {
    Serial.printf("DNS lookup failed for %s (result=%d)\n", host.c_str(), dnsResult);
    return;
  }
  Serial.printf("DNS resolved %s -> %s\n", host.c_str(), resolved.toString().c_str());

  // Test a fresh verified TLS handshake independently of HTTPClient.
  // This helps distinguish TCP/DNS/TLS failures from HTTP/API failures.
  WiFiClientSecure probe;
  probe.useBuiltinCACertBundle();
  probe.setHandshakeTimeout(20);
  probe.setTimeout(15000);
  Serial.printf("Testing verified TLS connection to %s:443...\n", host.c_str());
  printTlsMemory("before_api_tls");
  if (probe.connect(host.c_str(), 443)) {
    Serial.println("Verified TLS handshake succeeded");
    probe.stop();
    return;
  }

  char tlsError[192] = {0};
  const int tlsErrorCode = probe.lastError(tlsError, sizeof(tlsError));
  Serial.printf("Verified TLS handshake failed: code=%d detail=%s\n",
                tlsErrorCode, tlsError[0] ? tlsError : "no TLS detail reported");
  probe.stop();
}

static bool verifyDeviceIdentity() {
  if (!cloudConfigured() || WiFi.status() != WL_CONNECTED || !timeReady()) return false;

  WiFiClientSecure tls;
  HTTPClient http;
  if (!beginVerifiedHttp(http, tls, apiUrl("/api/v1/devices/me"), HTTP_TIMEOUT_MS)) return false;
  setCommonHeaders(http);
  int code = http.GET();
  String response;
  if (code > 0) response = http.getString();

  if (code < 0) {
    Serial.printf("Device identity transport failed: HTTP %d (%s)\n",
                  code, http.errorToString(code).c_str());
    char tlsError[192] = {0};
    const int tlsErrorCode = tls.lastError(tlsError, sizeof(tlsError));
    Serial.printf("HTTP TLS client lastError: code=%d detail=%s\n",
                  tlsErrorCode, tlsError[0] ? tlsError : "no TLS detail reported");
    http.end();
    deviceAuthenticated = false;
    diagnoseApiTransport();
    return false;
  }
  http.end();

  if (code != 200) {
    Serial.printf("Device identity check failed: HTTP %d response=%s\n",
                  code, response.substring(0, 240).c_str());
    deviceAuthenticated = false;
    return false;
  }

  DynamicJsonDocument doc(768);
  DeserializationError err = deserializeJson(doc, response);
  if (err || !doc["device_uid"].is<const char *>() ||
      String(doc["device_uid"].as<const char *>()) != String(WALLWATCH_DEVICE_UID)) {
    Serial.println("Device identity response invalid or UID does not match secrets.h");
    deviceAuthenticated = false;
    return false;
  }

  authenticatedDeviceUid = doc["device_uid"].as<String>();
  deviceAuthenticated = true;
  Serial.printf("Authenticated with WallWatch API as %s\n", authenticatedDeviceUid.c_str());
  return true;
}

static bool cloudReady() {
  return cloudConfigured() && WiFi.status() == WL_CONNECTED &&
         timeReady() && deviceAuthenticated;
}

// ---------------------------- Telemetry API ----------------------------
static String buildTelemetryBody() {
  String nowStamp;
  if (!utcTimestamp(nowStamp)) return "";

  DynamicJsonDocument doc(2048);
  doc["device_event_id"] = pendingTelemetryId;
  doc["reported_at"] = nowStamp;
  doc["firmware_version"] = FIRMWARE_VERSION;

  if (dhtHasValidReading && dhtMeasuredAt.length()) {
    doc["dht22_status"] = "ok";
    doc["dht22_measured_at"] = dhtMeasuredAt;
    doc["temperature_c"] = temperatureC;
    doc["humidity_percent"] = humidityPercent;
  } else {
    doc["dht22_status"] = "read_error";
    doc["dht22_measured_at"] = nullptr;
    doc["temperature_c"] = nullptr;
    doc["humidity_percent"] = nullptr;
  }

  if (mpuHasValidReading && mpuMeasuredAt.length()) {
    doc["mpu6050_status"] = "ok";
    doc["mpu6050_measured_at"] = mpuMeasuredAt;
    doc["accel_x_mps2"] = accelX;
    doc["accel_y_mps2"] = accelY;
    doc["accel_z_mps2"] = accelZ;
    doc["gyro_x_rad_s"] = gyroX;
    doc["gyro_y_rad_s"] = gyroY;
    doc["gyro_z_rad_s"] = gyroZ;
  } else {
    doc["mpu6050_status"] = mpuAvailable ? "read_error" : "unavailable";
    doc["mpu6050_measured_at"] = nullptr;
    doc["accel_x_mps2"] = nullptr;
    doc["accel_y_mps2"] = nullptr;
    doc["accel_z_mps2"] = nullptr;
    doc["gyro_x_rad_s"] = nullptr;
    doc["gyro_y_rad_s"] = nullptr;
    doc["gyro_z_rad_s"] = nullptr;
  }

  JsonObject metadata = doc.createNestedObject("metadata");
  metadata["source"] = "esp32cam";
  metadata["telemetry_poll_hz_mpu"] = 10;
  metadata["mpu_configured_odr_hz"] = 100;

  String body;
  serializeJson(doc, body);
  return body;
}

static bool postTelemetry() {
  if (!cloudReady()) {
    Serial.println("Telemetry not sent: Wi-Fi, trusted clock, or device authentication unavailable");
    return false;
  }

  if (pendingTelemetryId.length() == 0) {
    pendingTelemetryId = makeUuid();
    pendingTelemetryBody = buildTelemetryBody();
    if (pendingTelemetryBody.length() == 0) {
      pendingTelemetryId = "";
      Serial.println("Telemetry not created: device clock is not synchronized");
      return false;
    }
  }

  WiFiClientSecure tls;
  HTTPClient http;
  if (!beginVerifiedHttp(http, tls, apiUrl("/api/v1/telemetry"), HTTP_TIMEOUT_MS)) return false;
  http.addHeader("Content-Type", "application/json");
  setCommonHeaders(http);
  int code = http.POST(pendingTelemetryBody);
  String response = http.getString();
  http.end();

  if (code == 200 || code == 201) {
    DynamicJsonDocument doc(512);
    if (!deserializeJson(doc, response)) {
      const char *statusValue = doc["status"] | "stored";
      Serial.printf("Telemetry %s (HTTP %d)\n", statusValue, code);
    } else {
      Serial.printf("Telemetry stored (HTTP %d)\n", code);
    }
    pendingTelemetryId = "";
    pendingTelemetryBody = "";
    return true;
  }

  // Keep the exact event ID and body for the next retry.
  Serial.printf("Telemetry failed: HTTP %d. Will retry same event ID.\n", code);
  return false;
}

// ---------------------------- Capture and image upload API ----------------------------
static bool registerCapture(const String &deviceCaptureId, const String &capturedAt,
                            String &serverCaptureId) {
  DynamicJsonDocument doc(512);
  doc["device_capture_id"] = deviceCaptureId;
  doc["captured_at_device"] = capturedAt;
  String body;
  serializeJson(doc, body);

  for (int attempt = 1; attempt <= 2; ++attempt) {
    WiFiClientSecure tls;
    HTTPClient http;
    if (!beginVerifiedHttp(http, tls, apiUrl("/api/v1/captures"), HTTP_TIMEOUT_MS)) continue;
    http.addHeader("Content-Type", "application/json");
    setCommonHeaders(http);
    int code = http.POST(body);
    String response = http.getString();
    http.end();

    if (code == 200 || code == 201) {
      DynamicJsonDocument result(768);
      if (!deserializeJson(result, response) && result["capture_id"].is<const char *>()) {
        serverCaptureId = result["capture_id"].as<String>();
        return true;
      }
    }
    Serial.printf("Capture registration attempt %d failed: HTTP %d\n", attempt, code);
  }
  return false;
}

static bool uploadJpeg(const String &captureId, const uint8_t *jpeg, size_t jpegLength) {
  String path = "/api/v1/captures/" + captureId + "/image";
  for (int attempt = 1; attempt <= 2; ++attempt) {
    WiFiClientSecure tls;
    HTTPClient http;
    if (!beginVerifiedHttp(http, tls, apiUrl(path.c_str()), IMAGE_HTTP_TIMEOUT_MS)) continue;
    http.addHeader("Content-Type", "image/jpeg");
    int code = http.sendRequest("PUT", const_cast<uint8_t *>(jpeg), jpegLength);
    String response = http.getString();
    http.end();

    if (code == 200) {
      DynamicJsonDocument result(1024);
      if (!deserializeJson(result, response)) {
        Serial.printf("JPEG upload %s; processing job %s\n",
          result["status"] | "uploaded",
          result["processing_job_id"] | "unknown");
      } else {
        Serial.println("JPEG upload accepted");
      }
      return true;
    }
    Serial.printf("JPEG upload attempt %d failed: HTTP %d; retrying same capture and bytes\n", attempt, code);
  }
  return false;
}

static void captureAndUpload() {
  camera_fb_t *fb = esp_camera_fb_get();
  if (fb == nullptr) {
    Serial.println("Camera capture failed: no framebuffer");
    return;
  }

  const size_t jpegLength = fb->len;
  const uint16_t width = fb->width;
  const uint16_t height = fb->height;
  const bool jpegLooksValid = fb->format == PIXFORMAT_JPEG && jpegLength >= 4 &&
                              fb->buf[0] == 0xFF && fb->buf[1] == 0xD8 &&
                              fb->buf[jpegLength - 2] == 0xFF && fb->buf[jpegLength - 1] == 0xD9;

  if (!jpegLooksValid || jpegLength > MAX_IMAGE_BYTES) {
    Serial.println("Camera returned invalid JPEG or image exceeds 10 MiB");
    esp_camera_fb_return(fb);
    return;
  }

  // Copy out of the camera framebuffer and release it before slow network I/O.
  uint8_t *jpegCopy = nullptr;
  if (psramFound()) {
    jpegCopy = static_cast<uint8_t *>(heap_caps_malloc(jpegLength, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
  }
  if (jpegCopy == nullptr) jpegCopy = static_cast<uint8_t *>(malloc(jpegLength));
  if (jpegCopy == nullptr) {
    Serial.println("Not enough memory to copy JPEG; releasing camera framebuffer");
    esp_camera_fb_return(fb);
    return;
  }
  memcpy(jpegCopy, fb->buf, jpegLength);
  esp_camera_fb_return(fb);

  Serial.printf("Camera capture OK: %ux%u, %u bytes\n", width, height, static_cast<unsigned>(jpegLength));

  if (!cloudConfigured()) {
    Serial.println("Cloud disabled: JPEG validated locally; no upload attempted");
    free(jpegCopy);
    return;
  }
  if (!cloudReady()) {
    Serial.println("JPEG retained only during this operation; upload skipped because cloud is not ready");
    free(jpegCopy);
    return;
  }

  String capturedAt;
  if (!utcTimestamp(capturedAt)) {
    Serial.println("Capture upload skipped: device clock is not synchronized");
    free(jpegCopy);
    return;
  }

  const String deviceCaptureId = makeUuid();
  String captureId;
  if (!registerCapture(deviceCaptureId, capturedAt, captureId)) {
    Serial.println("Capture registration failed; capture buffer will be discarded");
    free(jpegCopy);
    return;
  }

  const bool uploaded = uploadJpeg(captureId, jpegCopy, jpegLength);
  Serial.printf("Capture %s (%ux%u): %s\n", captureId.c_str(), width, height,
                uploaded ? "uploaded and queued" : "upload failed; recapture required after reboot");
  free(jpegCopy);
}

// ---------------------------- Arduino setup/loop ----------------------------
void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("\n\n=== WallWatch ESP32-CAM firmware 0.1.0 ===");
  Serial.printf("Chip: %s | PSRAM: %s\n", ESP.getChipModel(), psramFound() ? "yes" : "no");

  apiBase = String(WALLWATCH_API_BASE_URL);
  while (apiBase.endsWith("/")) apiBase.remove(apiBase.length() - 1);

  initSensors();

  camera_config_t cameraConfig = makeCameraConfig();
  esp_err_t cameraResult = esp_camera_init(&cameraConfig);
  if (cameraResult == ESP_OK) {
    Serial.println("OV2640 camera initialized");
    // Frame size and JPEG quality were configured in camera_config_t before init.
  } else {
    Serial.printf("Camera initialization failed: 0x%x\n", cameraResult);
  }

  startWifi();
  Serial.println("Commands: s = sensor/status report, t = send telemetry, c = capture/upload");
}

void loop() {
  const uint32_t nowMs = millis();
  pollDht(nowMs);
  pollMpu(nowMs);
  maintainWifi(nowMs);

  if (cloudConfigured() && WiFi.status() == WL_CONNECTED) {
    clockIsSynced = syncClock();

    if (clockIsSynced && !deviceAuthenticated && nowMs - lastIdentityAttempt >= 10000) {
      lastIdentityAttempt = nowMs;
      verifyDeviceIdentity();
    }

    if (cloudReady() && nowMs - lastTelemetryAttempt >= TELEMETRY_INTERVAL_MS) {
      lastTelemetryAttempt = nowMs;
      postTelemetry();
    }
  }

  while (Serial.available() > 0) {
    char command = static_cast<char>(Serial.read());
    if (command == 's' || command == 'S') {
      printSensorStatus();
    } else if (command == 't' || command == 'T') {
      printSensorStatus();
      if (cloudConfigured()) postTelemetry();
      else Serial.println("Cloud mode disabled; telemetry not sent");
    } else if (command == 'c' || command == 'C') {
      captureAndUpload();
    }
    else if (command == 'x' || command == 'X') {
      runTlsMatrix();
}
  }

  delay(2);
}
