"""AI worker for one camera: video in -> FramePipeline -> video out.

Builds the real parts and runs the loop. All per-frame logic (and its fault isolation)
lives in pipeline.py; all network I/O lives in comms.py.
"""

import logging
import signal
import sys
import time

import cv2

from . import coco, settings as settings_mod
from .api_client import ControlApi
from .comms import Comms
from .detector import Detector
from .pipeline import FramePipeline
from .reid import ReID
from .state import SharedState
from .tracking import Tracker
from .video_in import FrameGrabber
from .video_out import FfmpegWriter

log = logging.getLogger("worker")


def run(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    cfg = settings_mod.load(argv)
    W, H = cfg.frame_w, cfg.frame_h

    state = SharedState()
    api = ControlApi(cfg.api_base, cfg.api_key, cfg.camera_id)
    comms = Comms(api, state, W, H)
    comms.start()

    grabber = FrameGrabber(cfg.rtsp_input)
    log.info("Waiting for first frame from %s ...", cfg.rtsp_input)
    if not grabber.wait_first_frame(30):
        log.warning("No frames after 30 s - is OBS streaming? (still waiting in background)")

    pipeline = FramePipeline(W, H, state, Detector(), Tracker(), ReID(),
                             FfmpegWriter(cfg.rtmp_output, W, H, cfg.fps))
    session_start = time.time()

    stopping = {"flag": False}

    def _stop(*_):
        stopping["flag"] = True
    signal.signal(signal.SIGTERM, _stop)          # systemd stop -> the session is saved too
    signal.signal(signal.SIGINT, _stop)

    log.info("Detection running for %s", cfg.camera_id)
    last_seq = -1
    while not stopping["flag"]:
        seq, frame = grabber.read()
        if frame is None or seq == last_seq:
            time.sleep(0.005)
            continue
        last_seq = seq
        pipeline.process(cv2.resize(frame, (W, H)), time.time(),
                         generation=grabber.stream_generation(), src_shape=frame.shape)

    log.info("Stopping - saving session")
    api.save_session({
        "camera": cfg.camera_name,
        "start": session_start,
        "model": pipeline.detector.current,
        "conf": state.settings().conf,
        "classes": [coco.label(c) for c in pipeline.class_ids],
        "counts": state.session_counts(),
    })
    comms.stop()
    grabber.stop()
    pipeline.writer.close()
    return 0


if __name__ == "__main__":
    sys.exit(run())
