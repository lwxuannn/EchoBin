/*
 * EchoBin ESP32-S3 firmware
 *
 * Audio: INMP441 -> Wi-Fi UDP port 5005 (sequence uint32 + int16 PCM).
 * Commands: UDP port 5006: SORT <bin>, SERVO <a> <b>, HOME, TEST, PING,
 * LEVELS, CAL EMPTY <bin>, CAL FULL <bin>.
 *
 * Required Arduino libraries: ESP32Servo and Adafruit_VL53L0X.
 * Select "ESP32S3 Dev Module" with an Espressif Arduino core 3.x.
 * Copy secrets.example.h to secrets.h and set Wi-Fi + host address first.
 *
 * Wiring (ESP32-S3-DevKitC-1):
 * INMP441: 3V3, GND, SCK GPIO4, WS GPIO5, SD GPIO6, L/R GND.
 * Servos: signals GPIO15 (flap) and GPIO16 (swing chute); power from a
 * separate regulated 5 V supply, with its ground joined to ESP32 GND.
 * TCA9548A: SDA GPIO8, SCL GPIO9, VCC 3V3, GND; VL53L0X sensors on channels 0-4.
 * Sensor I/O must be 3.3 V safe. Never connect servo power to ESP32 3V3.
 */

#include <WiFi.h>
#include <WiFiUdp.h>
#include <ESP32Servo.h>
#include <Wire.h>
#include <Preferences.h>
#include <Adafruit_VL53L0X.h>
#include "driver/i2s_std.h"
#include "secrets.h"

static constexpr uint8_t PIN_I2S_SCK = 4, PIN_I2S_WS = 5, PIN_I2S_SD = 6;
static constexpr uint8_t PIN_SERVO_FLAP = 15, PIN_SERVO_CHUTE = 16;
static constexpr uint8_t PIN_I2C_SDA = 8, PIN_I2C_SCL = 9;
static constexpr uint8_t MUX_ADDR = 0x70;
static constexpr uint16_t AUDIO_PORT = 5005, CMD_PORT = 5006;
static constexpr uint32_t SAMPLE_RATE = 16000;
static constexpr size_t SAMPLES_PER_PACKET = 512;
static constexpr int MIC_GAIN = 1;
static constexpr uint32_t LEVEL_REPORT_MS = 5000;

struct Bin { const char *name; uint8_t channel; int chuteAngle; };
static constexpr Bin BINS[] = {
  {"glass", 0, 15}, {"metal", 1, 45}, {"plastic", 2, 75},
  {"paper", 3, 105}, {"reject", 4, 135}
};
static constexpr size_t BIN_COUNT = sizeof(BINS) / sizeof(BINS[0]);
static constexpr int SERVO_MIN_ANGLE = 10, SERVO_MAX_ANGLE = 150;
static constexpr int FLAP_CLOSED = 10, FLAP_OPEN = 90, CHUTE_HOME = 90;
static constexpr uint32_t CHUTE_SETTLE_MS = 700, FLAP_OPEN_MS = 1000;
static constexpr uint32_t FLAP_CLOSE_MS = 300, RETURN_HOME_MS = 500;

struct LevelCalibration { uint16_t emptyMm = 0, fullMm = 0, lastMm = 0; bool valid = false; };
LevelCalibration levels[BIN_COUNT];
Adafruit_VL53L0X tof[BIN_COUNT];
bool sensorReady[BIN_COUNT] = {};
Preferences prefs;
Servo flapServo, chuteServo;
WiFiUDP udp;
IPAddress hostIp;
i2s_chan_handle_t rxChan = nullptr;
uint32_t packetSeq = 0;
int32_t i2sBuf[SAMPLES_PER_PACKET];
uint8_t audioPacket[4 + SAMPLES_PER_PACKET * 2];

enum SortState : uint8_t { IDLE, MOVE_CHUTE, OPEN_FLAP, CLOSE_FLAP, HOME_CHUTE, FINISH_SORT };
SortState sortState = IDLE;
uint32_t stateAt = 0;
int activeBin = -1;
IPAddress replyIp;
uint16_t replyPort = 0;
bool replyPending = false;
bool testMode = false;

bool muxSelect(uint8_t channel) {
  if (channel > 7) return false;
  Wire.beginTransmission(MUX_ADDR);
  Wire.write(1u << channel);
  return Wire.endTransmission() == 0;
}

int findBin(const String &name) {
  for (size_t i = 0; i < BIN_COUNT; ++i) if (name.equalsIgnoreCase(BINS[i].name)) return (int)i;
  return -1;
}

void sendReply(IPAddress ip, uint16_t port, const String &message) {
  udp.beginPacket(ip, port);
  udp.write((const uint8_t *)message.c_str(), message.length());
  udp.endPacket();
}

void sendAudio() {
  size_t bytesRead = 0;
  esp_err_t err = i2s_channel_read(rxChan, i2sBuf, sizeof(i2sBuf), &bytesRead, 0);
  if (err != ESP_OK || bytesRead < sizeof(int32_t)) return;
  size_t n = min(bytesRead / sizeof(int32_t), SAMPLES_PER_PACKET);
  for (size_t i = 0; i < n; ++i) {
    int32_t sample = (i2sBuf[i] >> 16) * MIC_GAIN;
    sample = constrain(sample, -32768, 32767);
    int16_t pcm = (int16_t)sample;
    memcpy(audioPacket + 4 + i * sizeof(pcm), &pcm, sizeof(pcm));
  }
  memcpy(audioPacket, &packetSeq, sizeof(packetSeq));
  udp.beginPacket(hostIp, AUDIO_PORT);
  udp.write(audioPacket, 4 + n * sizeof(int16_t));
  udp.endPacket();
  ++packetSeq;
}

void beginI2S() {
  i2s_chan_config_t channelCfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_AUTO, I2S_ROLE_MASTER);
  channelCfg.dma_desc_num = 8;
  channelCfg.dma_frame_num = 256;
  ESP_ERROR_CHECK(i2s_new_channel(&channelCfg, nullptr, &rxChan));
  i2s_std_config_t stdCfg = {
    .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(SAMPLE_RATE),
    .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO),
    .gpio_cfg = {
      .mclk = I2S_GPIO_UNUSED, .bclk = (gpio_num_t)PIN_I2S_SCK,
      .ws = (gpio_num_t)PIN_I2S_WS, .dout = I2S_GPIO_UNUSED,
      .din = (gpio_num_t)PIN_I2S_SD,
      .invert_flags = {.mclk_inv = false, .bclk_inv = false, .ws_inv = false}
    }
  };
  stdCfg.slot_cfg.slot_mask = I2S_STD_SLOT_LEFT; // INMP441 L/R tied to GND
  ESP_ERROR_CHECK(i2s_channel_init_std_mode(rxChan, &stdCfg));
  ESP_ERROR_CHECK(i2s_channel_enable(rxChan));
}

void beginServos() {
  ESP32PWM::allocateTimer(0);
  ESP32PWM::allocateTimer(1);
  flapServo.setPeriodHertz(50);
  chuteServo.setPeriodHertz(50);
  flapServo.attach(PIN_SERVO_FLAP, 600, 2300);
  chuteServo.attach(PIN_SERVO_CHUTE, 600, 2300);
  flapServo.write(FLAP_CLOSED);
  chuteServo.write(CHUTE_HOME);
}

void startSort(int index, IPAddress ip, uint16_t port) {
  if (sortState != IDLE) { sendReply(ip, port, "ERR sorter busy"); return; }
  activeBin = index;
  replyIp = ip;
  replyPort = port;
  replyPending = true;
  sortState = MOVE_CHUTE;
  chuteServo.write(BINS[index].chuteAngle);
  stateAt = millis();
  Serial.printf("Sorting to %s; flap remains closed while chute moves\n", BINS[index].name);
}

void serviceSort() {
  if (sortState == IDLE) return;
  uint32_t elapsed = millis() - stateAt;
  switch (sortState) {
    case MOVE_CHUTE:
      if (elapsed >= CHUTE_SETTLE_MS) { flapServo.write(FLAP_OPEN); sortState = OPEN_FLAP; stateAt = millis(); }
      break;
    case OPEN_FLAP:
      if (elapsed >= FLAP_OPEN_MS) { flapServo.write(FLAP_CLOSED); sortState = CLOSE_FLAP; stateAt = millis(); }
      break;
    case CLOSE_FLAP:
      if (elapsed >= FLAP_CLOSE_MS) { chuteServo.write(CHUTE_HOME); sortState = HOME_CHUTE; stateAt = millis(); }
      break;
    case HOME_CHUTE:
      if (elapsed >= RETURN_HOME_MS) { sortState = FINISH_SORT; }
      break;
    case FINISH_SORT:
      if (testMode && activeBin + 1 < (int)BIN_COUNT) {
        activeBin++;
        chuteServo.write(BINS[activeBin].chuteAngle);
        sortState = MOVE_CHUTE;
        stateAt = millis();
        Serial.printf("TEST: moving to %s\n", BINS[activeBin].name);
      } else {
        if (replyPending) sendReply(replyIp, replyPort, testMode ? "OK test done" : String("OK ") + BINS[activeBin].name);
        replyPending = false; testMode = false; sortState = IDLE; activeBin = -1;
      }
      break;
    default: break;
  }
}

void reportLevels(IPAddress ip = IPAddress(0,0,0,0), uint16_t port = 0) {
  bool serialOnly = (port == 0);
  String summary;
  for (size_t i = 0; i < BIN_COUNT; ++i) {
    String line = String("LEVEL ") + BINS[i].name + " ";
    if (levels[i].lastMm == 0) line += "NO_ECHO";
    else if (!levels[i].valid) line += String("UNCAL ") + levels[i].lastMm;
    else {
      int pct = (int)lroundf(100.0f * (levels[i].emptyMm - levels[i].lastMm) /
                             (float)((int)levels[i].emptyMm - (int)levels[i].fullMm));
      pct = constrain(pct, 0, 100);
      line += String(pct) + "% " + levels[i].lastMm + "mm";
    }
    if (serialOnly) Serial.println(line);
    else { if (summary.length()) summary += "; "; summary += line; }
  }
  if (!serialOnly) sendReply(ip, port, summary);
}

void setCalibration(const String &command, IPAddress ip, uint16_t port) {
  int split = command.indexOf(' ', 4);
  if (split < 0) { sendReply(ip, port, "ERR usage: CAL EMPTY|FULL <bin>"); return; }
  String which = command.substring(4, split); which.toUpperCase();
  String binName = command.substring(split + 1); binName.trim();
  int i = findBin(binName);
  if (i < 0 || levels[i].lastMm == 0) { sendReply(ip, port, "ERR bin unknown or no valid sensor reading"); return; }
  if (which == "EMPTY") levels[i].emptyMm = levels[i].lastMm;
  else if (which == "FULL") levels[i].fullMm = levels[i].lastMm;
  else { sendReply(ip, port, "ERR usage: CAL EMPTY|FULL <bin>"); return; }
  levels[i].valid = levels[i].emptyMm > levels[i].fullMm;
  String key = String(BINS[i].name);
  prefs.putUShort((key + "_e").c_str(), levels[i].emptyMm);
  prefs.putUShort((key + "_f").c_str(), levels[i].fullMm);
  if (!levels[i].valid) {
    sendReply(ip, port, "ERR calibration must have empty distance greater than full distance; redo both points");
    return;
  }
  sendReply(ip, port, String("OK calibrated ") + BINS[i].name + " empty=" + levels[i].emptyMm + "mm full=" + levels[i].fullMm + "mm");
}

void handleCommands() {
  int packetSize = udp.parsePacket();
  if (packetSize <= 0) return;
  IPAddress ip = udp.remoteIP(); uint16_t port = udp.remotePort();
  char input[96]; int len = udp.read(input, sizeof(input) - 1);
  if (len <= 0) return; input[len] = '\0';
  String cmd(input); cmd.trim();
  if (cmd.startsWith("SORT ")) {
    String name = cmd.substring(5); name.trim(); int i = findBin(name);
    if (i < 0) sendReply(ip, port, String("ERR unknown bin ") + name); else startSort(i, ip, port);
  } else if (cmd.startsWith("SERVO ")) {
    int a, b;
    if (sortState != IDLE) sendReply(ip, port, "ERR sorter busy");
    else if (sscanf(cmd.c_str(), "SERVO %d %d", &a, &b) == 2) {
      a = constrain(a, SERVO_MIN_ANGLE, SERVO_MAX_ANGLE);
      b = constrain(b, SERVO_MIN_ANGLE, SERVO_MAX_ANGLE);
      flapServo.write(a); chuteServo.write(b);
      sendReply(ip, port, String("OK servo ") + a + " " + b);
    } else sendReply(ip, port, "ERR usage: SERVO <flap_angle> <chute_angle>");
  } else if (cmd == "HOME") {
    if (sortState != IDLE) sendReply(ip, port, "ERR sorter busy");
    else { flapServo.write(FLAP_CLOSED); chuteServo.write(CHUTE_HOME); sendReply(ip, port, "OK home"); }
  } else if (cmd == "TEST") {
    if (sortState != IDLE) sendReply(ip, port, "ERR sorter busy");
    else {
      sendReply(ip, port, "OK test started; follow progress in Serial Monitor");
      testMode = true;
      startSort(0, ip, port);
      replyPending = false; // a five-bin test lasts longer than the host's command timeout
    }
  } else if (cmd == "PING") sendReply(ip, port, "PONG");
  else if (cmd == "LEVELS") reportLevels(ip, port);
  else if (cmd.startsWith("CAL ")) setCalibration(cmd, ip, port);
  else sendReply(ip, port, "ERR unknown command");
}

// Ranging runs one mux channel at a time and is polled non-blockingly so audio
// capture and UDP servicing can continue during the sensor integration period.
uint8_t scanChannel = 0;
bool rangeStarted = false;
uint32_t scanStartedAt = 0;
uint32_t lastLevelReport = 0;
void serviceToF() {
  if (sortState != IDLE) return; // avoid ranging while the mechanism vibrates
  uint32_t now = millis();
  if (!rangeStarted) {
    if (!sensorReady[scanChannel]) { levels[scanChannel].lastMm = 0; scanChannel = (scanChannel + 1) % BIN_COUNT; return; }
    if (!muxSelect(scanChannel)) { levels[scanChannel].lastMm = 0; scanChannel = (scanChannel + 1) % BIN_COUNT; return; }
    rangeStarted = tof[scanChannel].startRange();
    scanStartedAt = now;
    if (!rangeStarted) { levels[scanChannel].lastMm = 0; scanChannel = (scanChannel + 1) % BIN_COUNT; }
    return;
  }
  if (muxSelect(scanChannel) && tof[scanChannel].isRangeComplete()) {
    uint16_t mm = tof[scanChannel].readRangeResult();
    uint8_t status = tof[scanChannel].readRangeStatus();
    levels[scanChannel].lastMm = (status == 0 && mm > 0 && mm < 2000) ? mm : 0;
    rangeStarted = false;
    scanChannel = (scanChannel + 1) % BIN_COUNT;
  } else if (now - scanStartedAt > 150) {
    levels[scanChannel].lastMm = 0;
    rangeStarted = false;
    scanChannel = (scanChannel + 1) % BIN_COUNT;
  }
}

void setup() {
  Serial.begin(115200);
  delay(300);
  beginServos();
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL, 100000);
  prefs.begin("echobin", false);
  for (size_t i = 0; i < BIN_COUNT; ++i) {
    String key = String(BINS[i].name);
    levels[i].emptyMm = prefs.getUShort((key + "_e").c_str(), 0);
    levels[i].fullMm = prefs.getUShort((key + "_f").c_str(), 0);
    levels[i].valid = levels[i].emptyMm > levels[i].fullMm && levels[i].fullMm > 0;
    if (muxSelect(BINS[i].channel)) {
      sensorReady[i] = tof[i].begin(VL53L0X_I2C_ADDR, false, &Wire, Adafruit_VL53L0X::VL53L0X_SENSE_HIGH_SPEED);
      Serial.printf("VL53L0X %s channel %u: %s\n", BINS[i].name, BINS[i].channel, sensorReady[i] ? "ready" : "NOT FOUND");
    } else Serial.printf("I2C mux not responding for %s; check GPIO8/9, power and address\n", BINS[i].name);
  }
  beginI2S();
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.print("Connecting to Wi-Fi");
  uint32_t wifiStart = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - wifiStart < 20000) { delay(250); Serial.print('.'); }
  if (WiFi.status() != WL_CONNECTED) Serial.println("\nWi-Fi not connected. Restart after correcting secrets.h / network.");
  else Serial.printf("\nWi-Fi connected. ESP32 IP: %s\n", WiFi.localIP().toString().c_str());
  hostIp.fromString(ECHOBIN_HOST_IP);
  if (hostIp == IPAddress(0, 0, 0, 0)) Serial.println("WARNING: set ECHOBIN_HOST_IP in secrets.h to the laptop's LAN IPv4 address.");
  udp.begin(CMD_PORT);
  Serial.println("Audio UDP 5005; commands UDP 5006. Fill levels are estimates after calibration.");
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) WiFi.reconnect();
  sendAudio();
  handleCommands();
  serviceSort();
  serviceToF();
  uint32_t now = millis();
  if (now - lastLevelReport >= LEVEL_REPORT_MS) { reportLevels(); lastLevelReport = now; }
}
