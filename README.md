# DFPlayer Studio

An Arduino Uno R3 + DFPlayer Mini (HW-247A) project: a serial/button controller
sketch, plus one desktop app (`DFPlayerStudio.py`) for preparing the SD card.

## DFRobot attribution

The Arduino sketch uses the [DFRobotDFPlayerMini library](https://github.com/DFRobot/DFRobotDFPlayerMini) developed by [DFRobot](https://github.com/DFRobot). Thanks to DFRobot for maintaining the upstream library and publishing the DFPlayer Mini documentation and examples.

## Manufacturer documentation

| Hardware | Official links |
| --- | --- |
| Arduino Uno R3 | [Board reference and pinout](https://docs.arduino.cc/hardware/uno-rev3/) · [Getting started with the Uno R3](https://docs.arduino.cc/tutorials/uno-rev3/getting-started/) |
| DFRobot DFPlayer Mini (DFR0299) | [Product page](https://www.dfrobot.com/product-1121.html) · [Module specs and troubleshooting](https://wiki.dfrobot.com/dfr0299) · [Arduino wiring, microSD setup, and code examples](https://wiki.dfrobot.com/dfr0299/docs/20906) · [DFRobot Arduino library](https://github.com/DFRobot/DFRobotDFPlayerMini) |

The DFRobot documentation covers the DFR0299. If you're using an HW-247A,
check the markings on your module and follow the [wiring for this sketch](#the-sketch-dfplayerserialino).

Start the app by double-clicking `StartDFPlayerStudio.bat` (or run
`python DFPlayerStudio.py`). It needs Python with Tk (included with the standard
installer) and FFmpeg for conversion and audio extraction.

## The app (tabs)

| Tab | Purpose |
| --- | --- |
| Card Builder | Lay out the SD card, rename and convert files, and write the card. |
| Audio Extractor | Pull audio out of a video, trim it, and export MP3/WAV. |
| Player Control | Buttons, serial monitor and live player feedback for the Uno (needs `pip install pyserial`). |
| IR Troubleshooter | Send NEC loopback tests and watch IR decoder output over the shared serial connection. |
| README | This document. |

### Player Control

Pick the UNO's COM port and press Connect (9600 baud). Connecting resets the Uno,
and only one program can hold the port, so close the Arduino IDE serial monitor
first. Buttons cover transport, play by track/folder, advert, EQ, repeat and
queries. The monitor shows everything the sketch prints (blue is what you sent,
green is player events) and accepts typed commands with Up/Down history. The
feedback panel parses state, volume, EQ, current track, file and folder counts,
and the last player event. Volume has a slider, -/+ and Mute/Max buttons; the
sketch starts at volume 30 on every power-up.

### Card Builder

Builds a card that follows the DFPlayer rules so you do not have to remember them.

1. Pick the card (or any folder) at the top. The drive list shows label and file system.
2. Choose a section on the left and add files:
   - `\MP3` becomes `0001.mp3`, `0002.mp3`, ... Played with `playMp3Folder(N)`.
   - `\ADVERT` becomes `0001.mp3`, ... Interrupts playback. Played with `advertise(N)`.
     The sketch plays `\ADVERT\0001.mp3` once at startup.
   - `\01` to `\99` (use "New folder") become `001.mp3` or `001.wav`, ... Played with
     `playFolder(F, N)`. This is the only place WAV files work.
3. Reorder with Move up/down or Sort A-Z. Each row shows the card file name and the
   Arduino call that plays it.
4. Read the red/amber/grey checks, then press BUILD CARD.

What it enforces and checks:

- Card must be FAT16 or FAT32; free space; limits of 3000 files in `\MP3`/`\ADVERT`
  and 255 per numbered folder.
- Sequential names with no gaps (it renumbers for you).
- WAV must be 16-bit PCM, 8-48 kHz; anything else is converted. WAV or other formats
  headed for `\MP3`/`\ADVERT` are converted to MP3 (192k) with FFmpeg.
- Large ID3 tags warn; "Strip tags/artwork" removes them.
- "Wipe managed folders first" (default) clears `\MP3`, `\ADVERT` and `\01`-`\99`
  and writes files in order, because `play`, `next`, `previous` and `random` follow
  physical copy order, not names. Card-resident sources are staged first.
- "Move stray root audio to \raw" keeps loose audio in the card root from shifting
  track numbers. Other folders such as `\raw` are ignored by the player.
- "Import from card" loads the existing layout for editing; "Save/Load plan" keeps
  a JSON layout.

Workflow: power down the Uno, move the card to the PC, edit and build, use
"Safely Remove", put the card back, and power up.

The DFPlayer cannot list files or read names; it reports only track numbers and
counts. Use the naming rules above as the index.

### Audio Extractor

Uses FFmpeg, FFprobe and FFplay.

- Inspect a video and pick an audio stream.
- Decode to a temporary waveform, including recoverable audio from damaged inputs.
  The duration shown is the decoded duration, and truncated recovery is flagged.
- Drag on the waveform or type start/end times; preview and stop.
- Export MP3 or WAV with title/artist/album tags, gain, fades and optional
  speech cleanup (high-pass plus light denoise).

Add exported files to a section in the Card Builder tab to put them on the card.

Self-tests without the GUI: `python VideoAudioEditor.py --self-test VIDEO` and
`python CardBuilder.py --self-test`.

## The sketch (`DFPlayerSerial.ino`)

Wiring (the HW-247A has no silkscreen; left row top to bottom is VCC, RX, TX,
DAC_R, DAC_L, SPK_1, GND, SPK_2):

- D10 <- player TX
- D11 -> 1 kohm resistor -> player RX
- Common GND; 5 V supply
- D2 -> pushbutton -> GND
- IR receiver module: `G` (green) -> Uno GND, `D` (red) -> Uno D3,
  `V` (yellow) -> Uno 5 V
- Speaker across SPK_1 and SPK_2 only. Never connect SPK pins to AUX or GND.
- AUX output (if used): DAC_L to tip, DAC_R to ring, GND to sleeve.

Behavior:

- Volume starts at 30 on every power-up. It is sent, read back and retried, so a lost
  command cannot leave it quiet. `vol N`, `volup` and `voldown` change it afterwards
  (also via the Player Control slider); the change lasts until the next power-up.
- On startup it tries `\ADVERT\0001.mp3` and reports whether playback started.
- The D2 button requests `/MP3/0001.mp3` only when the player reports idle. After a
  press there is a four-second lockout, and presses during playback are ignored.
- The remote uses the first captured NEC code set plus the explicitly requested
  digit-7 code `FF42BD`; no other codes from the other remotes are used.

  | Button | NEC code | Action |
  | --- | --- | --- |
  | POWER | `0xFF45BA` | Reset the DFPlayer |
  | FUNC/STOP | `0xFF47B8` | Stop playback |
  | VOL+ | `0xFF46B9` | Increase volume |
  | UP | `0xFF09F6` | Increase volume |
  | VOL- | `0xFF15EA` | Decrease volume |
  | DOWN | `0xFF07F8` | Decrease volume |
  | Previous | `0xFF44BB` | Play previous track |
  | PLAY/PAUSE or OK | `0xFF40BF` | Play selected track; otherwise toggle playback |
  | Next | `0xFF43BC` | Play next track |
  | EQ | `0xFF19E6` | Advance Normal → Pop → Rock → Jazz → Classic → Bass |
  | ST/REPT | `0xFF0DF2` | Toggle loop-all to continue through tracks |
  | 0 | `0xFF16E9` | Enter digit 0 |
  | 1 | `0xFF0CF3` | Enter digit 1 |
  | 2 | `0xFF18E7` | Enter digit 2 |
  | 3 | `0xFF5EA1` | Enter digit 3 |
  | 4 | `0xFF08F7` | Enter digit 4 |
  | 5 | `0xFF1CE3` | Enter digit 5 |
  | 6 | `0xFF5AA5` | Enter digit 6 |
  | 7 | `0xFF42BD` | Enter digit 7 |
  | 8 | `0xFF52AD` | Enter digit 8 |
  | 9 | `0xFF4AB5` | Enter digit 9 |

  Enter four digits, then press PLAY/PAUSE (or OK) to play that file:
  `0001` plays `/MP3/0001.mp3`, and `0007` plays `/MP3/0007.mp3`.
  Without a pending selection, PLAY/PAUSE toggles playback. An incomplete
  entry or unconfirmed selection clears after five seconds. Hold-repeat frames
  are ignored to prevent repeated commands. Press ST/REPT to turn on loop-all
  and continue through tracks; press it again to turn loop-all off. The Player
  Control tab's "Loop all on/off" buttons set the same mode.
- IR actions and decoded key codes appear in the Player Control serial monitor
  and the IR Troubleshooter tab. Unsupported or mismatched frames also report
  their raw decoded value and bit count to help identify noise.
- The Serial Monitor (9600 baud, Newline) accepts the full command set; type `help`.

### IR Troubleshooter

Connect to the Uno once in the Player Control tab; the IR Troubleshooter shares
that serial connection. For wired loopback, disconnect the breakout's yellow
`Y` signal from D3, then connect Uno D4 to D3 through a 1 kOhm resistor. Keep
the green `G` and red `R` connections in place. Select a key in the
IR Troubleshooter: the firmware emits its NEC pulse envelope on D4 and decodes
it on D3 before running the mapped action. This tests the wired input, decoder
and key mapping, but not the optical receiver. After testing, remove the D4
jumper and reconnect `Y` to D3 before testing the remote.

The sketch uses DFRobotDFPlayerMini and IRremote 4.7.1; install them through
Arduino Library Manager if they are not already installed. From this folder,
build and upload with:

```text
arduino-cli compile --fqbn arduino:avr:uno .
arduino-cli upload --fqbn arduino:avr:uno -p COM5 .
```

IRremote's decoded NEC address and command are normalized to the codes in the
button table above.

## Support and reporting

- Use [GitHub Issues](https://github.com/makerbridgeprojects/DFPlayerSerial/issues) for bugs and feature requests. Include steps to reproduce the problem when you can.
- Email [support@makerbridgeprojects.com](mailto:support@makerbridgeprojects.com) to report security issues or share sensitive details privately. Keep credentials, personal information, and private logs out of public issues.

## License

This project's code is available under the [MIT License](LICENSE). Third-party libraries and tools retain their own licenses.
