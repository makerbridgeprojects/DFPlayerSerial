#!/usr/bin/env python3
"""DFPlayer Studio: Card Builder, Audio Extractor and README in one window."""

import sys
import tkinter as tk
from pathlib import Path
from tkinter import ttk

import CardBuilder
import SerialTab
import VideoAudioEditor

HERE = Path(__file__).resolve().parent


def fill_readme(text_widget, markdown):
    """Show README.md with light formatting (headings, code, bullets)."""
    text_widget.configure(state="normal", font=("Segoe UI", 10), wrap="word", padx=14, pady=10)
    text_widget.tag_configure("h1", font=("Segoe UI", 18, "bold"), spacing3=8)
    text_widget.tag_configure("h2", font=("Segoe UI", 14, "bold"), spacing1=10, spacing3=4)
    text_widget.tag_configure("h3", font=("Segoe UI", 11, "bold"), spacing1=8, spacing3=2)
    text_widget.tag_configure("code", font=("Consolas", 10), background="#f0f0f0")
    text_widget.tag_configure("bullet", lmargin1=18, lmargin2=34)
    in_code = False
    for line in markdown.splitlines():
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            text_widget.insert("end", line + "\n", "code")
        elif line.startswith("### "):
            text_widget.insert("end", line[4:] + "\n", "h3")
        elif line.startswith("## "):
            text_widget.insert("end", line[3:] + "\n", "h2")
        elif line.startswith("# "):
            text_widget.insert("end", line[2:] + "\n", "h1")
        elif line.lstrip().startswith(("- ", "* ")):
            text_widget.insert("end", "\u2022 " + line.lstrip()[2:].replace("`", "") + "\n", "bullet")
        else:
            text_widget.insert("end", line.replace("`", "") + "\n")
    text_widget.configure(state="disabled")


def build_readme_tab(parent):
    frame = ttk.Frame(parent)
    text = tk.Text(frame, borderwidth=0)
    scroll = ttk.Scrollbar(frame, command=text.yview)
    text.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    text.pack(side="left", fill="both", expand=True)
    readme = HERE / "README.md"
    if readme.is_file():
        content = readme.read_text(encoding="utf-8", errors="replace")
    else:
        content = "# README\n\nREADME.md was not found next to this program.\n\n" + CardBuilder.RULES
    fill_readme(text, content)
    return frame


def main():
    video = next((Path(a) for a in sys.argv[1:] if not a.startswith("-")), None)
    root = tk.Tk()
    root.title("DFPlayer Studio")
    root.geometry("1120x860")
    root.minsize(900, 700)

    notebook = ttk.Notebook(root)
    notebook.pack(fill="both", expand=True)

    builder = CardBuilder.create_tab(notebook)
    notebook.add(builder, text="Card Builder")

    extractor_frame = ttk.Frame(notebook)
    notebook.add(extractor_frame, text="Audio Extractor")
    extractor = VideoAudioEditor.VideoAudioEditor(extractor_frame, video, embedded=True)

    serial_tab = SerialTab.create_tab(notebook)
    notebook.add(serial_tab, text="Player Control")

    ir_troubleshooter = SerialTab.create_ir_tab(notebook, serial_tab)
    notebook.add(ir_troubleshooter, text="IR Troubleshooter")

    notebook.add(build_readme_tab(notebook), text="README")
    if video:
        notebook.select(extractor_frame)

    def close():
        if not CardBuilder.confirm_close(builder, root):
            return
        extractor.shutdown()
        serial_tab.shutdown()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
