"""Wildlife-crossing monitor: run the pipeline on a recorded video or a live camera.

Per frame: detect (NanoDetector via the existing ``video_detector.detect_frame``, then
``detection_filter`` drops a second box nested on the same animal) -> track
(``tracker``) -> check the warning zone (``zones``) -> zone-triggered warning (``warnings_logic``)
-> log events (``event_log``) -> draw (``overlay``) -> show and save.

Warnings are zone-triggered only: any part of an animal's tracked box overlaps the
configured warning zone, so the warning (red box) starts before the
animal reaches the road and lasts until it has fully left it. Crossings use the bottom-centre of
the box entering the road. There is no trajectory prediction.

Sources (see ``frame_source``):
* a video file - processed frame by frame; event timing uses video time (frame number / fps).
* ``picamera`` (Raspberry Pi camera) or ``webcam`` / ``webcam:N`` (OpenCV camera) - live;
  event timing uses the real clock (seconds since the run started), and the run continues
  until ``q``/``Esc`` in the window, Ctrl+C, or ``--max-frames``.

Outputs (never overwriting existing files):
* annotated video: ``videos/output/<name>_monitored.mp4`` (``_2``, ``_3``, ... if taken).
  Always saved for a video file; saved for a live camera only with ``--save-video``, at the
  measured processing rate, because continuous live recording would fill the disk.
* event records:   ``events/<name>_<UTC start time>.jsonl``

``<name>`` is the video's file stem, ``picamera`` or ``webcamN``. Zones come from
``config/<name>.json`` unless ``--config`` is given.

Usage:
    .venv/Scripts/python.exe src/crossing_monitor.py videos/input/stable_camera_deer_crossing_road.mp4
    .venv/Scripts/python.exe src/crossing_monitor.py <video> --no-display --max-frames 30
    .venv/Scripts/python.exe src/crossing_monitor.py webcam --config config/<zones>.json
    python src/crossing_monitor.py picamera --no-display        (on the Raspberry Pi)
    python src/crossing_monitor.py picamera --backend hailo     (Pi, detection on the AI HAT+)
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import socket
import sys
import time
from collections.abc import Callable, Sequence
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from crossings import CrossingCounter
from detection_filter import remove_nested_duplicates
from event_log import EVENTS_DIR, EventLog, TrackSnapshot
from frame_source import (
    DEFAULT_CAMERA_FPS,
    DEFAULT_CAMERA_SIZE,
    SourceSpec,
    VideoFileSource,
    open_source,
    parse_source,
)
from outbox import OUTBOX_PATH, Outbox
from overlay import render_frame
from settings import CONFIG_DIR, PROJECT_ROOT, Settings, load_settings
from snapshot import Snapshot, make_snapshot
from tracker import IoUTracker, Track
from warnings_logic import WarningEngine
from zones import box_in_zone, box_overlaps_zone
from dashboard_stream import LiveCameraStream

OUTPUT_DIR = PROJECT_ROOT / "videos" / "output"
WINDOW_TITLE = "Wildlife Crossing - Monitor"
# Default model name for event records; a detector built by build_detector carries its own
# ``model_name`` (the .pt for PyTorch, the .hef for the AI HAT+), which is recorded instead.
MODEL_NAME = "NanoDetector_YOLOv5m_v1.pt"
DETECTOR_IOU = 0.45  # fixed inside video_detector.detect_frame
# Detected only so they can be blurred in crossing snapshots; never tracked, counted or logged.
PRIVACY_CLASSES = ("human", "vehicle")
LIVE_FPS_WARMUP_FRAMES = 10  # a live recording's frame rate is measured over this many frames

Detection = tuple[tuple[int, int, int, int], str, float]
DetectFn = Callable[[np.ndarray], list[Detection]]
Clock = Callable[[], float]


@dataclass(frozen=True)
class RunSummary:
    frames_processed: int
    output_path: Path | None  # None when a live run was not recorded
    events_path: Path
    event_counts: dict
    stopped_by_user: bool
    elapsed_seconds: float
    detection_seconds: float
    live: bool = False
    crossings_by_class: dict = field(default_factory=dict)
    queued: int = 0  # crossing records added to the upload queue in this run

    @property
    def processing_fps(self) -> float:
        return self.frames_processed / self.elapsed_seconds if self.elapsed_seconds > 0 else 0.0


def unique_output_path(video_path: Path, output_dir: Path = OUTPUT_DIR) -> Path:
    """``<stem>_monitored.mp4``, or ``_monitored_2.mp4``, ... so nothing is overwritten."""
    output_dir.mkdir(parents=True, exist_ok=True)
    candidate = output_dir / f"{video_path.stem}_monitored.mp4"
    index = 2
    while candidate.exists():
        candidate = output_dir / f"{video_path.stem}_monitored_{index}.mp4"
        index += 1
    return candidate


class AnnotatedVideoWriter:
    """Writes annotated frames to an mp4.

    With ``fps`` (a video file) the file is created immediately at that rate. Without it (a live
    camera) the first ``warmup`` frames are held while the processing rate is measured, so the
    saved video plays back at about real speed.
    """

    def __init__(self, path: Path, size: tuple[int, int], fps: float | None = None,
                 warmup: int = LIVE_FPS_WARMUP_FRAMES, clock: Clock = time.monotonic) -> None:
        self.path, self.size, self._warmup, self._clock = path, size, warmup, clock
        self._writer: cv2.VideoWriter | None = None
        self._held: list[np.ndarray] = []
        self._first_at: float | None = None
        self.fps: float | None = None
        if fps:
            self._open(fps)

    def _open(self, fps: float) -> None:
        self.fps = fps
        self._writer = cv2.VideoWriter(str(self.path), cv2.VideoWriter_fourcc(*"mp4v"), fps, self.size)
        if not self._writer.isOpened():
            raise OSError(f"Could not create output video: {self.path}")

    def _measured_fps(self) -> float:
        span = self._clock() - self._first_at if self._first_at is not None else 0.0
        if len(self._held) < 2 or span <= 0:
            return 1.0
        return round(min(max((len(self._held) - 1) / span, 0.5), 60.0), 2)

    def write(self, frame: np.ndarray) -> None:
        if self._writer is not None:
            self._writer.write(frame)
            return
        if self._first_at is None:
            self._first_at = self._clock()
        self._held.append(frame.copy())
        if len(self._held) >= self._warmup:
            self._flush()

    def _flush(self) -> None:
        self._open(self._measured_fps())
        for held in self._held:
            self._writer.write(held)
        self._held.clear()

    def close(self) -> None:
        if self._writer is None and self._held:
            self._flush()
        if self._writer is not None:
            self._writer.release()


def crossing_payload(record: dict, *, device_id: str, live: bool, image: Snapshot | None = None) -> dict:
    """The upload-queue record for one ``crossing`` event: the dashboard ``detections`` fields
    plus what identifies the crossing (track, run, device) and, if given, its snapshot as
    base64 JPEG. ``id`` is added by the outbox."""
    payload = {
        "event_type": "crossing",
        "detected_at": record["detected_at"],
        "animal_class": record["animal_class"],
        "confidence": record["confidence"],
        "location_label": record["location_label"],
        "warning_triggered": record["warning_triggered"],
        "warning_triggered_at": record["warning_triggered_at"],
        "warning_lead_s": record["warning_lead_s"],
        "track_id": record["track_id"],
        "run_id": record["run_id"],
        "device_id": device_id,
        "source_live": live,
        "image_url": None,
        "notes": record["notes"],
        "status": "new",
    }
    if image is not None:
        payload["image_jpeg_base64"] = base64.b64encode(image.jpeg).decode("ascii")
        payload["image_width"], payload["image_height"] = image.width, image.height
    return payload


def detection_payload(record: dict, *, device_id: str, live: bool, image: Snapshot | None = None) -> dict:
    """One confirmed animal track for the dashboard history, with an optional privacy-filtered snapshot."""
    payload = {
        "event_type": "detection",
        "detected_at": record["detected_at"],
        "animal_class": record["animal_class"],
        "confidence": record["confidence"],
        "location_label": record["location_label"],
        "warning_triggered": False,
        "warning_triggered_at": None,
        "warning_lead_s": None,
        "track_id": record["track_id"],
        "run_id": record.get("run_id"),
        "device_id": device_id,
        "source_live": live,
        "image_url": None,
        "notes": record["notes"],
        "status": "new",
    }
    if image is not None:
        payload["image_jpeg_base64"] = base64.b64encode(image.jpeg).decode("ascii")
        payload["image_width"], payload["image_height"] = image.width, image.height
    return payload


def process_video(video_path: Path, settings: Settings, detect: DetectFn, **kwargs) -> RunSummary:
    """Run the full pipeline on one recorded video. ``detect`` maps a BGR frame to detections."""
    with VideoFileSource(video_path) as source:
        return process_source(source, settings, detect, **kwargs)


def process_source(
    source,
    settings: Settings,
    detect: DetectFn,
    *,
    display: bool = True,
    max_frames: int | None = None,
    output_dir: Path = OUTPUT_DIR,
    events_dir: Path = EVENTS_DIR,
    save_video: bool | None = None,
    clock: Clock = time.monotonic,
    outbox: Outbox | None = None,
    device_id: str = "",
    frame_publisher: Callable[[np.ndarray], None] | None = None,
) -> RunSummary:
    """Run the full pipeline on an open frame source (see ``frame_source``).

    ``save_video`` defaults to True for a video file and False for a live camera.
    Each crossing is logged; with ``outbox`` it is also queued for upload to the dashboard.
    The caller owns ``source`` and ``outbox`` and closes them.
    """
    info = source.info
    live = info.live
    fps = info.fps
    width, height = info.width, info.height
    if save_video is None:
        save_video = not live

    output: AnnotatedVideoWriter | None = None
    if save_video:
        output = AnnotatedVideoWriter(unique_output_path(Path(info.name), output_dir), (width, height),
                                      fps=None if live else fps, clock=clock)

    tracker = IoUTracker.from_settings(settings.tracker)
    engine = WarningEngine.from_settings(settings.warning)
    counter = CrossingCounter()
    first_warning_time: dict[int, float] = {}  # video time of each track's first warning
    crossings_by_class: Counter[str] = Counter()
    queued = 0
    targets = set(settings.target_classes)
    log = EventLog(info.log_name, settings.location_label, events_dir=events_dir)

    def snapshot(track: Track) -> TrackSnapshot:
        return TrackSnapshot(
            track_id=track.track_id,
            animal_class=track.class_name,
            model_class=track.class_name,  # no class mapping: the model's class is used as is
            confidence=track.confidence,
            box=track.box,
            in_warning_zone=box_overlaps_zone(track.box, settings.warning_zone, width, height),
            in_road=box_in_zone(track.box, settings.road, width, height),
        )

    def log_ended(track: Track, frame_index: int, at_time: float, reason: str) -> None:
        log.track_ended(
            snapshot(track),
            frame_index=frame_index,
            video_time=at_time,
            first_seen_frame=track.first_seen_frame,
            first_seen_time=track.first_seen_time,
            last_seen_frame=track.last_seen_frame,
            last_seen_time=track.last_seen_time,
            detections=track.hits,
            end_reason=reason,
        )

    frames_processed = 0
    detection_seconds = 0.0
    stopped_by_user = False
    video_time = 0.0
    live_start: float | None = None
    started = time.perf_counter()  # wall clock: used only for the on-screen processing FPS
    try:
        log.run_started(
            fps=fps,
            frame_size=(width, height),
            frame_count=info.frame_count,
            model=getattr(detect, "model_name", MODEL_NAME),
            target_classes=settings.target_classes,
            zones={"road": settings.road, "warning_zone": settings.warning_zone},
            settings_files=[_relative(path) for path in settings.sources],
            settings={
                "confidence": settings.detection.confidence,
                "image_size": settings.detection.image_size,
                "tracker": vars(settings.tracker),
                "warning": vars(settings.warning),
            },
            source={"description": info.description, "live": live, "video_saved": bool(save_video)},
        )
        try:
            while max_frames is None or frames_processed < max_frames:
                frame = source.read()
                if frame is None:
                    break
                frame_index = frames_processed
                if live:
                    now = clock()
                    if live_start is None:
                        live_start = now
                    video_time = max(now - live_start, video_time)  # never goes backwards
                else:
                    video_time = frame_index / fps

                detect_started = time.perf_counter()
                # One animal sometimes gets a second, larger box of the same class; keep one so it
                # cannot become a second track (a second warning and crossing). See detection_filter.
                found = remove_nested_duplicates(detect(frame))
                detections = [d for d in found if d[1] in targets]
                privacy_boxes = [d[0] for d in found if d[1] in PRIVACY_CLASSES and d[1] not in targets]
                detection_seconds += time.perf_counter() - detect_started

                update = tracker.update(detections, frame_index, video_time)
                for track in update.started:
                    record = log.track_started(snapshot(track), frame_index=frame_index, video_time=video_time,
                                               first_seen_frame=track.first_seen_frame)
                    if outbox is not None:
                        try:
                            image = make_snapshot(frame, track.box, privacy_boxes)
                        except (ValueError, RuntimeError):
                            image = None
                        record["run_id"] = log.run_id
                        outbox.add("detection", detection_payload(record, device_id=device_id, live=live, image=image))
                        queued += 1

                # Warning (red box): any part of the box overlaps the warning zone, so it starts
                # before the animal reaches the road and lasts until it has fully left it.
                membership = {t.track_id: box_overlaps_zone(t.box, settings.warning_zone, width, height)
                              for t in update.visible}
                warning = engine.update(membership, frame_index, video_time)
                visible = {t.track_id: t for t in update.visible}
                for event in warning.events:
                    first_warning_time.setdefault(event.track_id, video_time)
                    log.warning_triggered(snapshot(visible[event.track_id]), frame_index=frame_index,
                                          video_time=video_time, reason=event.reason)

                on_road = {t.track_id: box_in_zone(t.box, settings.road, width, height) for t in update.visible}
                for crossing in counter.update(on_road, frame_index, video_time):
                    track = visible[crossing.track_id]
                    warned_at = first_warning_time.get(crossing.track_id)
                    record = log.crossing(snapshot(track), frame_index=frame_index, video_time=video_time,
                                          reason=crossing.reason,
                                          warning_lead_s=None if warned_at is None else video_time - warned_at)
                    crossings_by_class[track.class_name] += 1
                    if outbox is not None:
                        try:  # the frame has no overlay yet: snapshots show the scene as the camera saw it
                            image = make_snapshot(frame, track.box, privacy_boxes)
                        except (ValueError, RuntimeError):
                            image = None  # a crossing is still worth recording without its picture
                        outbox.add("crossing", crossing_payload(record, device_id=device_id, live=live, image=image))
                        queued += 1

                for track in update.ended:
                    log_ended(track, frame_index, video_time, "lost")
                ended_ids = [track.track_id for track in update.ended]
                engine.forget(ended_ids)
                counter.forget(ended_ids)
                for track_id in ended_ids:
                    first_warning_time.pop(track_id, None)

                frames_processed += 1
                elapsed = max(time.perf_counter() - started, 1e-9)
                render_frame(
                    frame,
                    road=settings.road,
                    warning_zone=settings.warning_zone,
                    tracks=update.visible,
                    tracks_inside=warning.tracks_inside,
                    warning_active=warning.active,
                    processing_fps=frames_processed / elapsed,
                    source_fps=None if live else fps,
                    frame_index=frame_index,
                    video_time=video_time,
                    live=live,
                )
                if frame_publisher is not None and live:
                    frame_publisher(frame)
                if output is not None:
                    output.write(frame)
                if display:
                    cv2.imshow(WINDOW_TITLE, frame)
                    if cv2.waitKey(1) & 0xFF in (ord("q"), 27):
                        stopped_by_user = True
                        break
        except KeyboardInterrupt:  # Ctrl+C: stop cleanly and keep everything processed so far
            stopped_by_user = True

        last_frame = max(frames_processed - 1, 0)
        end_time = video_time if live else last_frame / fps
        for track in tracker.finish():
            log_ended(track, last_frame, end_time, "run_stopped" if live else "video_end")
        log.run_finished(frames_processed=frames_processed, stopped_by_user=stopped_by_user)
    finally:
        if output is not None:
            output.close()
        log.close()
        if display:
            cv2.destroyAllWindows()

    return RunSummary(
        frames_processed=frames_processed,
        output_path=output.path if output is not None else None,
        events_path=log.path,
        event_counts=dict(log.counts),
        stopped_by_user=stopped_by_user,
        elapsed_seconds=time.perf_counter() - started,
        detection_seconds=detection_seconds,
        live=live,
        crossings_by_class=dict(crossings_by_class),
        queued=queued,
    )


BACKENDS = ("pytorch", "hailo")


def detection_classes(settings: Settings) -> tuple[str, ...]:
    """The settings file decides which species are kept; people and vehicles are also detected,
    only so crossing snapshots can blur them."""
    return tuple(settings.target_classes) + tuple(c for c in PRIVACY_CLASSES if c not in settings.target_classes)


def build_detector(settings: Settings, device_name: str = "", backend: str = "pytorch") -> tuple[DetectFn, str]:
    """Load NanoDetector.

    ``pytorch`` (default): the .pt weights through the existing video_detector module, on the
    processor (or ``device_name``). ``hailo``: the compiled .hef on the AI HAT+ (``hailo_detector``);
    if the chip or its software is not available, this prints why and falls back to ``pytorch``.
    The returned detector may have a ``close()`` method; call it when done.
    Modules are imported here, not at module import, so the rest of this file can be used and
    tested without the model."""
    if backend not in BACKENDS:
        raise ValueError(f"Unknown detector backend {backend!r}; choose one of {', '.join(BACKENDS)}.")
    if backend == "hailo":
        if settings.detection.image_size != 640:
            print(f"Note: detection.image_size={settings.detection.image_size} is ignored; the Hailo model uses 640.")
        if settings.detection.confidence < 0.2:
            print("Note: the Hailo model only reports confidences of 0.2 or more.")
        try:
            from hailo_detector import HailoDetector

            detector = HailoDetector(detection_classes(settings), settings.detection.confidence)
            return detector, "Hailo-8 (AI HAT+)"
        except Exception as error:  # noqa: BLE001 - HailoRT's own errors derive from Exception only
            if not (isinstance(error, (ImportError, OSError, RuntimeError))
                    or type(error).__module__.startswith("hailo_platform")):
                raise
            print(f"Note: Hailo backend unavailable ({error}); using PyTorch instead.", file=sys.stderr)

    import video_detector as vd
    from utils.torch_utils import select_device  # yolov5 path is added by video_detector

    if not vd.WEIGHTS_PATH.is_file():
        raise FileNotFoundError(f"NanoDetector weights not found: {vd.WEIGHTS_PATH}")
    device = select_device(device_name)
    model = vd.DetectMultiBackend(vd.WEIGHTS_PATH, device=device, dnn=False, data=None, fp16=False)
    image_size = settings.detection.image_size
    model.warmup(imgsz=(1, 3, image_size, image_size))
    confidence = settings.detection.confidence
    classes = detection_classes(settings)

    def detect(frame: np.ndarray) -> list[Detection]:
        return vd.detect_frame(model, frame, image_size, confidence, classes)

    detect.model_name = vd.WEIGHTS_PATH.name  # recorded in the run_started event
    return detect, str(device)


def start_uploader(outbox_path: Path, required: bool = False, env_path: Path | None = None):
    """Start the background uploader for this run, or return None (with a note) if the upload
    settings (.env.device) are missing or invalid. With ``required`` that is an error instead."""
    from uploader import DEVICE_ENV_PATH, BackgroundUploader, ConfigError, load_config

    try:
        config = load_config(env_path or DEVICE_ENV_PATH)
    except ConfigError as error:
        if required:
            raise
        print(f"Upload: off ({error}); crossings stay queued for src/uploader.py.")
        return None
    uploader = BackgroundUploader(outbox_path, config)
    print(f"Upload:   to the dashboard every {uploader.interval:g} s as device '{config.device_id}' "
          "(last pass when the run stops)")
    return uploader.start()


def resolve_video(requested: Path) -> Path:
    path = requested if requested.is_absolute() else PROJECT_ROOT / requested
    if not path.is_file():
        raise FileNotFoundError(f"Input video does not exist: {path}")
    return path


def source_name(spec: SourceSpec) -> str:
    """Name used for the default config file and the output files."""
    if spec.kind == "file":
        return spec.path.stem
    if spec.kind == "webcam":
        return f"webcam{spec.index}"
    return spec.kind


def parse_size(text: str) -> tuple[int, int]:
    try:
        width, height = (int(part) for part in text.lower().split("x"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected WIDTHxHEIGHT, for example 1280x720, got {text!r}") from None
    if width < 32 or height < 32:
        raise argparse.ArgumentTypeError("camera size must be at least 32x32")
    return width, height


def _relative(path: Path) -> str:
    try:
        return Path(path).resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return str(path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Detect, track and raise zone-triggered warnings on a recorded video or a live camera."
    )
    parser.add_argument("source", metavar="SOURCE",
                        help="Input video path, 'picamera' (Raspberry Pi camera), or 'webcam' / 'webcam:N'.")
    parser.add_argument("--config", type=Path, help="Zone/settings file (default: config/<name>.json).")
    parser.add_argument("--device", default="", help="Inference device, for example cpu or 0 (default: auto).")
    parser.add_argument("--backend", choices=BACKENDS, default="pytorch",
                        help="Where NanoDetector runs: pytorch (processor, default) or hailo "
                             "(Raspberry Pi AI HAT+; falls back to pytorch if unavailable).")
    parser.add_argument("--no-display", action="store_true", help="Do not open the playback window.")
    parser.add_argument("--max-frames", type=int, help="Stop after this many frames.")
    parser.add_argument("--camera-size", type=parse_size, default=DEFAULT_CAMERA_SIZE, metavar="WxH",
                        help="Live camera frame size (default: 1280x720).")
    parser.add_argument("--camera-fps", type=float, default=DEFAULT_CAMERA_FPS,
                        help="Live camera frame rate to request (default: %(default)s).")
    parser.add_argument("--save-video", action="store_true",
                        help="Live camera only: also save the annotated video (video files are always saved).")
    parser.add_argument("--queue", action=argparse.BooleanOptionalAction, default=None,
                        help="Add detections and crossings to the dashboard upload queue (default: on for a camera, "
                             "off for a video file, so test footage stays out of the statistics).")
    parser.add_argument("--upload", action=argparse.BooleanOptionalAction, default=None,
                        help="Send queued detections and crossings to the dashboard during the run (background uploader, "
                             "every 15 s, settings from .env.device). Default: on whenever the queue is on "
                             "and .env.device exists.")
    parser.add_argument("--outbox", type=Path, default=OUTBOX_PATH,
                        help="Upload queue file (default: events/outbox.sqlite3).")
    parser.add_argument("--device-id", default=socket.gethostname(),
                        help="Name of this monitoring unit in uploaded records (default: the computer name).")
    args = parser.parse_args(argv)
    if args.max_frames is not None and args.max_frames < 1:
        print("Error: --max-frames must be at least 1.", file=sys.stderr)
        return 2
    if args.camera_fps <= 0:
        print("Error: --camera-fps must be positive.", file=sys.stderr)
        return 2
    if args.upload and args.queue is False:
        print("Error: --upload needs the upload queue; drop --no-queue.", file=sys.stderr)
        return 2

    spec = parse_source(args.source)
    try:
        if spec.kind == "file":
            spec = SourceSpec("file", path=resolve_video(spec.path))
        config_path = args.config or CONFIG_DIR / f"{source_name(spec)}.json"
        if not config_path.is_absolute():
            config_path = PROJECT_ROOT / config_path
        if not config_path.is_file():
            raise FileNotFoundError(
                f"No zone settings for this source: {config_path}. Create it (see config/) or pass --config."
            )
        settings = load_settings(config_path)
        if abs(settings.detection.iou - DETECTOR_IOU) > 1e-9:
            print(f"Note: detection.iou={settings.detection.iou} is ignored; the existing detector uses {DETECTOR_IOU}.")
        detect, device = build_detector(settings, args.device, args.backend)
        with contextlib.ExitStack() as cleanup:
            if hasattr(detect, "close"):
                cleanup.callback(detect.close)
            source = cleanup.enter_context(open_source(spec, args.camera_size, args.camera_fps))
            camera_stream = None
            if spec.kind == "picamera":
                camera_stream = LiveCameraStream()
                camera_stream.start()
                cleanup.callback(camera_stream.stop)
            use_queue = source.info.live if args.queue is None else args.queue
            outbox_path = args.outbox if args.outbox.is_absolute() else PROJECT_ROOT / args.outbox
            print(f"Input:    {source.info.description}")
            if camera_stream is not None:
                host, port = camera_stream.address
                print(f"Dashboard camera: http://{host}:{port}/stream.mjpg")
            print(f"Settings: {config_path}")
            print(f"Device:   {device}")
            print(f"Upload queue: {outbox_path if use_queue else 'off (crossings are only logged)'}")
            if source.info.live:
                print("Live mode: press q or Esc in the window, or Ctrl+C here, to stop safely.")
            elif not args.no_display:
                print("Press q or Esc in the playback window to stop safely.")
            # Create the queue file before the uploader thread opens it: two connections setting
            # up a brand-new SQLite file at once can fail with "database is locked".
            outbox = Outbox(outbox_path) if use_queue else None
            if outbox is not None:
                cleanup.callback(outbox.close)  # also closed below; closing twice is harmless
            start = use_queue and args.upload is not False
            uploader = start_uploader(outbox_path, required=bool(args.upload)) if start else None
            if uploader is not None:
                cleanup.callback(uploader.stop)
            try:
                summary = process_source(source, settings, detect, display=not args.no_display,
                                         max_frames=args.max_frames, save_video=True if args.save_video else None,
                                         outbox=outbox, device_id=args.device_id,
                                         frame_publisher=camera_stream.publish if camera_stream else None)
                if uploader is not None:
                    uploader.stop()  # last pass first, so the summary below shows what was sent
                queue_counts = outbox.counts() if outbox is not None else None
            finally:
                if outbox is not None:
                    outbox.close()
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as error:  # SettingsError is a ValueError
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # Ctrl+C before processing started (e.g. while the model loads)
        print("Stopped before processing started.", file=sys.stderr)
        return 130

    per_frame_ms = summary.detection_seconds / summary.frames_processed * 1000 if summary.frames_processed else 0.0
    print(f"Frames processed: {summary.frames_processed}")
    print(f"Elapsed time: {summary.elapsed_seconds:.2f} seconds")
    print(f"Average processing FPS: {summary.processing_fps:.2f}")
    print(f"Average detection time: {per_frame_ms:.1f} ms/frame")
    print(f"Tracks started: {summary.event_counts['track_started']}, "
          f"warnings: {summary.event_counts['warning_triggered']}, tracks ended: {summary.event_counts['track_ended']}")
    by_class = ", ".join(f"{name} {count}" for name, count in sorted(summary.crossings_by_class.items()))
    print(f"Crossings: {summary.event_counts['crossing']}" + (f" ({by_class})" if by_class else ""))
    if queue_counts is not None:
        print(f"Queued for upload: {summary.queued} this run; queue now holds "
              f"{queue_counts['pending']} pending, {queue_counts['uploaded']} uploaded")
    if summary.output_path is not None:
        print(f"Annotated video: {summary.output_path}")
    else:
        print("Annotated video: not saved (live run; add --save-video to record one)")
    print(f"Event records:   {summary.events_path}")
    if summary.stopped_by_user:
        print("Stopped by user; the processed portion was saved.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
