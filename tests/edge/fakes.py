"""Test doubles: a fake ReID that 'recognises' boxes by the colour painted in the frame."""

import math

import numpy as np


class FakeReID:
    """Appearance = the brightness painted inside the box. Same brightness -> similarity 1."""
    available = True

    def extract(self, crop):
        if crop is None or crop.size == 0 or crop.shape[0] < 12 or crop.shape[1] < 12:
            return None
        v = float(crop.mean()) / 255.0 * (math.pi / 2)
        return np.array([math.cos(v), math.sin(v)])

    @staticmethod
    def sim(a, b):
        if a is None or b is None:
            return 0.0
        return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-8))


def frame_with(boxes_and_brightness, w=1920, h=1080):
    frame = np.zeros((h, w, 3), dtype=np.uint8)
    for box, value in boxes_and_brightness:
        frame[box.y1:box.y2, box.x1:box.x2] = value
    return frame
