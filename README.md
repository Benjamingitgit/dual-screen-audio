# Dual Screen Audio

Play your PC's sound on **two (or more) output devices at the same time** on Windows,
with a separate volume bar for each one. Built for playing horror games with two
people, each with headphones plugged into their own monitor's AUX jack, but it works
with any output: monitors (HDMI/DisplayPort), USB headsets, Bluetooth headphones,
speakers…

![icon](icon.png)

## Features

- Copies everything playing on your **main** device (the Windows default) to any number of extra devices
- One volume bar per device: click, drag or **scroll the mouse wheel** on it
- Live level meter next to each bar
- The bars are the real Windows volumes, so keyboard volume keys still work
- Turning down the main device doesn't turn down the copies
- Reconnects by itself when a screen sleeps or a device is plugged in or out
- Remembers which devices you picked

## Setup

1. Install [Python 3](https://www.python.org/downloads/) (3.10+)
2. Install the dependencies:
   ```powershell
   python -m pip install -r requirements.txt
   ```
3. Double-click **`build.bat`**. It builds **`Dual Screen Audio.exe`**, a standalone
   app with its own taskbar icon. Run that, or make a desktop shortcut to it.

   (Or skip building and run **`Start Dual Audio.bat`**. That works too, but the
   taskbar shows the Python icon.)

## Usage

- **MAIN** must be your Windows default output, because that's where games play.
- Press **＋ ADD DEVICE** to add another output and pick it from the list. Press **✕** to remove one.
- Press **↻** to rescan devices.

## Notes

- The copies are about 30 ms behind the main device. You won't notice that with
  separate headphones, but you may hear a slight echo from speakers in the same room.
- If you **mute** the main device in Windows, the copies go silent too. Use the
  volume bar instead.

## How it works

It records the main device's output using WASAPI loopback (via
[PyAudioWPatch](https://github.com/s0d3s/PyAudioWPatch)) and plays it on each
extra device. Windows applies the main device's volume to what gets recorded, so
the app undoes that gain first. That keeps every volume bar independent.
