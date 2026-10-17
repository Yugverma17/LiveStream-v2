"""Everything drawn onto the AI video: boxes, labels, the followed target, the counts panel."""

import cv2

from . import coco

FOLLOW_COLOR = (0, 255, 255)


def draw_boxes(frame, boxes, class_ids):
    for b in boxes:
        if b.cls not in class_ids:
            continue
        color = coco.color(b.cls)
        cv2.rectangle(frame, (b.x1, b.y1), (b.x2, b.y2), color, 2)
        text = coco.label(b.cls)                      # no tracker id shown
        tw = len(text) * 10
        cv2.rectangle(frame, (b.x1, b.y1 - 26), (b.x1 + tw, b.y1), color, -1)
        cv2.putText(frame, text, (b.x1 + 4, b.y1 - 7),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)


def draw_following(frame, box):
    cv2.rectangle(frame, (box.x1, box.y1), (box.x2, box.y2), FOLLOW_COLOR, 3)
    cv2.putText(frame, "FOLLOWING", (box.x1 + 4, box.y1 - 30),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, FOLLOW_COLOR, 2)


def draw_counts_panel(frame, class_ids, counter):
    height = 22 + len(class_ids) * 22
    cv2.rectangle(frame, (0, 0), (340, height), (0, 0, 0), -1)
    cv2.putText(frame, "AGROCAST AI", (6, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.45, FOLLOW_COLOR, 1)
    for row, cid in enumerate(class_ids):
        color = coco.color(cid)
        y = 32 + row * 22
        cv2.circle(frame, (10, y - 4), 4, color, -1)
        text = (f"{coco.label(cid).capitalize()}: {counter.in_frame.get(cid, 0)} | "
                f"Total: {counter.totals.get(cid, 0)}")
        cv2.putText(frame, text, (18, y), cv2.FONT_HERSHEY_SIMPLEX, 0.42, color, 1)


def draw_loading(frame, model_name):
    cv2.rectangle(frame, (0, 0), (480, 50), (0, 0, 0), -1)
    cv2.putText(frame, f"Loading {model_name}...", (10, 32),
                cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 200, 255), 2)
