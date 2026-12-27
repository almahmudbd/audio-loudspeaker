# Audio Loudspeaker

A lightweight desktop GUI application built with Python and Tkinter that routes microphone input directly to a selected speaker/output device in real time, with optional WAV recording.

## Features

- **Real-time Mic-to-Speaker Passthrough:** Low-latency audio monitoring using `sounddevice` and `numpy`.
- **Device Selection:** Supports OS default devices or manual selection of input/output audio devices.
- **Live Level Meter & Clipping Indicator:** 24-segment dB meter with clip warning.
- **Mute & Status Controls:** Quick toggle between Ready, Live, and Muted states.
- **Optional Recording:** Save audio directly to a `.wav` file.

## Run from Source

```bash
pip install numpy sounddevice
python loudspeaker.py
```

## Build Executable (Windows)

Build the standalone `AudioLoudspeaker.exe` using PyInstaller and the included spec file:

```bash
pip install pyinstaller
pyinstaller AudioLoudspeaker.spec
```

The output executable will be generated at `dist/AudioLoudspeaker.exe`.
