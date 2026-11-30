"""Extract evenly spaced frames from every test video into dataset/calibration/ for Hailo compiling.

Frames are saved unchanged (original size, JPEG quality 95) as <video stem>_<frame>.jpg.
The compile step letterboxes them to 640x640 exactly like video_detector.detect_frame.
Never overwrites: refuses to run if the output folder already has images.
Usage: python make_calibration_set.py <project root> [frames per video]
"""
import sys
from pathlib import Path

import cv2
import numpy as np

root = Path(sys.argv[1])
per_video = int(sys.argv[2]) if len(sys.argv) > 2 else 100
out = root / "dataset" / "calibration"
if out.exists() and any(out.glob("*.jpg")):
    sys.exit(f"{out} already has images - not overwriting")
out.mkdir(parents=True, exist_ok=True)

total = 0
for video in sorted((root / "videos" / "input").glob("*.mp4")):
    cap = cv2.VideoCapture(str(video))
    count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    wanted = np.unique(np.linspace(0, count - 1, min(per_video, count)).round().astype(int))
    saved = 0
    for n in wanted:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(n))
        ok, frame = cap.read()
        if ok and cv2.imwrite(str(out / f"{video.stem}_{n:05d}.jpg"), frame, [cv2.IMWRITE_JPEG_QUALITY, 95]):
            saved += 1
    cap.release()
    total += saved
    print(f"{video.name}: {saved} frames")
print(f"total {total} frames in {out}")
