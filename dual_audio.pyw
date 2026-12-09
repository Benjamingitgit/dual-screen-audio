"""
Dual Screen Audio
-----------------
Plays everything from your main audio device (the Windows default, where the
game plays) on as many other output devices as you like (other screens, USB
headsets, Bluetooth headphones...), each with its own volume bar.

How it works: the main device's output is recorded ("loopback") and played on
every extra device. Windows applies the main device's volume to what gets
recorded, so the app undoes that first. That way each bar only changes its
own device.
"""

import ctypes
import json
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

import numpy as np
import pyaudiowpatch as pa
from pycaw.pycaw import AudioUtilities

if getattr(sys, "frozen", False):                 # built .exe (PyInstaller)
    HERE = os.path.dirname(sys.executable)
    ICON = os.path.join(getattr(sys, "_MEIPASS", HERE), "icon.ico")
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
    ICON = os.path.join(HERE, "icon.ico")
SETTINGS = os.path.join(HERE, "dual_audio_settings.json")

BLOCK = 480                # frames per callback (10 ms @ 48 kHz)
PRIME_FRAMES = 1440        # buffer this much before (re)starting playback (~30 ms)
MAX_FRAMES = 4800          # never let a copy lag more than ~100 ms
WHEEL_STEP = 0.02          # 2% per mouse-wheel notch
DEVICE_POLL_S = 3.0        # how often to look for plugged/unplugged devices

BG = "#0c0c0e"
CARD = "#16161a"
TRACK = "#24242a"
FILL = "#a3172c"
FILL_HI = "#d42a42"
TEXT = "#e8e6e3"
DIM = "#8a8790"
WARN = "#e6c13a"


# --------------------------------------------------------------------------- #
# Windows endpoint helpers
# --------------------------------------------------------------------------- #
def _active_render_devices():
    out = []
    for d in AudioUtilities.GetAllDevices():
        state = getattr(d.state, "name", str(d.state))
        if state.endswith("Active") and str(d.id).startswith("{0.0.0."):
            out.append(d)
    return out


def active_output_names():
    try:
        return frozenset(d.FriendlyName for d in _active_render_devices())
    except Exception:
        return frozenset()


def find_endpoint(name):
    """Return pycaw IAudioEndpointVolume for the active output with this name."""
    try:
        for d in _active_render_devices():
            if d.FriendlyName == name:
                return d.EndpointVolume
    except Exception:
        pass
    return None


# --------------------------------------------------------------------------- #
# Audio: one loopback input -> many outputs
# --------------------------------------------------------------------------- #
class Output:
    def __init__(self, p, dev, in_ch, in_rate, router):
        self.p, self.dev, self.router = p, dev, router
        self.in_ch, self.in_rate = in_ch, in_rate
        self.out_ch = max(1, min(int(dev["maxOutputChannels"]), in_ch))
        self.out_rate = int(dev["defaultSampleRate"])
        self.lock = threading.Lock()
        self.buf = np.zeros((0, self.out_ch), np.float32)
        self.priming = True
        self.peak = 0.0
        self.stream = None

    def _convert(self, x):
        # channels
        if x.shape[1] != self.out_ch:
            if self.out_ch == 1:
                x = x.mean(axis=1, keepdims=True)
            else:
                y = np.zeros((x.shape[0], self.out_ch), np.float32)
                n = min(x.shape[1], self.out_ch)
                y[:, :n] = x[:, :n]
                if x.shape[1] == 1:
                    y[:, :] = x
                x = y
        # sample rate (simple linear resample; only used when rates differ)
        if self.in_rate != self.out_rate and len(x):
            n_out = max(1, int(round(len(x) * self.out_rate / self.in_rate)))
            t_in = np.arange(len(x))
            t_out = np.linspace(0, len(x) - 1, n_out)
            x = np.stack([np.interp(t_out, t_in, x[:, c]) for c in range(x.shape[1])],
                         axis=1).astype(np.float32)
        return x

    def push(self, x):
        x = self._convert(x)
        with self.lock:
            self.buf = np.concatenate((self.buf, x))
            if len(self.buf) > MAX_FRAMES:           # keep latency bounded
                self.buf = self.buf[-PRIME_FRAMES:]

    def _cb(self, data, frames, info, status):
        out = np.zeros((frames, self.out_ch), np.float32)
        with self.lock:
            if self.priming and len(self.buf) >= PRIME_FRAMES:
                self.priming = False
            if not self.priming:
                n = min(frames, len(self.buf))
                out[:n] = self.buf[:n]
                self.buf = self.buf[n:]
                if n < frames:                        # ran dry -> re-prime
                    self.priming = True
        out *= self.router.gain
        np.clip(out, -1.0, 1.0, out=out)
        if frames:
            self.peak = max(self.peak, float(np.abs(out).max()))
        return (out.tobytes(), pa.paContinue)

    def start(self):
        self.stream = self.p.open(
            format=pa.paFloat32, channels=self.out_ch, rate=self.out_rate,
            output=True, output_device_index=self.dev["index"],
            frames_per_buffer=BLOCK, stream_callback=self._cb)

    def healthy(self):
        try:
            return bool(self.stream and self.stream.is_active())
        except Exception:
            return False

    def stop(self):
        try:
            if self.stream:
                self.stream.stop_stream()
                self.stream.close()
        except Exception:
            pass
        self.stream = None

    def take_peak(self):
        v, self.peak = self.peak, 0.0
        return v


class Router:
    def __init__(self, p, loopback, devices):
        self.p, self.lb = p, loopback
        self.in_ch = int(loopback["maxInputChannels"])
        self.in_rate = int(loopback["defaultSampleRate"])
        self.gain = 1.0          # set from UI thread (undoes main device's volume)
        self.peak_in = 0.0
        self.outputs = {}        # device name -> Output
        self.failed = {}         # device name -> error text
        self.instream = None
        self._devices = devices

    def _in_cb(self, data, frames, info, status):
        x = np.frombuffer(data, np.float32).reshape(-1, self.in_ch)
        if len(x):
            self.peak_in = max(self.peak_in, float(np.abs(x).max()))
        for o in list(self.outputs.values()):
            o.push(x)
        return (None, pa.paContinue)

    def start(self):
        for dev in self._devices:
            o = Output(self.p, dev, self.in_ch, self.in_rate, self)
            try:
                o.start()
                self.outputs[dev["name"]] = o
            except Exception as e:                    # one bad device shouldn't kill the rest
                o.stop()
                self.failed[dev["name"]] = str(e)
        self.instream = self.p.open(
            format=pa.paFloat32, channels=self.in_ch, rate=self.in_rate,
            input=True, input_device_index=self.lb["index"],
            frames_per_buffer=BLOCK, stream_callback=self._in_cb)

    def healthy(self):
        try:
            if not (self.instream and self.instream.is_active()):
                return False
        except Exception:
            return False
        return all(o.healthy() for o in self.outputs.values())

    def stop(self):
        try:
            if self.instream:
                self.instream.stop_stream()
                self.instream.close()
        except Exception:
            pass
        self.instream = None
        for o in self.outputs.values():
            o.stop()

    def take_peaks(self):
        a, self.peak_in = self.peak_in, 0.0
        return a, {n: o.take_peak() for n, o in self.outputs.items()}


# --------------------------------------------------------------------------- #
# Fader widget: click / drag / mouse-wheel, with a live level meter
# --------------------------------------------------------------------------- #
class Fader(tk.Canvas):
    W, H = 120, 300
    PAD_T, PAD_B = 46, 16

    def __init__(self, master, on_change):
        super().__init__(master, width=self.W, height=self.H, bg=CARD,
                         highlightthickness=0, cursor="hand2")
        self.on_change = on_change
        self.value = 0.5
        self.level = 0.0
        self.hover = False
        self.bind("<Button-1>", self._mouse)
        self.bind("<B1-Motion>", self._mouse)
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.draw()

    def _set_hover(self, h):
        self.hover = h
        self.draw()

    def _y_to_val(self, y):
        top, bot = self.PAD_T, self.H - self.PAD_B
        return min(1.0, max(0.0, (bot - y) / (bot - top)))

    def _mouse(self, e):
        self.set(self._y_to_val(e.y), user=True)

    def _wheel(self, e):
        self.set(self.value + WHEEL_STEP * (e.delta / 120), user=True)

    def set(self, v, user=False):
        v = min(1.0, max(0.0, round(v, 3)))
        if abs(v - self.value) < 1e-4:
            return
        self.value = v
        self.draw()
        if user:
            self.on_change(v)

    def set_level(self, lvl):
        if abs(lvl - self.level) < 1e-3:
            return
        self.level = lvl
        self.draw()

    def draw(self):
        self.delete("all")
        top, bot = self.PAD_T, self.H - self.PAD_B
        self.create_text(self.W / 2, 22, text=f"{round(self.value * 100)}%",
                         fill=TEXT, font=("Segoe UI Semibold", 18))
        x0, x1 = 30, 62
        self.create_rectangle(x0, top, x1, bot, fill=TRACK, outline="")
        fy = bot - (bot - top) * self.value
        self.create_rectangle(x0, fy, x1, bot, fill=FILL_HI if self.hover else FILL,
                              outline="")
        self.create_rectangle(x0 - 6, fy - 3, x1 + 6, fy + 3, fill=TEXT, outline="")
        mx0, mx1 = 76, 90
        segs = 24
        seg_h = (bot - top) / segs
        lit = int(round(self.level * segs))
        for i in range(segs):
            y1 = bot - i * seg_h
            y0 = y1 - seg_h + 2
            frac = i / segs
            if i < lit:
                col = "#3ecf6e" if frac < 0.65 else (WARN if frac < 0.85 else "#e5484d")
            else:
                col = "#1e1e23"
            self.create_rectangle(mx0, y0, mx1, y1, fill=col, outline="")


def peak_to_meter(peak):
    if peak <= 1e-5:
        return 0.0
    db = 20 * np.log10(peak)
    return float(min(1.0, max(0.0, (db + 60) / 60)))


# --------------------------------------------------------------------------- #
# App
# --------------------------------------------------------------------------- #
class Slot:
    """One device card: slot 0 is the main device, the rest are copies."""

    def __init__(self, name):
        self.name = name
        self.ep = None
        self.last_user = 0.0
        self.meter = 0.0
        self.combo = None
        self.fader = None
        self.note = None


class App:
    def __init__(self, root):
        self.root = root
        self.p = None
        self.router = None
        self.next_retry = 0.0
        self.next_device_poll = time.time() + DEVICE_POLL_S
        self.known_devices = active_output_names()
        self.outputs, self.loopbacks, self.names = {}, {}, []
        self.default_name = ""

        s = self._load_settings()
        copies = s.get("copies")
        if copies is None:                            # old settings format
            copies = [s["dst"]] if s.get("dst") else []
        self.slots = [Slot(s.get("src"))] + [Slot(n) for n in copies]

        root.title("Dual Screen Audio")
        root.configure(bg=BG)
        root.resizable(False, False)
        if os.path.exists(ICON):
            try:
                root.iconbitmap(default=ICON)
            except Exception:
                pass

        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TCombobox", fieldbackground=TRACK, background=TRACK,
                        foreground=TEXT, arrowcolor=TEXT, bordercolor=TRACK)
        style.map("TCombobox", fieldbackground=[("readonly", TRACK)],
                  foreground=[("readonly", TEXT)])
        root.option_add("*TCombobox*Listbox.background", TRACK)
        root.option_add("*TCombobox*Listbox.foreground", TEXT)

        head = tk.Frame(root, bg=BG)
        head.pack(fill="x", padx=18, pady=(14, 4))
        tk.Label(head, text="DUAL SCREEN AUDIO", bg=BG, fg=TEXT,
                 font=("Segoe UI Black", 14)).pack(side="left")
        self._flat_button(head, "↻", self.refresh, size=13).pack(side="right")

        self.body = tk.Frame(root, bg=BG)
        self.body.pack(padx=12, pady=6, anchor="w")

        self.status = tk.Label(root, text="", bg=BG, fg=DIM, font=("Segoe UI", 9),
                               wraplength=700, justify="left")
        self.status.pack(fill="x", padx=18, pady=(2, 12))

        root.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()
        self.tick()

    @staticmethod
    def _flat_button(parent, text, cmd, size=11, bg=BG):
        return tk.Button(parent, text=text, command=cmd, bg=bg, fg=DIM, bd=0,
                         activebackground=bg, activeforeground=TEXT, relief="flat",
                         font=("Segoe UI", size), cursor="hand2")

    # ---- settings ----
    def _load_settings(self):
        try:
            with open(SETTINGS, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_settings(self):
        try:
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump({"src": self.slots[0].name,
                           "copies": [s.name for s in self.slots[1:]]}, f, indent=1)
        except Exception:
            pass

    # ---- cards ----
    def build_cards(self):
        for w in self.body.winfo_children():
            w.destroy()
        for i, slot in enumerate(self.slots):
            card = tk.Frame(self.body, bg=CARD, padx=14, pady=12)
            card.pack(side="left", padx=6, anchor="n")
            top = tk.Frame(card, bg=CARD)
            top.pack(fill="x")
            tk.Label(top, text="MAIN" if i == 0 else f"COPY {i}", bg=CARD, fg=TEXT,
                     font=("Segoe UI Black", 12)).pack(side="left")
            if i > 0:
                self._flat_button(top, "✕", lambda s=slot: self.remove_slot(s),
                                  size=10, bg=CARD).pack(side="right")
            tk.Label(card, text="game plays here (Windows default)" if i == 0
                     else "plays the same sound", bg=CARD, fg=DIM,
                     font=("Segoe UI", 9)).pack(anchor="w")
            cb = ttk.Combobox(card, state="readonly", width=28, values=self.names)
            cb.set(slot.name or "")
            cb.pack(pady=(8, 6))
            cb.bind("<<ComboboxSelected>>",
                    lambda e, s=slot, c=cb: self.choose_device(s, c.get()))
            slot.combo = cb
            slot.fader = Fader(card, lambda v, s=slot: self.user_volume(s, v))
            slot.fader.pack()
            slot.note = tk.Label(card, text="", bg=CARD, fg=WARN, font=("Segoe UI", 8),
                                 wraplength=220, justify="left")
            slot.note.pack(anchor="w")

        add = tk.Frame(self.body, bg=BG)
        add.pack(side="left", padx=6, fill="y")
        btn = tk.Button(add, text="＋\nADD\nDEVICE", command=self.add_slot, bg=CARD,
                        fg=DIM, bd=0, relief="flat", activebackground=TRACK,
                        activeforeground=TEXT, font=("Segoe UI Black", 10),
                        cursor="hand2", width=8)
        btn.pack(fill="y", expand=True)

    def add_slot(self):
        used = {s.name for s in self.slots}
        free = [n for n in self.names if n not in used]
        self.slots.append(Slot(free[0] if free else None))
        self._save_settings()
        self.build_cards()
        self.restart()

    def remove_slot(self, slot):
        self.slots.remove(slot)
        self._save_settings()
        self.build_cards()
        self.restart()

    def choose_device(self, slot, name):
        slot.name = name
        self._save_settings()
        self.restart()

    # ---- devices ----
    def refresh(self):
        self.stop_router()
        if self.p:
            try:
                self.p.terminate()
            except Exception:
                pass
        self.p = pa.PyAudio()
        wasapi = self.p.get_host_api_info_by_type(pa.paWASAPI)
        self.outputs, self.loopbacks = {}, {}
        for d in self.p.get_device_info_generator_by_host_api(host_api_index=wasapi["index"]):
            if d.get("isLoopbackDevice"):
                self.loopbacks[d["name"].replace(" [Loopback]", "")] = d
            elif d["maxOutputChannels"] > 0:
                self.outputs[d["name"]] = d
        self.names = list(self.outputs)
        try:
            self.default_name = self.p.get_device_info_by_index(
                wasapi["defaultOutputDevice"])["name"]
        except Exception:
            self.default_name = self.names[0] if self.names else ""
        self.known_devices = active_output_names()

        main = self.slots[0]
        if main.name not in self.names:
            main.name = self.default_name
        if len(self.slots) == 1:                      # first run: add one copy
            others = [n for n in self.names if n != main.name]
            if others:
                self.slots.append(Slot(others[0]))
        self.build_cards()
        self.restart()

    def stop_router(self):
        if self.router:
            self.router.stop()
            self.router = None

    def restart(self):
        self.stop_router()
        for slot in self.slots:
            slot.ep = find_endpoint(slot.name) if slot.name else None
            if slot.ep and slot.fader:
                try:
                    slot.fader.set(slot.ep.GetMasterVolumeLevelScalar())
                except Exception:
                    pass
            if slot.note:
                slot.note.config(text="")

        main = self.slots[0]
        targets, seen = [], {main.name}
        for slot in self.slots[1:]:
            if not slot.name:
                slot.note.config(text="Pick a device from the list. Plugged something "
                                      "in? Press ↻ first.")
                continue
            if slot.name in seen:
                slot.note.config(text="Already used in another card - pick a different device.")
                continue
            if slot.name not in self.outputs:
                slot.note.config(text="Not connected right now.")
                continue
            seen.add(slot.name)
            targets.append(self.outputs[slot.name])

        if main.name not in self.loopbacks:
            self.set_status("Can't find the main device - is it on? Press ↻ to rescan.",
                            warn=True)
            return
        if not targets:
            self.set_status("Add a device to copy the sound to (＋ ADD DEVICE).")
            return
        try:
            self.router = Router(self.p, self.loopbacks[main.name], targets)
            self.update_gain()
            self.router.start()
        except Exception as e:
            self.stop_router()
            self.set_status(f"Couldn't start audio: {e}. Retrying…", warn=True)
            self.next_retry = time.time() + 3
            return

        for slot in self.slots[1:]:
            if slot.name in self.router.failed:
                slot.note.config(text="Couldn't open this device (in use by another "
                                      "app in exclusive mode?).")
        n = len(self.router.outputs)
        msg = (f"Running - copying to {n} device{'s' if n != 1 else ''}. "
               "Drag, click or scroll the bars to change volume.")
        warn = False
        if main.name != self.default_name:
            msg += ("  ⚠ MAIN isn't the Windows default output - the game has to "
                    "play on MAIN for this to work.")
            warn = True
        self.set_status(msg, warn=warn)

    def set_status(self, text, warn=False):
        self.status.config(text=text, fg=WARN if warn else DIM)

    # ---- volume ----
    def user_volume(self, slot, v):
        slot.last_user = time.time()
        if slot.ep:
            try:
                slot.ep.SetMasterVolumeLevelScalar(float(v), None)
                if v > 0 and slot.ep.GetMute():
                    slot.ep.SetMute(0, None)
            except Exception:
                pass
        if slot is self.slots[0]:
            self.update_gain()

    def update_gain(self):
        """Undo the main device's Windows volume so the copies don't follow it."""
        if not self.router:
            return
        ep = self.slots[0].ep
        if not ep:
            self.router.gain = 1.0
            return
        try:
            if ep.GetMute():
                self.router.gain = 0.0          # loopback is silent anyway when muted
            else:
                db = ep.GetMasterVolumeLevel()
                self.router.gain = float(min(10 ** (-db / 20), 10 ** (80 / 20)))
        except Exception:
            self.router.gain = 1.0

    @staticmethod
    def amp(ep):
        if not ep:
            return 1.0
        try:
            if ep.GetMute():
                return 0.0
            return 10 ** (ep.GetMasterVolumeLevel() / 20)
        except Exception:
            return 1.0

    # ---- loop ----
    def tick(self):
        now = time.time()
        for slot in self.slots:                       # follow Windows volume changes
            if slot.ep and slot.fader and now - slot.last_user > 0.4:
                try:
                    slot.fader.set(slot.ep.GetMasterVolumeLevelScalar())
                except Exception:
                    pass
        self.update_gain()

        peaks = {}
        if self.router:
            pin, pouts = self.router.take_peaks()
            peaks[id(self.slots[0])] = pin
            for slot in self.slots[1:]:
                if slot.name in pouts:
                    peaks[id(slot)] = pouts[slot.name] * self.amp(slot.ep)
            if not self.router.healthy():
                self.stop_router()
                self.set_status("A device went away (screen asleep / unplugged?). "
                                "Reconnecting…", warn=True)
                self.next_retry = now + 2
        elif self.next_retry and now >= self.next_retry:
            self.next_retry = 0.0
            self.refresh()

        if now >= self.next_device_poll:              # something plugged in / out?
            self.next_device_poll = now + DEVICE_POLL_S
            current = active_output_names()
            if current and current != self.known_devices:
                self.refresh()

        for slot in self.slots:
            if not slot.fader:
                continue
            target = peak_to_meter(peaks.get(id(slot), 0.0))
            slot.meter = target if target > slot.meter else max(target, slot.meter - 0.04)
            slot.fader.set_level(slot.meter)
        self.root.after(40, self.tick)

    def close(self):
        self.stop_router()
        try:
            self.p.terminate()
        except Exception:
            pass
        self.root.destroy()


if __name__ == "__main__":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    try:
        # Own taskbar identity, so Windows shows our icon instead of Python's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "DualScreenAudio.App")
    except Exception:
        pass
    root = tk.Tk()
    App(root)
    root.mainloop()
