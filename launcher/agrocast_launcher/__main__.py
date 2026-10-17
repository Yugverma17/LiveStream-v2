"""AgrocastLauncher.exe: double-click, and the drone video goes live.

A small window shows what's happening; the work runs on a background thread so the
window never freezes.
"""

import queue
import sys
import threading
import time
import tkinter as tk
from functools import partial

from . import config, discovery, obs
from .core import Launcher

OBS_DOWNLOAD = "https://obsproject.com/download"


class Window:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Agrocast Live")
        self.root.geometry("520x300")
        self.root.configure(bg="#0a0d10")
        tk.Label(self.root, text="Agrocast Live", fg="#3ddc84", bg="#0a0d10",
                 font=("Segoe UI", 16, "bold")).pack(anchor="w", padx=16, pady=(14, 4))
        self.text = tk.Text(self.root, height=10, bg="#11161b", fg="#e6edf3", relief="flat",
                            font=("Consolas", 10), wrap="word")
        self.text.pack(fill="both", expand=True, padx=16)
        tk.Button(self.root, text="Quit", command=self.quit).pack(anchor="e", padx=16, pady=10)
        self.lines = queue.Queue()
        self.stop = threading.Event()
        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.root.after(200, self.pump)

    def say(self, line):
        self.lines.put(f"{time.strftime('%H:%M:%S')}  {line}")

    def pump(self):
        while not self.lines.empty():
            self.text.insert("end", self.lines.get() + "\n")
            self.text.see("end")
        self.root.after(200, self.pump)

    def quit(self):
        self.stop.set()
        self.root.destroy()


def work(win):
    path = config.find_config()
    if not path:
        win.say(f"No {config.FILE_NAME} found. Put the file you got from Agrocast next to this program.")
        return
    try:
        cfg = config.load(path)
    except (ValueError, OSError) as e:
        win.say(f"Can't read {config.FILE_NAME}: {e}")
        return
    exe, portable = obs.find_obs(config.app_dir())
    if not exe:
        win.say(f"OBS Studio isn't installed. Install it from {OBS_DOWNLOAD} and start this again.")
        return
    if obs.is_running():
        win.say("OBS is already open. Close it, then start this again.")
        return
    process = obs.ObsProcess(exe, portable)
    launcher = Launcher(cfg, discovery.ask, process,
                        partial(obs.write_profile, obs.config_dir(exe, portable)), win.say)
    win.say(f"Camera {cfg.camera_id} of {cfg.client}. Looking for the video server…")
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
