#include <Arduino.h>
#include <string.h>

const byte DESK_COUNT = 3;
const byte PIR_PINS[DESK_COUNT] = {2, 3, 4};       // D2, D3, D4 — входи від HC-SR501
const byte LED_PINS[DESK_COUNT] = {8, 9, 10};      // D8, D9, D10 — індикатори зайнятості
const char* SENSOR_IDS[DESK_COUNT] = {"desk-01", "desk-02", "desk-03"};

const unsigned long HEARTBEAT_MS = 4000;           // Періодична відправка стану кожні 4 с
unsigned long lastHeartbeat = 0;
unsigned long boardSeq = 0;

int lastPirState[DESK_COUNT] = {LOW, LOW, LOW};
bool deskOccupied[DESK_COUNT] = {false, false, false};

char cmdBuffer[80];
byte cmdLen = 0;
bool cmdOverflow = false;

int findDeskIndex(const char* sensorId) {
  for (byte i = 0; i < DESK_COUNT; i++) {
    if (strcmp(SENSOR_IDS[i], sensorId) == 0) {
      return i;
    }
  }
  return -1;
}

void sendTelemetry(byte idx, int motionVal) {
  boardSeq++;
  Serial.print("T,");
  Serial.print(boardSeq);
  Serial.print(",");
  Serial.print(SENSOR_IDS[idx]);
  Serial.print(",");
  Serial.println(motionVal);
}

// Розбір вхідної команди формату: C,<command_id>,<sensor_id>,<action>
void processCommand(char* line) {
  if (strncmp(line, "C,", 2) != 0) {
    return;
  }

  char* cmdId = line + 2;
  char* firstComma = strchr(cmdId, ',');
  if (firstComma == NULL || firstComma == cmdId || (firstComma - cmdId) > 36) {
    return;
  }
  *firstComma = '\0';

  char* sensorId = firstComma + 1;
  char* secondComma = strchr(sensorId, ',');
  if (secondComma == NULL || secondComma == sensorId) {
    Serial.print("A,");
    Serial.print(cmdId);
    Serial.println(",unknown,rejected");
    return;
  }
  *secondComma = '\0';

  char* action = secondComma + 1;
  int idx = findDeskIndex(sensorId);

  if (idx < 0 || strcmp(action, "release_desk") != 0) {
    Serial.print("A,");
    Serial.print(cmdId);
    Serial.print(",");
    Serial.print(sensorId);
    Serial.println(",rejected");
    return;
  }

  // Виконуємо дію: знімаємо зайнятість та вимикаємо світлодіод
  deskOccupied[idx] = false;
  digitalWrite(LED_PINS[idx], LOW);

  Serial.print("A,");
  Serial.print(cmdId);
  Serial.print(",");
  Serial.print(sensorId);
  Serial.println(",applied");
}

void setup() {
  Serial.begin(9600);
  for (byte i = 0; i < DESK_COUNT; i++) {
    pinMode(PIR_PINS[i], INPUT);
    pinMode(LED_PINS[i], OUTPUT);
    digitalWrite(LED_PINS[i], LOW);
  }
}

void loop() {
  // 1. Читання вхідних команд по UART (захист від переповнення буфера)
  while (Serial.available() > 0) {
    char ch = (char)Serial.read();
    if (ch == '\n') {
      if (!cmdOverflow) {
        cmdBuffer[cmdLen] = '\0';
        processCommand(cmdBuffer);
      }
      cmdLen = 0;
      cmdOverflow = false;
    } else if (ch != '\r') {
      if (cmdLen < sizeof(cmdBuffer) - 1) {
        cmdBuffer[cmdLen++] = ch;
      } else {
        cmdOverflow = true;
      }
    }
  }

  // 2. Миттєва реакція на появу руху (перехід LOW -> HIGH)
  for (byte i = 0; i < DESK_COUNT; i++) {
    int currentPir = digitalRead(PIR_PINS[i]);
    if (currentPir == HIGH && lastPirState[i] == LOW) {
      deskOccupied[i] = true;
      digitalWrite(LED_PINS[i], HIGH);
      sendTelemetry(i, 1);
    }
    lastPirState[i] = currentPir;
  }

  // 3. Періодична відправка поточного стану всіх 3 датчиків
  unsigned long now = millis();
  if (now - lastHeartbeat >= HEARTBEAT_MS) {
    lastHeartbeat = now;
    for (byte i = 0; i < DESK_COUNT; i++) {
      int val = (digitalRead(PIR_PINS[i]) == HIGH) ? 1 : 0;
      if (val == 1) {
        deskOccupied[i] = true;
        digitalWrite(LED_PINS[i], HIGH);
      }
      sendTelemetry(i, val);
    }
  }
}