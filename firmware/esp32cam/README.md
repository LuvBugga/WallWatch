# WallWatch ESP32-CAM firmware 0.1.0

Target: AI Thinker ESP32-CAM with OV2640, DHT22 and GY-521/MPU6050.

## Pin assignment

| Part | ESP32-CAM | Supply |
|---|---:|---:|
| DHT22 DATA | GPIO15 | 3.3 V logic |
| DHT22 VCC | 3V3 | 3.3 V |
| DHT22 GND | GND | GND |
| MPU6050 SDA | GPIO13 | 3.3 V logic |
| MPU6050 SCL | GPIO14 | 3.3 V logic |
| MPU6050 VCC | 3V3 | 3.3 V |
| MPU6050 GND | GND | GND |

Use a common ground. For a bare DHT22, fit a 4.7–10 kOhm pull-up from DATA to 3.3 V unless the sensor breakout already has one. Do not connect 5 V logic to ESP32 pins. Power the ESP32-CAM from a stable 5 V supply suitable for camera/Wi-Fi peaks; do not power the board from the sensor 3.3 V rail. Do not use the microSD interface while GPIO13/14 are used for I2C.

GPIO15 is an ESP32 boot-strapping pin. After wiring DHT22, perform a full power-off/cold boot test, not only an IDE reset. If the module prevents boot, disconnect its DATA line and diagnose the pull-up/module wiring before proceeding.

## Arduino IDE libraries

Install through Library Manager:

- DHT sensor library by Adafruit
- ArduinoJson

`esp_camera`, Wi-Fi, Wire and HTTPClient are provided by the Espressif ESP32 Arduino board package.

## Arduino IDE configuration (ESP32 Arduino Core 4.0.0)

Install/select Espressif's **esp32** platform at exactly **4.0.0** in Boards Manager, then restart the IDE. If needed, add Espressif's stable Boards Manager index in Preferences: `https://espressif.github.io/arduino-esp32/package_esp32_index.json`.

Open `esp32cam.ino` and set these Tools menu values:

| Setting | Value |
|---|---|
| Board | ESP32 Arduino → **AI Thinker ESP32-CAM** |
| Upload Speed | **115200** (safe serial-adapter speed) |
| CPU Frequency | **240MHz (WiFi/BT)** |
| Flash Frequency | **80MHz** |
| Flash Mode | **QIO** |
| Flash Size | **4MB (32Mb)** |
| Partition Scheme | **Huge APP (3MB No OTA/1MB SPIFFS)** |
| Core Debug Level | **None** |
| Erase All Flash Before Sketch Upload | **Disabled** |
| PSRAM | The Core 4.0.0 AI Thinker board profile enables `BOARD_HAS_PSRAM`; if a separate PSRAM menu is shown, select **Enabled**. |

The settings above match Espressif Core 4.0.0's AI Thinker board definition. Keep the board default for any menu item not listed here.

## Install and first hardware test

1. Open `esp32cam.ino` in Arduino IDE and select the Core 4.0.0 board settings above.
2. Keep the existing local `secrets.h` private. For a local-only camera/sensor check, set `WALLWATCH_CLOUD_ENABLED` to `0`. For the requested cloud demonstration, keep it enabled only after confirming locally that Wi-Fi, the provisioned UID/token, and an HTTPS API origin are configured. Never paste the token into shared code or logs.
3. Install **DHT sensor library by Adafruit** and **ArduinoJson** through Library Manager if the IDE reports them missing.
4. Connect the ESP32-CAM or its USB programming base. Select its actual USB-to-serial COM port in **Tools → Port**; do not assume a Bluetooth COM port is the board.
5. Click **Verify** to compile. Resolve missing-board/library errors before upload; do not change working source just to hide a toolchain setup problem.
6. Click **Upload**. If upload stalls at `Connecting...`, hold **BOOT/GPIO0** low while starting upload; release it when writing begins. On an ESP32-CAM-MB base, use its BOOT/RESET buttons as designed. After upload, ensure GPIO0 is released and press **RESET** or power-cycle.
7. Open Serial Monitor at **115200 baud**. Confirm `OV2640 camera initialized`, PSRAM status, UTC/NTP synchronization, and authenticated device UID before testing cloud capture.
8. Type `s` for sensor status; type `t` to send telemetry. Type `c` to capture, register, and upload a new JPEG when cloud mode is enabled and the API is ready. Confirm serial output says `uploaded and queued` and record the returned capture ID. No worker is started by firmware.

The sketch initializes DHT22 on GPIO15 and I2C on SDA GPIO13/SCL GPIO14. It polls DHT22 every 2.5 seconds and MPU6050 at 10 Hz. MPU6050 `WHO_AM_I` must read `0x68`; an unavailable device is re-probed every five seconds without restarting the camera, Wi-Fi or DHT22. At rest, accelerometer magnitude should be near 9.8 m/s² (gravity depends on orientation) and gyro values near zero with sensor bias. Firmware reports acceleration in m/s² and gyro in rad/s. UTC sample timestamps require a synchronized system clock; cloud telemetry waits for NTP. A failed read clears the valid flag and values rather than reusing the last sample.

Interpret statuses: DHT22 `read_error` means the latest read was invalid or had no timestamp; MPU6050 `unavailable` means its address/identity was not detected during startup/retries; MPU6050 `read_error` means it was detected but a later register read failed. The current cloud row reports DHT22 `read_error` and MPU6050 `unavailable`; serial output from the target board is needed to identify the live cause.

## Serial commands

- `s`: print sensor, camera memory and Wi-Fi status.
- `t`: print sensor state and send telemetry only when cloud mode is configured and authenticated.
- `c`: capture a JPEG. With cloud mode enabled and HTTPS configured, register and upload it; otherwise validate locally.
- `x`: run verified TLS probes against example.com, Cloudflare, and the configured API hostname. This is a diagnostic only; success still needs to be observed on the board/network being used.

## Isolated TLS diagnostic

Use `firmware/tls-diagnostic/tls-diagnostic.ino` to test Wi-Fi, NTP, DNS, and verified TLS without initializing the camera, sensors, or HTTP client. Copy its `secrets.example.h` to `secrets.h`, enter local Wi-Fi credentials, set the API hostname, and upload it to the AI Thinker ESP32-CAM. Select **AI Thinker ESP32-CAM** and the same ESP32 Core 4.0.0 version as the production sketch. Compare results against the firmware's `x` command. `DNS FAIL` isolates name resolution; a DNS pass plus TLS failure with synchronized time points to the TLS/core/network path. If isolated TLS passes while the camera sketch fails, compare `internal_largest` before the handshake to identify camera-induced internal heap pressure. `psram_free` is reported separately because PSRAM is not interchangeable with the internal memory needed by parts of the TLS stack. The isolated sketch makes no HTTP request and sends no device token. Both sketches require physical testing; TLS results can depend on the router and network.

## Sampling and reliability behavior

- DHT22 polling: every 2.5 seconds.
- MPU6050 internal output data rate: configured to 100 Hz.
- Firmware MPU6050 polling: 10 Hz. These are distinct rates.
- Cloud telemetry interval: 10 seconds.
- Failed sensor reads clear the validity flag; stale values are never sent as fresh readings.
- Telemetry retries in RAM reuse the same event UUID and exact JSON body until a successful 200/201 response. A reset loses pending RAM-only telemetry; there is no SD card persistence in this build.
- Camera framebuffer is copied to PSRAM (or heap fallback) and released before HTTP upload. The copied JPEG is reused for in-process upload retries.

## Cloud mode and TLS requirements

The repository contains prior evidence of device telemetry and a camera image reaching FastAPI/Supabase, but this revision has not been recompiled or exercised on the demo board here. `secrets.example.h` intentionally leaves `WALLWATCH_CLOUD_ENABLED` at `0`; the private local `secrets.h` controls the actual device configuration and must not be committed or shared. For the demonstration, its local values need Wi-Fi credentials, the registered UID and provisioned device token, a reachable public HTTPS API origin (no path or trailing slash), and cloud mode enabled. Never use `localhost`, a LAN-only URL, plain HTTP, or an insecure TLS fallback.

The firmware verifies the server using the ESP32 Arduino core's built-in Mozilla CA bundle through `useBuiltinCACertBundle()`. It never calls `setInsecure()` and needs no custom PEM. NTP synchronization is required before identity verification and timestamped telemetry/capture registration. Type `x` to run verified TLS probes on the device's actual network before capture; probe results must be observed from the board, not inferred from desktop requests.
