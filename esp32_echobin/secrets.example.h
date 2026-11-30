// Copy this file to secrets.h (same folder) and replace all three values.
// Keep secrets.h private; it is ignored by Git.
// Use a 2.4 GHz Wi-Fi network supported by the ESP32-S3.
// Find the laptop's Wi-Fi IPv4 address with `ipconfig` and use that address.
// ECHOBIN_HOST_IP is fixed in firmware; reserve the laptop's IP in the router
// if possible, or update secrets.h and upload again when the laptop IP changes.
// Run echobin_host.py on the laptop, listening for UDP audio on port 5005.
// The laptop firewall must allow inbound UDP ports 5005 (audio) and 5007
// (bin-level telemetry/alerts). Commands arrive at the ESP32 on UDP 5006.
#define WIFI_SSID "YOUR_2_4_GHZ_WIFI_NAME"
#define WIFI_PASS "YOUR_WIFI_PASSWORD"
#define ECHOBIN_HOST_IP "192.168.1.100"
