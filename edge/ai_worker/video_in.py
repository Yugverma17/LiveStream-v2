"""Reads the RTSP feed on its own thread, keeping only the NEWEST decoded frame.

If the main loop read directly and fell behind, mediamtx would see a slow reader and
discard data mid-GOP, handing the decoder a broken H.264 stream ("corrupted macroblock"
spam) that made YOLO lose the followed object. Reading continuously and skipping whole
frames when behind keeps the video clean and the delay bounded.

A stalled stream (the MK15 dropped off, a view switch that hangs the encoder) must not block
the read for long: opening and reading time out after a few seconds, then it reconnects.
`generation` counts reconnects so the worker knows the picture was replaced.
"""

import logging
import os
import threading
import time

import cv2

log = logging.getLogger("video_in")

OPEN_TIMEOUT_MS = 5000
READ_TIMEOUT_MS = 5000


class FrameGrabber:
    def __init__(self, url):
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"
        self.url = url
        self.lock = threading.Lock()
        self.frame = None
        self.seq = 0
        self.generation = 0          # +1 on every reconnect
        self.last_frame_ts = None    # wall clock of the newest frame
        self.running = True
        self.cap = self._open()
        threading.Thread(target=self._loop, daemon=True, name="frame-grabber").start()

    def _open(self):
        params = []
        if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC") and hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
            params = [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, OPEN_TIMEOUT_MS,
                      cv2.CAP_PROP_READ_TIMEOUT_MSEC, READ_TIMEOUT_MS]
        try:
            if params:
                cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG, params)
            else:
                cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
        except Exception:                        # OpenCV builds without the params overload
            cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)      # tiny buffer: we want the newest frame
        return cap

    def _loop(self):
        while self.running:
            try:
                ok, f = self.cap.read()
            except Exception as e:               # a decoder error must not end this thread
                log.warning("Stream read raised %s", e)
                ok, f = False, None
            if not ok or f is None:
                log.warning("Stream read failed (%s), reconnecting...", self.url)
                try:
                    self.cap.release()
                except Exception:
                    pass
                time.sleep(1)
                try:
                    self.cap = self._open()
                except Exception as e:           # try again next round
                    log.warning("Stream open raised %s", e)
                with self.lock:
                    self.generation += 1
                continue
            with self.lock:
                self.frame = f
                self.seq += 1
                self.last_frame_ts = time.time()

    def read(self):
        """(seq, frame). `seq` lets the caller skip a frame it has already processed."""
        with self.lock:
            return self.seq, self.frame

    def stream_generation(self):
        with self.lock:
            return self.generation

    def wait_first_frame(self, timeout=30.0):
        t0 = time.time()
        while self.read()[1] is None:
            if time.time() - t0 > timeout:
                return False
            time.sleep(0.2)
        return True

    def stop(self):
        self.running = False
        try:
            self.cap.release()
        except Exception:
            pass
