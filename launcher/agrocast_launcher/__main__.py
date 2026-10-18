"""Agrocast Live (the drone PC program): double-click, and the drone video goes live.

The first time, the downloaded setup file also installs itself with a desktop shortcut,
installs OBS if needed and finds the capture card. A small window shows what's
happening; the work runs on a background thread so the window never freezes.
"""

import queue
import sys
import threading
import time
import tkinter as tk
from functools import partial

from . import config, discovery, obs, setup
from .core import Launcher

OBS_DOWNLOAD = "https://obsproject.com/download"


class Window:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Agrocast Live")
        self.root.geometry("560x340")
        self.root.configure(bg="#0a0d10")
        self.heading = tk.Label(self.root, text="Agrocast Live", fg="#3ddc84", bg="#0a0d10",
                                font=("Segoe UI", 16, "bold"))
        self.heading.pack(anchor="w", padx=16, pady=(14, 4))
        self.text = tk.Text(self.root, height=11, bg="#11161b", fg="#e6edf3", relief="flat",
                            font=("Consolas", 10), wrap="word")
        self.text.pack(fill="both", expand=True, padx=16)
        bar = tk.Frame(self.root, bg="#0a0d10")
        bar.pack(fill="x", padx=16, pady=10)
        self.autostart = tk.BooleanVar(value=False)
        self.autostart_box = tk.Checkbutton(bar, text="Start streaming when this PC starts", variable=self.autostart,
                                            bg="#0a0d10", fg="#e6edf3", selectcolor="#11161b",
                                            activebackground="#0a0d10", activeforeground="#e6edf3",
                                            command=self.toggle_autostart, state="disabled")
        self.autostart_box.pack(side="left")
        tk.Button(bar, text="Quit", command=self.quit).pack(side="right")
        self.lines = queue.Queue()
        self.stop = threading.Event()
        self.cfg = self.installed = None
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.root.after(200, self.pump)

    def say(self, line):
        self.lines.put(f"{time.strftime('%H:%M:%S')}  {line}")

    def ready(self, cfg, installed):
        """Called from the worker once installed: enable the autostart box (via the UI thread)."""
        def go():
            self.cfg, self.installed = cfg, installed
            self.heading.config(text=f"Agrocast Live - {cfg.camera_name or cfg.camera_id}")
            self.autostart.set(setup.autostart_on(cfg))
            self.autostart_box.config(state="normal")
        self.root.after(0, go)

    def toggle_autostart(self):
        if self.cfg and self.installed:
            setup.set_autostart(self.cfg, self.installed, self.autostart.get())
            self.say("Will start with Windows." if self.autostart.get() else "Won't start with Windows.")

    def pump(self):
        while not self.lines.empty():
            self.text.insert("end", self.lines.get() + "\n")
            self.text.see("end")
        self.root.after(200, self.pump)

    def quit(self):
        self.stop.set()
        self.root.destroy()


def work(win):
    try:
        cfg, source = config.find()
    except (ValueError, OSError) as e:
        win.say(f"The setup file is damaged ({e}). Download it again from the Agrocast portal.")
        return
    if not cfg:
        win.say("This program has no drone settings. Download your drone PC setup from the Agrocast portal.")
        return
    win.say(f"{cfg.title}")

    installed = sys.executable
    if getattr(sys, "frozen", False):
        try:
            installed = setup.install_self(cfg)
            win.say("Installed. Next time, use the 'Agrocast Live' shortcut on the desktop.")
        except OSError as e:
            win.say(f"(Couldn't install a copy: {e}. Running from here.)")
    win.ready(cfg, installed)

    exe, portable = setup.ensure_obs(win.say, config.app_dir())
    if not exe:
        win.say(f"Without OBS this can't stream. You can also install it from {OBS_DOWNLOAD}.")
        return
    if obs.is_running():
        win.say("OBS is already open. Close it, then start this again.")
        return

    paths = setup.video_devices_with_paths()
    capture = setup.pick_capture(list(paths) or setup.capture_devices())
    capture_id = setup.device_id(capture, paths)
    if capture:
        win.say(f"Video from: {capture}")
    else:
        win.say("No capture card found yet. Plug it in; you can also choose it in OBS (double-click 'Capture card').")

    process = obs.ObsProcess(exe, portable)
    launcher = Launcher(cfg, discovery.ask, process,
                        partial(obs.write_profile, obs.config_dir(exe, portable), capture_id=capture_id), win.say)
    win.say("Looking for the video server...")
    try:
        while not win.stop.is_set() and not launcher.done:
            delay = launcher.step()
            win.stop.wait(delay)
    finally:
        if win.stop.is_set():
            process.stop()                     # Quit pressed: stop streaming too


def main():
    win = Window()
    threading.Thread(target=work, args=(win,), daemon=True).start()
    win.root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
