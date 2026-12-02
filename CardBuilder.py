"""DFPlayer Mini SD card builder.

Pick files for each DFPlayer section, and the tool names, converts, orders and
copies them onto the card so the DFPlayer rules never have to be remembered.

Sections
  MP3     -> \\MP3\\0001.mp3 ...   played with playMp3Folder(N)   (mp3 only)
  ADVERT  -> \\ADVERT\\0001.mp3 .. played with advertise(N)       (mp3 only)
  01..99  -> \\01\\001.mp3|wav ... played with playFolder(F, N)   (mp3 or wav)

Run:  python CardBuilder.py            (GUI)
      python CardBuilder.py --self-test (headless build into a temp folder)
"""
import ctypes
import glob
import json
import os
import queue
import shutil
import string
import subprocess
import sys
import tempfile
import threading
import wave
from pathlib import Path

AUDIO_EXT = {".mp3", ".wav", ".wma", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".aiff", ".aif"}
LIMIT_MP3 = 3000       # tracks in \MP3 or \ADVERT
LIMIT_FOLDER = 255     # tracks in a numbered folder
BIG_ID3 = 16 * 1024    # ID3 tags larger than this can stall some DFPlayer clones
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

RULES = (
    "DFPlayer SD card rules (enforced by this tool)\n\n"
    "- Card must be FAT16 or FAT32 (exFAT/NTFS will not work).\n"
    "- \\MP3 holds 0001.mp3, 0002.mp3 ... (4 digits, mp3 only, up to 3000). "
    "Play with playMp3Folder(N).\n"
    "- \\ADVERT holds 0001.mp3 ... and interrupts playback. Play with advertise(N).\n"
    "- Folders \\01 to \\99 hold 001.mp3 or 001.wav ... (3 digits, up to 255). "
    "Play with playFolder(F, N).\n"
    "- WAV must be 16-bit PCM, 8-48 kHz, and only works in numbered folders.\n"
    "- Names must be sequential with no gaps; the tool renumbers for you.\n"
    "- play/next/previous/random use the order files were physically copied, "
    "not names. The tool copies in order onto a wiped section so they match.\n"
    "- Other files and folders (like \\raw) are ignored by the player; stray "
    "audio in the root can shift play/next numbering.\n"
    "- Big ID3 tags or cover art can stall some modules; 'Strip tags' removes them."
)


def find_ffmpeg():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    base = os.environ.get("LOCALAPPDATA", "")
    hits = glob.glob(os.path.join(base, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "*", "bin", "ffmpeg.exe"))
    return hits[0] if hits else None


def list_drives():
    """Return (root, label, filesystem, kind) for removable and fixed drives."""
    out = []
    mask = ctypes.windll.kernel32.GetLogicalDrives()
    system = os.environ.get("SystemDrive", "C:").upper() + "\\"
    for i, letter in enumerate(string.ascii_uppercase):
        if not (mask >> i) & 1:
            continue
        root = f"{letter}:\\"
        kind = ctypes.windll.kernel32.GetDriveTypeW(root)
        if kind not in (2, 3) or root == system:
            continue
        label = ctypes.create_unicode_buffer(261)
        fs = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(root, label, 261, None, None, None, fs, 261)
        out.append((root, label.value if ok else "", fs.value if ok else "", "removable" if kind == 2 else "fixed"))
    return out


def fs_of(path):
    root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
    fs = ctypes.create_unicode_buffer(261)
    ok = ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, None, None, None, fs, 261)
    return fs.value if ok else ""


def section_sort_key(name):
    return (0, 0) if name == "MP3" else (1, 0) if name == "ADVERT" else (2, int(name))


def is_folder_section(section):
    return section not in ("MP3", "ADVERT")


def dest_name(section, index, ext):
    return f"{index:04d}{ext}" if not is_folder_section(section) else f"{index:03d}{ext}"


def arduino_call(section, index):
    if section == "MP3":
        return f"playMp3Folder({index})"
    if section == "ADVERT":
        return f"advertise({index})"
    return f"playFolder({int(section)}, {index})"


_analysis_cache = {}


def analyze(path, section):
    """Decide how a source file must be handled for a section."""
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {"fmt": "missing", "convert": False, "ext": ".mp3", "errors": ["file not found"], "warns": []}
    key = (path, mtime, is_folder_section(section))
    if key in _analysis_cache:
        return _analysis_cache[key]
    ext = Path(path).suffix.lower()
    info = {"fmt": ext[1:].upper(), "convert": False, "ext": ".mp3", "errors": [], "warns": []}
    folder = is_folder_section(section)
    if ext == ".mp3":
        try:
            with open(path, "rb") as f:
                head = f.read(10)
            if head[:3] == b"ID3":
                size = ((head[6] & 0x7F) << 21) | ((head[7] & 0x7F) << 14) | ((head[8] & 0x7F) << 7) | (head[9] & 0x7F)
                if size > BIG_ID3:
                    info["warns"].append(f"large ID3 tag ({size // 1024} KB)")
        except OSError:
            info["errors"].append("cannot read file")
    elif ext == ".wav":
        ok = False
        try:
            with wave.open(path, "rb") as w:
                rate, width, ch = w.getframerate(), w.getsampwidth(), w.getnchannels()
                ok = w.getcomptype() == "NONE" and width == 2 and 8000 <= rate <= 48000
                info["fmt"] = f"WAV {rate}Hz {width * 8}-bit {'mono' if ch == 1 else 'stereo'}"
        except (wave.Error, EOFError, OSError):
            info["fmt"] = "WAV (unreadable header)"
        if folder and ok:
            info["ext"] = ".wav"
        elif folder:
            info["ext"], info["convert"] = ".wav", True
        else:
            info["convert"] = True
    else:
        info["convert"] = True
        info["fmt"] = ext[1:].upper() or "?"
    if info["convert"]:
        info["fmt"] += " -> " + info["ext"][1:].upper()
    _analysis_cache[key] = info
    return info


def validate(plan, target, opts):
    """Return a list of (level, message); level is 'error', 'warn' or 'info'."""
    out = []
    total = 0
    if not target or not os.path.isdir(target):
        out.append(("error", "Choose a valid target drive or folder."))
    else:
        fs = fs_of(target)
        if fs and fs.upper() not in ("FAT32", "FAT", "FAT16"):
            out.append(("error", f"Target is {fs}; the DFPlayer needs FAT16 or FAT32."))
        elif fs.upper() == "FAT":
            out.append(("info", "Target is FAT16; FAT32 is preferred for cards over 2 GB."))
    ffmpeg = find_ffmpeg()
    if not any(plan.values()):
        out.append(("warn", "No files added yet."))
    for section, items in plan.items():
        label = f"\\{section}"
        limit = LIMIT_FOLDER if is_folder_section(section) else LIMIT_MP3
        if len(items) > limit:
            out.append(("error", f"{label} has {len(items)} files; the limit is {limit}."))
        for i, src in enumerate(items, 1):
            info = analyze(src, section)
            name = f"{label}\\{dest_name(section, i, info['ext'])}"
            for e in info["errors"]:
                out.append(("error", f"{name}: {e} ({os.path.basename(src)})"))
            if info["convert"] and not ffmpeg:
                out.append(("error", f"{name}: needs conversion ({info['fmt']}) but FFmpeg was not found."))
            for w in info["warns"]:
                if "ID3" in w and opts.get("strip"):
                    continue
                out.append(("warn", f"{name}: {w}; enable 'Strip tags' to remove."))
            try:
                total += os.path.getsize(src)
            except OSError:
                pass
    if target and os.path.isdir(target):
        try:
            free = shutil.disk_usage(target).free
            if opts.get("wipe"):
                free += sum(dir_size(Path(target, n)) for n in managed_names())
            if total > free:
                out.append(("error", f"Files need ~{total // 2**20} MB but only {free // 2**20} MB is available."))
        except OSError:
            pass
        stray = stray_root_audio(target)
        if stray:
            what = "will be moved to \\raw" if opts.get("move_stray") else "can shift play/next numbering"
            out.append(("warn", f"{len(stray)} audio file(s) in the card root {what}."))
        if not opts.get("wipe"):
            out.append(("info", "Wipe is off: copy order of existing files is kept, so next/random order may not match names."))
    if plan.get("MP3") and not any(w for w in plan.values()):
        pass
    return out


def managed_names():
    return ["MP3", "ADVERT"] + [f"{n:02d}" for n in range(1, 100)]


def dir_size(path):
    total = 0
    if path.is_dir():
        for p in path.rglob("*"):
            try:
                if p.is_file():
                    total += p.stat().st_size
            except OSError:
                pass
    return total


def stray_root_audio(target):
    try:
        return [p for p in Path(target).iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXT
                and not p.name.startswith("._")]
    except OSError:
        return []


def import_card(target):
    """Read an existing card into a plan (sources point at the card files)."""
    plan = {"MP3": [], "ADVERT": []}
    for name in managed_names():
        d = Path(target, name)
        if d.is_dir():
            files = sorted(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in (".mp3", ".wav"))
            if files or name in plan:
                plan[name] = [str(p) for p in files]
    return plan


def run_ffmpeg(ffmpeg, args):
    r = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error"] + args,
                       capture_output=True, text=True, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "ffmpeg failed")


def build_card(plan, target, opts, log, progress):
    """Write the plan to the target. Runs in a worker thread."""
    target = Path(target)
    ffmpeg = find_ffmpeg()
    strip = opts.get("strip", False)
    plan = {k: list(v) for k, v in plan.items() if v}
    total = sum(len(v) for v in plan.values())
    done = 0
    stage = None
    try:
        # Sources living on the card would be destroyed by the wipe or moved by
        # the stray-file cleanup, so stage them first.
        card_prefix = os.path.normcase(str(target.resolve())) + os.sep
        if opts.get("wipe") or opts.get("move_stray"):
            for section, items in plan.items():
                for i, src in enumerate(items):
                    if os.path.normcase(str(Path(src).resolve())).startswith(card_prefix):
                        stage = stage or tempfile.mkdtemp(prefix="cardstage_")
                        copy = os.path.join(stage, f"{section}_{i}_{os.path.basename(src)}")
                        shutil.copyfile(src, copy)
                        items[i] = copy
            if stage:
                log("Staged card-resident sources to a temp folder.")
        if opts.get("move_stray"):
            stray = stray_root_audio(target)
            if stray:
                raw = target / "raw"
                raw.mkdir(exist_ok=True)
                for p in stray:
                    dest = raw / p.name
                    n = 1
                    while dest.exists():
                        dest = raw / f"{p.stem}_{n}{p.suffix}"
                        n += 1
                    shutil.move(str(p), str(dest))
                    log(f"Moved stray {p.name} -> \\raw")
        if opts.get("wipe"):
            for name in managed_names():
                d = target / name
                if d.is_dir():
                    shutil.rmtree(d)
                    log(f"Cleared \\{name}")
        for section in sorted(plan, key=section_sort_key):
            dest_dir = target / section
            dest_dir.mkdir(exist_ok=True)
            for i, src in enumerate(plan[section], 1):
                info = analyze(src, section)
                dest = dest_dir / dest_name(section, i, info["ext"])
                if info["convert"]:
                    if info["ext"] == ".wav":
                        args = ["-i", src, "-vn", "-ar", "44100", "-c:a", "pcm_s16le", str(dest)]
                    else:
                        args = ["-i", src, "-vn", "-ar", "44100", "-c:a", "libmp3lame", "-b:a", "192k"]
                        if strip:
                            args += ["-map_metadata", "-1", "-write_id3v2", "0", "-write_id3v1", "0"]
                        args.append(str(dest))
                    run_ffmpeg(ffmpeg, args)
                elif strip and info["ext"] == ".mp3":
                    run_ffmpeg(ffmpeg, ["-i", src, "-map", "0:a", "-c", "copy", "-map_metadata", "-1",
                                        "-write_id3v2", "0", "-write_id3v1", "0", str(dest)])
                else:
                    shutil.copyfile(src, dest)
                if not dest.exists() or dest.stat().st_size == 0:
                    raise RuntimeError(f"Write failed: {dest}")
                done += 1
                progress(done, total)
                log(f"\\{section}\\{dest.name}  <-  {os.path.basename(src)}   [{arduino_call(section, i)}]")
        log("Build complete. Eject the card safely before removing it.")
        return True
    except Exception as exc:  # report any failure to the GUI
        log(f"ERROR: {exc}")
        return False
    finally:
        if stage:
            shutil.rmtree(stage, ignore_errors=True)


def self_test():
    tmp = Path(tempfile.mkdtemp(prefix="cardtest_"))
    try:
        src = tmp / "src"
        card = tmp / "card"
        src.mkdir()
        card.mkdir()
        files = []
        for n, rate in enumerate((44100, 22050), 1):
            p = src / f"tone{n}.wav"
            with wave.open(str(p), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(rate)
                w.writeframes(b"\x00\x10" * (rate // 4))
            files.append(str(p))
        (card / "stray.wav").write_bytes(b"x")
        plan = {"MP3": files if find_ffmpeg() else [], "01": files}
        opts = {"wipe": True, "move_stray": True, "strip": False}
        problems = [m for lvl, m in validate(plan, str(card), opts) if lvl == "error"]
        print("validation errors:", problems)
        ok = build_card(plan, str(card), opts, print, lambda d, t: None)
        found = sorted(str(p.relative_to(card)) for p in card.rglob("*") if p.is_file())
        print(found)
        expected = {"01\\001.wav", "01\\002.wav", "raw\\stray.wav"}
        if plan["MP3"]:
            expected |= {"MP3\\0001.mp3", "MP3\\0002.mp3"}
        assert ok and set(found) == expected, "self-test failed"
        print("SELF-TEST OK")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def create_tab(parent):
    """Build the card builder as a frame that can live in a window or notebook."""
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk

    class App(ttk.Frame):
        def __init__(self):
            super().__init__(parent)
            self.plan = {"MP3": [], "ADVERT": []}
            self.sections = ["MP3", "ADVERT"]
            self.current = "MP3"
            self.q = queue.Queue()
            self.busy = False
            self.v_wipe = tk.BooleanVar(value=True)
            self.v_stray = tk.BooleanVar(value=True)
            self.v_strip = tk.BooleanVar(value=False)
            self.v_target = tk.StringVar()
            self._ui()
            self.refresh_drives()
            self.refresh()
            self.after(100, self.poll)

        def _ui(self):
            top = ttk.Frame(self, padding=6)
            top.pack(fill="x")
            ttk.Label(top, text="Card:").pack(side="left")
            self.drive_box = ttk.Combobox(top, width=38, state="readonly")
            self.drive_box.pack(side="left", padx=4)
            self.drive_box.bind("<<ComboboxSelected>>", self.on_drive)
            ttk.Button(top, text="Refresh", command=self.refresh_drives).pack(side="left")
            ttk.Entry(top, textvariable=self.v_target, width=30).pack(side="left", padx=6)
            ttk.Button(top, text="Folder...", command=self.pick_folder).pack(side="left")
            ttk.Button(top, text="Import from card", command=self.do_import).pack(side="left", padx=6)
            ttk.Button(top, text="Rules", command=lambda: messagebox.showinfo("DFPlayer rules", RULES)).pack(side="right")
            self.v_target.trace_add("write", lambda *a: self.refresh())

            main = ttk.PanedWindow(self, orient="horizontal")
            main.pack(fill="both", expand=True, padx=6)
            left = ttk.Frame(main)
            main.add(left, weight=1)
            self.sec_list = tk.Listbox(left, exportselection=False, width=18)
            self.sec_list.pack(fill="both", expand=True)
            self.sec_list.bind("<<ListboxSelect>>", self.on_section)
            ttk.Button(left, text="New folder (01-99)...", command=self.new_folder).pack(fill="x", pady=2)
            ttk.Button(left, text="Delete empty folder", command=self.del_folder).pack(fill="x")
            self.hint = ttk.Label(left, wraplength=190, justify="left", foreground="#444")
            self.hint.pack(fill="x", pady=6)

            right = ttk.Frame(main)
            main.add(right, weight=5)
            cols = ("n", "card", "src", "fmt", "call", "note")
            self.tree = ttk.Treeview(right, columns=cols, show="headings", selectmode="extended", height=14)
            for c, t, w in (("n", "#", 40), ("card", "Card file", 90), ("src", "Source", 280),
                            ("fmt", "Format", 150), ("call", "Arduino call", 150), ("note", "Notes", 200)):
                self.tree.heading(c, text=t)
                self.tree.column(c, width=w, anchor="w")
            sb = ttk.Scrollbar(right, command=self.tree.yview)
            self.tree.configure(yscrollcommand=sb.set)
            self.tree.pack(side="left", fill="both", expand=True)
            sb.pack(side="left", fill="y")

            bar = ttk.Frame(self, padding=6)
            bar.pack(fill="x")
            for text, cmd in (("Add files...", self.add_files), ("Remove", self.remove), ("Move up", lambda: self.move(-1)),
                              ("Move down", lambda: self.move(1)), ("Sort A-Z", self.sort), ("Save plan...", self.save_plan),
                              ("Load plan...", self.load_plan)):
                ttk.Button(bar, text=text, command=cmd).pack(side="left", padx=2)

            opt = ttk.Frame(self, padding=(6, 0))
            opt.pack(fill="x")
            ttk.Checkbutton(opt, text="Wipe managed folders first (recommended)", variable=self.v_wipe, command=self.refresh).pack(side="left")
            ttk.Checkbutton(opt, text="Move stray root audio to \\raw", variable=self.v_stray, command=self.refresh).pack(side="left", padx=10)
            ttk.Checkbutton(opt, text="Strip tags/artwork", variable=self.v_strip, command=self.refresh).pack(side="left")
            self.build_btn = ttk.Button(opt, text="BUILD CARD", command=self.build)
            self.build_btn.pack(side="right")

            self.checks = tk.Text(self, height=8, wrap="word")
            self.checks.pack(fill="x", padx=6, pady=4)
            for tag, color in (("error", "#b00020"), ("warn", "#9a6700"), ("info", "#555555"), ("ok", "#1a7f37")):
                self.checks.tag_configure(tag, foreground=color)
            self.progress = ttk.Progressbar(self)
            self.progress.pack(fill="x", padx=6)
            self.log = tk.Text(self, height=7, wrap="none")
            self.log.pack(fill="both", padx=6, pady=4)

        def opts(self):
            return {"wipe": self.v_wipe.get(), "move_stray": self.v_stray.get(), "strip": self.v_strip.get()}

        def refresh_drives(self):
            self.drives = list_drives()
            self.drive_box["values"] = [f"{r}  {l or '(no label)'}  {fs}  {k}" for r, l, fs, k in self.drives]

        def on_drive(self, _e=None):
            i = self.drive_box.current()
            if i >= 0:
                self.v_target.set(self.drives[i][0])

        def pick_folder(self):
            d = filedialog.askdirectory()
            if d:
                self.v_target.set(d)

        def on_section(self, _e=None):
            sel = self.sec_list.curselection()
            if sel:
                self.current = self.sections[sel[0]]
                self.refresh()

        def new_folder(self):
            n = simpledialog.askinteger("New folder", "Folder number (1-99):", minvalue=1, maxvalue=99, parent=self)
            if n:
                name = f"{n:02d}"
                if name not in self.plan:
                    self.plan[name] = []
                self.current = name
                self.refresh()

        def del_folder(self):
            if is_folder_section(self.current) and not self.plan[self.current]:
                del self.plan[self.current]
                self.current = "MP3"
                self.refresh()

        def add_files(self):
            files = filedialog.askopenfilenames(parent=self, title="Add audio",
                                                filetypes=[("Audio/Video", "*.mp3 *.wav *.wma *.flac *.m4a *.aac *.ogg *.mp4 *.mov"), ("All", "*.*")])
            self.plan[self.current].extend(files)
            self.refresh()

        def selected(self):
            return sorted(int(i) for i in self.tree.selection())

        def remove(self):
            for i in reversed(self.selected()):
                del self.plan[self.current][i]
            self.refresh()

        def move(self, d):
            items = self.plan[self.current]
            sel = self.selected()
            if not sel or sel[0] + d < 0 or sel[-1] + d >= len(items):
                return
            for i in (sel if d < 0 else reversed(sel)):
                items[i], items[i + d] = items[i + d], items[i]
            self.refresh([i + d for i in sel])

        def sort(self):
            self.plan[self.current].sort(key=lambda p: os.path.basename(p).lower())
            self.refresh()

        def save_plan(self):
            f = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("Plan", "*.json")])
            if f:
                Path(f).write_text(json.dumps(self.plan, indent=1), encoding="utf-8")

        def load_plan(self):
            f = filedialog.askopenfilename(filetypes=[("Plan", "*.json")])
            if f:
                self.set_plan(json.loads(Path(f).read_text(encoding="utf-8")))

        def set_plan(self, plan):
            plan.setdefault("MP3", [])
            plan.setdefault("ADVERT", [])
            self.plan = plan
            self.current = "MP3"
            self.refresh()

        def do_import(self):
            t = self.v_target.get()
            if not os.path.isdir(t):
                messagebox.showerror("Import", "Choose a valid card first.")
                return
            self.set_plan(import_card(t))

        def refresh(self, reselect=None):
            self.sections = sorted(self.plan, key=section_sort_key)
            self.sec_list.delete(0, "end")
            for s in self.sections:
                self.sec_list.insert("end", f"\\{s}   ({len(self.plan[s])})")
            if self.current not in self.plan:
                self.current = "MP3"
            self.sec_list.selection_set(self.sections.index(self.current))
            hints = {"MP3": "Files become 0001.mp3, 0002.mp3 ... (mp3 only). Play with playMp3Folder(N).",
                     "ADVERT": "Interrupt sounds 0001.mp3 ... Play with advertise(N)."}
            self.hint.config(text=hints.get(self.current, f"Files become 001.mp3/wav ... Play with playFolder({int(self.current) if self.current.isdigit() else 0}, N)."))
            self.tree.delete(*self.tree.get_children())
            for i, src in enumerate(self.plan[self.current]):
                info = analyze(src, self.current)
                notes = info["errors"] + info["warns"] + (["will convert"] if info["convert"] else [])
                self.tree.insert("", "end", iid=str(i), values=(
                    i + 1, dest_name(self.current, i + 1, info["ext"]), src, info["fmt"],
                    arduino_call(self.current, i + 1), "; ".join(notes)))
            if reselect:
                self.tree.selection_set([str(i) for i in reselect])
            self.show_checks()

        def show_checks(self):
            res = validate(self.plan, self.v_target.get(), self.opts())
            self.checks.config(state="normal")
            self.checks.delete("1.0", "end")
            if not any(l == "error" for l, _ in res):
                self.checks.insert("end", "Ready: no blocking problems.\n", "ok")
            for lvl, msg in res:
                self.checks.insert("end", f"[{lvl.upper()}] {msg}\n", lvl)
            self.checks.config(state="disabled")
            self.has_errors = any(l == "error" for l, _ in res)
            self.has_warns = any(l == "warn" for l, _ in res)

        def build(self):
            if self.busy:
                return
            self.show_checks()
            if self.has_errors:
                messagebox.showerror("Cannot build", "Fix the red errors first.")
                return
            t = self.v_target.get()
            msg = f"Write the plan to {t}?"
            if self.v_wipe.get():
                msg += "\n\nThis DELETES the \\MP3, \\ADVERT and \\01-\\99 folders on the target first."
            if self.has_warns:
                msg += "\n\nThere are warnings; review them before continuing."
            if not messagebox.askyesno("Build card", msg):
                return
            self.busy = True
            self.build_btn.state(["disabled"])
            self.log.delete("1.0", "end")
            plan = {k: list(v) for k, v in self.plan.items()}
            opts = self.opts()
            threading.Thread(target=lambda: self.q.put(("done", build_card(
                plan, t, opts, lambda m: self.q.put(("log", m)), lambda d, n: self.q.put(("prog", (d, n)))))),
                daemon=True).start()

        def poll(self):
            try:
                while True:
                    kind, val = self.q.get_nowait()
                    if kind == "log":
                        self.log.insert("end", val + "\n")
                        self.log.see("end")
                    elif kind == "prog":
                        self.progress.config(maximum=val[1], value=val[0])
                    else:
                        self.busy = False
                        self.build_btn.state(["!disabled"])
                        self.show_checks()
                        (messagebox.showinfo if val else messagebox.showerror)(
                            "Build", "Card built. Eject it safely." if val else "Build failed; see the log.")
            except queue.Empty:
                pass
            self.after(100, self.poll)

    return App()


def confirm_close(tab, root):
    """Refuse to close while a card build is writing; return True if closing is safe."""
    if getattr(tab, "busy", False):
        from tkinter import messagebox
        messagebox.showwarning("Card build running",
                               "A card build is in progress. Wait for it to finish before closing.",
                               parent=root)
        return False
    return True


def run_gui():
    import tkinter as tk
    root = tk.Tk()
    root.title("DFPlayer Card Builder")
    root.geometry("1100x760")
    tab = create_tab(root)
    tab.pack(fill="both", expand=True)
    root.protocol("WM_DELETE_WINDOW", lambda: root.destroy() if confirm_close(tab, root) else None)
    root.mainloop()


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        self_test()
    else:
        run_gui()
