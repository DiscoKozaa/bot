#include <Keyboard.h>
#include <Mouse.h>

static bool parseKeyToken(String token, uint8_t &outKey) {
  token.trim();
  token.toLowerCase();
  if (token.length() == 0) return false;

  if (token == "space" || token == "spacebar") {
    outKey = ' ';
    return true;
  }

  if (token.length() == 1) {
    char c = token.charAt(0);
    if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')) {
      outKey = static_cast<uint8_t>(c);
      return true;
    }
  }

  if (token == "f1")  { outKey = KEY_F1;  return true; }
  if (token == "f2")  { outKey = KEY_F2;  return true; }
  if (token == "f3")  { outKey = KEY_F3;  return true; }
  if (token == "f4")  { outKey = KEY_F4;  return true; }
  if (token == "f5")  { outKey = KEY_F5;  return true; }
  if (token == "f6")  { outKey = KEY_F6;  return true; }
  if (token == "f7")  { outKey = KEY_F7;  return true; }
  if (token == "f8")  { outKey = KEY_F8;  return true; }
  if (token == "f9")  { outKey = KEY_F9;  return true; }
  if (token == "f10") { outKey = KEY_F10; return true; }
  if (token == "f11") { outKey = KEY_F11; return true; }
  if (token == "f12") { outKey = KEY_F12; return true; }

  return false;
}

void handleButtonDown(const String &b) {
  if (b == "RDOWN") Mouse.press(MOUSE_RIGHT);
  else if (b == "MDOWN") Mouse.press(MOUSE_MIDDLE);
  else Mouse.press(MOUSE_LEFT);
}

void handleButtonUp(const String &b) {
  if (b == "RUP") Mouse.release(MOUSE_RIGHT);
  else if (b == "MUP") Mouse.release(MOUSE_MIDDLE);
  else Mouse.release(MOUSE_LEFT);
}

void setup() {
  Serial.begin(115200);
  Serial.setTimeout(8);
  Mouse.begin();
  Keyboard.begin();
}

void loop() {
  if (!Serial.available()) return;

  String cmd = Serial.readStringUntil('\n');
  cmd.trim();
  if (cmd.length() == 0) return;

  if (cmd == "PINGKBD") {
    Serial.println("OKKBD");
    return;
  }

  if (cmd == "CLICK") {
    Mouse.click(MOUSE_LEFT);
    return;
  }
  if (cmd == "RCLICK") {
    Mouse.click(MOUSE_RIGHT);
    return;
  }
  if (cmd == "LDOWN" || cmd == "RDOWN" || cmd == "MDOWN") {
    handleButtonDown(cmd);
    return;
  }
  if (cmd == "LUP" || cmd == "RUP" || cmd == "MUP") {
    handleButtonUp(cmd);
    return;
  }

  if (cmd.startsWith("KPRESS ")) {
    String keyName = cmd.substring(7);
    uint8_t keyCode = 0;
    if (parseKeyToken(keyName, keyCode)) {
      Keyboard.press(keyCode);
      delay(8);
      Keyboard.release(keyCode);
    }
    return;
  }
  if (cmd.startsWith("KDOWN ")) {
    String keyName = cmd.substring(6);
    uint8_t keyCode = 0;
    if (parseKeyToken(keyName, keyCode)) {
      Keyboard.press(keyCode);
    }
    return;
  }
  if (cmd.startsWith("KUP ")) {
    String keyName = cmd.substring(4);
    uint8_t keyCode = 0;
    if (parseKeyToken(keyName, keyCode)) {
      Keyboard.release(keyCode);
    }
    return;
  }

  if (cmd.startsWith("MOVE ")) {
    int sp1 = cmd.indexOf(' ');
    int sp2 = cmd.indexOf(' ', sp1 + 1);
    if (sp2 > sp1) {
      int dx = cmd.substring(sp1 + 1, sp2).toInt();
      int dy = cmd.substring(sp2 + 1).toInt();
      dx = constrain(dx, -127, 127);
      dy = constrain(dy, -127, 127);
      Mouse.move(dx, dy, 0);
    }
    return;
  }

  if (cmd.startsWith("SCROLL ")) {
    int v = cmd.substring(7).toInt();
    v = constrain(v, -127, 127);
    Mouse.move(0, 0, v);
    return;
  }
}
