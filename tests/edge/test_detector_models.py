"""The AI worker never hands a model name it doesn't know to YOLO() (a URL or a path there
downloads and loads a file, which can run code). No GPU or ultralytics needed: the real
loader is replaced."""

import time

from edge.ai_worker.detector import Detector
from edge.yolo_models import ALLOWED_MODELS


def detector(loaded):
    d = Detector.__new__(Detector)                 # skip __init__ (it imports ultralytics)
    d.device, d.model, d.current, d.requested, d.loading, d._failed = "cpu", "m-s", "yolov8s.pt", "yolov8s.pt", False, set()
    d._load = lambda name: loaded.append(name) or f"m-{name}"
    return d


def test_unknown_models_are_never_loaded():
    loaded = []
    d = detector(loaded)
    for bad in ("https://example.com/evil.pt", "/tmp/evil.pt", "../evil.pt", "yolov8s"):
        d.switch(bad)
    time.sleep(0.1)
    assert loaded == [] and d.current == d.requested == "yolov8s.pt" and not d.loading


def test_the_four_models_still_switch():
    loaded = []
    d = detector(loaded)
    d.switch("yolov8n.pt")
    deadline = time.time() + 2
    while d.current != "yolov8n.pt" and time.time() < deadline:
        time.sleep(0.01)
    assert loaded == ["yolov8n.pt"] and d.current == "yolov8n.pt" and d.model == "m-yolov8n.pt"
    assert set(ALLOWED_MODELS) == {"yolov8n.pt", "yolov8s.pt", "yolov8m.pt", "yolov8x.pt"}
