"""Frame sources for the wildlife-crossing monitor: a recorded video file or a live camera.

Every source has ``info`` (a ``SourceInfo``), ``read()`` returning the next BGR frame or
``None`` when there are no more frames, and ``close()``. Sources are context managers.

* ``VideoFileSource``  - a recorded video, read with OpenCV.
* ``WebcamSource``     - a USB or built-in camera through OpenCV (``webcam`` or ``webcam:1``).
  Used to test live mode on a PC.
* ``PiCameraSource``   - the Raspberry Pi camera (Camera Module 3 Wide NoIR) through
  Picamera2. Picamera2 ships with Raspberry Pi OS; it is imported only when this source is
  opened, so the rest of the project runs on Windows without it.

``parse_source`` turns the command-line text into one of these; ``open_source`` opens it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import cv2
import numpy as np

DEFAULT_CAMERA_SIZE = (1280, 720)  # 16:9, the Camera Module 3 sensor's native aspect ratio
DEFAULT_CAMERA_FPS = 30.0
MAX_CONSECUTIVE_READ_FAILURES = 30  # a live camera may drop a frame; this many in a row ends the run
PICAMERA_KEYWORD = "picamera"
_WEBCAM_PATTERN = re.compile(r"^webcam(?::(\d+))?$")


@dataclass(frozen=True)
class SourceInfo:
    name: str  # used in output file names, e.g. "stable_camera_deer_crossing_road" or "picamera"
    live: bool
    fps: float  # file: the video's frame rate; camera: the requested rate
    width: int
    height: int
    frame_count: int | None  # None for live sources
    description: str
    log_name: str = ""  # the "video" value in event records; defaults to ``name``

    def __post_init__(self) -> None:
        if not self.log_name:
            object.__setattr__(self, "log_name", self.name)


@dataclass(frozen=True)
class SourceSpec:
    kind: str  # "file", "webcam" or "picamera"
    path: Path | None = None
    index: int = 0


def parse_source(text: str) -> SourceSpec:
    """``picamera`` -> Pi camera, ``webcam`` / ``webcam:N`` -> OpenCV camera N, else a file path."""
    value = text.strip()
    if value.lower() == PICAMERA_KEYWORD:
        return SourceSpec("picamera")
    match = _WEBCAM_PATTERN.match(value.lower())
    if match:
        return SourceSpec("webcam", index=int(match.group(1) or 0))
    return SourceSpec("file", path=Path(value))


class _Source:
    info: SourceInfo

    def read(self) -> np.ndarray | None:  # pragma: no cover - overridden
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def __enter__(self):
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


class VideoFileSource(_Source):
    def __init__(self, path: Path) -> None:
        self._capture = cv2.VideoCapture(str(path))
        if not self._capture.isOpened():
            self._capture.release()
            raise OSError(f"Could not open input video: {path}")
        fps = self._capture.get(cv2.CAP_PROP_FPS)
        self.info = SourceInfo(
            name=Path(path).stem,
            live=False,
            fps=fps if fps and fps > 0 else 30.0,
            width=int(self._capture.get(cv2.CAP_PROP_FRAME_WIDTH)),
            height=int(self._capture.get(cv2.CAP_PROP_FRAME_HEIGHT)),
            frame_count=int(self._capture.get(cv2.CAP_PROP_FRAME_COUNT)) or None,
            description=f"video file {Path(path).name}",
            log_name=Path(path).name,
        )

    def read(self) -> np.ndarray | None:
        ok, frame = self._capture.read()
        return frame if ok else None

    def close(self) -> None:
        self._capture.release()


class WebcamSource(_Source):
    """An OpenCV camera. Cameras may ignore the requested size, so the first frame sets it."""

    def __init__(self, index: int = 0, size: tuple[int, int] = DEFAULT_CAMERA_SIZE,
                 fps: float = DEFAULT_CAMERA_FPS, capture_factory=cv2.VideoCapture) -> None:
        self._capture = capture_factory(index)
        if not self._capture.isOpened():
            self._capture.release()
            raise OSError(f"Could not open camera {index} (is it connected and not used by another app?)")
        self._capture.set(cv2.CAP_PROP_FRAME_WIDTH, size[0])
        self._capture.set(cv2.CAP_PROP_FRAME_HEIGHT, size[1])
        self._capture.set(cv2.CAP_PROP_FPS, fps)
        self._pending = self._read_with_retries()
        if self._pending is None:
            self._capture.release()
            raise OSError(f"Camera {index} opened but returned no frames")
        height, width = self._pending.shape[:2]
        self.info = SourceInfo(name=f"webcam{index}", live=True, fps=fps, width=width, height=height,
                               frame_count=None, description=f"webcam {index} ({width}x{height})")

    def _read_with_retries(self) -> np.ndarray | None:
        for _ in range(MAX_CONSECUTIVE_READ_FAILURES):
            ok, frame = self._capture.read()
            if ok and frame is not None:
                return frame
        return None

    def read(self) -> np.ndarray | None:
        if self._pending is not None:
            frame, self._pending = self._pending, None
            return frame
        return self._read_with_retries()

    def close(self) -> None:
        self._capture.release()


class PiCameraSource(_Source):
    """Raspberry Pi camera through Picamera2.

    ``RGB888`` in Picamera2 gives pixels in B, G, R byte order, which is what OpenCV and the
    detector expect, so frames are used without conversion. Continuous autofocus is turned on
    when the camera supports it (Camera Module 3 does).
    """

    def __init__(self, size: tuple[int, int] = DEFAULT_CAMERA_SIZE, fps: float = DEFAULT_CAMERA_FPS,
                 picamera2_module: ModuleType | None = None) -> None:
        if picamera2_module is None:
            try:
                import picamera2 as picamera2_module  # noqa: PLC0415 - only available on the Pi
            except ImportError as error:
                raise RuntimeError(
                    "Picamera2 is not available. Use 'picamera' on the Raspberry Pi, with a virtual "
                    "environment created with --system-site-packages; on a PC use 'webcam' instead."
                ) from error
        self._camera = picamera2_module.Picamera2()
        try:
            controls = {"FrameRate": float(fps)}
            if "AfMode" in getattr(self._camera, "camera_controls", {}):
                controls["AfMode"] = 2  # libcamera AfModeContinuous
            config = self._camera.create_video_configuration(
                main={"size": tuple(size), "format": "RGB888"}, controls=controls
            )
            self._camera.configure(config)
            self._camera.start()
        except Exception:
            self._camera.close()
            raise
        self.info = SourceInfo(name=PICAMERA_KEYWORD, live=True, fps=float(fps), width=int(size[0]),
                               height=int(size[1]), frame_count=None,
                               description=f"Raspberry Pi camera ({size[0]}x{size[1]})")

    def read(self) -> np.ndarray | None:
        frame = self._camera.capture_array("main")
        if frame is None:
            return None
        frame = np.ascontiguousarray(frame[:, :, :3])  # drop any padding/alpha channel
        if frame.shape[1] != self.info.width or frame.shape[0] != self.info.height:
            frame = np.ascontiguousarray(frame[: self.info.height, : self.info.width])
        return frame

    def close(self) -> None:
        try:
            self._camera.stop()
        finally:
            self._camera.close()


def open_source(spec: SourceSpec, size: tuple[int, int] = DEFAULT_CAMERA_SIZE,
                fps: float = DEFAULT_CAMERA_FPS) -> _Source:
    if spec.kind == "file":
        return VideoFileSource(spec.path)
    if spec.kind == "webcam":
        return WebcamSource(spec.index, size, fps)
    if spec.kind == "picamera":
        return PiCameraSource(size, fps)
    raise ValueError(f"Unknown source kind: {spec.kind}")
