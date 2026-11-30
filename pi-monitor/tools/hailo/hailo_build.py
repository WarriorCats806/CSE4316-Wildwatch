"""Hailo steps 2-3: model script + quantization (700 calibration images) + compile to .hef.

Inputs:  ~/hailo_build/nanodetector_parsed.har (from hailo_parse.py), calibration array (.npy, N x 640x640x3 RGB uint8)
Outputs: ~/hailo_build/nms_config.json, nanodetector.alls, nanodetector_quantized.har, nanodetector.hef
         and a copy of the .hef at models/NanoDetector_YOLOv5m_v1.hef (never overwrites an existing file).
Usage:   python hailo_build.py <calibration .npy>
"""
import json
import shutil
import sys
import time
from pathlib import Path

import numpy as np
from hailo_sdk_client import ClientRunner

BUILD = Path.home() / "hailo_build"
MODELS = Path(__file__).resolve().parents[2] / "models"
CALIB = Path(sys.argv[1])
T0 = time.time()


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')} +{(time.time() - T0) / 60:5.1f} min] {msg}", flush=True)


# NanoDetector: 25 classes, YOLOv5 default anchors (read from the trained weights), strides 8/16/32.
nms = {
    "nms_scores_th": 0.2,
    "nms_iou_th": 0.45,
    "image_dims": [640, 640],
    "max_proposals_per_class": 100,
    "classes": 25,
    "background_removal": False,
    "background_removal_index": 0,
    "bbox_decoders": [
        {"name": "bbox_decoder65", "w": [10, 16, 33], "h": [13, 30, 23], "stride": 8, "encoded_layer": "conv65"},
        {"name": "bbox_decoder74", "w": [30, 62, 59], "h": [61, 45, 119], "stride": 16, "encoded_layer": "conv74"},
        {"name": "bbox_decoder82", "w": [116, 156, 373], "h": [90, 198, 326], "stride": 32, "encoded_layer": "conv82"},
    ],
}
(BUILD / "nms_config.json").write_text(json.dumps(nms, indent=2))

alls = f"""normalization1 = normalization([0.0, 0.0, 0.0], [255.0, 255.0, 255.0])
change_output_activation(conv65, sigmoid)
change_output_activation(conv74, sigmoid)
change_output_activation(conv82, sigmoid)
nms_postprocess("{BUILD}/nms_config.json", meta_arch=yolov5, engine=cpu)
model_optimization_flavor(optimization_level=1, compression_level=0)
model_optimization_config(calibration, batch_size=8, calibset_size=700)
"""
(BUILD / "nanodetector.alls").write_text(alls)
log("model script:\n" + alls)

runner = ClientRunner(har=str(BUILD / "nanodetector_parsed.har"))
runner.load_model_script(alls)

calib = np.load(CALIB).astype(np.float32)
log(f"calibration data {calib.shape} {calib.dtype}")

log("optimize (quantize) started")
runner.optimize(calib)
del calib
quantized = BUILD / "nanodetector_quantized.har"
runner.save_har(str(quantized))
log(f"optimize done -> {quantized}")

log("compile started")
hef = runner.compile()
hef_path = BUILD / "nanodetector.hef"
hef_path.write_bytes(hef)
log(f"compile done -> {hef_path} ({len(hef) / 2**20:.1f} MiB)")

target = MODELS / "NanoDetector_YOLOv5m_v1.hef"
if target.exists():
    log(f"{target} already exists - left unchanged; new file is {hef_path}")
else:
    shutil.copy2(hef_path, target)
    log(f"copied to {target}")
log("ALL DONE")
