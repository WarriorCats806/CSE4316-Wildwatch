"""Prepare dataset/calibration/ images as the Hailo model's input: 640x640 letterbox, RGB, uint8.

Uses YOLOv5's own letterbox with a square 640x640 output (auto=False), padding with grey 114,
which is exactly what the Hailo run-time path will feed the chip. Saves one .npy array (N,640,640,3).
Usage: python make_calib_array.py <project root> <output .npy>
"""
import sys
from pathlib import Path

import cv2
import numpy as np

root, out = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(root / "yolov5"))
from utils.augmentations import letterbox  # noqa: E402

paths = sorted(p for p in (root / "dataset" / "calibration").iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
data = np.empty((len(paths), 640, 640, 3), np.uint8)
for i, p in enumerate(paths):
    bgr = cv2.imread(str(p))
    data[i] = letterbox(bgr, 640, stride=32, auto=False)[0][:, :, ::-1]  # BGR -> RGB
np.save(out, data)
print(f"{len(paths)} images -> {out} {data.shape} {data.dtype}, {data.nbytes / 2**20:.0f} MiB")
