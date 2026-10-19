"""Encodes annotated frames on the GPU (NVENC) and pushes them to mediamtx as `<stream>_ai`.

If ffmpeg dies, frames are dropped and a restart is attempted every few seconds. The
original slept 3 s inside the video loop; this never blocks the loop.
"""

import logging
import shutil
import subprocess
import time

log = logging.getLogger("video_out")

RESTART_BACKOFF_S = 3.0


def _encoder_args():
    if shutil.which("nvidia-smi"):
        return ["-c:v", "h264_nvenc", "-preset", "p2"]
    log.warning("No NVIDIA GPU - encoding with libx264 (CPU)")
    return ["-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency"]


class FfmpegWriter:
    def __init__(self, rtmp_url, width=1920, height=1080, fps=25):
        self.cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "rawvideo", "-vcodec", "rawvideo",
            "-pix_fmt", "bgr24", "-s", f"{width}x{height}", "-r", str(fps),
            "-i", "pipe:0",
            *_encoder_args(),
            "-pix_fmt", "yuv420p",
            "-profile:v", "baseline",
            "-bf", "0",                   # no B-frames: no reordering delay
            # a full picture every `fps` frames (~1-2 s at the detector's real rate): a viewer
            # starts on one, so with ffmpeg's default (250) switching to AI took 8-17 s
            "-g", str(fps),
            "-b:v", "2500k", "-maxrate", "3000k", "-bufsize", "6000k",
            "-f", "flv", rtmp_url,
        ]
        self.proc = None
        self.next_restart = 0.0
        self._start()

    def _start(self):
        try:
            self.proc = subprocess.Popen(self.cmd, stdin=subprocess.PIPE)
            log.info("ffmpeg started -> %s", self.cmd[-1])
        except Exception as e:
            self.proc = None
            self.next_restart = time.time() + RESTART_BACKOFF_S
            log.error("Could not start ffmpeg: %s", e)

    def write(self, frame):
        if self.proc is None:
            if time.time() >= self.next_restart:
                self._start()
            return
        try:
            self.proc.stdin.write(frame.tobytes())
        except Exception as e:
            log.error("ffmpeg write failed (%s) - restarting in %.0fs", e, RESTART_BACKOFF_S)
            self._kill()
            self.next_restart = time.time() + RESTART_BACKOFF_S

    def _kill(self):
        try:
            self.proc.kill()
        except Exception:
            pass
        self.proc = None

    def close(self):
        if self.proc is None:
            return
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:
            self._kill()
