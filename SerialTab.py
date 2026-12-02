"""Serial control tab for DFPlayer Studio: buttons, serial monitor, player feedback."""
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import ttk

try:
    import serial
    from serial.tools import list_ports
except ImportError:  # shown in the tab instead of crashing the app
    serial = None

BAUD = 9600
EQ_MODES = ("normal", "pop", "rock", "jazz", "classic", "bass")
IR_TEST_CODES = (
    ("Power", "FF45BA"), ("Func / Stop", "FF47B8"), ("VOL+", "FF46B9"),
    ("Previous", "FF44BB"), ("Play / Pause / OK", "FF40BF"), ("Next", "FF43BC"),
    ("Down", "FF07F8"), ("VOL-", "FF15EA"), ("Up", "FF09F6"),
    ("EQ", "FF19E6"), ("ST / REPT", "FF0DF2"),
    ("0", "FF16E9"), ("1", "FF0CF3"), ("2", "FF18E7"),
    ("3", "FF5EA1"), ("4", "FF08F7"), ("5", "FF1CE3"),
    ("6", "FF5AA5"), ("7", "FF42BD"), ("8", "FF52AD"), ("9", "FF4AB5"),
)

# Lines the sketch prints, mapped to the feedback fields they update.
FEEDBACK_PATTERNS = (
    ("state", re.compile(r"Playback state:\s*(\S.*)")),
    ("volume", re.compile(r"Volume(?: now)?:?\s*(\d+)", re.I)),
    ("eq", re.compile(r"Equalizer:\s*(\d+)")),
    ("track", re.compile(r"Current \w+ track number:\s*(\d+)")),
    ("count", re.compile(r"\w+ file count:\s*(\S.*)")),
    ("folders", re.compile(r"Folder count:\s*(\S.*)")),
)
STATE_NAMES = {"0": "Idle / stopped", "1": "Playing", "2": "Paused"}


def create_tab(parent):
    return SerialTab(parent)


def create_ir_tab(parent, serial_tab):
    return IRTroubleshooter(parent, serial_tab)


class SerialTab(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent)
        self.port = None
        self.reader = None
        self.stop_event = threading.Event()
        self.q = queue.Queue()
        self.line_listeners = []
        self.history = []
        self.history_pos = 0
        self.feedback = {k: tk.StringVar(value="-") for k in
                         ("connection", "state", "volume", "eq", "track", "count", "folders", "event")}
        self.feedback["connection"].set("Disconnected")
        self.v_port = tk.StringVar()
        self.v_cmd = tk.StringVar()
        self.v_track = tk.StringVar(value="1")
        self.v_folder = tk.StringVar(value="1")
        self.v_eq = tk.StringVar(value="normal")
        self.v_auto = tk.BooleanVar(value=False)
        self.v_vol = tk.IntVar(value=30)
        self._vol_job = None
        self._syncing_vol = False
        self._build()
        self.refresh_ports()
        self.after(50, self._poll)
        self.after(2000, self._auto_status)

    def _build(self):
        if serial is None:
            ttk.Label(self, text="pyserial is not installed.\nRun: pip install pyserial",
                      padding=20).pack()
            self.unavailable = True
            return
        self.unavailable = False

        top = ttk.Frame(self, padding=6)
        top.pack(fill="x")
        ttk.Label(top, text="Port:").pack(side="left")
        self.port_box = ttk.Combobox(top, textvariable=self.v_port, width=42, state="readonly")
        self.port_box.pack(side="left", padx=4)
        ttk.Button(top, text="Refresh", command=self.refresh_ports).pack(side="left")
        self.conn_btn = ttk.Button(top, text="Connect", command=self.toggle_connection)
        self.conn_btn.pack(side="left", padx=6)
        ttk.Label(top, text="9600 baud. Connecting resets the Uno; close the Arduino IDE monitor first.",
                  foreground="#555").pack(side="left", padx=6)

        body = ttk.PanedWindow(self, orient="horizontal")
        body.pack(fill="both", expand=True, padx=6)

        left = ttk.Frame(body)
        body.add(left, weight=1)
        self._controls(left)

        right = ttk.Frame(body)
        body.add(right, weight=2)
        self._feedback_panel(right)
        self._monitor(right)

    def _controls(self, f):
        box = ttk.LabelFrame(f, text="Transport", padding=6)
        box.pack(fill="x", pady=(0, 6))
        for i, (text, cmd) in enumerate((("Prev", "prev"), ("Play/Resume", "resume"), ("Pause", "pause"),
                                         ("Next", "next"), ("Stop", "stop"), ("Random", "random"))):
            ttk.Button(box, text=text, width=12, command=lambda c=cmd: self.send(c)).grid(
                row=i // 3, column=i % 3, padx=2, pady=2)

        box = ttk.LabelFrame(f, text="Play a file", padding=6)
        box.pack(fill="x", pady=(0, 6))
        ttk.Label(box, text="Track #").grid(row=0, column=0, sticky="w")
        ttk.Entry(box, textvariable=self.v_track, width=7).grid(row=0, column=1, padx=4)
        ttk.Button(box, text="\\MP3 track", command=lambda: self.send(f"playmp3 {self.v_track.get()}")).grid(row=0, column=2, padx=2)
        ttk.Button(box, text="Global #", command=lambda: self.send(f"play {self.v_track.get()}")).grid(row=0, column=3, padx=2)
        ttk.Button(box, text="Loop one", command=lambda: self.send(f"loop {self.v_track.get()}")).grid(row=0, column=4, padx=2)
        ttk.Label(box, text="Folder").grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Entry(box, textvariable=self.v_folder, width=7).grid(row=1, column=1, padx=4, pady=(4, 0))
        ttk.Button(box, text="Folder + track", command=lambda: self.send(f"folder {self.v_folder.get()} {self.v_track.get()}")).grid(row=1, column=2, columnspan=2, pady=(4, 0))
        ttk.Button(box, text="Loop folder", command=lambda: self.send(f"loopfolder {self.v_folder.get()}")).grid(row=1, column=4, pady=(4, 0))
        ttk.Button(box, text="Advert", command=lambda: self.send(f"advertise {self.v_track.get()}")).grid(row=2, column=2, pady=(4, 0))
        ttk.Button(box, text="Stop advert", command=lambda: self.send("advertstop")).grid(row=2, column=3, columnspan=2, pady=(4, 0))

        box = ttk.LabelFrame(f, text="Modes", padding=6)
        box.pack(fill="x", pady=(0, 6))
        ttk.Label(box, text="EQ").grid(row=0, column=0)
        ttk.Combobox(box, textvariable=self.v_eq, values=EQ_MODES, width=9, state="readonly").grid(row=0, column=1, padx=4)
        ttk.Button(box, text="Set EQ", command=lambda: self.send(f"eq {self.v_eq.get()}")).grid(row=0, column=2)
        ttk.Button(box, text="Repeat on", command=lambda: self.send("repeat on")).grid(row=1, column=0, pady=3)
        ttk.Button(box, text="Repeat off", command=lambda: self.send("repeat off")).grid(row=1, column=1, pady=3)
        ttk.Button(box, text="Loop all on", command=lambda: self.send("loopall on")).grid(row=1, column=2)
        ttk.Button(box, text="Loop all off", command=lambda: self.send("loopall off")).grid(row=1, column=3)
        ttk.Label(box, text="Volume").grid(row=2, column=0, sticky="w", pady=(6, 0))
        self.vol_scale = tk.Scale(box, from_=0, to=30, orient="horizontal", length=170, showvalue=True,
                                  variable=self.v_vol, command=self._vol_moved)
        self.vol_scale.grid(row=2, column=1, columnspan=2, sticky="w", pady=(2, 0))
        ttk.Button(box, text="-", width=3, command=lambda: self.step_volume("voldown")).grid(row=2, column=3, pady=(6, 0))
        ttk.Button(box, text="+", width=3, command=lambda: self.step_volume("volup")).grid(row=2, column=4, pady=(6, 0))
        ttk.Button(box, text="Mute", width=6, command=lambda: self.set_volume(0)).grid(row=3, column=0, pady=2)
        ttk.Button(box, text="Max", width=6, command=lambda: self.set_volume(30)).grid(row=3, column=1, pady=2)
        ttk.Label(box, text="Starts at 30 on every power-up.", foreground="#555").grid(row=3, column=2, columnspan=3, sticky="w")

        box = ttk.LabelFrame(f, text="Queries / device", padding=6)
        box.pack(fill="x")
        for i, (text, cmd) in enumerate((("Status", "status"), ("State", "state"), ("Track #", "track"),
                                         ("File count", "count"), ("Folder count", "foldercount"),
                                         ("Help", "help"), ("Reset player", "reset"), ("Sleep", "sleep"))):
            ttk.Button(box, text=text, width=12, command=lambda c=cmd: self.send(c)).grid(
                row=i // 3, column=i % 3, padx=2, pady=2)

    def _feedback_panel(self, f):
        box = ttk.LabelFrame(f, text="Player feedback", padding=6)
        box.pack(fill="x", pady=(0, 6))
        items = (("Connection", "connection"), ("State", "state"), ("Volume", "volume"), ("EQ", "eq"),
                 ("Current track", "track"), ("File count", "count"), ("Folders", "folders"),
                 ("Last event", "event"))
        for i, (label, key) in enumerate(items):
            r, c = divmod(i, 2)
            ttk.Label(box, text=label + ":").grid(row=r, column=c * 2, sticky="e", padx=(8, 2))
            ttk.Label(box, textvariable=self.feedback[key], font=("Segoe UI", 10, "bold")).grid(
                row=r, column=c * 2 + 1, sticky="w", padx=(0, 12))
        ttk.Checkbutton(box, text="Auto-refresh status every 2 s (idle only)", variable=self.v_auto).grid(
            row=4, column=0, columnspan=4, sticky="w", pady=(6, 0))

    def _monitor(self, f):
        box = ttk.LabelFrame(f, text="Serial monitor", padding=4)
        box.pack(fill="both", expand=True)
        self.monitor = tk.Text(box, height=18, wrap="word", state="disabled", font=("Consolas", 10))
        sb = ttk.Scrollbar(box, command=self.monitor.yview)
        self.monitor.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.monitor.pack(fill="both", expand=True)
        self.monitor.tag_configure("tx", foreground="#0a5cc4")
        self.monitor.tag_configure("rx", foreground="#222222")
        self.monitor.tag_configure("evt", foreground="#1a7f37")
        self.monitor.tag_configure("err", foreground="#b00020")
        row = ttk.Frame(f)
        row.pack(fill="x", pady=4)
        entry = ttk.Entry(row, textvariable=self.v_cmd)
        entry.pack(side="left", fill="x", expand=True)
        entry.bind("<Return>", lambda e: self.send_entry())
        entry.bind("<Up>", lambda e: self.recall(-1))
        entry.bind("<Down>", lambda e: self.recall(1))
        ttk.Button(row, text="Send", command=self.send_entry).pack(side="left", padx=4)
        ttk.Button(row, text="Clear", command=self.clear).pack(side="left")

    def refresh_ports(self):
        if self.unavailable:
            return
        self.ports = [(p.device, p.description) for p in list_ports.comports()]
        self.port_box["values"] = [f"{d}  {desc}" for d, desc in self.ports]
        arduino = [i for i, (_, desc) in enumerate(self.ports) if "arduino" in desc.lower()]
        if self.ports and not self.v_port.get():
            self.port_box.current(arduino[0] if arduino else 0)

    def log(self, text, tag="rx"):
        self.monitor.configure(state="normal")
        self.monitor.insert("end", text + "\n", tag)
        if int(self.monitor.index("end-1c").split(".")[0]) > 2000:
            self.monitor.delete("1.0", "400.0")
        self.monitor.see("end")
        self.monitor.configure(state="disabled")

    def add_line_listener(self, callback):
        self.line_listeners.append(callback)

    def clear(self):
        self.monitor.configure(state="normal")
        self.monitor.delete("1.0", "end")
        self.monitor.configure(state="disabled")

    def toggle_connection(self):
        if self.port:
            self.disconnect()
            return
        sel = self.port_box.current()
        if sel < 0:
            self.log("Choose a port first.", "err")
            return
        device = self.ports[sel][0]
        try:
            self.port = serial.Serial(device, BAUD, timeout=0.2)
        except (serial.SerialException, OSError) as exc:
            self.port = None
            self.log(f"Cannot open {device}: {exc}", "err")
            return
        self.stop_event.clear()
        self.reader = threading.Thread(target=self._read_loop, args=(self.port,), daemon=True)
        self.reader.start()
        self.conn_btn.config(text="Disconnect")
        self.feedback["connection"].set(f"Connected {device}")
        self.log(f"-- connected to {device} (Uno resets; wait ~3 s) --", "evt")

    def disconnect(self):
        self.stop_event.set()
        if self.reader:
            self.reader.join(timeout=1)
        if self.port:
            try:
                self.port.close()
            except (serial.SerialException, OSError):
                pass
        self.port = None
        self.reader = None
        if not self.unavailable:
            self.conn_btn.config(text="Connect")
            self.feedback["connection"].set("Disconnected")

    def _read_loop(self, port):
        buf = b""
        while not self.stop_event.is_set():
            try:
                data = port.read(256)
            except (serial.SerialException, OSError) as exc:
                self.q.put(("lost", str(exc)))
                return
            if not data:
                continue
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                self.q.put(("line", line.decode("utf-8", "replace").strip()))

    def send_entry(self):
        cmd = self.v_cmd.get().strip()
        if cmd:
            if not self.history or self.history[-1] != cmd:
                self.history.append(cmd)
            self.history_pos = len(self.history)
            self.v_cmd.set("")
            self.send(cmd)

    def recall(self, d):
        if not self.history:
            return
        self.history_pos = max(0, min(len(self.history), self.history_pos + d))
        self.v_cmd.set(self.history[self.history_pos] if self.history_pos < len(self.history) else "")

    def send(self, cmd):
        if not self.port:
            self.log("Not connected.", "err")
            return
        try:
            self.port.write((cmd + "\n").encode("ascii", "replace"))
            self.log("> " + cmd, "tx")
            self.last_tx = time.time()
        except (serial.SerialException, OSError) as exc:
            self.log(f"Write failed: {exc}", "err")
            self.disconnect()

    def step_volume(self, cmd):
        self.send(cmd)
        self.after(300, lambda: self.send("volume?"))

    def set_volume(self, level):
        self.v_vol.set(level)
        self._vol_moved(level)

    def _vol_moved(self, _value):
        # Debounce so dragging the slider sends one command, not dozens.
        if self._syncing_vol:
            return
        if self._vol_job:
            self.after_cancel(self._vol_job)
        self._vol_job = self.after(250, lambda: self.send(f"vol {self.v_vol.get()}"))

    def _parse(self, line):
        for key, pattern in FEEDBACK_PATTERNS:
            m = pattern.search(line)
            if m:
                value = m.group(1).strip()
                if key == "state":
                    value = STATE_NAMES.get(value, value)
                self.feedback[key].set(value)
                if key == "volume" and value.isdigit() and int(value) <= 30:
                    self._syncing_vol = True
                    self.v_vol.set(int(value))
                    self._syncing_vol = False
        if line.startswith("DFPlayer "):
            self.feedback["event"].set(line[len("DFPlayer "):])
        if "DFPlayer ready" in line:
            self.feedback["state"].set("Ready")

    def _poll(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "line":
                    if val:
                        tag = "evt" if val.startswith("DFPlayer ") else "err" if "did not respond" in val else "rx"
                        self.log(val, tag)
                        self._parse(val)
                        for callback in tuple(self.line_listeners):
                            callback(val)
                else:
                    self.log(f"Connection lost: {val}", "err")
                    self.disconnect()
        except queue.Empty:
            pass
        self.after(50, self._poll)

    def _auto_status(self):
        if self.port and self.v_auto.get():
            self.send("status")
        self.after(2000, self._auto_status)

    def shutdown(self):
        if not self.unavailable:
            self.disconnect()


class IRTroubleshooter(ttk.Frame):
    """Run NEC key tests through the shared Player Control serial connection."""

    def __init__(self, parent, serial_tab):
        super().__init__(parent, padding=10)
        self.serial_tab = serial_tab
        self.test_buttons = []
        self.pending_test_id = 0
        self._build()
        self.serial_tab.add_line_listener(self._on_serial_line)
        self._refresh_connection()

    def _build(self):
        ttk.Label(
            self,
            text="Connect to the Uno in Player Control first. This tab shares that COM connection.",
            font=("Segoe UI", 10, "bold"),
        ).pack(anchor="w", pady=(0, 6))
        self.connection_label = ttk.Label(self, text="Checking connection...")
        self.connection_label.pack(anchor="w", pady=(0, 8))

        wiring = ttk.LabelFrame(self, text="D3 loopback wiring", padding=8)
        wiring.pack(fill="x", pady=(0, 8))
        ttk.Label(
            wiring,
            text=("Disconnect the breakout's yellow Y signal wire from D3. Connect Uno D4 "
                  "to D3 through a 1 kOhm resistor. Keep the G and R wires connected. "
                  "The Uno generates a NEC pulse envelope on D4 for IRremote to decode "
                  "on D3; this tests the decoder and button mapping, not the optical sensor."),
            wraplength=950,
            justify="left",
        ).pack(anchor="w")
        ttk.Label(
            wiring,
            text="After loopback testing, remove the D4 jumper and reconnect breakout Y to D3.",
            foreground="#8a3b00",
            wraplength=950,
        ).pack(anchor="w", pady=(5, 0))

        keys = ttk.LabelFrame(self, text="Send a simulated ELEGOO remote key", padding=8)
        keys.pack(fill="x", pady=(0, 8))
        for index, (label, code) in enumerate(IR_TEST_CODES):
            button = ttk.Button(keys, text=label, command=lambda c=code: self._send_test(c))
            button.grid(row=index // 6, column=index % 6, padx=3, pady=3, sticky="ew")
            self.test_buttons.append(button)
        for column in range(6):
            keys.columnconfigure(column, weight=1)

        results = ttk.LabelFrame(self, text="IR activity", padding=4)
        results.pack(fill="both", expand=True)
        self.activity = tk.Text(results, height=16, wrap="word", state="disabled",
                                font=("Consolas", 10))
        scrollbar = ttk.Scrollbar(results, command=self.activity.yview)
        self.activity.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.activity.pack(fill="both", expand=True)
        row = ttk.Frame(self)
        row.pack(fill="x", pady=(5, 0))
        ttk.Button(row, text="Clear activity", command=self._clear_activity).pack(side="right")

    def _refresh_connection(self):
        connected = bool(self.serial_tab.port)
        self.connection_label.configure(
            text=("Connected through Player Control." if connected else
                  "Not connected. Select the Uno's port and press Connect in Player Control.")
        )
        state = "normal" if connected else "disabled"
        for button in self.test_buttons:
            button.configure(state=state)
        self.after(400, self._refresh_connection)

    def _append_activity(self, text):
        self.activity.configure(state="normal")
        self.activity.insert("end", text + "\n")
        if int(self.activity.index("end-1c").split(".")[0]) > 500:
            self.activity.delete("1.0", "100.0")
        self.activity.see("end")
        self.activity.configure(state="disabled")

    def _send_test(self, code):
        if not self.serial_tab.port:
            self._append_activity("Not connected. Connect in Player Control first.")
            return
        self.pending_test_id += 1
        test_id = self.pending_test_id
        self._append_activity(f"> irtest {code} (waiting for D3 decode)")
        self.serial_tab.send(f"irtest {code}")
        self.after(1200, lambda: self._report_missing_decode(test_id, code))

    def _report_missing_decode(self, test_id, code):
        if test_id == self.pending_test_id:
            self._append_activity(
                f"No decoded frame for {code}. Check the D4-to-D3 jumper and disconnect "
                "the breakout's Y signal during loopback."
            )

    def _on_serial_line(self, line):
        if line.startswith("IR "):
            self._append_activity(line)
            if line.startswith("IR decoded code:"):
                self.pending_test_id += 1

    def _clear_activity(self):
        self.activity.configure(state="normal")
        self.activity.delete("1.0", "end")
        self.activity.configure(state="disabled")
