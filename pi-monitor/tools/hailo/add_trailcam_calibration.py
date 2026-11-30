"""Copy ~200 trail-camera images (about 70% night infrared) into dataset/calibration/.

Source: dataset/roboflow_trailcam_v2 (Roboflow Universe "trailcam-detection" v2, CC BY 4.0).
Images are copied unchanged as trailcam_<original name>; the dataset itself is not modified.
Selection is deterministic (fixed seed). Refuses to run if trailcam_ files already exist.
Usage: python add_trailcam_calibration.py <project root> [count] [night share]
"""
import random
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np

root = Path(sys.argv[1])
count = int(sys.argv[2]) if len(sys.argv) > 2 else 200
night_share = float(sys.argv[3]) if len(sys.argv) > 3 else 0.7
src = root / "dataset" / "roboflow_trailcam_v2"
out = root / "dataset" / "calibration"
if any(out.glob("trailcam_*")):
    sys.exit("trailcam images are already in the calibration set - not adding again")


def is_infrared(path: Path) -> bool:
    """Night infrared trail-camera shots are (near) greyscale: the colour channels barely differ."""
    im = cv2.imread(str(path))
    if im is None:
        return False
    b, g, r = (im[:, :, i].astype(np.int16) for i in range(3))
    return float(np.abs(b - g).mean() + np.abs(g - r).mean()) < 6


images = sorted(p for p in src.rglob("*") if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
night = [p for p in images if is_infrared(p)]
day = [p for p in images if p not in set(night)]
rng = random.Random(2026)
n_night = min(len(night), round(count * night_share))
pick = rng.sample(night, n_night) + rng.sample(day, min(len(day), count - n_night))
for p in pick:
    shutil.copy2(p, out / f"trailcam_{p.name}")
print(f"source: {len(images)} images ({len(night)} infrared, {len(day)} colour)")
print(f"added {len(pick)}: {n_night} infrared + {len(pick) - n_night} colour -> {out}")
