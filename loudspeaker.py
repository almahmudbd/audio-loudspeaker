"""Simple audio loudspeaker GUI: mic -> speaker passthrough with optional recording.

Default system input/output device preselected. Run: python loudspeaker.py
"""
import os
import queue
import wave
import tkinter as tk
from collections import Counter
from contextlib import ExitStack
from datetime import datetime
from math import log10
from pathlib import Path
from time import monotonic
from tkinter import filedialog, font, messagebox, ttk
from uuid import UUID

import numpy as np
import sounddevice as sd

FS = 1024  # frames per block
OS_DEFAULT = (None, "Default by OS")
METER_FLOOR_DB = -60
COLORS = {
    "window": "#0F151D",
    "panel": "#19232F",
    "field": "#111A25",
    "border": "#354455",
    "control": "#263647",
    "hover": "#32485C",
    "text": "#EDF4FA",
    "muted": "#ABBCCB",
    "disabled": "#7E92A4",
    "mint": "#75E2BB",
    "mint_hover": "#9AF1D2",
    "amber": "#FFD185",
    "rose": "#FF9EAA",
    "rose_hover": "#FFBBC3",
}


def configure_appearance(window):
    families = font.families(window)
    family = next((name for name in ("Inter", "Segoe UI") if name in families),
                  font.nametofont("TkDefaultFont", root=window).actual("family"))
    colors = COLORS
    style = ttk.Style(window)
    style.theme_use('clam')
    window.configure(background=colors["window"])
    style.configure(".", font=(family, 11), foreground=colors["text"],
                    background=colors["window"])
    style.configure("Title.TLabel", font=(family, 26, "bold"))
    style.configure("Panel.TFrame", background=colors["panel"], relief='solid',
                    borderwidth=1, bordercolor=colors["border"],
                    lightcolor=colors["border"], darkcolor=colors["border"])
    style.configure("Panel.TLabel", background=colors["panel"])
    style.configure("Heading.Panel.TLabel", font=(family, 12, "bold"))
    style.configure("Detail.Panel.TLabel", font=(family, 10), foreground=colors["muted"])
    style.configure("Clip.Panel.TLabel", font=(family, 10, "bold"), foreground=colors["rose"])
    style.configure("Recording.Panel.TLabel", font=(family, 10, "bold"), foreground=colors["rose"])
    for state, background, foreground in (
        ("Ready", "#233142", colors["muted"]),
        ("Live", "#1B4037", colors["mint"]),
        ("Muted", "#413323", colors["amber"]),
    ):
        style.configure(f"{state}.TLabel", background=background, foreground=foreground,
                        font=(family, 10, "bold"), padding=(12, 5))

    style.configure("TButton", font=(family, 11, "bold"), padding=(14, 7),
                    background=colors["control"], foreground=colors["text"],
                    borderwidth=1, bordercolor=colors["border"],
                    lightcolor=colors["control"], darkcolor=colors["control"],
                    focuscolor=colors["mint"])
    style.map("TButton", background=[('disabled', colors["panel"]), ('active', colors["hover"])],
              foreground=[('disabled', colors["disabled"])],
              bordercolor=[('focus', colors["mint"])])
    style.configure("Monitor.TButton", padding=(16, 11))
    for name, base, hover, ink in (
        ("Start", colors["mint"], colors["mint_hover"], "#102920"),
        ("Stop", colors["rose"], colors["rose_hover"], "#361721"),
    ):
        style.configure(f"{name}.Monitor.TButton", background=base, foreground=ink,
                        bordercolor=base, lightcolor=base, darkcolor=base, focuscolor=ink)
        style.map(f"{name}.Monitor.TButton", background=[('active', hover)],
                  bordercolor=[('focus', ink)])

    for widget in ("TEntry", "TCombobox"):
        style.configure(widget, padding=(10, 7), fieldbackground=colors["field"],
                        foreground=colors["text"], bordercolor=colors["border"],
                        lightcolor=colors["field"], darkcolor=colors["field"],
                        background=colors["control"], arrowcolor=colors["muted"],
                        insertcolor=colors["text"], selectbackground=colors["hover"],
                        selectforeground=colors["text"])
        style.map(widget, fieldbackground=[('disabled', colors["panel"]),
                                           ('readonly', colors["field"])],
                  foreground=[('disabled', colors["muted"])],
                  bordercolor=[('focus', colors["mint"])])
    for option, color in (
        ("background", colors["field"]), ("foreground", colors["text"]),
        ("selectBackground", colors["hover"]), ("selectForeground", colors["text"]),
    ):
        window.option_add(f"*TCombobox*Listbox.{option}", color)
    window.option_add("*TCombobox*Listbox.font", (family, 11))

    style.configure("TCheckbutton", background=colors["panel"], foreground=colors["text"],
                    font=(family, 11, "bold"), indicatorbackground=colors["field"],
                    indicatorforeground=colors["mint"], indicatorcolor=colors["field"],
                    focuscolor=colors["mint"])
    style.map("TCheckbutton", background=[('active', colors["panel"])],
              foreground=[('disabled', colors["muted"])],
              indicatorcolor=[('selected', colors["mint"])])


class LevelMeter(tk.Canvas):
    def __init__(self, parent):
        super().__init__(parent, width=1, height=12, background=COLORS["panel"],
                         highlightthickness=0, borderwidth=0, takefocus=False)
        self.segments = [
            self.create_rectangle(0, 0, 0, 0, fill=COLORS["border"], outline="")
            for _ in range(24)
        ]
        self.filled = 0
        self.bind("<Configure>", self._resize)

    def _resize(self, event):
        step = event.width / len(self.segments)
        for index, segment in enumerate(self.segments):
            self.coords(segment, round(index * step), 0,
                        round((index + 1) * step) - 3, event.height)

    def show(self, db, clipping):
        ratio = max(0, min(1, (db - METER_FLOOR_DB) / -METER_FLOOR_DB))
        filled = len(self.segments) if clipping else round(ratio * len(self.segments))
        if filled == self.filled:
            return
        self.filled = filled
        active_colors = [COLORS["mint"]] * 18 + [COLORS["amber"]] * 4 + [COLORS["rose"]] * 2
        for index, segment in enumerate(self.segments):
            self.itemconfigure(segment, fill=active_colors[index] if index < filled else COLORS["border"])


def documents_path():
    if os.name == 'nt':
        import ctypes

        documents_id = (ctypes.c_ubyte * 16).from_buffer_copy(
            UUID("FDD39AD0-238F-46AF-ADB4-6C85480369C7").bytes_le
        )
        folder = ctypes.c_wchar_p()
        try:
            result = ctypes.windll.shell32.SHGetKnownFolderPath(
                ctypes.byref(documents_id), 0, None, ctypes.byref(folder)
            )
            if result == 0 and folder.value:
                return Path(folder.value)
        finally:
            if folder:
                ctypes.windll.ole32.CoTaskMemFree(folder)
    return Path.home() / "Documents"


def recording_filename():
    return datetime.now().strftime("recording_%Y-%m-%d_%H-%M-%S.wav")


def open_recording_file(folder):
    path = folder / recording_filename()
    stem = path.stem
    suffix = 2
    while True:
        try:
            return path, path.open('xb')
        except FileExistsError:
            path = folder / f"{stem}_{suffix}.wav"
            suffix += 1


def device_list(devices, kind):
    """[(index, label)] for devices with input or output channels."""
    ch = 'max_input_channels' if kind == 'in' else 'max_output_channels'
    options = [(d['index'], f"{d['name']}  ({d['default_samplerate']:.0f}Hz)")
               for d in devices if d[ch] > 0]
    label_counts = Counter(label for _, label in options)
    return [OS_DEFAULT] + [
        (idx, f"{label} [{idx}]" if label_counts[label] > 1 else label)
        for idx, label in options
    ]


def resolve_devices(in_idx, out_idx, host):
    if in_idx is None and out_idx is None and host is None:
        in_idx, out_idx = sd.default.device
    elif in_idx is None or out_idx is None:
        if host is None:
            selected = out_idx if in_idx is None else in_idx
            host = sd.query_devices(selected)['hostapi']
        api = sd.query_hostapis(host)
        if in_idx is None:
            in_idx = api['default_input_device']
        if out_idx is None:
            out_idx = api['default_output_device']
    if in_idx is None or in_idx < 0:
        raise RuntimeError("No available microphone found.")
    if out_idx is None or out_idx < 0:
        raise RuntimeError("No available speaker found.")
    return in_idx, out_idx


def pick_rate(in_idx, out_idx, extra_settings=None):
    """Input default rate, else fall back to something the pair likely shares."""
    for sr in (int(sd.query_devices(in_idx)['default_samplerate']), 48000, 44100):
        try:
            sd.check_input_settings(in_idx, samplerate=sr, channels=1,
                                    extra_settings=extra_settings)
            sd.check_output_settings(out_idx, samplerate=sr, channels=1,
                                     extra_settings=extra_settings)
            return sr
        except Exception:
            continue
    raise RuntimeError("No common sample rate between selected devices")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Loudspeaker")
        self.resizable(True, False)
        configure_appearance(self)
        self.stream = None
        self.wav = None
        self.recording_files = ExitStack()
        self.recording_path = None
        self.q = queue.Queue()
        self.poll_id = None
        self.muted = False
        self.mic_peak = 0.0
        self.display_peak = 0.0
        self.clip_until = 0.0

        self.wasapi_host = next(
            (idx for idx, api in enumerate(sd.query_hostapis())
             if api['name'] == 'Windows WASAPI'),
            None,
        )
        devices = sd.query_devices()
        if self.wasapi_host is not None:
            # WASAPI lists active Windows endpoints, one per physical route.
            devices = [d for d in devices if d['hostapi'] == self.wasapi_host]
        self.ins = device_list(devices, 'in')
        self.outs = device_list(devices, 'out')

        self.default_recording_folder = documents_path() / "Music"
        self.rec_var = tk.BooleanVar(value=False)
        self.folder_var = tk.StringVar(value=str(self.default_recording_folder))
        self.live_status = tk.StringVar(value="Ready")
        self.level_text = tk.StringVar(value="—")
        self.status = tk.StringVar()
        self.recording_status = tk.StringVar()
        self.filename_caption = tk.StringVar()
        self.filename_var = tk.StringVar()

        content = ttk.Frame(self, padding=(24, 20))
        content.pack(fill='both', expand=True)
        header = ttk.Frame(content)
        header.pack(fill='x', pady=(0, 14))
        ttk.Label(header, text="Loudspeaker", style="Title.TLabel").pack(side='left')
        self.state_label = ttk.Label(header, textvariable=self.live_status, style="Ready.TLabel")
        self.state_label.pack(side='right')

        self._build_live_panel(content)
        self._build_device_panel(content)
        self._build_recording_panel(content)
        self.folder_var.trace_add("write", self._preview_recording_filename)
        self.rec_var.trace_add("write", self._preview_recording_filename)
        self._preview_recording_filename()
        self.minsize(round(self.winfo_fpixels("4.6i")), 1)
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _build_live_panel(self, parent):
        panel = ttk.Frame(parent, style="Panel.TFrame", padding=(16, 12))
        panel.pack(fill='x', pady=(0, 12))
        panel.columnconfigure(0, weight=3)
        panel.columnconfigure(1, weight=2)
        ttk.Label(panel, text="Microphone level", style="Heading.Panel.TLabel").grid(
            row=0, column=0, sticky='w',
        )
        self.level_label = ttk.Label(panel, textvariable=self.level_text, style="Detail.Panel.TLabel")
        self.level_label.grid(row=0, column=1, sticky='e')
        self.level_meter = LevelMeter(panel)
        self.level_meter.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(8, 12))
        self.btn = ttk.Button(panel, text="Start audio", command=self.toggle,
                              style="Start.Monitor.TButton")
        self.btn.grid(row=2, column=0, sticky='ew', padx=(0, 8))
        self.mute_button = ttk.Button(panel, text="Mute speaker", command=self._toggle_mute,
                                      style="Monitor.TButton", state='disabled')
        self.mute_button.grid(row=2, column=1, sticky='ew')
        ttk.Label(panel, width=1, textvariable=self.status, style="Detail.Panel.TLabel").grid(
            row=3, column=0, columnspan=2, sticky='ew', pady=(6, 0),
        )

    def _build_device_panel(self, parent):
        panel = ttk.Frame(parent, style="Panel.TFrame", padding=(16, 12))
        panel.pack(fill='x', pady=(0, 12))
        panel.columnconfigure(1, weight=1)
        ttk.Label(panel, text="Audio devices", style="Heading.Panel.TLabel").grid(
            row=0, column=0, columnspan=2, sticky='w', pady=(0, 8),
        )
        ttk.Label(panel, text="Microphone", style="Panel.TLabel").grid(
            row=1, column=0, sticky='w', padx=(0, 16),
        )
        self.in_box = ttk.Combobox(panel, state='readonly', width=46,
                                   values=[label for _, label in self.ins])
        self.in_box.current(0)
        self.in_box.grid(row=1, column=1, sticky='ew')
        ttk.Label(panel, text="Speaker", style="Panel.TLabel").grid(
            row=2, column=0, sticky='w', padx=(0, 16), pady=(8, 0),
        )
        self.out_box = ttk.Combobox(panel, state='readonly', width=46,
                                    values=[label for _, label in self.outs])
        self.out_box.current(0)
        self.out_box.grid(row=2, column=1, sticky='ew', pady=(8, 0))

    def _build_recording_panel(self, parent):
        panel = ttk.Frame(parent, style="Panel.TFrame", padding=(16, 12))
        panel.pack(fill='x')
        panel.columnconfigure(0, weight=1)
        self.record_toggle = ttk.Checkbutton(panel, text="Record WAV", variable=self.rec_var)
        self.record_toggle.grid(row=0, column=0, sticky='w')
        ttk.Label(panel, textvariable=self.recording_status, style="Recording.Panel.TLabel").grid(
            row=0, column=1, sticky='e',
        )
        self.folder_entry = ttk.Entry(panel, textvariable=self.folder_var, width=46,
                                      state='readonly', exportselection=False)
        self.folder_entry.grid(row=1, column=0, sticky='ew', padx=(0, 8), pady=(8, 0))
        self.folder_button = ttk.Button(panel, text="Choose folder…", command=self._choose_folder)
        self.folder_button.grid(row=1, column=1, sticky='ew', pady=(8, 0))

        filename_row = tk.Frame(panel, background=COLORS["panel"])
        filename_row.grid(row=2, column=0, columnspan=2, sticky='ew', pady=(8, 0))
        filename_row.columnconfigure(1, weight=1)
        ttk.Label(filename_row, textvariable=self.filename_caption, width=12,
                  style="Detail.Panel.TLabel").grid(row=0, column=0, sticky='w')
        self.filename_entry = ttk.Entry(filename_row, textvariable=self.filename_var,
                                        state='readonly', width=1, exportselection=False)
        self.filename_entry.grid(row=0, column=1, sticky='ew', padx=(8, 0))

    def _show_recording_filename(self, caption, name):
        self.filename_caption.set(caption)
        self.filename_var.set(name)
        self.filename_entry.xview_moveto(1)

    def _preview_recording_filename(self, *_):
        if self.stream is None:
            self._show_recording_filename("File preview", recording_filename())

    def _choose_folder(self):
        folder = Path(self.folder_var.get())
        if not folder.is_dir():
            folder = self.default_recording_folder.parent
        selected = filedialog.askdirectory(
            parent=self,
            title="Choose recording folder",
            initialdir=str(folder),
            mustexist=True,
        )
        if selected:
            self.folder_var.set(str(Path(selected)))

    def _show_live_state(self):
        active = self.stream is not None
        if self.muted:
            state, style = "Speaker muted", "Muted.TLabel"
        elif active:
            state, style = "Live", "Live.TLabel"
        else:
            state, style = "Ready", "Ready.TLabel"
        self.live_status.set(state)
        self.state_label.configure(style=style)
        self.mute_button.configure(text="Unmute speaker" if self.muted else "Mute speaker",
                                   state='normal' if active else 'disabled')

    def _set_stream_controls(self):
        active = self.stream is not None
        self.btn.configure(text="Stop audio" if active else "Start audio",
                           style="Stop.Monitor.TButton" if active else "Start.Monitor.TButton")
        self.in_box.configure(state='disabled' if active else 'readonly')
        self.out_box.configure(state='disabled' if active else 'readonly')
        self.record_toggle.configure(state='disabled' if active else 'normal')
        self.folder_button.configure(state='disabled' if active else 'normal')
        self._show_live_state()

    def _toggle_mute(self):
        if self.stream is not None:
            self.muted = not self.muted
            self._show_live_state()

    def toggle(self):
        self.stop() if self.stream else self.start()

    def _open_recording(self, sr):
        folder = Path(self.folder_var.get())
        if folder == self.default_recording_folder:
            folder.mkdir(parents=True, exist_ok=True)
        path, file = open_recording_file(folder)
        self.recording_files.enter_context(file)
        self.wav = self.recording_files.enter_context(wave.open(file, 'wb'))
        self.wav.setnchannels(1)
        self.wav.setsampwidth(2)
        self.wav.setframerate(sr)
        return path

    def start(self):
        try:
            in_dev, out_dev = resolve_devices(
                self.ins[self.in_box.current()][0], self.outs[self.out_box.current()][0],
                self.wasapi_host,
            )
            extra_settings = (
                sd.WasapiSettings(auto_convert=True) if self.wasapi_host is not None else None
            )
            sr = pick_rate(in_dev, out_dev, extra_settings)
        except Exception as e:
            messagebox.showerror("Device error", str(e))
            return

        def callback(indata, outdata, frames, time, status):
            if status:
                self.q.put(str(status))
            if self.muted:
                outdata.fill(0)
            else:
                outdata[:] = indata
            if frames:
                self.mic_peak = max(float(indata.max()), -float(indata.min()))
                if self.mic_peak >= 0.999:
                    self.clip_until = monotonic() + 0.9
            if self.wav:
                self.wav.writeframesraw((indata * 32767).astype(np.int16).tobytes())

        try:
            self.stream = sd.Stream(device=(in_dev, out_dev), samplerate=sr, channels=1,
                                    blocksize=FS, callback=callback,
                                    extra_settings=extra_settings)
        except Exception as e:
            messagebox.showerror("Cannot start audio", str(e))
            return

        if self.rec_var.get():
            try:
                self.recording_path = self._open_recording(sr)
            except (OSError, ValueError, wave.Error) as e:
                self._teardown()
                messagebox.showerror("Cannot write file", str(e))
                return

        try:
            self.stream.start()
        except Exception as e:
            self._teardown()
            messagebox.showerror("Cannot start audio", str(e))
            return

        self._set_stream_controls()
        self.recording_status.set("Recording" if self.recording_path else "")
        if self.recording_path:
            self._show_recording_filename("WAV file", self.recording_path.name)
        self.status.set(f"{sr:,} Hz")
        self._poll()

    def stop(self):
        recorded = self.recording_path
        try:
            self._teardown()
        except (sd.PortAudioError, OSError, wave.Error) as error:
            self.status.set("Could not finish the audio session")
            messagebox.showerror("Audio session error", str(error), parent=self)
        else:
            if recorded:
                self._show_recording_filename("Saved file", recorded.name)
            self.status.set("")
        finally:
            self._set_stream_controls()
            self._show_level()
            self.recording_status.set("")

    def _teardown(self):
        if self.poll_id is not None:
            self.after_cancel(self.poll_id)
            self.poll_id = None
        try:
            if self.stream:
                try:
                    self.stream.stop()
                finally:
                    self.stream.close()
        finally:
            self.stream = None
            self.wav = None
            self.recording_path = None
            self.muted = False
            self.mic_peak = 0.0
            self.display_peak = 0.0
            self.clip_until = 0.0
            while not self.q.empty():
                self.q.get_nowait()
            self.recording_files.close()

    def _show_level(self):
        self.display_peak = max(self.mic_peak, self.display_peak * 0.76)
        db = 20 * log10(max(self.display_peak, 0.000001))
        clipping = monotonic() < self.clip_until
        if clipping:
            level = "Clipping"
        elif self.stream is None:
            level = "—"
        elif db <= METER_FLOOR_DB:
            level = "No signal"
        else:
            level = f"{db:.0f} dBFS"
        self.level_text.set(level)
        self.level_label.configure(style="Clip.Panel.TLabel" if clipping else "Detail.Panel.TLabel")
        self.level_meter.show(db, clipping)

    def _poll(self):
        self.poll_id = None
        while not self.q.empty():
            self.status.set(self.q.get())
        if self.stream:
            self._show_level()
            self.poll_id = self.after(50, self._poll)

    def _close(self):
        self._teardown()
        self.destroy()


if __name__ == "__main__":
    App().mainloop()
