/*
 * EchoBin - ESP32-S3 firmware hi i am lissa
 *
 * What it does
 *   1. Reads the INMP441 I2S microphone (16 kHz, mono).
 *   2. Streams the audio to your laptop over Wi-Fi (UDP, port 5005).
 *   3. Listens for text commands from the laptop (UDP, port 5006) and moves the
 *      two MG996R servos to sort the item into the right bin.
 *
 * Commands (sent by echobin_host.py)
 *   SORT glass|metal|paper|plastic|reject   move the flaps, hold, then go home
 *   SERVO <a> <b>                           set both servo angles (for calibration)
 *   HOME                                    go to the home position
 *   TEST                                    visit every bin once
 *   PING                                    reply "PONG"
 *
 * Arduino IDE setup
 *   - Boards Manager: install "esp32" by Espressif (version 3.x).
 *   - Library Manager: install "ESP32Servo".
 *   - Board: "ESP32S3 Dev Module". Use the USB port labelled UART for upload,
 *     or enable "USB CDC On Boot" if you use the other USB port.
 *   - Serial Monitor: 115200 baud.
 *
 * Wiring (ESP32-S3-DevKitC-1)
 *   INMP441  VDD -> 3V3     GND -> GND     L/R -> GND (left channel)
 *            SCK -> GPIO 4  WS  -> GPIO 5  SD  -> GPIO 6
 *   Servo A signal -> GPIO 15      Servo B signal -> GPIO 16
 *   Servo power (red) -> +5 V of the 5 V 5 A adapter, NOT the ESP32
 *   Servo ground (brown/black) -> adapter GND
 *   IMPORTANT: adapter GND must ALSO be connected to an ESP32 GND pin.
 *   Put the 1000 uF capacitors across the servo +5 V and GND (stripe = negative).
 *
 * If you use the ESP32-DevKitC V4 (WROOM-32) instead, change the pins below
 * (for example SCK 26, WS 25, SD 33, servos 18 and 19).
 */

#include <WiFi.h>
#include <WiFiUdp.h>
#include <ESP32Servo.h>
#include "driver/i2s_std.h"

// ------------------------- USER SETTINGS -------------------------
const char* WIFI_SSID = "YOUR_WIFI_NAME";
const char* WIFI_PASS = "YOUR_WIFI_PASSWORD";

// "255.255.255.255" broadcasts to every device on the network, so you don't need
// the laptop's IP. If nothing arrives, put your laptop's IP here (e.g. "192.168.1.23").
const char* LAPTOP_IP = "255.255.255.255";

const uint16_t AUDIO_PORT = 5005;
const uint16_t CMD_PORT   = 5006;

#define PIN_I2S_SCK 4
#define PIN_I2S_WS  5
#define PIN_I2S_SD  6
#define PIN_SERVO_A 15
#define PIN_SERVO_B 16

#define SAMPLE_RATE        16000
#define SAMPLES_PER_PACKET 512
#define MIC_GAIN           4      // INMP441 is quiet. Lower to 1 or 2 if the recording clips.

// Servo angles for each bin. These are PLACEHOLDERS: they depend on how your
// teammate builds the flaps. Find the right numbers with: SERVO <a> <b>
struct Bin { const char* name; int a; int b; };
Bin BINS[] = {
  {"glass",   30,  30},
  {"metal",   30, 150},
  {"paper",  150,  30},
  {"plastic",150, 150},
  {"reject",  90,  90},
};
const int NUM_BINS = sizeof(BINS) / sizeof(BINS[0]);

const int HOME_A = 90;
const int HOME_B = 90;
const int HOLD_MS = 1500;         // how long the flaps stay open so the item can fall
// ------------------------------------------------------------------

i2s_chan_handle_t rx_chan;
Servo servoA, servoB;
WiFiUDP udp;
IPAddress dest;

uint32_t seq = 0;
int32_t  i2sBuf[SAMPLES_PER_PACKET];
uint8_t  packet[4 + SAMPLES_PER_PACKET * 2];

void setupI2S() {
  i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_AUTO, I2S_ROLE_MASTER);
  chan_cfg.dma_desc_num = 8;
  chan_cfg.dma_frame_num = 256;
  ESP_ERROR_CHECK(i2s_new_channel(&chan_cfg, NULL, &rx_chan));

  i2s_std_config_t std_cfg = {
    .clk_cfg  = I2S_STD_CLK_DEFAULT_CONFIG(SAMPLE_RATE),
    .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO),
    .gpio_cfg = {
      .mclk = I2S_GPIO_UNUSED,
      .bclk = (gpio_num_t)PIN_I2S_SCK,
      .ws   = (gpio_num_t)PIN_I2S_WS,
      .dout = I2S_GPIO_UNUSED,
      .din  = (gpio_num_t)PIN_I2S_SD,
      .invert_flags = { .mclk_inv = false, .bclk_inv = false, .ws_inv = false },
    },
  };
  std_cfg.slot_cfg.slot_mask = I2S_STD_SLOT_LEFT;   // L/R pin is tied to GND
  ESP_ERROR_CHECK(i2s_channel_init_std_mode(rx_chan, &std_cfg));
  ESP_ERROR_CHECK(i2s_channel_enable(rx_chan));
}

void setupServos() {
  ESP32PWM::allocateTimer(0);
  ESP32PWM::allocateTimer(1);
  servoA.setPeriodHertz(50);
  servoB.setPeriodHertz(50);
  servoA.attach(PIN_SERVO_A, 500, 2400);   // MG996R pulse range in microseconds
  servoB.attach(PIN_SERVO_B, 500, 2400);
  servoA.write(HOME_A);
  servoB.write(HOME_B);
}

void connectWiFi() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);                    // lower latency, steadier streaming
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.print("Connecting to Wi-Fi");
  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
  }
  Serial.print("\nConnected. ESP32 IP: ");
  Serial.println(WiFi.localIP());
}

void goHome() {
  servoA.write(HOME_A);
  servoB.write(HOME_B);
}

bool sortTo(const String& name) {
  for (int i = 0; i < NUM_BINS; i++) {
    if (name == BINS[i].name) {
      Serial.printf("Sorting to %s (A=%d, B=%d)\n", BINS[i].name, BINS[i].a, BINS[i].b);
      servoA.write(BINS[i].a);
      servoB.write(BINS[i].b);
      delay(HOLD_MS);
      goHome();
      delay(400);
      return true;
    }
  }
  return false;
}

void reply(IPAddress ip, uint16_t port, const String& text) {
  udp.beginPacket(ip, port);
  udp.write((const uint8_t*)text.c_str(), text.length());
  udp.endPacket();
}

void handleCommands() {
  int size = udp.parsePacket();
  if (size <= 0) return;

  IPAddress rip = udp.remoteIP();
  uint16_t rport = udp.remotePort();
  char buf[64];
  int len = udp.read(buf, sizeof(buf) - 1);
  if (len <= 0) return;
  buf[len] = 0;
  String cmd(buf);
  cmd.trim();
  Serial.println("Command: " + cmd);

  if (cmd.startsWith("SORT ")) {
    String name = cmd.substring(5);
    name.trim();
    reply(rip, rport, sortTo(name) ? "OK " + name : "ERR unknown bin " + name);
  } else if (cmd.startsWith("SERVO ")) {
    int a, b;
    if (sscanf(cmd.c_str(), "SERVO %d %d", &a, &b) == 2) {
      a = constrain(a, 0, 180);
      b = constrain(b, 0, 180);
      servoA.write(a);
      servoB.write(b);
      reply(rip, rport, "OK servo " + String(a) + " " + String(b));
    } else {
      reply(rip, rport, "ERR usage: SERVO <a> <b>");
    }
  } else if (cmd == "HOME") {
    goHome();
    reply(rip, rport, "OK home");
  } else if (cmd == "TEST") {
    for (int i = 0; i < NUM_BINS; i++) sortTo(BINS[i].name);
    reply(rip, rport, "OK test done");
  } else if (cmd == "PING") {
    reply(rip, rport, "PONG");
  } else {
    reply(rip, rport, "ERR unknown command");
  }
}

void setup() {
  Serial.begin(115200);
  delay(500);
  setupServos();
  setupI2S();
  connectWiFi();
  dest.fromString(LAPTOP_IP);
  udp.begin(CMD_PORT);
  Serial.println("Streaming audio. Waiting for commands...");
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("Wi-Fi lost, reconnecting...");
    WiFi.reconnect();
    delay(1000);
    return;
  }

  size_t bytesRead = 0;
  i2s_channel_read(rx_chan, i2sBuf, sizeof(i2sBuf), &bytesRead, 200);
  int n = bytesRead / 4;
  if (n > 0) {
    // INMP441 sends 24-bit samples left-aligned in a 32-bit slot.
    // Taking the top 16 bits keeps the loudness correct.
    for (int i = 0; i < n; i++) {
      int32_t s = (i2sBuf[i] >> 16) * MIC_GAIN;
      if (s > 32767) s = 32767;
      if (s < -32768) s = -32768;
      int16_t s16 = (int16_t)s;
      memcpy(packet + 4 + i * 2, &s16, 2);
    }
    memcpy(packet, &seq, 4);
    udp.beginPacket(dest, AUDIO_PORT);
    udp.write(packet, 4 + n * 2);
    udp.endPacket();
    seq++;
  }

  handleCommands();
}
