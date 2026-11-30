"""Run NanoDetector on the Raspberry Pi AI HAT+ (Hailo-8) instead of the processor.

``models/NanoDetector_YOLOv5m_v1.hef`` is the same NanoDetector weights, compiled for the
Hailo-8 with the Hailo Dataflow Compiler 3.33 (8-bit, 640x640 input, YOLOv5 box decoding and
per-class duplicate removal (NMS, IoU 0.45, score >= 0.2) built in). ``HailoDetector`` gives the
same ``(box, class_name, confidence)`` tuples as ``video_detector.detect_frame``, so the rest of
the pipeline does not change.

Per frame: YOLOv5's letterbox to a square 640x640 (grey padding, ``auto=False``), BGR -> RGB,
uint8 -> chip -> boxes as fractions of the 640x640 image -> back to frame pixels.
The class names come from the ``.pt`` checkpoint, because the ``.hef`` only stores class numbers.

Needs ``hailo_platform`` (HailoRT, from the Pi's ``hailo-all`` package) and ``/dev/hailo0``.
``decode_detections`` does not, so it can be tested anywhere.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
HEF_PATH = PROJECT_ROOT / "models" / "NanoDetector_YOLOv5m_v1.hef"
WEIGHTS_PATH = PROJECT_ROOT / "models" / "NanoDetector_YOLOv5m_v1.pt"
YOLOV5_ROOT = PROJECT_ROOT / "yolov5"
IMAGE_SIZE = 640  # fixed when the .hef was compiled
CHIP_SCORE_THRESHOLD = 0.2  # set when the .hef was compiled; lower confidences never reach us

Detection = tuple[tuple[int, int, int, int], str, float]


def letterbox_geometry(frame_shape: Sequence[int], size: int = IMAGE_SIZE) -> tuple[float, float, float]:
    """Scale and padding YOLOv5's letterbox(auto=False) uses: (gain, pad_x, pad_y)."""
    height, width = frame_shape[:2]
    gain = min(size / height, size / width)
    new_w, new_h = int(round(width * gain)), int(round(height * gain))
    return gain, (size - new_w) / 2, (size - new_h) / 2


def decode_detections(per_class: Sequence, names: Sequence[str], keep: Iterable[str], confidence: float,
                      frame_shape: Sequence[int], size: int = IMAGE_SIZE) -> list[Detection]:
    """Turn the chip's per-class output into ``(box, class_name, confidence)`` tuples.

    ``per_class[c]`` holds rows ``[ymin, xmin, ymax, xmax, score]`` as fractions of the
    ``size`` x ``size`` letterboxed image. Boxes are mapped back to frame pixels the way
    YOLOv5's ``scale_boxes`` does (remove padding, divide by the gain, clip, round).
    """
    keep = {name.lower() for name in keep}
    gain, pad_x, pad_y = letterbox_geometry(frame_shape, size)
    height, width = frame_shape[:2]
    found = []
    for class_id, rows in enumerate(per_class):
        if class_id >= len(names) or names[class_id].lower() not in keep:
            continue
        for ymin, xmin, ymax, xmax, score in np.asarray(rows, dtype=np.float64).reshape(-1, 5):
            if score < confidence:
                continue
            x1 = np.clip((xmin * size - pad_x) / gain, 0, width)
            y1 = np.clip((ymin * size - pad_y) / gain, 0, height)
            x2 = np.clip((xmax * size - pad_x) / gain, 0, width)
            y2 = np.clip((ymax * size - pad_y) / gain, 0, height)
            box = tuple(int(round(v)) for v in (x1, y1, x2, y2))
            found.append((box, names[class_id], float(score)))
    found.sort(key=lambda d: d[2], reverse=True)  # like YOLOv5's NMS output order
    return found


def load_class_names(weights: Path = WEIGHTS_PATH) -> list[str]:
    """Class names in model order, read from the NanoDetector checkpoint."""
    import torch

    if str(YOLOV5_ROOT) not in sys.path:
        sys.path.insert(0, str(YOLOV5_ROOT))  # the checkpoint pickles yolov5 classes
    checkpoint = torch.load(weights, map_location="cpu", weights_only=False)
    names = (checkpoint.get("ema") or checkpoint["model"]).names
    if isinstance(names, dict):
        names = [names[i] for i in sorted(names)]
    return list(names)


class HailoDetector:
    """Callable detector backed by the Hailo-8. Call ``close()`` when done (or use ``with``)."""

    def __init__(self, classes: Iterable[str], confidence: float, hef_path: Path = HEF_PATH,
                 names: Sequence[str] | None = None):
        from hailo_platform import (HEF, ConfigureParams, FormatType, HailoStreamInterface,
                                    InferVStreams, InputVStreamParams, OutputVStreamParams, VDevice)

        if str(YOLOV5_ROOT) not in sys.path:
            sys.path.insert(0, str(YOLOV5_ROOT))
        from utils.augmentations import letterbox

        if not Path(hef_path).is_file():
            raise FileNotFoundError(f"Hailo model not found: {hef_path}")
        self._letterbox = letterbox
        self.classes = tuple(classes)
        self.confidence = confidence
        self.names = list(names) if names is not None else load_class_names()
        self.model_name = Path(hef_path).name  # recorded in the run_started event
        hef = HEF(str(hef_path))
        self._input = hef.get_input_vstream_infos()[0].name
        self._output = hef.get_output_vstream_infos()[0].name
        self._device = VDevice()
        try:
            params = ConfigureParams.create_from_hef(hef, interface=HailoStreamInterface.PCIe)
            group = self._device.configure(hef, params)[0]
            self._pipeline = InferVStreams(group, InputVStreamParams.make(group, format_type=FormatType.UINT8),
                                           OutputVStreamParams.make(group, format_type=FormatType.FLOAT32))
            self._pipeline.__enter__()
            self._activation = group.activate(group.create_params())
            self._activation.__enter__()
        except Exception:
            self._device.release()
            raise

    def __call__(self, frame: np.ndarray) -> list[Detection]:
        image = self._letterbox(frame, IMAGE_SIZE, stride=32, auto=False)[0][:, :, ::-1]  # BGR -> RGB
        result = self._pipeline.infer({self._input: np.ascontiguousarray(image)[None]})[self._output]
        return decode_detections(result[0], self.names, self.classes, self.confidence, frame.shape)

    def close(self) -> None:
        for step in ("_activation", "_pipeline"):
            context = getattr(self, step, None)
            if context is not None:
                context.__exit__(None, None, None)
                setattr(self, step, None)
        if getattr(self, "_device", None) is not None:
            self._device.release()
            self._device = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
