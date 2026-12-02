#!/usr/bin/env python3
"""Small FFmpeg-backed GUI for extracting and trimming audio from video files."""

from __future__ import annotations

import argparse
import array
import json
import math
import os
from pathlib import Path
import queue
import shutil
import subprocess
import tempfile
import threading
import wave
import tkinter as tk
from tkinter import filedialog, messagebox, ttk


APP_TITLE = "Video Audio Segment Editor"
WAVEFORM_BARS = 1400
PCM_RATE = 44100
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
VIDEO_TYPES = (
    ("Video files", "*.mov *.mp4 *.m4v *.mkv *.avi *.webm *.wmv"),
    ("All files", "*.*"),
)


class MediaError(Exception):
    """Raised when FFmpeg tools cannot inspect, decode, or export media."""


def find_tool(name: str) -> str | None:
    """Find an FFmpeg executable on PATH or in a standard WinGet install."""
    executable = name + (".exe" if os.name == "nt" else "")
    found = shutil.which(executable)
    if found:
        return found

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        packages = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        for package in packages.glob("Gyan.FFmpeg*"):
            matches = sorted(package.glob(f"ffmpeg-*/bin/{executable}"))
            if matches:
                return str(matches[-1])
    return None


def run_process(args: list[str], timeout: int | None = None) -> subprocess.CompletedProcess[str]:
    """Run a media command without opening a console window on Windows."""
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            creationflags=NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MediaError(str(exc)) from exc
    return result


def probe_media(ffprobe: str, media_path: Path) -> dict:
    result = run_process(
        [
            ffprobe,
            "-v",
            "error",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(media_path),
        ],
        timeout=60,
    )
    if result.returncode:
        raise MediaError(result.stderr.strip() or "FFprobe could not read this file.")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise MediaError("FFprobe returned invalid media information.") from exc


def extract_pcm(ffmpeg: str, media_path: Path, stream_index: int, wav_path: Path) -> tuple[str, int]:
    """Decode one audio stream to editable PCM, accepting FFmpeg partial recovery."""
    result = run_process(
        [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "warning",
            "-y",
            "-err_detect",
            "ignore_err",
            "-i",
            str(media_path),
            "-map",
            f"0:{stream_index}",
            "-vn",
            "-sn",
            "-dn",
            "-ac",
            "2",
            "-ar",
            str(PCM_RATE),
            "-c:a",
            "pcm_s16le",
            str(wav_path),
        ],
        timeout=600,
    )
    if not wav_path.is_file() or wav_path.stat().st_size <= 44:
        message = result.stderr.strip() or "No decodable audio was found."
        raise MediaError(message[-3000:])
    if result.returncode and "Error" not in result.stderr:
        raise MediaError(result.stderr.strip()[-3000:] or "Audio decoding failed.")
    return result.stderr.strip(), result.returncode


def wav_duration(wav_path: Path) -> float:
    with wave.open(str(wav_path), "rb") as audio:
        if audio.getframerate() <= 0:
            raise MediaError("The decoded WAV has an invalid sample rate.")
        return audio.getnframes() / audio.getframerate()


def waveform_peaks(wav_path: Path, bar_count: int = WAVEFORM_BARS) -> list[float]:
    """Read PCM in bounded chunks and calculate one peak level per display bar."""
    with wave.open(str(wav_path), "rb") as audio:
        total_frames = audio.getnframes()
        channels = audio.getnchannels()
        frame_width = audio.getsampwidth()
        if frame_width != 2 or channels < 1:
            raise MediaError("Waveform display expects 16-bit PCM audio.")
        count = min(bar_count, max(1, total_frames))
        peaks: list[float] = []
        for index in range(count):
            first = (index * total_frames) // count
            last = ((index + 1) * total_frames) // count
            audio.setpos(first)
            samples = array.array("h")
            samples.frombytes(audio.readframes(max(1, last - first)))
            if not samples:
                peaks.append(0.0)
            else:
                peak = max(abs(min(samples)), abs(max(samples)))
                peaks.append(peak / 32768.0)
    return peaks


def self_test(sample_path: Path) -> int:
    """Exercise probe, damaged-stream recovery, trim, and MP3 export."""
    ffmpeg, ffprobe = find_tool("ffmpeg"), find_tool("ffprobe")
    if not ffmpeg or not ffprobe:
        print("ERROR: FFmpeg and FFprobe are required.")
        return 2
    if not sample_path.is_file():
        print(f"ERROR: sample not found: {sample_path}")
        return 2

    with tempfile.TemporaryDirectory(prefix="video-audio-editor-test-") as work:
        work_dir = Path(work)
        metadata = probe_media(ffprobe, sample_path)
        audio_streams = [stream for stream in metadata.get("streams", []) if stream.get("codec_type") == "audio"]
        if not audio_streams:
            print("ERROR: no audio streams found.")
            return 1
        decoded_path = work_dir / "decoded.wav"
        warnings, _ = extract_pcm(ffmpeg, sample_path, int(audio_streams[0]["index"]), decoded_path)
        duration = wav_duration(decoded_path)
        if duration <= 0:
            print("ERROR: no recoverable audio.")
            return 1

        clip_duration = min(0.20, duration)
        clip_start = max(0.0, duration - clip_duration)
        output_path = work_dir / "sample-segment.mp3"
        result = run_process(
            [
                ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-loglevel",
                "error",
                "-y",
                "-ss",
                f"{clip_start:.6f}",
                "-i",
                str(decoded_path),
                "-t",
                f"{clip_duration:.6f}",
                "-c:a",
                "libmp3lame",
                "-b:a",
                "128k",
                "-metadata",
                "title=Sample recovered segment",
                str(output_path),
            ],
            timeout=60,
        )
        if result.returncode or not output_path.is_file() or output_path.stat().st_size == 0:
            print(f"ERROR: sample MP3 export failed: {result.stderr.strip()}")
            return 1
        exported = probe_media(ffprobe, output_path)
        print(f"Sample: {sample_path}")
        print(f"Audio streams: {len(audio_streams)}")
        print(f"Recoverable decoded audio: {duration:.3f} seconds")
        print(f"Test MP3 export: {output_path.stat().st_size} bytes")
        if warnings:
            print("FFmpeg reported source decode warnings (partial recovery is available):")
            print(warnings[-1200:])
        container_duration = float(metadata.get("format", {}).get("duration", 0) or 0)
        if container_duration > duration + 0.25:
            print(
                f"WARNING: recovered audio is shorter than the video by "
                f"{container_duration - duration:.3f} seconds; source audio may be damaged/truncated."
            )
        else:
            print("Audio duration matches the source video; no truncation detected.")
        return 0


class VideoAudioEditor:
    def __init__(self, root: tk.Misc, initial_path: Path | None = None, embedded: bool = False) -> None:
        # When embedded in a notebook tab, the parent owns the window, so skip
        # window-level setup and let the host call shutdown() on exit.
        self.root = root
        self.embedded = embedded
        if not embedded:
            self.root.title(APP_TITLE)
            self.root.geometry("1020x790")
            self.root.minsize(850, 680)

        self.ffmpeg = find_tool("ffmpeg")
        self.ffprobe = find_tool("ffprobe")
        self.ffplay = find_tool("ffplay")
        self.source_path: Path | None = None
        self.wav_path: Path | None = None
        self.work_dir: Path | None = None
        self.audio_streams: list[dict] = []
        self.wave_peaks: list[float] = []
        self.recoverable_duration = 0.0
        self.container_duration = 0.0
        self.decode_warning = ""
        self.worker_queue: queue.Queue | None = None
        self.player_process: subprocess.Popen | None = None
        self.drag_start: float | None = None
        self.selection_start = 0.0
        self.selection_end = 0.0
        self.busy = False

        self.source_var = tk.StringVar()
        self.stream_var = tk.StringVar()
        self.status_var = tk.StringVar(value="Choose a video to extract its audio.")
        self.duration_var = tk.StringVar(value="No audio loaded.")
        self.start_var = tk.StringVar(value="0.000")
        self.end_var = tk.StringVar(value="0.000")
        self.output_name_var = tk.StringVar(value="audio_segment.mp3")
        self.format_var = tk.StringVar(value="MP3")
        self.bitrate_var = tk.StringVar(value="192k")
        self.title_var = tk.StringVar()
        self.artist_var = tk.StringVar()
        self.album_var = tk.StringVar()
        self.gain_var = tk.StringVar(value="0")
        self.fade_in_var = tk.StringVar(value="0")
        self.fade_out_var = tk.StringVar(value="0")
        self.cleanup_var = tk.BooleanVar(value=False)

        self._build_ui()
        self._set_busy(False)
        if not embedded:
            self.root.protocol("WM_DELETE_WINDOW", self._close)

        if not self.ffmpeg or not self.ffprobe:
            self.status_var.set("FFmpeg/FFprobe not found. Install FFmpeg and restart this app.")
            self.load_button.configure(state="disabled")
        if initial_path and initial_path.is_file() and self.ffmpeg and self.ffprobe:
            self.source_var.set(str(initial_path))
            self.root.after(150, self._probe_source)

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(4, weight=1)

        ttk.Label(outer, text="Video file").grid(row=0, column=0, sticky="w")
        source_row = ttk.Frame(outer)
        source_row.grid(row=1, column=0, sticky="ew", pady=(3, 10))
        source_row.columnconfigure(0, weight=1)
        ttk.Entry(source_row, textvariable=self.source_var).grid(row=0, column=0, sticky="ew")
        ttk.Button(source_row, text="Browse…", command=self._browse_source).grid(row=0, column=1, padx=(6, 0))
        self.probe_button = ttk.Button(source_row, text="Inspect", command=self._probe_source)
        self.probe_button.grid(row=0, column=2, padx=(6, 0))

        controls = ttk.Frame(outer)
        controls.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(controls, text="Audio stream:").pack(side="left")
        self.stream_combo = ttk.Combobox(controls, textvariable=self.stream_var, state="readonly", width=45)
        self.stream_combo.pack(side="left", padx=6)
        self.load_button = ttk.Button(controls, text="Extract audio", command=self._extract_audio)
        self.load_button.pack(side="left")
        ttk.Label(controls, textvariable=self.duration_var).pack(side="right", padx=(8, 0))

        ttk.Label(
            outer,
            text="Drag across the waveform to select a segment. You can also edit the start/end times below.",
        ).grid(row=3, column=0, sticky="w", pady=(0, 4))

        waveform_frame = ttk.Frame(outer)
        waveform_frame.grid(row=4, column=0, sticky="nsew")
        waveform_frame.rowconfigure(0, weight=1)
        waveform_frame.columnconfigure(0, weight=1)
        self.wave_canvas = tk.Canvas(
            waveform_frame,
            background="#101820",
            highlightthickness=1,
            highlightbackground="#52616b",
            height=230,
        )
        self.wave_canvas.grid(row=0, column=0, sticky="nsew")
        self.wave_canvas.bind("<Configure>", lambda _event: self._draw_waveform())
        self.wave_canvas.bind("<Button-1>", self._wave_click)
        self.wave_canvas.bind("<B1-Motion>", self._wave_drag)
        self.wave_canvas.bind("<ButtonRelease-1>", self._wave_release)

        edit_row = ttk.Frame(outer)
        edit_row.grid(row=5, column=0, sticky="ew", pady=(8, 0))
        ttk.Label(edit_row, text="Start (seconds):").pack(side="left")
        start_entry = ttk.Entry(edit_row, textvariable=self.start_var, width=11)
        start_entry.pack(side="left", padx=(4, 12))
        start_entry.bind("<Return>", self._time_entry_changed)
        ttk.Label(edit_row, text="End (seconds):").pack(side="left")
        end_entry = ttk.Entry(edit_row, textvariable=self.end_var, width=11)
        end_entry.pack(side="left", padx=4)
        end_entry.bind("<Return>", self._time_entry_changed)
        ttk.Button(edit_row, text="Preview selection", command=self._preview).pack(side="left", padx=(8, 4))
        ttk.Button(edit_row, text="Stop preview", command=self._stop_preview).pack(side="left")

        settings = ttk.LabelFrame(outer, text="Export and cleanup", padding=8)
        settings.grid(row=6, column=0, sticky="ew", pady=(12, 0))
        for column in (1, 3, 5, 7):
            settings.columnconfigure(column, weight=1)

        ttk.Label(settings, text="File name:").grid(row=0, column=0, sticky="w")
        ttk.Entry(settings, textvariable=self.output_name_var, width=28).grid(row=0, column=1, sticky="ew", padx=(4, 12))
        ttk.Label(settings, text="Format:").grid(row=0, column=2, sticky="w")
        format_combo = ttk.Combobox(settings, textvariable=self.format_var, values=("MP3", "WAV"), state="readonly", width=7)
        format_combo.grid(row=0, column=3, sticky="w", padx=(4, 12))
        ttk.Label(settings, text="MP3 bitrate:").grid(row=0, column=4, sticky="w")
        ttk.Combobox(settings, textvariable=self.bitrate_var, values=("128k", "192k", "256k", "320k"), state="readonly", width=8).grid(row=0, column=5, sticky="w", padx=(4, 12))
        ttk.Checkbutton(settings, text="Speech cleanup (100 Hz high-pass + light denoise)", variable=self.cleanup_var).grid(row=0, column=6, columnspan=2, sticky="w")

        ttk.Label(settings, text="Title:").grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(settings, textvariable=self.title_var).grid(row=1, column=1, sticky="ew", padx=(4, 12), pady=(8, 0))
        ttk.Label(settings, text="Artist:").grid(row=1, column=2, sticky="w", pady=(8, 0))
        ttk.Entry(settings, textvariable=self.artist_var).grid(row=1, column=3, sticky="ew", padx=(4, 12), pady=(8, 0))
        ttk.Label(settings, text="Album:").grid(row=1, column=4, sticky="w", pady=(8, 0))
        ttk.Entry(settings, textvariable=self.album_var).grid(row=1, column=5, sticky="ew", padx=(4, 12), pady=(8, 0))

        ttk.Label(settings, text="Gain (dB):").grid(row=2, column=0, sticky="w", pady=(8, 0))
        ttk.Entry(settings, textvariable=self.gain_var, width=8).grid(row=2, column=1, sticky="w", padx=(4, 12), pady=(8, 0))
        ttk.Label(settings, text="Fade in (ms):").grid(row=2, column=2, sticky="w", pady=(8, 0))
        ttk.Entry(settings, textvariable=self.fade_in_var, width=8).grid(row=2, column=3, sticky="w", padx=(4, 12), pady=(8, 0))
        ttk.Label(settings, text="Fade out (ms):").grid(row=2, column=4, sticky="w", pady=(8, 0))
        ttk.Entry(settings, textvariable=self.fade_out_var, width=8).grid(row=2, column=5, sticky="w", padx=(4, 12), pady=(8, 0))
        self.export_button = ttk.Button(settings, text="Export selected segment…", command=self._export)
        self.export_button.grid(row=2, column=6, columnspan=2, sticky="e", pady=(8, 0))

        status_row = ttk.Frame(outer)
        status_row.grid(row=7, column=0, sticky="ew", pady=(10, 0))
        status_row.columnconfigure(0, weight=1)
        ttk.Label(status_row, textvariable=self.status_var, wraplength=800).grid(row=0, column=0, sticky="w")
        self.progress = ttk.Progressbar(status_row, mode="indeterminate", length=150)
        self.progress.grid(row=0, column=1, sticky="e", padx=(8, 0))

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        for name in ("probe_button", "load_button", "export_button"):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.configure(state=state)
        if busy:
            self.progress.start(12)
        else:
            self.progress.stop()

    def _worker(self, task, callback) -> None:
        if self.busy:
            return
        self._set_busy(True)
        self.worker_queue = queue.Queue(maxsize=1)

        def run() -> None:
            try:
                result = task()
                error = None
            except Exception as exc:  # Present worker failures in the GUI.
                result, error = None, str(exc)
            self.worker_queue.put((callback, result, error))

        threading.Thread(target=run, daemon=True).start()
        self.root.after(50, self._poll_worker)

    def _poll_worker(self) -> None:
        if self.worker_queue is None:
            return
        try:
            callback, result, error = self.worker_queue.get_nowait()
        except queue.Empty:
            self.root.after(50, self._poll_worker)
            return
        self.worker_queue = None
        self._finish_worker(callback, result, error)

    def _finish_worker(self, callback, result, error: str | None) -> None:
        self._set_busy(False)
        callback(result, error)

    def _browse_source(self) -> None:
        path = filedialog.askopenfilename(title="Open video", filetypes=VIDEO_TYPES)
        if path:
            self.source_var.set(path)
            self._probe_source()

    def _probe_source(self) -> None:
        if self.busy:
            return
        path_text = self.source_var.get().strip().strip('"')
        media_path = Path(path_text)
        if not media_path.is_file():
            messagebox.showerror(APP_TITLE, "Select an existing video or audio file.")
            return
        if not self.ffprobe:
            messagebox.showerror(APP_TITLE, "FFprobe was not found. Install FFmpeg and restart the app.")
            return
        self.source_path = media_path
        self.status_var.set("Inspecting media streams…")

        def task():
            info = probe_media(self.ffprobe, media_path)
            streams = [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]
            return info, streams

        self._worker(task, self._probe_finished)

    def _probe_finished(self, result, error: str | None) -> None:
        if error:
            self.status_var.set("Could not inspect media.")
            messagebox.showerror(APP_TITLE, error)
            return
        info, streams = result
        if not streams:
            self.status_var.set("No audio streams found.")
            messagebox.showerror(APP_TITLE, "This file has no audio stream.")
            return
        self.audio_streams = streams
        descriptions = []
        for position, stream in enumerate(streams, 1):
            codec = stream.get("codec_name", "unknown")
            channels = stream.get("channels", "?")
            rate = stream.get("sample_rate", "?")
            lang = stream.get("tags", {}).get("language", "und")
            descriptions.append(f"{position}: {codec}, {channels} ch, {rate} Hz, {lang}")
        self.stream_combo.configure(values=descriptions)
        self.stream_combo.current(0)
        try:
            self.container_duration = float(info.get("format", {}).get("duration", 0) or 0)
        except (TypeError, ValueError):
            self.container_duration = 0
        self.status_var.set(f"Found {len(streams)} audio stream(s). Choose a stream and extract it.")

    def _extract_audio(self) -> None:
        if self.busy:
            return
        if not self.source_path or not self.audio_streams:
            self._probe_source()
            return
        if not self.ffmpeg:
            messagebox.showerror(APP_TITLE, "FFmpeg was not found. Install FFmpeg and restart the app.")
            return

        stream_position = self.stream_combo.current()
        if stream_position < 0:
            messagebox.showerror(APP_TITLE, "Select an audio stream first.")
            return
        stream = self.audio_streams[stream_position]
        stream_index = int(stream["index"])
        source = self.source_path
        work_dir = Path(tempfile.mkdtemp(prefix="video-audio-editor-"))
        wav_path = work_dir / "decoded_audio.wav"
        self.status_var.set("Decoding audio to editable PCM. Damaged streams may recover only partially…")

        def task():
            try:
                warning, return_code = extract_pcm(self.ffmpeg, source, stream_index, wav_path)
                duration = wav_duration(wav_path)
                peaks = waveform_peaks(wav_path)
            except Exception:
                shutil.rmtree(work_dir, ignore_errors=True)
                raise
            return work_dir, wav_path, duration, warning, return_code, peaks

        self._worker(task, self._extract_finished)

    def _extract_finished(self, result, error: str | None) -> None:
        if error:
            self.status_var.set("Audio extraction failed.")
            messagebox.showerror(APP_TITLE, error)
            return
        work_dir, wav_path, duration, warning, return_code, peaks = result
        if self.work_dir and self.work_dir.exists():
            shutil.rmtree(self.work_dir, ignore_errors=True)
        self.work_dir = work_dir
        self.wav_path = wav_path
        self.recoverable_duration = duration
        self.decode_warning = warning
        self.wave_peaks = peaks
        self.selection_start = 0.0
        self.selection_end = duration
        self.start_var.set("0.000")
        self.end_var.set(f"{duration:.3f}")
        self.duration_var.set(f"Usable decoded audio: {duration:.3f} s")
        self._draw_waveform()

        if self.source_path:
            self.output_name_var.set(f"{self.source_path.stem}_segment.mp3")
            self.title_var.set(f"{self.source_path.stem} audio segment")
        if self.container_duration > duration + 0.25 or return_code:
            loss = max(0.0, self.container_duration - duration)
            self.status_var.set(
                f"WARNING: decoded {duration:.3f} s from a {self.container_duration:.3f} s file "
                f"({loss:.3f} s unavailable). See FFmpeg warnings before using the clip."
            )
            messagebox.showwarning(
                APP_TITLE,
                "The source audio appears damaged or truncated.\n"
                f"FFmpeg recovered {duration:.3f} seconds"
                + (f" from {self.container_duration:.3f} seconds." if self.container_duration else ".")
                + "\nSelect and preview only the recovered segment; it may not contain the complete speech.",
            )
        elif warning:
            self.status_var.set(f"Audio decoded ({duration:.3f} s) with FFmpeg warnings; preview before export.")
        else:
            self.status_var.set(f"Audio decoded successfully ({duration:.3f} s).")

    def _canvas_time(self, x: float) -> float:
        width = max(1, self.wave_canvas.winfo_width())
        return min(self.recoverable_duration, max(0.0, x / width * self.recoverable_duration))

    def _draw_waveform(self) -> None:
        if not hasattr(self, "wave_canvas"):
            return
        canvas = self.wave_canvas
        canvas.delete("all")
        width = max(1, canvas.winfo_width())
        height = max(1, canvas.winfo_height())
        mid = height // 2
        canvas.create_line(0, mid, width, mid, fill="#50616e")
        if not self.wave_peaks or self.recoverable_duration <= 0:
            canvas.create_text(width // 2, mid, text="Load a video and extract its audio to see the waveform", fill="#c6d1d8")
            return

        start_x = self.selection_start / self.recoverable_duration * width
        end_x = self.selection_end / self.recoverable_duration * width
        canvas.create_rectangle(start_x, 0, end_x, height, fill="#244b65", outline="")
        step = width / len(self.wave_peaks)
        for index, peak in enumerate(self.wave_peaks):
            x = int(index * step)
            amp = max(1, int(peak * (height * 0.44)))
            canvas.create_line(x, mid - amp, x, mid + amp, fill="#63d2b1", width=1)
        canvas.create_line(start_x, 0, start_x, height, fill="#ffe082", width=2)
        canvas.create_line(end_x, 0, end_x, height, fill="#ff8a80", width=2)
        canvas.create_text(8, 8, anchor="nw", text="0 s", fill="#c6d1d8")
        canvas.create_text(width - 8, 8, anchor="ne", text=f"{self.recoverable_duration:.2f} s", fill="#c6d1d8")

    def _set_selection(self, start: float, end: float) -> None:
        start = min(self.recoverable_duration, max(0.0, start))
        end = min(self.recoverable_duration, max(0.0, end))
        self.selection_start, self.selection_end = min(start, end), max(start, end)
        self.start_var.set(f"{self.selection_start:.3f}")
        self.end_var.set(f"{self.selection_end:.3f}")
        self._draw_waveform()

    def _wave_click(self, event) -> None:
        self.drag_start = self._canvas_time(event.x)
        self._set_selection(self.drag_start, self.drag_start)

    def _wave_drag(self, event) -> None:
        if self.drag_start is not None:
            self._set_selection(self.drag_start, self._canvas_time(event.x))

    def _wave_release(self, _event) -> None:
        self.drag_start = None

    def _time_entry_changed(self, _event=None) -> None:
        try:
            start = float(self.start_var.get())
            end = float(self.end_var.get())
            if not math.isfinite(start) or not math.isfinite(end) or end <= start:
                raise ValueError
            self._set_selection(start, end)
        except ValueError:
            messagebox.showerror(APP_TITLE, "Enter valid times with end greater than start.")

    def _selection(self) -> tuple[float, float]:
        try:
            start = float(self.start_var.get())
            end = float(self.end_var.get())
        except ValueError as exc:
            raise MediaError("Start and end must be valid times in seconds.") from exc
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
            raise MediaError("End time must be greater than the non-negative start time.")
        if end > self.recoverable_duration + 0.001:
            raise MediaError(f"End time exceeds the recoverable audio duration ({self.recoverable_duration:.3f} seconds).")
        return start, min(end, self.recoverable_duration)

    def _preview(self) -> None:
        if not self.wav_path or not self.wav_path.is_file():
            messagebox.showinfo(APP_TITLE, "Extract audio before previewing.")
            return
        if not self.ffplay:
            messagebox.showerror(APP_TITLE, "FFplay was not found. The selection can still be exported.")
            return
        try:
            start, end = self._selection()
        except MediaError as exc:
            messagebox.showerror(APP_TITLE, str(exc))
            return
        self._stop_preview()
        args = [
            self.ffplay,
            "-nodisp",
            "-autoexit",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{start:.6f}",
            "-t",
            f"{end - start:.6f}",
            str(self.wav_path),
        ]
        try:
            self.player_process = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW,
            )
            self.status_var.set(f"Previewing {start:.3f}–{end:.3f} seconds…")
            self.root.after(250, self._poll_preview)
        except OSError as exc:
            messagebox.showerror(APP_TITLE, f"Could not start FFplay: {exc}")

    def _poll_preview(self) -> None:
        if self.player_process and self.player_process.poll() is None:
            self.root.after(250, self._poll_preview)
        else:
            self.player_process = None

    def _stop_preview(self) -> None:
        if self.player_process and self.player_process.poll() is None:
            self.player_process.terminate()
        self.player_process = None

    def _export(self) -> None:
        if not self.wav_path or not self.wav_path.is_file():
            messagebox.showinfo(APP_TITLE, "Extract audio before exporting a segment.")
            return
        try:
            start, end = self._selection()
            gain = float(self.gain_var.get())
            fade_in_ms = float(self.fade_in_var.get())
            fade_out_ms = float(self.fade_out_var.get())
            if not all(math.isfinite(x) for x in (gain, fade_in_ms, fade_out_ms)):
                raise ValueError
            if fade_in_ms < 0 or fade_out_ms < 0:
                raise ValueError
        except (MediaError, ValueError) as exc:
            messagebox.showerror(APP_TITLE, str(exc) or "Gain and fade values must be non-negative numbers.")
            return

        extension = ".mp3" if self.format_var.get().upper() == "MP3" else ".wav"
        filename = self.output_name_var.get().strip() or f"{self.source_path.stem if self.source_path else 'audio'}_segment{extension}"
        if not filename.lower().endswith((".mp3", ".wav")):
            filename += extension
        default_dir = self.source_path.parent if self.source_path else Path.home()
        output_text = filedialog.asksaveasfilename(
            title="Export audio segment",
            initialdir=str(default_dir),
            initialfile=filename,
            defaultextension=extension,
            filetypes=(("MP3 audio", "*.mp3"), ("WAV audio", "*.wav")),
        )
        if not output_text:
            return
        output_path = Path(output_text)
        if output_path.exists() and not messagebox.askyesno(APP_TITLE, f"Replace existing file?\n{output_path}"):
            return
        if not self.ffmpeg:
            messagebox.showerror(APP_TITLE, "FFmpeg was not found.")
            return

        duration = end - start
        filters = [f"volume={gain:.2f}dB"]
        if self.cleanup_var.get():
            filters.extend(("highpass=f=100", "afftdn=nr=12:nf=-40"))
        fade_in = min(fade_in_ms / 1000.0, duration / 2)
        fade_out = min(fade_out_ms / 1000.0, duration / 2)
        if fade_in > 0:
            filters.append(f"afade=t=in:st=0:d={fade_in:.6f}")
        if fade_out > 0:
            filters.append(f"afade=t=out:st={duration - fade_out:.6f}:d={fade_out:.6f}")
        args = [
            self.ffmpeg,
            "-hide_banner",
            "-nostdin",
            "-loglevel",
            "warning",
            "-y",
            "-ss",
            f"{start:.6f}",
            "-i",
            str(self.wav_path),
            "-t",
            f"{duration:.6f}",
            "-af",
            ",".join(filters),
            "-metadata",
            f"title={self.title_var.get().strip() or output_path.stem}",
            "-metadata",
            f"artist={self.artist_var.get().strip()}",
            "-metadata",
            f"album={self.album_var.get().strip()}",
            "-metadata",
            f"comment=Segment {start:.3f}-{end:.3f}s from {self.source_path.name if self.source_path else 'audio'}",
        ]
        if output_path.suffix.lower() == ".mp3":
            bitrate = self.bitrate_var.get()
            if bitrate not in ("128k", "192k", "256k", "320k"):
                messagebox.showerror(APP_TITLE, "Choose a supported MP3 bitrate.")
                return
            args.extend(("-c:a", "libmp3lame", "-b:a", bitrate))
        else:
            args.extend(("-c:a", "pcm_s16le"))
        args.append(str(output_path))
        self.status_var.set(f"Exporting {duration:.3f}-second segment…")

        def task():
            result = run_process(args, timeout=600)
            if result.returncode or not output_path.is_file() or output_path.stat().st_size == 0:
                raise MediaError(result.stderr.strip()[-3000:] or "FFmpeg could not create the output file.")
            return output_path, duration, result.stderr.strip()

        self._worker(task, self._export_finished)

    def _export_finished(self, result, error: str | None) -> None:
        if error:
            self.status_var.set("Export failed.")
            messagebox.showerror(APP_TITLE, error)
            return
        output_path, duration, warning = result
        self.status_var.set(f"Exported {duration:.3f} seconds to {output_path}")
        message = f"Saved {duration:.3f} seconds:\n{output_path}"
        if self.decode_warning:
            message += "\n\nNote: the source audio had decode warnings; preview this segment carefully."
        if warning:
            message += "\n\nFFmpeg warning:\n" + warning[-800:]
        messagebox.showinfo(APP_TITLE, message)

    def shutdown(self) -> None:
        """Stop preview playback and delete temporary decoded audio."""
        self._stop_preview()
        if self.work_dir and self.work_dir.exists():
            shutil.rmtree(self.work_dir, ignore_errors=True)

    def _close(self) -> None:
        self.shutdown()
        self.root.destroy()


def main() -> int:
    parser = argparse.ArgumentParser(description=APP_TITLE)
    parser.add_argument("--self-test", metavar="VIDEO", type=Path, help="decode the video and test MP3 segment export without opening the GUI")
    parser.add_argument("video", nargs="?", type=Path, help="optional video to inspect on startup")
    args = parser.parse_args()

    if args.self_test:
        return self_test(args.self_test)

    if not find_tool("ffmpeg") or not find_tool("ffprobe"):
        print("FFmpeg/FFprobe are required. Install FFmpeg and then launch this app again.")
    root = tk.Tk()
    VideoAudioEditor(root, args.video)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
