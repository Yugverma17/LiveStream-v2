"""The only detection models a camera may use: the website's Fast / Balanced / Accurate / Best.

Shared by the control API (refuses anything else) and the AI worker (never loads anything
else). Ultralytics' YOLO() also accepts a URL or a file path, and loading a model file can
run code inside it, so a free-text model name would let anyone with the API key run code
on the GPU server.
"""

ALLOWED_MODELS = ("yolov8n.pt", "yolov8s.pt", "yolov8m.pt", "yolov8x.pt")


def is_allowed(name) -> bool:
    return name in ALLOWED_MODELS
