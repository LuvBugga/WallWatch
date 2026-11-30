// Minimal verified TLS diagnostic for AI Thinker ESP32-CAM / ESP32 Arduino Core.
// This sketch intentionally does not initialize esp_camera or any sensor.
#include <Arduino.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <time.h>
#include <esp_heap_caps.h>
#include <esp32-hal-psram.h>

#include "secrets.h"

#ifndef WALLWATCH_TLS_API_HOST
#define WALLWATCH_TLS_API_HOST "example.com"
#endif

static bool syncClock() {
  configTime(0, 0, "pool.ntp.org", "time.google.com", "time.cloudflare.com");
  const uint32_t start = millis();
  while (time(nullptr) < 1700000000 && millis() - start < 30000) {
    delay(250);
  }
  return time(nullptr) >= 1700000000;
}

static void printMemory(const char *label) {
  Serial.printf("%s internal_free=%u internal_largest=%u psram_free=%u\n",
                label,
                heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT),
                heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT),
                psramFound() ? heap_caps_get_free_size(MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT) : 0);
}

static void probe(const char *host) {
  IPAddress address;
  Serial.printf("\nTLS host=%s RSSI=%d\n", host, WiFi.RSSI());
  printMemory("before_tls");
  if (WiFi.hostByName(host, address) != 1) {
    Serial.printf("DNS FAIL host=%s\n", host);
    return;
  }
  Serial.printf("DNS PASS host=%s address=%s\n", host, address.toString().c_str());

  WiFiClientSecure client;
  client.useBuiltinCACertBundle();  // Validates hostname and certificate chain.
  client.setHandshakeTimeout(20);
  client.setTimeout(10000);
  if (client.connect(host, 443)) {
    Serial.printf("VERIFIED TLS PASS host=%s\n", host);
    printMemory("after_tls_pass");
    client.stop();
    return;
  }
  char detail[192] = {0};
  const int code = client.lastError(detail, sizeof(detail));
  Serial.printf("VERIFIED TLS FAIL host=%s code=%d detail=%s\n",
                host, code, detail[0] ? detail : "no TLS detail");
  printMemory("after_tls_fail");
  client.stop();
}

void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.printf("WallWatch isolated TLS diagnostic | ESP Arduino Core | PSRAM=%s\n",
                psramFound() ? "yes" : "no");
  printMemory("boot");
  WiFi.mode(WIFI_STA);
  WiFi.begin(WALLWATCH_WIFI_SSID, WALLWATCH_WIFI_PASSWORD);
  const uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 30000) delay(250);
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("Wi-Fi connection failed; check local secrets and network.");
    return;
  }
  Serial.printf("Wi-Fi PASS ip=%s rssi=%d\n", WiFi.localIP().toString().c_str(), WiFi.RSSI());
  if (!syncClock()) {
    Serial.println("NTP FAIL; verified TLS tests skipped because certificate dates cannot be checked.");
    return;
  }
  Serial.printf("NTP PASS epoch=%lld\n", static_cast<long long>(time(nullptr)));
  probe("example.com");
  probe("www.cloudflare.com");
  probe(WALLWATCH_TLS_API_HOST);
  Serial.println("TLS matrix complete. No HTTP request or credentials were sent.");
}

void loop() { delay(1000); }
