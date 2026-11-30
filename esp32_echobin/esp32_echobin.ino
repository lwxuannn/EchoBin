/*
 * EchoBin ESP32-S3 firmware
 *
 * Runtime flow:
 *   INMP441 audio -> laptop AI classifier -> SORT <bin> over UDP
 *   ESP32 points swing chute -> opens both acrylic doors -> waits for drop
 *   -> closes doors -> returns chute to plastic/center.
 *   Five VL53L0X sensors are read one-at-a-time through a TCA9548A mux.
 *   Level telemetry and 80% full alerts are sent to the laptop over UDP.
 *
 * Board: ESP32-S3-DevKitC-1-N8R8, Espressif Arduino core 3.x.
 * Libraries: ESP32Servo, Adafruit_VL53L0X.
 *
 * PIN MAP (ESP32-S3-DevKitC-1):
 *   INMP441: VDD=3V3, GND=GND, SCK=GPIO4, WS=GPIO5, SD=GPIO6, L/R=GND.
 *   Chute servo signal=GPIO15; left-door servo signal=GPIO16;
 *   right-door servo signal=GPIO17.
 *   TCA9548A: SDA=GPIO8, SCL=GPIO9, VCC=3V3, GND=GND.
 *   VL53L0X sensors: mux channels 0..4, in BINS[] order below.
 *
 * POWER:
 *   Power all three MG996R servos from the separate regulated 5 V supply.
 *   Join that supply's GND to ESP32 GND. Do not power servos from ESP32 3V3.
 *   Sensor and I2C signal voltage must be safe for 3.3 V ESP32 GPIO.
 *
 * MECHANICAL CALIBRATION:
 *   Chute commands assume plastic=center=90, metal=45, glass=0,
 *   paper=135 and reject=180 degrees. These are requested logical positions;
 *   if the installed servo or linkage reaches a stop early, adjust the angles
 *   below before attaching the mechanism. Door boards open 45 degrees each
 *   in opposite directions (90 degrees total gap). Tune the named constants
 *   to the actual hinges. Test with the boards unloaded first.
 *
 * UDP:
 *   Audio ESP32 -> laptop: 5005 (uint32 sequence + signed int16 PCM)
 *   Commands laptop -> ESP32: 5006
 *   Telemetry/alerts ESP32 -> laptop: 5007 (LEVEL/FULL text records)
 *
 * Commands: SORT <bin>, SERVOS <left> <right> <chute>, HOME, TEST, PING,
 *           LEVELS, CAL EMPTY <bin>, CAL FULL <bin>
 */

#include <WiFi.h>
#include <WiFiUdp.h>
#include <ESP32Servo.h>
#include <Wire.h>
#include <Preferences.h>
#include <Adafruit_VL53L0X.h>
#include <math.h>
#include <string.h>
#include "driver/i2s_std.h"
#include "secrets.h"

// ----------------------------- Pin assignments -----------------------------
static constexpr uint8_t PIN_I2S_SCK = 4;
static constexpr uint8_t PIN_I2S_WS = 5;
static constexpr uint8_t PIN_I2S_SD = 6;

static constexpr uint8_t PIN_SERVO_CHUTE = 15;
static constexpr uint8_t PIN_SERVO_DOOR_LEFT = 16;
static constexpr uint8_t PIN_SERVO_DOOR_RIGHT = 17;

static constexpr uint8_t PIN_I2C_SDA = 8;
static constexpr uint8_t PIN_I2C_SCL = 9;
static constexpr uint8_t MUX_ADDR = 0x70;

// --------------------------- Network/audio settings ------------------------
static constexpr uint16_t AUDIO_PORT = 5005;
static constexpr uint16_t CMD_PORT = 5006;
static constexpr uint16_t TELEMETRY_PORT = 5007;
static constexpr uint32_t SAMPLE_RATE = 16000;
static constexpr size_t SAMPLES_PER_PACKET = 512;
static constexpr int MIC_GAIN = 1;

// ----------------------------- Servo positions -----------------------------
// Chute: plastic is the center; glass/metal are left, paper/reject are right.
static constexpr int CHUTE_GLASS_DEG = 0;
static constexpr int CHUTE_METAL_DEG = 45;
static constexpr int CHUTE_PLASTIC_DEG = 90;
static constexpr int CHUTE_PAPER_DEG = 135;
static constexpr int CHUTE_REJECT_DEG = 180;

// Each acrylic board opens outward from its closed position.
static constexpr int DOOR_LEFT_CLOSED_DEG = 90;
static constexpr int DOOR_RIGHT_CLOSED_DEG = 90;
static constexpr int DOOR_OPEN_OFFSET_DEG = 45;

// Servo pulse range. Tune against your specific MG996R/linkage if its travel
// reaches a mechanical stop. Do not force a stalled servo against a stop.
static constexpr int SERVO_MIN_US = 600;
static constexpr int SERVO_MAX_US = 2300;

static constexpr uint32_t CHUTE_SETTLE_MS = 700;
static constexpr uint32_t ITEM_DROP_HOLD_MS = 3000;
static constexpr uint32_t DOOR_CLOSE_SETTLE_MS = 500;
static constexpr uint32_t CHUTE_HOME_SETTLE_MS = 700;

// ---------------------------- Bin/sensor mapping ---------------------------
struct Bin {
  const char *name;
  uint8_t muxChannel;
  int chuteAngle;
};

static constexpr Bin BINS[] = {
  {"glass",   0, CHUTE_GLASS_DEG},
  {"metal",   1, CHUTE_METAL_DEG},
  {"plastic", 2, CHUTE_PLASTIC_DEG},
  {"paper",   3, CHUTE_PAPER_DEG},
  {"reject",  4, CHUTE_REJECT_DEG}
};
static constexpr size_t BIN_COUNT = sizeof(BINS) / sizeof(BINS[0]);
static constexpr int FULL_ALERT_PERCENT = 80;
static constexpr int FULL_ALERT_RESET_PERCENT = 75; // re-arm after bin is emptied
static constexpr uint32_t LEVEL_REPORT_MS = 5000;

struct LevelCalibration {
  uint16_t emptyMm = 0;
  uint16_t fullMm = 0;
  uint16_t lastMm = 0;
  bool valid = false;
  bool fullAlertSent = false;
};

LevelCalibration levels[BIN_COUNT];
Adafruit_VL53L0X tof[BIN_COUNT];
bool sensorReady[BIN_COUNT] = {};
Preferences prefs;

Servo chuteServo;
Servo leftDoorServo;
Servo rightDoorServo;
WiFiUDP udp;
IPAddress hostIp;
i2s_chan_handle_t rxChan = nullptr;
uint32_t packetSeq = 0;
int32_t i2sBuf[SAMPLES_PER_PACKET];
uint8_t audioPacket[4 + SAMPLES_PER_PACKET * 2];
int16_t pendingPcm[SAMPLES_PER_PACKET];
size_t pendingPcmSamples = 0;

enum SortState : uint8_t {
  IDLE,
  MOVE_CHUTE,
  HOLD_DOORS_OPEN,
  SETTLE_DOORS_CLOSED,
  RETURN_CHUTE,
  WAIT_CHUTE_HOME,
  FINISH_SORT
};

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
  Wire.write((uint8_t)(1u << channel));
  return Wire.endTransmission() == 0;
}

int findBin(const String &name) {
  for (size_t i = 0; i < BIN_COUNT; ++i) {
    if (name.equalsIgnoreCase(BINS[i].name)) return (int)i;
  }
  return -1;
}

int levelPercent(size_t i) {
  if (i >= BIN_COUNT || !levels[i].valid || levels[i].lastMm == 0) return -1;
  const int empty = levels[i].emptyMm;
  const int full = levels[i].fullMm;
  if (empty <= full) return -1;
  const float pct = 100.0f * (float)(empty - (int)levels[i].lastMm) /
                    (float)(empty - full);
  return constrain((int)lroundf(pct), 0, 100);
}

void sendReply(IPAddress ip, uint16_t port, const String &message) {
  if (WiFi.status() != WL_CONNECTED || port == 0) return;
  udp.beginPacket(ip, port);
  udp.write((const uint8_t *)message.c_str(), message.length());
  udp.endPacket();
}

void sendTelemetry(const String &message) {
  if (WiFi.status() != WL_CONNECTED || hostIp == IPAddress(0, 0, 0, 0)) return;
  udp.beginPacket(hostIp, TELEMETRY_PORT);
  udp.write((const uint8_t *)message.c_str(), message.length());
  udp.endPacket();
}

void sendAudio() {
  if (rxChan == nullptr || WiFi.status() != WL_CONNECTED ||
      hostIp == IPAddress(0, 0, 0, 0)) return;

  size_t bytesRead = 0;
  // One 512-sample packet takes about 32 ms at 16 kHz. Allow a little time for
  // the DMA buffers to fill, but preserve any partial data returned on timeout.
  const esp_err_t err = i2s_channel_read(rxChan, i2sBuf, sizeof(i2sBuf), &bytesRead, 100);
  if (bytesRead < sizeof(int32_t)) {
    if (err != ESP_OK && err != ESP_ERR_TIMEOUT) {
      Serial.printf("I2S read error: %s\n", esp_err_to_name(err));
    }
    return;
  }

  const size_t samplesRead = min(bytesRead / sizeof(int32_t), SAMPLES_PER_PACKET);
  for (size_t i = 0; i < samplesRead; ++i) {
    int32_t sample = (i2sBuf[i] >> 16) * MIC_GAIN;
    sample = constrain(sample, -32768, 32767);
    pendingPcm[pendingPcmSamples++] = (int16_t)sample;

    // Keep every UDP audio packet at the 512-sample size expected by the host.
    if (pendingPcmSamples == SAMPLES_PER_PACKET) {
      memcpy(audioPacket, &packetSeq, sizeof(packetSeq));
      memcpy(audioPacket + sizeof(packetSeq), pendingPcm, sizeof(pendingPcm));
      udp.beginPacket(hostIp, AUDIO_PORT);
      udp.write(audioPacket, sizeof(audioPacket));
      udp.endPacket();
      ++packetSeq;
      pendingPcmSamples = 0;
    }
  }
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
      .mclk = I2S_GPIO_UNUSED,
      .bclk = (gpio_num_t)PIN_I2S_SCK,
      .ws = (gpio_num_t)PIN_I2S_WS,
      .dout = I2S_GPIO_UNUSED,
      .din = (gpio_num_t)PIN_I2S_SD,
      .invert_flags = {.mclk_inv = false, .bclk_inv = false, .ws_inv = false}
    }
  };
  stdCfg.slot_cfg.slot_mask = I2S_STD_SLOT_LEFT; // INMP441 L/R is tied to GND.
  ESP_ERROR_CHECK(i2s_channel_init_std_mode(rxChan, &stdCfg));
  ESP_ERROR_CHECK(i2s_channel_enable(rxChan));
}

void writeDoorsClosed() {
  leftDoorServo.write(DOOR_LEFT_CLOSED_DEG);
  rightDoorServo.write(DOOR_RIGHT_CLOSED_DEG);
}

void writeDoorsOpen() {
  const int leftOpen = constrain(DOOR_LEFT_CLOSED_DEG - DOOR_OPEN_OFFSET_DEG, 0, 180);
  const int rightOpen = constrain(DOOR_RIGHT_CLOSED_DEG + DOOR_OPEN_OFFSET_DEG, 0, 180);
  leftDoorServo.write(leftOpen);
  rightDoorServo.write(rightOpen);
}

void beginServos() {
  ESP32PWM::allocateTimer(0);
  ESP32PWM::allocateTimer(1);
  ESP32PWM::allocateTimer(2);
  chuteServo.setPeriodHertz(50);
  leftDoorServo.setPeriodHertz(50);
  rightDoorServo.setPeriodHertz(50);
  chuteServo.attach(PIN_SERVO_CHUTE, SERVO_MIN_US, SERVO_MAX_US);
  leftDoorServo.attach(PIN_SERVO_DOOR_LEFT, SERVO_MIN_US, SERVO_MAX_US);
  rightDoorServo.attach(PIN_SERVO_DOOR_RIGHT, SERVO_MIN_US, SERVO_MAX_US);
  writeDoorsClosed();
  chuteServo.write(CHUTE_PLASTIC_DEG);
}

void startSort(int index, IPAddress ip, uint16_t port) {
  if (index < 0 || index >= (int)BIN_COUNT) {
    sendReply(ip, port, "ERR unknown bin");
    return;
  }
  if (sortState != IDLE) {
    sendReply(ip, port, "ERR sorter busy");
    return;
  }

  activeBin = index;
  replyIp = ip;
  replyPort = port;
  replyPending = (port != 0);
  sortState = MOVE_CHUTE;
  chuteServo.write(BINS[index].chuteAngle);
  stateAt = millis();
  Serial.printf("SORT %s: chute moving; acrylic doors stay closed\n", BINS[index].name);
}

void finishSort() {
  const int completedBin = activeBin;
  const bool wasTest = testMode;

  if (wasTest && completedBin + 1 < (int)BIN_COUNT) {
    activeBin++;
    chuteServo.write(BINS[activeBin].chuteAngle);
    sortState = MOVE_CHUTE;
    stateAt = millis();
    Serial.printf("TEST: next bin %s\n", BINS[activeBin].name);
    return;
  }

  if (replyPending && completedBin >= 0) {
    sendReply(replyIp, replyPort,
              wasTest ? String("OK test done") : String("OK sorted ") + BINS[completedBin].name);
  }
  sendTelemetry(String("SORTED ") + BINS[completedBin].name);
  Serial.printf("SORT complete: %s\n", BINS[completedBin].name);
  replyPending = false;
  testMode = false;
  activeBin = -1;
  sortState = IDLE;
}

void serviceSort() {
  if (sortState == IDLE) return;
  const uint32_t elapsed = millis() - stateAt;

  switch (sortState) {
    case MOVE_CHUTE:
      if (elapsed >= CHUTE_SETTLE_MS) {
        writeDoorsOpen();
        sortState = HOLD_DOORS_OPEN;
        stateAt = millis();
        Serial.println("Acrylic doors open; waiting for item to drop");
      }
      break;

    case HOLD_DOORS_OPEN:
      if (elapsed >= ITEM_DROP_HOLD_MS) {
        writeDoorsClosed();
        sortState = SETTLE_DOORS_CLOSED;
        stateAt = millis();
        Serial.println("Acrylic doors closing");
      }
      break;

    case SETTLE_DOORS_CLOSED:
      if (elapsed >= DOOR_CLOSE_SETTLE_MS) {
        chuteServo.write(CHUTE_PLASTIC_DEG);
        sortState = WAIT_CHUTE_HOME;
        stateAt = millis();
        Serial.println("Chute returning to plastic/center position");
      }
      break;

    case WAIT_CHUTE_HOME:
      if (elapsed >= CHUTE_HOME_SETTLE_MS) sortState = FINISH_SORT;
      break;

    case FINISH_SORT:
      finishSort();
      break;

    case IDLE:
    default:
      break;
  }
}

void reportLevels(IPAddress ip = IPAddress(0, 0, 0, 0), uint16_t port = 0) {
  const bool serialOnly = (port == 0);
  String summary;

  for (size_t i = 0; i < BIN_COUNT; ++i) {
    String line = String("LEVEL ") + BINS[i].name + " ";
    const int pct = levelPercent(i);
    if (levels[i].lastMm == 0) line += "NO_ECHO";
    else if (pct < 0) line += String("UNCAL ") + levels[i].lastMm;
    else line += String(pct) + "% " + levels[i].lastMm + "mm";

    if (serialOnly) Serial.println(line);
    else {
      if (summary.length()) summary += "; ";
      summary += line;
    }

    // Periodic telemetry lets the laptop log levels for its dashboard/data view.
    if (pct >= 0) {
      sendTelemetry(String("LEVEL ") + BINS[i].name + " " + pct + " " + levels[i].lastMm);
    }
  }
  if (!serialOnly) sendReply(ip, port, summary);
}

void serviceFullAlerts(size_t i) {
  const int pct = levelPercent(i);
  if (pct < 0) return; // no alert from an uncalibrated or missing sensor

  if (pct >= FULL_ALERT_PERCENT && !levels[i].fullAlertSent) {
    levels[i].fullAlertSent = true;
    const String alert = String("FULL ") + BINS[i].name + " " + pct + " " + levels[i].lastMm;
    Serial.println(String("FULL ALERT: ") + BINS[i].name + " is at least 80% full");
    sendTelemetry(alert); // laptop bridge can forward this to Telegram
  } else if (pct <= FULL_ALERT_RESET_PERCENT) {
    levels[i].fullAlertSent = false; // re-arm after the bin is emptied
  }
}

void setCalibration(const String &command, IPAddress ip, uint16_t port) {
  const int split = command.indexOf(' ', 4);
  if (split < 0) {
    sendReply(ip, port, "ERR usage: CAL EMPTY|FULL <bin>");
    return;
  }
  String which = command.substring(4, split);
  which.toUpperCase();
  String binName = command.substring(split + 1);
  binName.trim();
  const int i = findBin(binName);
  if (i < 0 || levels[i].lastMm == 0) {
    sendReply(ip, port, "ERR bin unknown or no valid sensor reading");
    return;
  }

  if (which == "EMPTY") levels[i].emptyMm = levels[i].lastMm;
  else if (which == "FULL") levels[i].fullMm = levels[i].lastMm;
  else {
    sendReply(ip, port, "ERR usage: CAL EMPTY|FULL <bin>");
    return;
  }

  levels[i].valid = levels[i].emptyMm > levels[i].fullMm && levels[i].fullMm > 0;
  const String key = String(BINS[i].name);
  prefs.putUShort((key + "_e").c_str(), levels[i].emptyMm);
  prefs.putUShort((key + "_f").c_str(), levels[i].fullMm);
  if (!levels[i].valid) {
    sendReply(ip, port,
              "ERR calibration needs empty distance greater than full distance; redo both points");
    return;
  }

  levels[i].fullAlertSent = false;
  sendReply(ip, port, String("OK calibrated ") + BINS[i].name + " empty=" +
            levels[i].emptyMm + "mm full=" + levels[i].fullMm + "mm");
}

void handleCommands() {
  const int packetSize = udp.parsePacket();
  if (packetSize <= 0) return;

  const IPAddress ip = udp.remoteIP();
  const uint16_t port = udp.remotePort();
  char input[96];
  const int len = udp.read(input, sizeof(input) - 1);
  if (len <= 0) return;
  input[len] = '\0';
  String cmd(input);
  cmd.trim();

  if (cmd.startsWith("SORT ")) {
    String name = cmd.substring(5);
    name.trim();
    const int i = findBin(name);
    if (i < 0) sendReply(ip, port, String("ERR unknown bin ") + name);
    else startSort(i, ip, port);
  } else if (cmd.startsWith("SERVOS ")) {
    int leftAngle, rightAngle, chuteAngle;
    if (sortState != IDLE) sendReply(ip, port, "ERR sorter busy");
    else if (sscanf(cmd.c_str(), "SERVOS %d %d %d", &leftAngle, &rightAngle, &chuteAngle) == 3) {
      leftAngle = constrain(leftAngle, 0, 180);
      rightAngle = constrain(rightAngle, 0, 180);
      chuteAngle = constrain(chuteAngle, 0, 180);
      leftDoorServo.write(leftAngle);
      rightDoorServo.write(rightAngle);
      chuteServo.write(chuteAngle);
      sendReply(ip, port, String("OK servos left=") + leftAngle + " right=" +
                rightAngle + " chute=" + chuteAngle);
    } else sendReply(ip, port, "ERR usage: SERVOS <left> <right> <chute>");
  } else if (cmd == "HOME") {
    if (sortState != IDLE) sendReply(ip, port, "ERR sorter busy");
    else {
      writeDoorsClosed();
      chuteServo.write(CHUTE_PLASTIC_DEG);
      sendReply(ip, port, "OK home (plastic center)");
    }
  } else if (cmd == "TEST") {
    if (sortState != IDLE) sendReply(ip, port, "ERR sorter busy");
    else {
      sendReply(ip, port, "OK test started; follow progress in Serial Monitor");
      testMode = true;
      startSort(0, ip, port);
      replyPending = false; // multi-bin test takes longer than a command timeout
    }
  } else if (cmd == "PING") {
    sendReply(ip, port, "PONG");
  } else if (cmd == "LEVELS") {
    reportLevels(ip, port);
  } else if (cmd.startsWith("CAL ")) {
    setCalibration(cmd, ip, port);
  } else {
    sendReply(ip, port, "ERR unknown command");
  }
}

// Poll only one mux channel at a time; service audio and UDP between polls.
uint8_t scanChannel = 0;
bool rangeStarted = false;
uint32_t scanStartedAt = 0;
uint32_t lastLevelReport = 0;

void serviceToF() {
  if (sortState != IDLE) return; // avoid noisy/inaccurate ranging during motion
  const uint32_t now = millis();

  if (!rangeStarted) {
    if (!sensorReady[scanChannel] || !muxSelect(BINS[scanChannel].muxChannel)) {
      levels[scanChannel].lastMm = 0;
      scanChannel = (scanChannel + 1) % BIN_COUNT;
      return;
    }
    rangeStarted = tof[scanChannel].startRange();
    scanStartedAt = now;
    if (!rangeStarted) {
      levels[scanChannel].lastMm = 0;
      scanChannel = (scanChannel + 1) % BIN_COUNT;
    }
    return;
  }

  if (muxSelect(BINS[scanChannel].muxChannel) && tof[scanChannel].isRangeComplete()) {
    const uint16_t mm = tof[scanChannel].readRangeResult();
    const uint8_t status = tof[scanChannel].readRangeStatus();
    levels[scanChannel].lastMm = (status == 0 && mm > 0 && mm < 2000) ? mm : 0;
    serviceFullAlerts(scanChannel);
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
    const String key = String(BINS[i].name);
    levels[i].emptyMm = prefs.getUShort((key + "_e").c_str(), 0);
    levels[i].fullMm = prefs.getUShort((key + "_f").c_str(), 0);
    levels[i].valid = levels[i].emptyMm > levels[i].fullMm && levels[i].fullMm > 0;
    if (muxSelect(BINS[i].muxChannel)) {
      sensorReady[i] = tof[i].begin(VL53L0X_I2C_ADDR, false, &Wire,
                                    Adafruit_VL53L0X::VL53L0X_SENSE_HIGH_SPEED);
      Serial.printf("VL53L0X %-7s mux channel %u: %s\n", BINS[i].name,
                    BINS[i].muxChannel, sensorReady[i] ? "ready" : "NOT FOUND");
    } else {
      Serial.printf("TCA9548A not responding for %s; check GPIO8/9, 3V3, GND, address 0x70\n",
                    BINS[i].name);
    }
  }

  beginI2S();
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.print("Connecting to Wi-Fi");
  const uint32_t wifiStart = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - wifiStart < 20000) {
    delay(250);
    Serial.print('.');
  }

  if (WiFi.status() != WL_CONNECTED) {
    Serial.println("\nWi-Fi not connected. Check secrets.h and use a supported 2.4 GHz network.");
  } else {
    Serial.printf("\nWi-Fi connected. ESP32 IP: %s\n", WiFi.localIP().toString().c_str());
  }

  if (!hostIp.fromString(ECHOBIN_HOST_IP) || hostIp == IPAddress(0, 0, 0, 0)) {
    Serial.println("ERROR: set ECHOBIN_HOST_IP in secrets.h to the laptop's current LAN IPv4 address.");
  }
  udp.begin(CMD_PORT);
  Serial.println("Audio UDP 5005; commands UDP 5006; level/alert telemetry UDP 5007.");
  Serial.println("Initial mechanism position: doors closed, chute at plastic center (90 degrees).");
  Serial.println("Calibrate each ToF bin empty/full before relying on its fullness percentage.");
}

uint32_t lastReconnectAttempt = 0;

void loop() {
  const uint32_t now = millis();
  if (WiFi.status() != WL_CONNECTED && now - lastReconnectAttempt >= 5000) {
    lastReconnectAttempt = now;
    WiFi.reconnect();
  }

  sendAudio();
  handleCommands();
  serviceSort();
  serviceToF();

  if (now - lastLevelReport >= LEVEL_REPORT_MS) {
    reportLevels();
    lastLevelReport = now;
  }
}
