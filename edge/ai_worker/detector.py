"""YOLOv8 object detection (Ultralytics), with model switching that never freezes video.

Settings from the website: confidence (slider), classes (checklist), model size
(n/s/m/x). NMS IoU is fixed at 0.35, stricter than the Ultralytics default of 0.7, so
overlapping duplicates are removed more aggressively for clean counts and clicks.
"""

import logging
import threading

from ..yolo_models import is_allowed

log = logging.getLogger("detector")

NMS_IOU = 0.35
DEFAULT_MODEL = "yolov8s.pt"


class Detector:
    def __init__(self, model_name=DEFAULT_MODEL):
        from ultralytics import YOLO      # heavy import kept inside this module
        import torch
        self._YOLO = YOLO
        self.device = 0 if torch.cuda.is_available() else "cpu"
        if self.device == "cpu":
            log.warning("No CUDA GPU found - running YOLO on CPU (slow; for testing only)")
        log.info("Loading model %s...", model_name)
        self.model = self._load(model_name)
        self.current = model_name        # what is loaded
        self.requested = model_name      # what the website asked for
        self.loading = False
        self._failed = set()             # names that failed to load: don't retry every frame

    def _load(self, name):
        m = self._YOLO(name)
        if self.device != "cpu":
            m.to("cuda")
        return m

    def switch(self, model_name):
        """Load another model in the background; `loading` is True meanwhile."""
        if model_name == self.requested or model_name in self._failed:
            return
        if not is_allowed(model_name):
            # e.g. a value saved before the control API checked it: never handed to YOLO()
            log.error("Refusing model %r (not one of the allowed models) - keeping %s", model_name, self.current)
            self._failed.add(model_name)
            return
        self.requested = model_name

        def _load():
            self.loading = True
            log.info("Switching to %s... (detection paused)", model_name)
            try:
                new_model = self._load(model_name)
                self.model, self.current = new_model, model_name
                log.info("%s loaded - detection resumed", model_name)
            except Exception as e:
                log.error("Could not load %s (%s) - keeping %s", model_name, e, self.current)
                self._failed.add(model_name)
                self.requested = self.current
            finally:
                self.loading = False

        threading.Thread(target=_load, daemon=True, name="model-switch").start()

    def detect(self, frame, conf, classes):
        """Ultralytics result for one frame (only the requested classes)."""
        return self.model(frame, verbose=False, conf=conf, iou=NMS_IOU,
                          classes=classes, device=self.device)[0]
