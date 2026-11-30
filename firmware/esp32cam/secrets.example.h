#pragma once

// Copy this file to secrets.h and fill in local values.
// Keep secrets.h out of Git. Never paste the device token into shared code.

#define WALLWATCH_CLOUD_ENABLED 0

static const char WALLWATCH_WIFI_SSID[] = "";
static const char WALLWATCH_WIFI_PASSWORD[] = "";
static const char WALLWATCH_DEVICE_UID[] = "WW-ESP32-001";
static const char WALLWATCH_DEVICE_TOKEN[] = "";

// Public HTTPS API origin, without a trailing slash.
// Do not use http://, localhost, 127.0.0.1, or a LAN IP.
static const char WALLWATCH_API_BASE_URL[] = "https://your-api-host.example";

// TLS server verification uses the ESP32 Arduino core's built-in Mozilla CA bundle.
// No custom root CA PEM is required. Never use setInsecure().
