// Smart Desk - Arduino UNO R4 WiFi
// Sensors: DHT11, PIR, KY-038 (noise), HC-SR04 (ultrasonic) | Display: TM1637 timer
// Alarm: coin vibration motor (A1, via NPN transistor) + end-of-timer LED (switched by the relay on D13).
//   It fires when the session ends, and when the student slumps toward the desk for 10 s during a session.
// Live readings, alerts, settings and history are on the website (backend on the laptop).
// Libraries: WiFiS3 (built in), ArduinoJson, "DHT sensor library" (Adafruit), "Adafruit Unified Sensor",
//            "TM1637" by Avishay Orpaz
// Reports go to the laptop over Wi-Fi every few seconds, and the same JSON line is printed on USB as a backup link.
// The desk works fully without Wi-Fi or the laptop: timer, buttons, motor and relay LED are all local.

#include <WiFiS3.h>
#include <ArduinoJson.h>
#include <DHT.h>
#include <TM1637Display.h>

#if __has_include("secrets.h")
#include "secrets.h"  // WIFI_SSID, WIFI_PASS, BACKEND_HOST, BACKEND_PORT, DEVICE_TOKEN (gitignored)
#define USE_WIFI 1
#else
#define USE_WIFI 0    // no secrets.h: USB link only. Copy include/secrets.example.h to enable Wi-Fi.
#endif

// ===== Pins =====
const uint8_t PIN_DHT = 2, PIN_PIR = 3, PIN_TRIG = 4, PIN_ECHO = 5;
const uint8_t PIN_CLK = 6, PIN_DIO = 7;
const uint8_t PIN_MOTOR = A1;                     // coin vibration motor, low-side NPN switch (1 kOhm base, 1N4007 across motor)
const uint8_t PIN_RELAY = 13;                     // relay module IN pin
const uint8_t PIN_NOISE = A0;                     // KY-038 AO
const uint8_t PIN_BTN_START = 10, PIN_BTN_PLUS = 11, PIN_BTN_MINUS = 12;  // buttons: pin -> GND

// ===== Fixed behaviour =====
const bool RELAY_ACTIVE_LOW = false;              // set true if your relay module switches ON when IN is LOW
const uint32_t ALARM_MS = 10000;                  // alarm stops by itself after 10 s
const uint32_t VIB_ON_MS = 400, VIB_OFF_MS = 300; // pulsing vibration pattern
const uint32_t LONG_PRESS_MS = 800;
const uint32_t PRESENCE_HOLD_MS = 60000;          // PIR "present" stays true this long after the last motion
const uint32_t NOISE_WINDOW_MS = 50;

// KY-038 is not a dB meter. Calibrate against a phone dB app:
// note the printed p2p at a known level, then set these two numbers.
const float NOISE_REF_P2P = 20.0;
const float NOISE_REF_DB = 40.0;

// Sensor failure rules (see the design spec, section 6.5)
const uint8_t DHT_FAILS_TO_FAIL = 3;
const uint32_t DHT_RETRY_MS = 5000;
const uint32_t NO_ECHO_FAIL_MS = 5000;
const uint32_t NOISE_PINNED_FAIL_MS = 30000;
const uint32_t SLUMP_ALARM_MS = 10000;  // wake-up alarm after this long too close to the desk during a session

// ===== Settings from the website =====
// Order, defaults and bounds must match contract/defaults.json.
// backend/tests/test_firmware_drift.py fails if they drift apart.
// The laptop sends them as one line in this order: "S <version> <v0> ... <v9>".
enum { S_TEMP_MIN, S_TEMP_MAX, S_HUM_MIN, S_HUM_MAX, S_NOISE_MAX, S_DIST_MIN, S_DIST_MAX,
       S_DHT_EVERY_S, S_DIST_EVERY_MS, S_REPORT_EVERY_S, S_COUNT };
const char* const SETTING_KEYS[S_COUNT] = {"temp_min_c", "temp_max_c", "humidity_min_pct", "humidity_max_pct",
  "noise_max_db", "dist_min_cm", "dist_max_cm", "dht_every_s", "dist_every_ms", "report_every_s"};
const float SETTING_DEFAULT[S_COUNT] = {20, 24, 40, 60, 35, 35, 50, 60, 500, 3};
const float SETTING_MIN[S_COUNT]     = {10, 15, 20, 40, 30, 10, 30, 2, 100, 2};
const float SETTING_MAX[S_COUNT]     = {30, 35, 60, 90, 90, 60, 150, 600, 5000, 30};
const uint8_t RULES[][3] = {{S_TEMP_MIN, S_TEMP_MAX, 1}, {S_HUM_MIN, S_HUM_MAX, 5}, {S_DIST_MIN, S_DIST_MAX, 5}};

float cfg[S_COUNT];
uint32_t settingsVersion = 0;  // 0 = compiled defaults, not yet synced with the backend

// ===== State =====
DHT dht(PIN_DHT, DHT11);
TM1637Display disp(PIN_CLK, PIN_DIO);

float tempC = NAN, hum = NAN, distCm = NAN, noiseDb = 0;
bool present = false;
bool dhtOk = true, usOk = true, noiseOk = true;
uint8_t dhtFails = 0;
uint32_t noEchoSince = 0, pinnedSince = 0;
int noiseMin = 1023, noiseMax = 0, lastP2p = 0, lastWinMin = 0, lastWinMax = 0;
uint32_t lastMotion = 0, tDht = 0, tDist = 0, tNoise = 0, tTick = 0, tPrint = 0;

uint32_t remainingSec = 0, initialSec = 0;   // initialSec = planned length of the session
bool running = false;
bool sessionActive = false;                  // a session has started and not yet ended
bool finished = false;                       // timer reached zero, until the next change
uint32_t sessionNo = 0;
bool alarmOn = false;
uint32_t alarmStart = 0;

bool lastBtnStart = HIGH, lastBtnPlus = HIGH, lastBtnMinus = HIGH;
uint32_t tBtnStart = 0, tBtnPlus = 0, tBtnMinus = 0;
uint32_t btnStartPressMs = 0;
bool btnStartPressed = false, btnStartLongHandled = false;
bool swallowButtons = false;                 // a press that silenced the alarm does nothing else
uint32_t lastButtonLow = 0;

uint32_t bootId = 0, seq = 0, tReport = 0, slumpSince = 0;
#if USE_WIFI
WiFiClient net;
uint32_t tWifi = 0, tWifiCheck = 0;
uint8_t reportFailures = 0;
bool wifiUp = false;
#endif

// ===== Alarm =====
void setRelay(bool on) {
  digitalWrite(PIN_RELAY, (on ^ RELAY_ACTIVE_LOW) ? HIGH : LOW);
}

void startAlarm() {
  alarmOn = true;
  alarmStart = millis();
  setRelay(true);
}

void stopAlarm() {
  alarmOn = false;
  setRelay(false);
  digitalWrite(PIN_MOTOR, LOW);
}

void updateAlarm(uint32_t now) {
  if (!alarmOn) return;
  if (now - alarmStart >= ALARM_MS) { stopAlarm(); return; }
  uint32_t phase = (now - alarmStart) % (VIB_ON_MS + VIB_OFF_MS);
  digitalWrite(PIN_MOTOR, phase < VIB_ON_MS ? HIGH : LOW);
}

// ===== Timer =====
void showTime() {
  disp.showNumberDecEx((remainingSec / 60) * 100 + remainingSec % 60, 0b01000000, true);
}

const __FlashStringHelper* timerState() {
  if (running) return F("running");
  if (finished) return F("finished");
  if (sessionActive) return F("paused");
  return remainingSec > 0 ? F("ready") : F("idle");
}

void startTimer() {
  if (remainingSec == 0) {
    Serial.println(F("Set a time first: set <minutes>"));
    return;
  }
  if (!sessionActive) {         // a fresh run, not a resume
    sessionActive = true;
    sessionNo++;
    initialSec = remainingSec;
  }
  finished = false;
  running = true;
  tTick = millis();
}

void toggleTimer() {
  if (running) running = false;
  else startTimer();
}

void setMinutes(uint32_t mins) {  // same as Serial "set <min>": resets and stops
  if (mins > 99) mins = 99;
  remainingSec = mins * 60;
  initialSec = remainingSec;
  running = false;
  sessionActive = false;
  finished = false;
  showTime();
}

void addMinute(bool plus) {
  if (plus) {
    uint32_t mins = (remainingSec + 60) / 60;
    remainingSec = (mins > 99 ? 99 : mins) * 60;
  } else {
    remainingSec = remainingSec >= 60 ? remainingSec - 60 : 0;
  }
  finished = false;
  if (!sessionActive) {
    initialSec = remainingSec;
  } else if (remainingSec == 0) {   // counted down to nothing by hand: treat as a reset, no alarm
    running = false;
    sessionActive = false;
    initialSec = 0;
  }
  showTime();
}

void tickTimer(uint32_t now) {
  if (!running || now - tTick < 1000) return;
  tTick += 1000;  // catches up one second per loop if the loop was briefly blocked
  if (remainingSec > 0) remainingSec--;
  if (remainingSec == 0) {
    running = false;
    sessionActive = false;
    finished = true;
    startAlarm();
  }
  showTime();
}

// ===== Buttons =====
void handleButtons(uint32_t now) {
  bool bStart = digitalRead(PIN_BTN_START);
  bool bPlus = digitalRead(PIN_BTN_PLUS);
  bool bMinus = digitalRead(PIN_BTN_MINUS);
  bool anyDown = !bStart || !bPlus || !bMinus;
  if (anyDown) lastButtonLow = now;

  if (alarmOn && anyDown) {
    stopAlarm();
    swallowButtons = true;
  }
  if (swallowButtons) {
    if (!anyDown && now - lastButtonLow > 100) swallowButtons = false;  // released and settled
    lastBtnStart = bStart; lastBtnPlus = bPlus; lastBtnMinus = bMinus;
    btnStartPressed = false;
    return;
  }

  // Button 1: short press = start/pause; long press while stopped = restart the planned time
  if (bStart != lastBtnStart && now - tBtnStart > 50) {
    tBtnStart = now;
    lastBtnStart = bStart;
    if (bStart == LOW) {
      btnStartPressed = true;
      btnStartPressMs = now;
      btnStartLongHandled = false;
    } else {
      if (btnStartPressed && !btnStartLongHandled) toggleTimer();
      btnStartPressed = false;
    }
  }
  if (btnStartPressed && !btnStartLongHandled && bStart == LOW && !running &&
      now - btnStartPressMs >= LONG_PRESS_MS) {
    btnStartLongHandled = true;
    if (initialSec > 0) {
      remainingSec = initialSec;
      sessionActive = false;  // force a new session number
      startTimer();
      showTime();
      Serial.println(F("Timer restarted from beginning"));
    } else {
      Serial.println(F("No initial time saved yet: set <minutes>"));
    }
  }

  // Button 2: +1 minute, Button 3: -1 minute
  if (bPlus != lastBtnPlus && now - tBtnPlus > 50) {
    tBtnPlus = now;
    lastBtnPlus = bPlus;
    if (bPlus == LOW) addMinute(true);
  }
  if (bMinus != lastBtnMinus && now - tBtnMinus > 50) {
    tBtnMinus = now;
    lastBtnMinus = bMinus;
    if (bMinus == LOW) addMinute(false);
  }
}

// ===== Sensors =====
float readDistanceCm() {
  digitalWrite(PIN_TRIG, LOW);
  delayMicroseconds(2);
  digitalWrite(PIN_TRIG, HIGH);
  delayMicroseconds(10);
  digitalWrite(PIN_TRIG, LOW);
  unsigned long d = pulseIn(PIN_ECHO, HIGH, 30000UL);  // 30 ms timeout (~5 m)
  float cm = d * 0.0343f / 2.0f;
  return (d == 0 || cm < 2 || cm > 500) ? NAN : cm;    // no echo is "unknown", not "far away"
}

void readPresence(uint32_t now) {
  if (digitalRead(PIN_PIR)) {
    lastMotion = now;
    present = true;
  } else if (present && now - lastMotion > PRESENCE_HOLD_MS) {
    present = false;
  }
}

void readNoise(uint32_t now) {
  int n = analogRead(PIN_NOISE);
  noiseMin = min(noiseMin, n);
  noiseMax = max(noiseMax, n);
  if (now - tNoise < NOISE_WINDOW_MS) return;
  tNoise = now;
  lastP2p = noiseMax - noiseMin;
  lastWinMin = noiseMin;
  lastWinMax = noiseMax;
  bool pinned = lastP2p == 0 || noiseMax <= 2 || noiseMin >= 1021;  // stuck flat or at a rail
  if (!pinned) {
    pinnedSince = 0;
    noiseOk = true;
  } else if (pinnedSince == 0) {
    pinnedSince = now;
  } else if (now - pinnedSince >= NOISE_PINNED_FAIL_MS) {
    noiseOk = false;
  }
  float p2p = lastP2p < 1 ? 1.0f : (float)lastP2p;
  noiseDb = constrain(NOISE_REF_DB + 20.0f * log10f(p2p / NOISE_REF_P2P), 0.0f, 130.0f);
  noiseMin = 1023;
  noiseMax = 0;
}

void readDht(uint32_t now) {
  uint32_t every = dhtFails ? DHT_RETRY_MS : (uint32_t)cfg[S_DHT_EVERY_S] * 1000UL;
  if (now - tDht < every) return;
  tDht = now;
  float t = dht.readTemperature(), h = dht.readHumidity();
  if (!isnan(t) && !isnan(h)) {
    tempC = t;
    hum = h;
    dhtFails = 0;
    dhtOk = true;
  } else if (++dhtFails >= DHT_FAILS_TO_FAIL) {
    dhtFails = DHT_FAILS_TO_FAIL;
    dhtOk = false;
    tempC = NAN;  // never show a stale reading as live
    hum = NAN;
  }
}

void readUltrasonic(uint32_t now) {
  if (now - tDist < (uint32_t)cfg[S_DIST_EVERY_MS]) return;
  tDist = now;
  distCm = readDistanceCm();
  if (!isnan(distCm)) {
    usOk = true;
    noEchoSince = 0;
  } else if (!present) {
    noEchoSince = 0;  // only judged while someone is at the desk
  } else if (noEchoSince == 0) {
    noEchoSince = now;
  } else if (now - noEchoSince >= NO_ECHO_FAIL_MS) {
    usOk = false;
  }
}

// bits 0-6: temp_low, temp_high, humidity_low, humidity_high, noise_high, too_close, too_far.
// Alerts from a failed sensor are suppressed.
uint8_t alerts() {
  uint8_t a = 0;
  if (dhtOk && !isnan(tempC)) {
    if (tempC < cfg[S_TEMP_MIN]) a |= 1 << 0;
    else if (tempC > cfg[S_TEMP_MAX]) a |= 1 << 1;
  }
  if (dhtOk && !isnan(hum)) {
    if (hum < cfg[S_HUM_MIN]) a |= 1 << 2;
    else if (hum > cfg[S_HUM_MAX]) a |= 1 << 3;
  }
  if (noiseOk && noiseDb > cfg[S_NOISE_MAX]) a |= 1 << 4;
  if (usOk && present && !isnan(distCm)) {
    if (distCm < cfg[S_DIST_MIN]) a |= 1 << 5;
    else if (distCm > cfg[S_DIST_MAX]) a |= 1 << 6;
  }
  return a;
}

// ===== Settings from the laptop =====
void applySettings(long version, const float v[S_COUNT]);
// Line after the leading "s ": "<version> <v0> ... <v9>". Anything malformed is ignored.
void applySettingsLine(const char* p) {
  char* end;
  long version = strtol(p, &end, 10);
  if (end == p || version < 1) return;
  float v[S_COUNT];
  for (int i = 0; i < S_COUNT; i++) {
    p = end;
    v[i] = strtod(p, &end);
    if (end == p) return;  // fewer than 10 numbers: keep what we have
  }
  applySettings(version, v);
}

void applySettings(long version, const float v[S_COUNT]) {
  for (int i = 0; i < S_COUNT; i++) {
    // Out of bounds or not a number: fall back to the default (NaN fails both tests)
    cfg[i] = (v[i] >= SETTING_MIN[i] && v[i] <= SETTING_MAX[i]) ? v[i] : SETTING_DEFAULT[i];
  }
  for (const auto& r : RULES) {
    if (cfg[r[0]] + r[2] > cfg[r[1]]) {
      cfg[r[0]] = SETTING_DEFAULT[r[0]];
      cfg[r[1]] = SETTING_DEFAULT[r[1]];
    }
  }
  settingsVersion = version;
}

// ===== Report to the laptop (one JSON line, same on Wi-Fi and USB) =====
void printReading(Print& out, const __FlashStringHelper* key, float v, float lo, float hi) {
  out.print('"'); out.print(key); out.print(F("\":"));
  if (isnan(v)) out.print(F("null"));
  else out.print(constrain(v, lo, hi), 1);
}

void printAlert(Print& out, bool on, const __FlashStringHelper* name, bool& first) {
  if (!on) return;
  if (!first) out.print(',');
  first = false;
  out.print('"'); out.print(name); out.print('"');
}

void writeReport(Print& out, uint32_t now) {
  out.print(F("{\"device_id\":\"desk-01\",\"boot_id\":")); out.print(bootId);
  out.print(F(",\"seq\":")); out.print(++seq);
  out.print(F(",\"uptime_s\":")); out.print(now / 1000);
  out.print(F(",\"readings\":{"));
  printReading(out, F("temp_c"), dhtOk ? tempC : NAN, -40, 80); out.print(',');
  printReading(out, F("humidity_pct"), dhtOk ? hum : NAN, 0, 100); out.print(',');
  printReading(out, F("noise_db_est"), noiseOk ? noiseDb : NAN, 0, 130); out.print(',');
  printReading(out, F("distance_cm"), usOk ? distCm : NAN, 2, 500);
  out.print(F(",\"present\":")); out.print(present ? F("true") : F("false"));
  out.print(F("},\"health\":{\"dht\":")); out.print(dhtOk ? F("\"ok\"") : F("\"fail\""));
  out.print(F(",\"ultrasonic\":")); out.print(usOk ? F("\"ok\"") : F("\"fail\""));
  out.print(F(",\"noise\":")); out.print(noiseOk ? F("\"ok\"") : F("\"fail\""));
  out.print(F("},\"alerts\":["));
  uint8_t a = alerts();
  bool first = true;
  printAlert(out, a & (1 << 0), F("temp_low"), first);
  printAlert(out, a & (1 << 1), F("temp_high"), first);
  printAlert(out, a & (1 << 2), F("humidity_low"), first);
  printAlert(out, a & (1 << 3), F("humidity_high"), first);
  printAlert(out, a & (1 << 4), F("noise_high"), first);
  printAlert(out, a & (1 << 5), F("too_close"), first);
  printAlert(out, a & (1 << 6), F("too_far"), first);
  out.print(F("],\"timer\":{\"state\":\"")); out.print(timerState());
  out.print(F("\",\"remaining_s\":")); out.print(remainingSec);
  out.print(F(",\"planned_s\":")); out.print(initialSec);
  out.print(F(",\"session_no\":")); out.print(sessionNo);
  out.print(F("},\"alarm_active\":")); out.print(alarmOn ? F("true") : F("false"));
  out.print(F(",\"settings_version\":")); out.print(settingsVersion);
  out.print('}');
}

// Collects a report in memory, so Wi-Fi gets it in one write (each print() on the R4 is a round trip to the Wi-Fi chip)
struct BufPrint : Print {
  char* buf; size_t cap, len = 0;
  BufPrint(char* b, size_t c) : buf(b), cap(c) { buf[0] = 0; }
  size_t write(uint8_t c) override {
    if (len + 1 >= cap) return 0;
    buf[len++] = c; buf[len] = 0;
    return 1;
  }
};

#if USE_WIFI
void keepWifi(uint32_t now) {
  if (now - tWifiCheck < 1000) return;  // status() talks to the Wi-Fi chip, so not every loop
  tWifiCheck = now;
  int st = WiFi.status();
  wifiUp = st == WL_CONNECTED;
  if (wifiUp || st == WL_NO_MODULE) return;
  if (tWifi != 0 && now - tWifi < 30000) return;
  tWifi = now;
  Serial.println(F("Connecting to Wi-Fi (2.4 GHz)..."));
  WiFi.begin(WIFI_SSID, WIFI_PASS);  // blocks for a few seconds; the timer catches up afterwards
  wifiUp = WiFi.status() == WL_CONNECTED;
  if (wifiUp) { Serial.print(F("Wi-Fi OK, board IP ")); Serial.println(WiFi.localIP()); }
}

bool postReport(const char* body, size_t bodyLen) {
  static char head[256];
  int n = snprintf(head, sizeof(head),
      "POST /api/v1/device/report HTTP/1.1\r\nHost: %s\r\nAuthorization: Bearer %s\r\n"
      "Content-Type: application/json\r\nConnection: close\r\nContent-Length: %u\r\n\r\n",
      BACKEND_HOST, DEVICE_TOKEN, (unsigned)bodyLen);
  if (n <= 0 || n >= (int)sizeof(head)) return false;
  net.setTimeout(1000);
  if (!net.connect(BACKEND_HOST, BACKEND_PORT)) return false;
  net.write((const uint8_t*)head, n);
  net.write((const uint8_t*)body, bodyLen);
  String status = net.readStringUntil('\n');  // e.g. "HTTP/1.1 200 OK"
  bool ok = status.startsWith("HTTP/1.1 200") && net.find("\r\n\r\n");
  if (ok) {
    JsonDocument reply;
    if (!deserializeJson(reply, net) && reply["settings"].is<JsonObject>()) {
      float v[S_COUNT];
      for (int i = 0; i < S_COUNT; i++) {
        JsonVariant x = reply["settings"][SETTING_KEYS[i]];
        v[i] = x.is<float>() ? x.as<float>() : NAN;  // NaN falls back to the default
      }
      applySettings(reply["settings_version"] | 0L, v);
    }
  }
  net.stop();
  return ok;
}
#endif

void sendReport(uint32_t now) {
  uint32_t every = (uint32_t)cfg[S_REPORT_EVERY_S] * 1000UL;
#if USE_WIFI
  if (reportFailures >= 3 && every < 15000) every = 15000;  // back off while the laptop is unreachable
#endif
  if (now - tReport < every) return;
  tReport = now;
  static char body[512];
  BufPrint bp(body, sizeof(body));
  writeReport(bp, now);
  Serial.println(body);  // USB backup link: the backend reads this line when the cable is plugged in
#if USE_WIFI
  if (!wifiUp || !postReport(body, bp.len)) {
    if (reportFailures < 3) reportFailures++;
  } else {
    reportFailures = 0;
  }
#endif
}

// Wake-up alarm: too close to the desk (head dropped) for SLUMP_ALARM_MS while a session runs
void checkSlump(uint32_t now) {
  bool slumped = running && present && usOk && !isnan(distCm) && distCm < cfg[S_DIST_MIN];
  if (!slumped) { slumpSince = 0; return; }
  if (slumpSince == 0) slumpSince = now;
  if (!alarmOn && now - slumpSince >= SLUMP_ALARM_MS) {
    startAlarm();
    slumpSince = now;  // still slumped after the alarm: it fires again after another 10 s
  }
}


// ===== Serial commands =====
void handleSerial() {
  if (!Serial.available()) return;
  String s = Serial.readStringUntil('\n');
  s.trim();
  s.toLowerCase();
  long v = s.substring(s.indexOf(' ') + 1).toInt();
  if (s.startsWith("s ")) {
    applySettingsLine(s.c_str() + 2);
  } else if (s == "start") {
    if (!running) startTimer();
  } else if (s == "pause") {
    running = false;
  } else if (s.startsWith("dht ") && v >= 2 && v <= 600) {
    cfg[S_DHT_EVERY_S] = v;      // local only, until the next change from the website
  } else if (s.startsWith("dist ") && v >= 100 && v <= 5000) {
    cfg[S_DIST_EVERY_MS] = v;
  } else if (s.startsWith("set ") && v > 0) {
    setMinutes((uint32_t)v);
  } else {
    Serial.println(F("Commands: set <min>, start, pause, dht <2-600 s>, dist <100-5000 ms>"));
  }
}

// ===== Arduino =====
void setup() {
  Serial.begin(115200);
  Serial.setTimeout(20);
  for (int i = 0; i < S_COUNT; i++) cfg[i] = SETTING_DEFAULT[i];
  randomSeed(analogRead(A2) ^ micros());
  bootId = random(1, 0x7FFFFFFF);

  pinMode(PIN_PIR, INPUT);
  pinMode(PIN_TRIG, OUTPUT);
  pinMode(PIN_ECHO, INPUT);
  pinMode(PIN_BTN_START, INPUT_PULLUP);
  pinMode(PIN_BTN_PLUS, INPUT_PULLUP);
  pinMode(PIN_BTN_MINUS, INPUT_PULLUP);
  setRelay(false);           // set the "off" level first so the relay does not click at boot
  pinMode(PIN_RELAY, OUTPUT);
  setRelay(false);
  pinMode(PIN_MOTOR, OUTPUT);
  digitalWrite(PIN_MOTOR, LOW);

  dht.begin();
  disp.setBrightness(5);
  showTime();
  tDht = millis() - (uint32_t)cfg[S_DHT_EVERY_S] * 1000UL;  // first DHT read right away
  Serial.println(F("Commands: set <min>, start, pause, dht <2-600 s>, dist <100-5000 ms>"));
}

void loop() {
  uint32_t now = millis();

  readPresence(now);
  readNoise(now);
  readDht(now);
  readUltrasonic(now);

  tickTimer(now);
  handleButtons(now);
  checkSlump(now);
  updateAlarm(now);

  if (now - tPrint >= 1000) {  // once a second, for calibration (use p2p for noise)
    tPrint = now;
    Serial.print(F("T=")); Serial.print(tempC, 1);
    Serial.print(F(" H=")); Serial.print(hum, 0);
    Serial.print(F(" p2p=")); Serial.print(lastP2p);
    Serial.print(F(" raw=")); Serial.print(lastWinMin); Serial.print('-'); Serial.print(lastWinMax);
    Serial.print(F(" dB~")); Serial.print(noiseDb, 0);
    Serial.print(F(" dist=")); Serial.print(distCm, 0);
    Serial.print(F(" present=")); Serial.print(present);
    Serial.print(F(" ok=")); Serial.print(dhtOk); Serial.print(usOk); Serial.println(noiseOk);
  }

  handleSerial();
#if USE_WIFI
  keepWifi(now);
#endif
  sendReport(now);
}
