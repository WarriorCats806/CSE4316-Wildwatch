"""Play a recorded video with NanoDetector wildlife detections."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import torch


PROJECT_ROOT = Path(__file__).resolve().parents[1]
YOLOV5_ROOT = PROJECT_ROOT / "yolov5"
if str(YOLOV5_ROOT) not in sys.path:
    sys.path.insert(0, str(YOLOV5_ROOT))

from models.common import DetectMultiBackend  # noqa: E402
from utils.augmentations import letterbox  # noqa: E402
from utils.general import non_max_suppression, scale_boxes  # noqa: E402
from utils.torch_utils import select_device  # noqa: E402


WEIGHTS_PATH = PROJECT_ROOT / "models" / "NanoDetector_YOLOv5m_v1.pt"
INPUT_DIR = PROJECT_ROOT / "videos" / "input"
OUTPUT_DIR = PROJECT_ROOT / "videos" / "output"
TARGET_CLASSES = {"deer", "fox", "domestic dog"}


def parse_args() -> argparse.Namespace:
    """Parse command-line options."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "video",
        nargs="?",
        type=Path,
        help="Input video path (defaults to the first supported video in videos/input).",
    )
    parser.add_argument("--confidence", type=float, default=0.25, help="Minimum detection confidence (default: 0.25).")
    parser.add_argument("--imgsz", type=int, default=640, help="Inference image size (default: 640).")
    parser.add_argument("--device", default="", help="Inference device, for example cpu or 0 (default: auto).")
    return parser.parse_args()


def choose_video(requested: Path | None) -> Path:
    """Resolve the input video, defaulting to the first file in the input folder."""
    if requested is not None:
        video_path = requested if requested.is_absolute() else PROJECT_ROOT / requested
        if not video_path.is_file():
            raise FileNotFoundError(f"Input video does not exist: {video_path}")
        return video_path

    candidates = sorted(path for path in INPUT_DIR.iterdir() if path.suffix.lower() in {".mp4", ".avi", ".mov", ".mkv"})
    if not candidates:
        raise FileNotFoundError(f"No supported videos found in {INPUT_DIR}")
    return candidates[0]


def unique_output_path(video_path: Path) -> Path:
    """Return an output path that will not overwrite an existing file."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    base_path = OUTPUT_DIR / f"{video_path.stem}_annotated.mp4"
    if not base_path.exists():
        return base_path

    index = 2
    while True:
        candidate = OUTPUT_DIR / f"{video_path.stem}_annotated_{index}.mp4"
        if not candidate.exists():
            return candidate
        index += 1


def detect_frame(model: DetectMultiBackend, frame: np.ndarray, image_size: int, confidence: float,
                 classes=None) -> list[tuple]:
    """Return target-class detections as (xyxy, label, confidence) tuples.

    ``classes`` lists the model class names to keep; by default ``TARGET_CLASSES``.
    """
    keep = TARGET_CLASSES if classes is None else {name.lower() for name in classes}
    stride = int(model.stride.max()) if isinstance(model.stride, torch.Tensor) else int(model.stride)
    resized = letterbox(frame, image_size, stride=stride, auto=bool(model.pt))[0]
    image = resized.transpose((2, 0, 1))[::-1]
    image = np.ascontiguousarray(image)
    tensor = torch.from_numpy(image).to(model.device)
    tensor = tensor.half() if model.fp16 else tensor.float()
    tensor /= 255.0
    if tensor.ndim == 3:
        tensor = tensor.unsqueeze(0)

    found = []
    with torch.inference_mode():
        prediction = model(tensor)
        detections = non_max_suppression(prediction, confidence, 0.45)
        for detection in detections:
            if not len(detection):
                continue
            detection[:, :4] = scale_boxes(tensor.shape[2:], detection[:, :4], frame.shape).round()
            for *box, score, class_id in detection.tolist():
                class_name = model.names[int(class_id)]
                if class_name.lower() not in keep:
                    continue
                found.append((tuple(int(value) for value in box), class_name, float(score)))
    return found


def draw_detections(frame: np.ndarray, detections: list[tuple]) -> np.ndarray:
    """Draw target detections on a video frame."""
    for (x1, y1, x2, y2), class_name, confidence in detections:
        cv2.rectangle(frame, (x1, y1), (x2, y2), (50, 220, 50), 2)
        label = f"{class_name} {confidence:.2f}"
        text_y = max(y1 - 8, 20)
        cv2.putText(frame, label, (x1, text_y), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (50, 220, 50), 2)
    return frame


def run(video_path: Path, confidence: float, image_size: int, device_name: str) -> None:
    """Process a video, display detections, and save an annotated copy."""
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        capture.release()
        raise OSError(f"Could not open input video: {video_path}")

    source_fps = capture.get(cv2.CAP_PROP_FPS)
    if not source_fps or source_fps <= 0:
        source_fps = 30.0
    width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
    output_path = unique_output_path(video_path)
    writer = cv2.VideoWriter(str(output_path), cv2.VideoWriter_fourcc(*"mp4v"), source_fps, (width, height))
    if not writer.isOpened():
        capture.release()
        raise OSError(f"Could not create output video: {output_path}")

    model = None
    processed_frames = 0
    inference_seconds = 0.0
    started = time.perf_counter()
    user_stopped = False
    try:
        selected_device = select_device(device_name)
        model = DetectMultiBackend(WEIGHTS_PATH, device=selected_device, dnn=False, data=None, fp16=False)
        stride = int(model.stride.max()) if isinstance(model.stride, torch.Tensor) else int(model.stride)
        model.warmup(imgsz=(1, 3, image_size, image_size))
        print(f"Input:  {video_path}")
        print(f"Output: {output_path}")
        print(f"Device: {selected_device}")
        print("Press q or Esc in the playback window to stop safely.")

        while True:
            read_ok, frame = capture.read()
            if not read_ok:
                if processed_frames == 0:
                    raise OSError(f"Video produced no readable frames: {video_path}")
                print("Video read ended (end of file or read error).")
                break

            inference_started = time.perf_counter()
            detections = detect_frame(model, frame, image_size, confidence)
            inference_seconds += time.perf_counter() - inference_started
            processed_frames += 1

            annotated = draw_detections(frame, detections)
            elapsed = max(time.perf_counter() - started, 1e-9)
            avg_fps = processed_frames / elapsed
            cv2.putText(
                annotated,
                f"Processing: {avg_fps:.1f} FPS",
                (12, 28),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (255, 255, 255),
                2,
            )
            writer.write(annotated)
            cv2.imshow("Wildlife Crossing - Detection", annotated)
            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27):
                user_stopped = True
                break

    finally:
        capture.release()
        writer.release()
        cv2.destroyAllWindows()

    total_seconds = max(time.perf_counter() - started, 1e-9)
    avg_fps = processed_frames / total_seconds
    per_frame_ms = (inference_seconds / processed_frames * 1000) if processed_frames else 0.0
    print(f"Frames processed: {processed_frames}")
    print(f"Elapsed time: {total_seconds:.2f} seconds")
    print(f"Average processing FPS: {avg_fps:.2f}")
    print(f"Average inference time: {per_frame_ms:.1f} ms/frame")
    print(f"Annotated video: {output_path}")
    if user_stopped:
        print("Playback stopped by user; the processed portion was saved.")


def main() -> int:
    """Program entry point."""
    args = parse_args()
    if not 0.0 <= args.confidence <= 1.0:
        print("Error: --confidence must be between 0 and 1.", file=sys.stderr)
        return 2
    if args.imgsz <= 0:
        print("Error: --imgsz must be positive.", file=sys.stderr)
        return 2

    try:
        video_path = choose_video(args.video)
        if not WEIGHTS_PATH.is_file():
            raise FileNotFoundError(f"NanoDetector weights not found: {WEIGHTS_PATH}")
        run(video_path, args.confidence, args.imgsz, args.device)
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
