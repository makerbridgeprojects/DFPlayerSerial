// SPDX-License-Identifier: MIT
/*
MIT License

Copyright (c) 2026 MakerBridge Projects

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
*/

/*
  DFPlayer Mini / HW-247A controller for Arduino Uno R3

  WIRING
  ------
  Wire with power disconnected. Use the printed labels on the DFPlayer and
  ELEGOO IR receiver breakout.

  Function          Connect from              Connect to
  ----------------  ------------------------  -----------------------------
  Uno power         USB cable                 Uno USB port
  Player power      Regulated 5 V supply +    DFPlayer VCC
  Common ground     Supply GND                DFPlayer GND and Uno GND
  Player serial TX  DFPlayer TX               Uno D10 (SoftwareSerial RX)
  Player serial RX  Uno D11 (SoftwareSerial TX) -> 1 kOhm -> DFPlayer RX
  Play button       Uno D2                    Momentary switch -> Uno GND
  IR ground         IR breakout G             Uno GND
  IR power          IR breakout R             Uno 5V
  IR signal         IR breakout Y             Uno D3

  Keep the external supply's +5 V off the Uno 5V pin when using USB to power
  the Uno. Leave D4 unconnected for normal use. Button input uses the Uno's
  internal pull-up, so the switch needs only two wires. D0 and D1 remain
  available for USB serial. The DFPlayer BUSY pin is not used by this sketch.

  Audio options
  - Passive speaker: wire it directly between SPK_1 and SPK_2. Neither
    speaker terminal goes to GND or to an AUX input.
  - Powered speaker or amplifier with stereo AUX: DAC_L -> plug tip,
    DAC_R -> ring, and DFPlayer GND -> sleeve. Verify the cable contacts
    before connecting. Use the DAC outputs for AUX.

  HW-247A orientation: with the SD socket and DFPlayer text facing you and
  VCC/BUSY at the top, the left pads from top to bottom are VCC, RX, TX,
  DAC_R, DAC_L, SPK_1, GND, SPK_2. Confirm labels on your board revision.

  Optional wired IR test: disconnect the receiver's Y wire from D3 before
  connecting D4 -> 1 kOhm -> D3. Use irtest HEX in Serial Monitor. Remove
  the jumper and reconnect Y to D3 before using the physical remote.
  Player USB+ / USB- pads are unrelated to the Uno's USB programming port.
  Verify the module revision and power path before attaching a USB drive.

  STARTUP AND STORAGE
  -------------------
  Insert the microSD card into the DFPlayer. Setup selects SD, sets volume
  to 30, and requests the optional /ADVERT/0001.mp3 startup clip.
  The wired button requests /MP3/0001.mp3 once. It blocks new starts while
  playback is active or during the four seconds after a button-started track.
  A fresh press is required to start the track again.

  ELEGOO NEC REMOTE KEY MAP
  -------------------------
  Key             NEC hex  Serial equivalent / DFPlayer library call
  --------------  -------  -----------------------------------------------
  POWER           FF45BA   reset -> player.reset()
  FUNC/STOP       FF47B8   stop -> player.stop()
  VOL+            FF46B9   volup -> player.volumeUp()
  UP              FF09F6   volup -> player.volumeUp()
  VOL-            FF15EA   voldown -> player.volumeDown()
  DOWN            FF07F8   voldown -> player.volumeDown()
  FAST BACK       FF44BB   prev -> player.previous()
  FAST FORWARD    FF43BC   next -> player.next()
  PLAY/PAUSE, OK  FF40BF   pause/start via player.pause()/player.start();
                           with four digits pending, player.playMp3Folder()
  EQ              FF19E6   Read player.readEQ() and cycle player.EQ() 0-5
  ST/REPT         FF0DF2   player.enableLoopAll()/player.disableLoopAll()
  0               FF16E9   Append 0 to the track number
  1               FF0CF3   Append 1 to the track number
  2               FF18E7   Append 2 to the track number
  3               FF5EA1   Append 3 to the track number
  4               FF08F7   Append 4 to the track number
  5               FF1CE3   Append 5 to the track number
  6               FF5AA5   Append 6 to the track number
  7               FF42BD   Append 7 to the track number
  8               FF52AD   Append 8 to the track number
  9               FF4AB5   Append 9 to the track number

  Enter four digits, then OK. Example: 0, 0, 0, 7, OK plays /MP3/0007.mp3.
  The entry expires after five seconds of inactivity. 0000 is invalid.
  Press each key separately. The decoder ignores NEC hold/repeat frames.
  Shuffle is available from Serial Monitor: random -> player.randomAll().

  SERIAL MONITOR
  --------------
  Use 9600 baud and Newline or Both NL & CR. Type help for the command list.
  Commands are case-insensitive. The player reports track numbers and counts.
  Dependencies: SoftwareSerial (AVR core), DFRobotDFPlayerMini, IRremote 4.7.1.
*/

#include <SoftwareSerial.h>
#include <DFRobotDFPlayerMini.h>
#include <IRremote.hpp>
#include <stdlib.h>
#include <string.h>
#include <errno.h>

// Hardware assignments and parser limits are centralized here for easy changes.
const uint8_t PLAYER_RX_PIN = 10;
const uint8_t PLAYER_TX_PIN = 11;
const uint8_t PLAY_BUTTON_PIN = 2;
const uint8_t IR_RECEIVER_PIN = 3;
const uint8_t IR_TEST_OUTPUT_PIN = 4;
const uint16_t BUTTON_TRACK_NUMBER = 1;
const uint8_t FIXED_VOLUME = 30;       // Volume applied at every power-up; adjustable afterwards.
const uint16_t STARTUP_ADVERT_TRACK = 1;  // Played from /ADVERT/0001.mp3 once at startup.
const uint8_t INPUT_CAPACITY = 64;
const uint8_t MAX_TOKENS = 4;
const unsigned long BUTTON_DEBOUNCE_MS = 35;
const unsigned long BUTTON_RETRIGGER_MS = 4000;
const unsigned long IR_DUPLICATE_GUARD_MS = 180;
const uint8_t REMOTE_TRACK_DIGIT_COUNT = 4;
const unsigned long REMOTE_TRACK_ENTRY_TIMEOUT_MS = 5000;

// SoftwareSerial uses the player's TX/RX without occupying Uno pins 0 and 1,
// which remain available to the USB-connected Serial Monitor.
SoftwareSerial playerSerial(PLAYER_RX_PIN, PLAYER_TX_PIN);
DFRobotDFPlayerMini player;
bool irTestPending = false;
unsigned long irTestSentAt = 0;

// Fixed-size command buffer and runtime state keep RAM use predictable on Uno.
char inputLine[INPUT_CAPACITY];
uint8_t inputLength = 0;
bool discardLine = false;
bool playerReady = false;
bool buttonStableState = HIGH;
bool buttonLastReading = HIGH;
bool buttonPlaybackLockout = false;
bool playerSleeping = false;
bool remoteRepeatEnabled = false;
bool remoteLoopAllEnabled = false;
unsigned long buttonLastChange = 0;
unsigned long buttonPlaybackStarted = 0;
unsigned long lastIrCode = 0;
unsigned long lastIrCommandAt = 0;
char remoteTrackDigits[REMOTE_TRACK_DIGIT_COUNT + 1] = {};
uint8_t remoteTrackDigitCount = 0;
unsigned long remoteTrackLastDigitAt = 0;

enum DeviceName {
  DEVICE_INVALID,
  DEVICE_SD,
  DEVICE_USB,
  DEVICE_FLASH
};

// Print the supported command syntax; F() stores constant strings in flash.
void printHelp() {
  Serial.println(F("Playback: play N | playmp3 N | folder F N | largefolder F N"));
  Serial.println(F("          next | prev | pause | resume | stop"));
  Serial.println(F("Repeat:   loop N | repeat on|off | loopfolder F | loopall on|off"));
  Serial.println(F("          random"));
  Serial.println(F("Volume:   vol N (0-30) | volup | voldown (starts at 30 each power-up)"));
  Serial.println(F("Audio:    eq normal|pop|rock|jazz|classic|bass"));
  Serial.println(F("          dac on|off | output on|off GAIN (0-31)"));
  Serial.println(F("Device:   device sd|usb|aux|flash|sleep"));
  Serial.println(F("          advertise N | advertstop | sleep | reset"));
  Serial.println(F("IR test:  irtest HEX (loopback only: D4 -> D3)"));
  Serial.println(F("Queries:  status | state | volume? | eq? | track [sd|usb|flash]"));
  Serial.println(F("          count [sd|usb|flash] | foldercount | countfolder F"));
  Serial.println(F("Track numbers/counts only; filenames and song tags are not exposed."));
}

// Parse a non-negative decimal integer, rejecting overflow and trailing junk.
bool parseNumber(const char *text, long &value) {
  if (text == NULL || *text == '\0' || *text == '-') {
    return false;
  }
  errno = 0;
  char *end = NULL;
  value = strtol(text, &end, 10);
  return errno == 0 && end != text && *end == '\0' && value >= 0;
}

// Convert the textual on/off option used by repeat and audio commands.
bool parseOnOff(const char *text, bool &enabled) {
  if (text == NULL) return false;
  if (strcmp(text, "on") == 0) {
    enabled = true;
    return true;
  }
  if (strcmp(text, "off") == 0) {
    enabled = false;
    return true;
  }
  return false;
}

// Translate user-friendly storage names to the internal device identifiers.
DeviceName parseDevice(const char *text) {
  if (text == NULL || strcmp(text, "sd") == 0) return DEVICE_SD;
  if (strcmp(text, "usb") == 0) return DEVICE_USB;
  if (strcmp(text, "flash") == 0) return DEVICE_FLASH;
  return DEVICE_INVALID;
}

// Convert a storage enum to the constant expected by the DFRobot library.
uint8_t playerDevice(DeviceName device) {
  if (device == DEVICE_USB) return DFPLAYER_DEVICE_U_DISK;
  if (device == DEVICE_FLASH) return DFPLAYER_DEVICE_FLASH;
  return DFPLAYER_DEVICE_SD;
}

// Map equalizer names to the preset values understood by the player.
bool parseEqualizer(const char *text, uint8_t &eq) {
  if (text == NULL) return false;
  if (strcmp(text, "normal") == 0) eq = DFPLAYER_EQ_NORMAL;
  else if (strcmp(text, "pop") == 0) eq = DFPLAYER_EQ_POP;
  else if (strcmp(text, "rock") == 0) eq = DFPLAYER_EQ_ROCK;
  else if (strcmp(text, "jazz") == 0) eq = DFPLAYER_EQ_JAZZ;
  else if (strcmp(text, "classic") == 0) eq = DFPLAYER_EQ_CLASSIC;
  else if (strcmp(text, "bass") == 0) eq = DFPLAYER_EQ_BASS;
  else return false;
  return true;
}

// Guard commands that communicate with the player after initialization.
bool requireReady() {
  if (playerReady) return true;
  Serial.println(F("DFPlayer is not ready; check power, shared GND, UART wiring, and storage."));
  return false;
}

// Reject missing or unexpected parameters before issuing a player command.
bool argumentCount(uint8_t actual, uint8_t expected) {
  if (actual == expected) return true;
  Serial.println(F("Wrong number of arguments; type help."));
  return false;
}

// Print a query result, marking a timeout or unsupported response explicitly.
void printQuery(const __FlashStringHelper *label, int value) {
  Serial.print(label);
  if (value < 0) Serial.println(F("No response / unsupported"));
  else Serial.println(value);
}

// Ask the player which track number is active on the chosen storage device.
void queryTrack(DeviceName device) {
  const uint8_t source = playerDevice(device);
  int number = player.readCurrentFileNumber(source);
  if (device == DEVICE_USB) printQuery(F("Current USB track number: "), number);
  else if (device == DEVICE_FLASH) printQuery(F("Current flash track number: "), number);
  else printQuery(F("Current SD track number: "), number);
}

// Ask the player for the number of files found on the chosen device.
void queryCount(DeviceName device) {
  const uint8_t source = playerDevice(device);
  int count = player.readFileCounts(source);
  if (device == DEVICE_USB) printQuery(F("USB file count: "), count);
  else if (device == DEVICE_FLASH) printQuery(F("Flash file count: "), count);
  else printQuery(F("SD file count: "), count);
}

// Split the input buffer in place, avoiding extra string allocations. Return
// MAX_TOKENS + 1 when the command contains too many arguments.
uint8_t tokenize(char *line, char *tokens[MAX_TOKENS]) {
  uint8_t count = 0;
  char *token = strtok(line, " \t");
  while (token != NULL) {
    if (count == MAX_TOKENS) return MAX_TOKENS + 1;
    tokens[count++] = token;
    token = strtok(NULL, " \t");
  }
  return count;
}

// Convert the six-digit ELEGOO key notation into the full NEC wire payload.
bool encodeIrTestCode(unsigned long code, uint32_t &wireCode) {
  if (code > 0xFFFFFFUL) return false;

  const uint8_t addressInverse = (uint8_t)(code >> 16);
  const uint8_t command = (uint8_t)(code >> 8);
  const uint8_t commandInverse = (uint8_t)code;
  if (addressInverse != 0xFF || commandInverse != (uint8_t)~command) {
    return false;
  }

  const uint8_t address = 0;
  wireCode = ((uint32_t)commandInverse << 24) |
             ((uint32_t)command << 16) |
             ((uint32_t)addressInverse << 8) |
             address;
  return true;
}

// Measure elapsed wall time so the receiver's periodic sampling ISR does not
// stretch generated pulse durations as delayMicroseconds() would.
void waitForIrMicros(uint16_t duration) {
  const unsigned long startedAt = micros();
  while (micros() - startedAt < duration) {
  }
}

// Generate the demodulated NEC pulse envelope expected at the IR receiver
// output. This is a wired decoder test, not a 38 kHz optical transmission.
void emitIrTestFrame(uint32_t wireCode) {
  pinMode(IR_TEST_OUTPUT_PIN, OUTPUT);
  digitalWrite(IR_TEST_OUTPUT_PIN, HIGH);
  waitForIrMicros(12000);

  digitalWrite(IR_TEST_OUTPUT_PIN, LOW);
  waitForIrMicros(9000);
  digitalWrite(IR_TEST_OUTPUT_PIN, HIGH);
  waitForIrMicros(4500);

  uint32_t bits = wireCode;
  for (uint8_t bit = 0; bit < 32; ++bit) {
    digitalWrite(IR_TEST_OUTPUT_PIN, LOW);
    waitForIrMicros(560);
    digitalWrite(IR_TEST_OUTPUT_PIN, HIGH);
    waitForIrMicros((bits & 1UL) ? 1690 : 560);
    bits >>= 1;
  }

  digitalWrite(IR_TEST_OUTPUT_PIN, LOW);
  waitForIrMicros(560);
  digitalWrite(IR_TEST_OUTPUT_PIN, HIGH);
}

// Normalize command/argument case, validate parameters, and dispatch commands.
// All commands are handled here so the Serial Monitor and button share the
// same player object and readiness state.
void handleCommand(char *line) {
  char *tokens[MAX_TOKENS];
  const uint8_t count = tokenize(line, tokens);
  if (count == 0) return;
  if (count > MAX_TOKENS) {
    Serial.println(F("Too many arguments; type help."));
    return;
  }

  char *command = tokens[0];
  for (char *p = command; *p; ++p) {
    if (*p >= 'A' && *p <= 'Z') *p += 'a' - 'A';
  }
  const size_t commandLength = strlen(command);
  if (commandLength > 0 && command[commandLength - 1] == '?') {
    command[commandLength - 1] = '\0';
  }
  for (uint8_t i = 1; i < count; ++i) {
    for (char *p = tokens[i]; *p; ++p) {
      if (*p >= 'A' && *p <= 'Z') *p += 'a' - 'A';
    }
  }

  if (strcmp(command, "help") == 0) {
    if (argumentCount(count, 1)) printHelp();
    return;
  }

  // Emit a NEC test frame through D4 into the receiver input on D3. The IR
  // decoder remains responsible for recognizing it and dispatching the action.
  if (strcmp(command, "irtest") == 0) {
    if (!argumentCount(count, 2)) return;
    errno = 0;
    char *end = NULL;
    const unsigned long code = strtoul(tokens[1], &end, 16);
    if (errno != 0 || end == tokens[1] || *end != '\0') {
      Serial.println(F("Use irtest HEX, for example: irtest FF45BA."));
      return;
    }
    uint32_t wireCode;
    if (!encodeIrTestCode(code, wireCode)) {
      Serial.println(F("Use a six-digit NEC code, for example: irtest FF46B9."));
      return;
    }
    // Release the decoded frame so the receiver can capture the next key.
    IrReceiver.resume();
    IrReceiver.irparams.rawlen = 0;
    IrReceiver.decodedIRData.rawlen = 0;
    IrReceiver.decodedIRData.flags &= (uint8_t)~IRDATA_FLAGS_WAS_OVERFLOW;
    irTestPending = true;
    emitIrTestFrame(wireCode);
    irTestSentAt = millis();
    Serial.print(F("IR test frame sent from D4 to D3: 0x"));
    Serial.println(code, HEX);
    return;
  }

  // Single-number commands: direct track, /MP3 track, repeat-one, advert, volume.
  if (strcmp(command, "play") == 0 || strcmp(command, "playmp3") == 0 ||
      strcmp(command, "loop") == 0 || strcmp(command, "advertise") == 0 ||
      strcmp(command, "vol") == 0) {
    long number;
    if (!argumentCount(count, 2)) return;
    if (!parseNumber(tokens[1], number)) {
      Serial.println(F("Argument must be a non-negative integer."));
      return;
    }
    if (strcmp(command, "vol") == 0) {
      if (number > 30) Serial.println(F("Volume must be 0-30."));
      else if (requireReady()) {
        player.volume((uint8_t)number);
        Serial.print(F("Volume set to "));
        Serial.println(number);
      }
    } else if (number < 1 || number > 32767) {
      Serial.println(F("Track number must be 1-32767."));
    } else if (requireReady()) {
      if (strcmp(command, "play") == 0) player.play((int)number);
      else if (strcmp(command, "playmp3") == 0) player.playMp3Folder((int)number);
      else if (strcmp(command, "loop") == 0) {
        player.loop((int)number);
        remoteRepeatEnabled = true;
        remoteLoopAllEnabled = false;
      }
      else player.advertise((int)number);
    }
    return;
  }

  // Folder playback APIs have different folder and file-number limits.
  if (strcmp(command, "folder") == 0 || strcmp(command, "largefolder") == 0) {
    long folder, track;
    const bool large = strcmp(command, "largefolder") == 0;
    const long maxFolder = large ? 15 : 99;
    const long maxTrack = large ? 4095 : 255;
    if (!argumentCount(count, 3)) return;
    if (!parseNumber(tokens[1], folder) || !parseNumber(tokens[2], track) ||
        folder < 1 || folder > maxFolder || track < 1 || track > maxTrack) {
      Serial.println(F("folder F N: F=1-99,N=1-255; largefolder F N: F=1-15,N=1-4095."));
    } else if (requireReady()) {
      if (large) player.playLargeFolder((uint8_t)folder, (uint16_t)track);
      else player.playFolder((uint8_t)folder, (uint8_t)track);
    }
    return;
  }

  // A named equalizer preset changes the player's sound profile.
  if (strcmp(command, "eq") == 0 && count == 2) {
    uint8_t eq;
    if (!parseEqualizer(tokens[1], eq)) {
      Serial.println(F("Use eq normal|pop|rock|jazz|classic|bass."));
    } else if (requireReady()) player.EQ(eq);
    return;
  }

  // Boolean controls select loop-all, repeat-current-track, or DAC output.
  if (strcmp(command, "loopall") == 0 || strcmp(command, "repeat") == 0 ||
      strcmp(command, "dac") == 0) {
    bool enabled;
    if (!argumentCount(count, 2)) return;
    if (!parseOnOff(tokens[1], enabled)) {
      Serial.println(F("Use on or off."));
      return;
    }
    if (!requireReady()) return;
    if (strcmp(command, "loopall") == 0) {
      if (enabled) player.enableLoopAll();
      else player.disableLoopAll();
      remoteLoopAllEnabled = enabled;
    } else if (strcmp(command, "repeat") == 0) {
      if (enabled) player.enableLoop();
      else player.disableLoop();
      remoteRepeatEnabled = enabled;
      remoteLoopAllEnabled = false;
    } else if (enabled) player.enableDAC();
    else player.disableDAC();
    return;
  }

  // Configure the module's output amplifier setting with a bounded gain value.
  if (strcmp(command, "output") == 0) {
    bool enabled;
    long gain;
    if (!argumentCount(count, 3)) return;
    if (!parseOnOff(tokens[1], enabled) || !parseNumber(tokens[2], gain) || gain > 31) {
      Serial.println(F("Use output on|off GAIN, where GAIN is 0-31."));
    } else if (requireReady()) player.outputSetting(enabled, (uint8_t)gain);
    return;
  }

  // Select which source the player should use for subsequent playback.
  if (strcmp(command, "device") == 0) {
    if (!argumentCount(count, 2)) return;
    uint8_t device;
    if (strcmp(tokens[1], "sd") == 0) device = DFPLAYER_DEVICE_SD;
    else if (strcmp(tokens[1], "usb") == 0) device = DFPLAYER_DEVICE_U_DISK;
    else if (strcmp(tokens[1], "aux") == 0) device = DFPLAYER_DEVICE_AUX;
    else if (strcmp(tokens[1], "flash") == 0) device = DFPLAYER_DEVICE_FLASH;
    else if (strcmp(tokens[1], "sleep") == 0) device = DFPLAYER_DEVICE_SLEEP;
    else {
      Serial.println(F("Use device sd|usb|aux|flash|sleep."));
      return;
    }
    if (requireReady()) player.outputDevice(device);
    return;
  }

  // Query file count or current track; SD is the default if omitted.
  if (strcmp(command, "count") == 0 || strcmp(command, "track") == 0) {
    DeviceName device = DEVICE_SD;
    if (count > 2) {
      Serial.println(F("Use count [sd|usb|flash] or track [sd|usb|flash]."));
      return;
    }
    if (count == 2) device = parseDevice(tokens[1]);
    if (device == DEVICE_INVALID) {
      Serial.println(F("Use sd, usb, or flash."));
      return;
    }
    if (requireReady()) {
      if (strcmp(command, "count") == 0) queryCount(device);
      else queryTrack(device);
    }
    return;
  }

  // Folder-specific queries and repeat mode use a one-based folder index.
  if (strcmp(command, "countfolder") == 0) {
    long folder;
    if (!argumentCount(count, 2)) return;
    if (!parseNumber(tokens[1], folder) || folder < 1 || folder > 99) {
      Serial.println(F("Use countfolder F, where F is 1-99."));
    } else if (requireReady()) {
      printQuery(F("Files in folder: "), player.readFileCountsInFolder((int)folder));
    }
    return;
  }

  if (strcmp(command, "loopfolder") == 0) {
    long folder;
    if (!argumentCount(count, 2)) return;
    if (!parseNumber(tokens[1], folder) || folder < 1 || folder > 99) {
      Serial.println(F("Use loopfolder F, where F is 1-99."));
    } else if (requireReady()) player.loopFolder((int)folder);
    return;
  }

  // Read-only queries request the current player state; status combines them.
  if (strcmp(command, "state") == 0 || strcmp(command, "volume") == 0 ||
      strcmp(command, "eq") == 0 || strcmp(command, "foldercount") == 0 ||
      strcmp(command, "status") == 0) {
    if (!argumentCount(count, 1)) return;
    if (!requireReady()) return;
    if (strcmp(command, "state") == 0) {
      printQuery(F("Playback state: "), player.readState());
    } else if (strcmp(command, "volume") == 0) {
      printQuery(F("Volume: "), player.readVolume());
    } else if (strcmp(command, "eq") == 0) {
      printQuery(F("Equalizer (0 normal, 1 pop, 2 rock, 3 jazz, 4 classic, 5 bass): "), player.readEQ());
    } else if (strcmp(command, "foldercount") == 0) {
      printQuery(F("Folder count: "), player.readFolderCounts());
    } else {
      printQuery(F("Playback state: "), player.readState());
      printQuery(F("Volume: "), player.readVolume());
      printQuery(F("Equalizer: "), player.readEQ());
      queryTrack(DEVICE_SD);
      queryCount(DEVICE_SD);
    }
    return;
  }

  // No-argument transport and power commands.
  if (strcmp(command, "next") == 0 || strcmp(command, "prev") == 0 ||
      strcmp(command, "pause") == 0 || strcmp(command, "resume") == 0 ||
      strcmp(command, "stop") == 0 || strcmp(command, "volup") == 0 ||
      strcmp(command, "voldown") == 0 || strcmp(command, "random") == 0 ||
      strcmp(command, "advertstop") == 0 || strcmp(command, "sleep") == 0 ||
      strcmp(command, "reset") == 0) {
    if (!argumentCount(count, 1) || !requireReady()) return;
    if (strcmp(command, "next") == 0) player.next();
    else if (strcmp(command, "prev") == 0) player.previous();
    else if (strcmp(command, "pause") == 0) player.pause();
    else if (strcmp(command, "resume") == 0) player.start();
    else if (strcmp(command, "stop") == 0) player.stop();
    else if (strcmp(command, "volup") == 0) player.volumeUp();
    else if (strcmp(command, "voldown") == 0) player.volumeDown();
    else if (strcmp(command, "random") == 0) player.randomAll();
    else if (strcmp(command, "advertstop") == 0) player.stopAdvertise();
    else if (strcmp(command, "sleep") == 0) {
      player.sleep();
      playerSleeping = true;
      Serial.println(F("Sleep sent; send reset to wake the player."));
    } else {
      player.reset();
      playerSleeping = false;
      Serial.println(F("Reset sent."));
    }
    return;
  }

  Serial.println(F("Unknown command. Type help."));
}

// Route simple remote actions through the same parser as typed serial commands.
// This keeps argument checks, player readiness messages, and behavior in sync.
void runIrCommand(const __FlashStringHelper *label, const char *command) {
  Serial.print(F("IR remote: "));
  Serial.println(label);

  char commandLine[INPUT_CAPACITY];
  strncpy(commandLine, command, INPUT_CAPACITY - 1);
  commandLine[INPUT_CAPACITY - 1] = '\0';
  handleCommand(commandLine);
}

// Clear the digit buffer after playback, an invalid entry, or expiration.
void clearRemoteTrackEntry() {
  remoteTrackDigitCount = 0;
  remoteTrackDigits[0] = '\0';
}

// Discard stale digits before acting on the next accepted remote key.
void clearExpiredRemoteTrackEntry(unsigned long now) {
  if (remoteTrackDigitCount == 0 ||
      now - remoteTrackLastDigitAt <= REMOTE_TRACK_ENTRY_TIMEOUT_MS) {
    return;
  }

  if (remoteTrackDigitCount < REMOTE_TRACK_DIGIT_COUNT) {
    Serial.println(F("IR remote: incomplete track entry cleared."));
  } else {
    Serial.println(F("IR remote: track selection expired."));
  }
  clearRemoteTrackEntry();
}

// Convert the four buffered digits to the numeric MP3-folder track index.
uint16_t getRemoteTrackNumber() {
  uint16_t track = 0;
  for (uint8_t i = 0; i < REMOTE_TRACK_DIGIT_COUNT; ++i) {
    track = (uint16_t)(track * 10 + (remoteTrackDigits[i] - '0'));
  }
  return track;
}

// Play the confirmed MP3-folder track and consume the pending selection.
void playRemoteTrackSelection() {
  const uint16_t track = getRemoteTrackNumber();
  if (track == 0) {
    Serial.println(F("IR remote: 0000 is not a valid track."));
  } else if (requireReady()) {
    player.playMp3Folder((int)track);
    Serial.print(F("IR remote: playing /MP3/"));
    Serial.print(remoteTrackDigits);
    Serial.println(F(".mp3"));
  }
  clearRemoteTrackEntry();
}

// Buffer one digit per press. A fifth digit starts a fresh selection.
void handleRemoteTrackDigit(uint8_t digit) {
  if (remoteTrackDigitCount == REMOTE_TRACK_DIGIT_COUNT) {
    clearRemoteTrackEntry();
    Serial.println(F("IR remote: new number started; previous selection canceled."));
  }

  const unsigned long now = millis();
  remoteTrackDigits[remoteTrackDigitCount++] = (char)('0' + digit);
  remoteTrackDigits[remoteTrackDigitCount] = '\0';
  remoteTrackLastDigitAt = now;
  Serial.print(F("IR remote: track digits "));
  Serial.print(remoteTrackDigits);
  Serial.print(F(" ("));
  Serial.print(remoteTrackDigitCount);
  Serial.println(F("/4)"));

  if (remoteTrackDigitCount < REMOTE_TRACK_DIGIT_COUNT) return;
  if (getRemoteTrackNumber() == 0) {
    Serial.println(F("IR remote: 0000 is not a valid track."));
    clearRemoteTrackEntry();
  } else {
    Serial.print(F("IR remote: selected /MP3/"));
    Serial.print(remoteTrackDigits);
    Serial.println(F(".mp3; press PLAY/PAUSE or OK to play."));
  }
}

// Decode the captured NEC values for the ELEGOO remote. NEC hold frames are
// ignored so a held key does not repeat volume or track commands.
void handleIrCode(unsigned long code) {
  if (code == 0xFFFFFFFFUL) return;

  const unsigned long now = millis();
  if (code == lastIrCode && now - lastIrCommandAt < IR_DUPLICATE_GUARD_MS) {
    return;
  }
  clearExpiredRemoteTrackEntry(now);
  lastIrCode = code;
  lastIrCommandAt = now;
  Serial.print(F("IR decoded code: 0x"));
  Serial.println(code, HEX);

  switch (code) {
    case 0xFF45BAUL:  // POWER
      runIrCommand(F("POWER (reset player)"), "reset");
      return;
    case 0xFF47B8UL:  // FUNC/STOP
      runIrCommand(F("FUNC/STOP"), "stop");
      return;
    case 0xFF46B9UL:  // VOL+
    case 0xFF09F6UL:  // UP
      runIrCommand(F("volume up"), "volup");
      return;
    case 0xFF15EAUL:  // VOL-
    case 0xFF07F8UL:  // DOWN
      runIrCommand(F("volume down"), "voldown");
      return;
    case 0xFF44BBUL:  // FAST BACK
      runIrCommand(F("previous track"), "prev");
      return;
    case 0xFF43BCUL:  // FAST FORWARD
      runIrCommand(F("next track"), "next");
      return;
    case 0xFF40BFUL: {  // PLAY/PAUSE or OK
      if (remoteTrackDigitCount > 0) {
        if (remoteTrackDigitCount < REMOTE_TRACK_DIGIT_COUNT) {
          Serial.print(F("IR remote: enter four digits before confirming ("));
          Serial.print(remoteTrackDigitCount);
          Serial.println(F(" entered)."));
        } else {
          playRemoteTrackSelection();
        }
        return;
      }
      if (!requireReady()) return;
      const int state = player.readState();
      if (state == 1) runIrCommand(F("pause"), "pause");
      else if (state == 0 || state == 2) runIrCommand(F("resume"), "resume");
      else Serial.println(F("IR remote: playback state unavailable; no action taken."));
      return;
    }
    case 0xFF19E6UL: {  // EQ
      if (!requireReady()) return;
      const int currentEq = player.readEQ();
      if (currentEq < 0 || currentEq > 5) {
        Serial.println(F("IR remote: equalizer state unavailable; no action taken."));
        return;
      }
      const uint8_t nextEq = (uint8_t)((currentEq + 1) % 6);
      player.EQ(nextEq);
      Serial.print(F("IR remote: equalizer preset "));
      Serial.println(nextEq);
      return;
    }
    case 0xFF0DF2UL:  // ST/REPT
      if (!requireReady()) return;
      remoteLoopAllEnabled = !remoteLoopAllEnabled;
      if (remoteLoopAllEnabled) player.enableLoopAll();
      else player.disableLoopAll();
      Serial.print(F("IR remote: loop-all "));
      Serial.println(remoteLoopAllEnabled ? F("on") : F("off"));
      return;
    case 0xFF16E9UL: handleRemoteTrackDigit(0); return;
    case 0xFF0CF3UL: handleRemoteTrackDigit(1); return;
    case 0xFF18E7UL: handleRemoteTrackDigit(2); return;
    case 0xFF5EA1UL: handleRemoteTrackDigit(3); return;
    case 0xFF08F7UL: handleRemoteTrackDigit(4); return;
    case 0xFF1CE3UL: handleRemoteTrackDigit(5); return;
    case 0xFF5AA5UL: handleRemoteTrackDigit(6); return;
    case 0xFF42BDUL: handleRemoteTrackDigit(7); return;
    case 0xFF52ADUL: handleRemoteTrackDigit(8); return;
    case 0xFF4AB5UL: handleRemoteTrackDigit(9); return;
    default:
      Serial.print(F("IR remote: unrecognized key code 0x"));
      Serial.println(code, HEX);
      return;
  }
}

// Convert asynchronous DFPlayer notifications into readable Serial Monitor text.
void printPlayerEvent(uint8_t type, uint16_t value) {
  Serial.print(F("DFPlayer "));
  switch (type) {
    case DFPlayerCardInserted: Serial.print(F("SD inserted")); break;
    case DFPlayerCardRemoved: Serial.print(F("SD removed")); break;
    case DFPlayerCardOnline: Serial.print(F("SD online")); break;
    case DFPlayerPlayFinished: Serial.print(F("track finished")); break;
    case DFPlayerError: Serial.print(F("error")); break;
    case DFPlayerUSBInserted: Serial.print(F("USB inserted")); break;
    case DFPlayerUSBRemoved: Serial.print(F("USB removed")); break;
    case DFPlayerUSBOnline: Serial.print(F("USB online")); break;
    case DFPlayerCardUSBOnline: Serial.print(F("SD and USB online")); break;
    case DFPlayerFeedBack: Serial.print(F("feedback")); break;
    case TimeOut: Serial.print(F("timeout")); break;
    case WrongStack: Serial.print(F("invalid response")); break;
    default: Serial.print(F("unknown event")); break;
  }
  Serial.print(F(", value "));
  Serial.println(value);
}

// Start the first /MP3-folder track only when the player is idle and the
// four-second button lockout has expired. Unknown status is treated as busy.
void playButtonTrack() {
  const unsigned long now = millis();
  if (buttonPlaybackLockout &&
      now - buttonPlaybackStarted < BUTTON_RETRIGGER_MS) {
    Serial.println(F("Button ignored: wait until the four-second lockout expires."));
    return;
  }
  buttonPlaybackLockout = false;

  const int state = player.readState();
  if (state != 0) {
    if (state == 1) {
      Serial.println(F("Button ignored: playback is already in progress."));
    } else {
      Serial.println(F("Button ignored: could not confirm the player is idle."));
    }
    return;
  }

  player.playMp3Folder(BUTTON_TRACK_NUMBER);
  buttonPlaybackStarted = millis();
  buttonPlaybackLockout = true;
  Serial.println(F("Button: playing /MP3/0001.mp3."));
}

// Start both serial ports, configure the button, and initialize the player.
void setup() {
  Serial.begin(9600);
  playerSerial.begin(9600);
  IrReceiver.begin(IR_RECEIVER_PIN);
  pinMode(PLAY_BUTTON_PIN, INPUT_PULLUP);
  buttonStableState = digitalRead(PLAY_BUTTON_PIN);
  buttonLastReading = buttonStableState;
  delay(1000);

  Serial.println(F("DFPlayer Serial Controller; Monitor 9600 baud, Newline."));
  Serial.println(F("IR receiver enabled on D3; use the ELEGOO NEC remote."));
  if (player.begin(playerSerial)) {
    playerReady = true;
    player.outputDevice(DFPLAYER_DEVICE_SD);
    // Send the volume, read it back, and retry so a command lost during the
    // player's power-up can never leave it quiet.
    for (uint8_t attempt = 0; attempt < 5; attempt++) {
      player.volume(FIXED_VOLUME);
      delay(300);
      if (player.readVolume() == FIXED_VOLUME) break;
    }
    Serial.print(F("DFPlayer ready; SD selected; volume now "));
    Serial.println(player.readVolume());

    // Play the startup advert if the card has /ADVERT/0001.mp3. The player gives
    // no file-exists query, so confirm by checking that playback actually began.
    player.advertise(STARTUP_ADVERT_TRACK);
    delay(600);
    if (player.readState() == 1) {
      Serial.println(F("Startup advert playing (/ADVERT/0001.mp3)."));
    } else {
      Serial.println(F("No startup advert played (is /ADVERT/0001.mp3 on the card?)."));
    }
  } else {
    Serial.println(F("DFPlayer did not respond. Check wiring, power, GND, and storage."));
  }
  printHelp();
}

// Poll the debounced pushbutton, assemble newline-delimited commands, and
// drain player events without blocking normal controller operation.
void loop() {
  // Decode IR frames without delay so serial input, the wired button, and
  // asynchronous DFPlayer events remain responsive during remote use.
  if (IrReceiver.decode()) {
    if (irTestPending) {
      Serial.print(F("IR test decoder accepted "));
      Serial.print(IrReceiver.getProtocolString());
      Serial.print(F(", raw value 0x"));
      Serial.println(IrReceiver.decodedIRData.decodedRawData, HEX);
    }
    irTestPending = false;
    // Normalize 32-bit NEC frames from address 0 to the six-digit key table.
    const IRData &decoded = IrReceiver.decodedIRData;
    if (decoded.protocol == NEC &&
      !(decoded.flags & IRDATA_FLAGS_IS_REPEAT)) {
      if (decoded.numberOfBits == 32 && decoded.address == 0) {
        const uint32_t code =
            0xFF0000UL |
            ((uint32_t)decoded.command << 8) |
            (uint8_t)~decoded.command;
        handleIrCode(code);
      } else {
        Serial.print(F("IR NEC frame did not match the first remote (address 0x"));
        Serial.print(decoded.address, HEX);
        Serial.print(F(", command 0x"));
        Serial.print(decoded.command, HEX);
        Serial.print(F(", raw value 0x"));
        Serial.print(decoded.decodedRawData, HEX);
        Serial.print(F(", bits "));
        Serial.print(decoded.numberOfBits);
        Serial.println(')');
      }
    } else if (decoded.protocol != NEC &&
               !(decoded.protocol == UNKNOWN && decoded.decodedRawData == 0 &&
                 decoded.numberOfBits == 0)) {
      Serial.print(F("IR decoded unsupported protocol: "));
      Serial.print(IrReceiver.getProtocolString());
      Serial.print(F(", raw value 0x"));
      Serial.print(decoded.decodedRawData, HEX);
      Serial.print(F(", bits "));
      Serial.println(decoded.numberOfBits);
    }
    // Release the decoded frame so the receiver can capture the next key.
    IrReceiver.resume();
  } else if (irTestPending &&
             (IrReceiver.decodedIRData.flags & IRDATA_FLAGS_WAS_OVERFLOW)) {
    Serial.println(F("IR test capture overflowed before decoding."));
    irTestPending = false;
  } else if (irTestPending && IrReceiver.irparams.rawlen > 0) {
    Serial.print(F("IR test capture rejected; raw ticks ("));
    Serial.print(IrReceiver.irparams.rawlen);
    Serial.print(F("): "));
    for (uint16_t i = 0; i < IrReceiver.irparams.rawlen; ++i) {
      if (i > 0) Serial.print(',');
      Serial.print(IrReceiver.irparams.rawbuf[i]);
    }
    Serial.println();
    irTestPending = false;
  } else if (irTestPending && millis() - irTestSentAt > 1000) {
    Serial.println(F("IR test timed out before D3 captured a complete frame."));
    irTestPending = false;
  }

  // INPUT_PULLUP makes an unpressed button HIGH and a pressed button LOW.
  // Debouncing and checking only the pressed edge makes one press send one play.
  const bool buttonReading = digitalRead(PLAY_BUTTON_PIN);
  if (buttonReading != buttonLastReading) {
    buttonLastReading = buttonReading;
    buttonLastChange = millis();
  }
  if (buttonReading != buttonStableState &&
      millis() - buttonLastChange >= BUTTON_DEBOUNCE_MS) {
    buttonStableState = buttonReading;
    if (buttonStableState == LOW) {
      if (requireReady()) {
        playButtonTrack();
      }
    }
  }

  // Collect one command at a time; discard overlong input until its line ending.
  while (Serial.available() > 0) {
    const char incoming = (char)Serial.read();
    if (incoming == '\r' || incoming == '\n') {
      if (discardLine) {
        discardLine = false;
        inputLength = 0;
        Serial.println(F("Command too long; type help."));
      } else if (inputLength > 0) {
        inputLine[inputLength] = '\0';
        handleCommand(inputLine);
        inputLength = 0;
      }
    } else if (!discardLine) {
      if (inputLength < INPUT_CAPACITY - 1) inputLine[inputLength++] = incoming;
      else discardLine = true;
    }
  }

  // Process any asynchronous notification received from the DFPlayer module.
  if (playerReady && player.available()) {
    const uint8_t type = player.readType();
    const uint16_t value = player.read();
    printPlayerEvent(type, value);
  }
}
