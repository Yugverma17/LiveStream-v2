"""Reads the RTSP feed on its own thread, keeping only the NEWEST decoded frame.

If the main loop read directly and fell behind, mediamtx would see a slow reader and
discard data mid-GOP, handing the decoder a broken H.264 stream ("corrupted macroblock"
spam) that made YOLO lose the followed object. Reading continuously and skipping whole
frames when behind keeps the video clean and the delay bounded.
"""

import logging
import os
import threading
import time

import cv2

log = logging.getLogger("video_in")


class FrameGrabber:
    def __init__(self, url):
        os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = "rtsp_transport;tcp"
        self.url = url
        self.lock = threading.Lock()
        self.frame = None
        self.seq = 0
        self.running = True
        self.cap = self._open()
        threading.Thread(target=self._loop, daemon=True, name="frame-grabber").start()

    def _open(self):
        cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)      # tiny buffer: we want the newest frame
        return cap

    def _loop(self):
        while self.running:
            ok, f = self.cap.read()
            if not ok or f is None:
                log.warning("Stream read failed (%s), reconnecting...", self.url)
                try:
                    self.cap.release()
                except Exception:
                    pass
                time.sleep(1)
                self.cap = self._open()
                continue
            with self.lock:
                self.frame = f
                self.seq += 1

    def read(self):
        """(seq, frame). `seq` lets the caller skip a frame it has already processed."""
        with self.lock:
            return self.seq, self.frame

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
