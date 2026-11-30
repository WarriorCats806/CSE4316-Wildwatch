"""Zone preview: draw the configured road and warning zones on sample video frames.

Visual review only. It does not load the model, run detection, tracking, or warnings.

For each video, evenly spaced frames are saved as PNGs with:
* the zones from ``config/<video stem>.json`` (drawn by ``overlay.draw_zones``), or a clear
  "no zones configured" note if that file does not exist. Polygons are never invented;
* a 10 % coordinate grid labelled 0.1-0.9, to help read or adjust zone coordinates;
* a header with the frame number, video time, zone status, and a camera-motion check.

Zone status is ``DRAFT`` when the config's description mentions "draft", ``CONFIGURED``
otherwise, and ``NONE`` when there is no config file.

The camera-motion check matches ORB features between consecutive sampled frames and takes
the median displacement. A large value means the camera moves or a large object crosses the
frame, so check the frames by eye. A small value does NOT prove a fixed camera: burned-in
text, a dashboard, or the car bonnet in dashcam footage stay still and pull it down.

Output goes to a new folder ``videos/output/zone_preview_<UTC time>/``; files are written in
exclusive-create mode, so nothing existing is ever overwritten.

Usage:
    .venv/Scripts/python.exe src/zone_preview.py                 # every video in videos/input
    .venv/Scripts/python.exe src/zone_preview.py videos/input/turkey_crossing.mp4 --frames 8
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

from overlay import draw_zones
from settings import CONFIG_DIR, PROJECT_ROOT, SettingsError, load_settings

INPUT_DIR = PROJECT_ROOT / "videos" / "input"
OUTPUT_ROOT = PROJECT_ROOT / "videos" / "output"
VIDEO_SUFFIXES = {".mp4", ".avi", ".mov", ".mkv"}
MOVING_CAMERA_THRESHOLD = 0.03  # median background shift, as a fraction of the frame diagonal
HEADER_COLOUR = (25, 25, 25)
FLAG_COLOUR = (0, 0, 200)
GRID_COLOUR = (255, 255, 255)
FONT = cv2.FONT_HERSHEY_SIMPLEX


@dataclass(frozen=True)
class ZoneConfig:
    status: str  # "DRAFT", "CONFIGURED" or "NONE"
    path: Path | None
    road: tuple | None = None
    warning_zone: tuple | None = None


# ---- pure helpers ---------------------------------------------------------------------


def sample_frame_indices(frame_count: int, count: int) -> list[int]:
    """Evenly spaced frame indices from the first to the last frame, without duplicates."""
    if frame_count <= 0 or count <= 0:
        return []
    if count == 1:
        return [0]
    step = (frame_count - 1) / (count - 1)
    return sorted({round(i * step) for i in range(count)})


def preview_filename(video_stem: str, frame_index: int, fps: float) -> str:
    """e.g. simulated_wildlife_road3_f0096_t3.20s.png"""
    return f"{video_stem}_f{frame_index:04d}_t{frame_index / fps:.2f}s.png"


def config_path_for(video: Path, config_dir: Path = CONFIG_DIR) -> Path:
    return config_dir / f"{video.stem}.json"


def load_zone_config(video: Path, config_dir: Path = CONFIG_DIR) -> ZoneConfig:
    """Zones for a video, or status NONE if it has no config file. Invalid files raise SettingsError."""
    path = config_path_for(video, config_dir)
    if not path.exists():
        return ZoneConfig("NONE", None)
    settings = load_settings(path)
    description = json.loads(path.read_text(encoding="utf-8")).get("description", "")
    status = "DRAFT" if "draft" in str(description).lower() else "CONFIGURED"
    return ZoneConfig(status, path, settings.road, settings.warning_zone)


def create_run_dir(output_root: Path, now: datetime | None = None) -> Path:
    """Make a new, empty folder zone_preview_<UTC time>[_N]; never reuses an existing one."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    output_root.mkdir(parents=True, exist_ok=True)
    index = 1
    while True:
        path = output_root / (f"zone_preview_{stamp}" if index == 1 else f"zone_preview_{stamp}_{index}")
        try:
            path.mkdir()
            return path
        except FileExistsError:
            index += 1


def write_png_exclusive(path: Path, image: np.ndarray) -> None:
    """Write a PNG, refusing (FileExistsError) if the file already exists."""
    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        raise OSError(f"Could not encode {path.name}")
    with open(path, "xb") as handle:
        handle.write(encoded.tobytes())


def estimate_camera_shift(frame_a: np.ndarray, frame_b: np.ndarray) -> float | None:
    """Median feature displacement between two frames as a fraction of the frame diagonal.

    Returns None when too few features match to judge.
    """
    gray_a = cv2.cvtColor(frame_a, cv2.COLOR_BGR2GRAY)
    gray_b = cv2.cvtColor(frame_b, cv2.COLOR_BGR2GRAY)
    orb = cv2.ORB_create(nfeatures=1000)
    kp_a, des_a = orb.detectAndCompute(gray_a, None)
    kp_b, des_b = orb.detectAndCompute(gray_b, None)
    if des_a is None or des_b is None or len(kp_a) < 10 or len(kp_b) < 10:
        return None
    matches = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(des_a, des_b)
    if len(matches) < 10:
        return None
    shifts = [np.hypot(*np.subtract(kp_b[m.trainIdx].pt, kp_a[m.queryIdx].pt)) for m in matches]
    height, width = frame_a.shape[:2]
    return float(np.median(shifts) / np.hypot(width, height))


def draw_grid(frame: np.ndarray) -> np.ndarray:
    """Light 10 % grid with 0.1-0.9 labels on the left and top edges."""
    height, width = frame.shape[:2]
    layer = frame.copy()
    scale = max(0.3, min(width, height) / 1500)
    for i in range(1, 10):
        x, y = round(width * i / 10), round(height * i / 10)
        cv2.line(layer, (x, 0), (x, height - 1), GRID_COLOUR, 1)
        cv2.line(layer, (0, y), (width - 1, y), GRID_COLOUR, 1)
    cv2.addWeighted(layer, 0.35, frame, 0.65, 0, dst=frame)
    for i in range(1, 10):
        x, y = round(width * i / 10), round(height * i / 10)
        _text(frame, f".{i}", (x + 2, height - 6), scale)  # x labels along the bottom
        _text(frame, f".{i}", (2, y - 3), scale)  # y labels along the left
    return frame


def header_lines(
    video_name: str,
    frame_index: int,
    last_frame: int,
    fps: float,
    zones: ZoneConfig,
    camera_shift: float | None,
) -> tuple[list[str], list[str]]:
    """(normal lines, flagged lines) for the preview header."""
    lines = [
        "ZONE PREVIEW - visual check only, no detection",
        f"{video_name}  frame {frame_index}/{last_frame}  t={frame_index / fps:.2f} s",
    ]
    if zones.status == "NONE":
        lines.append("Zones: NONE - no config file for this video")
    else:
        lines.append(f"Zones: {zones.status} ({zones.path.parent.name}/{zones.path.name})")
    flags = []
    if zones.status == "DRAFT":
        flags.append("DRAFT ZONES - not validated road boundaries")
    if camera_shift is None:
        flags.append("Camera motion: could not be measured")
    elif camera_shift >= MOVING_CAMERA_THRESHOLD:
        flags.append(f"MOTION MEASURED (shift {camera_shift:.0%}): camera or large object moves; fixed zones may not be valid")
    else:
        # Below the threshold is NOT proof of a fixed camera: burned-in text, a dashboard or a
        # car bonnet stay still in moving dashcam footage and pull the median down.
        lines.append(f"Low bg shift {camera_shift:.1%} (auto check; does not prove a fixed camera)")
    return lines, flags


def render_preview(frame: np.ndarray, zones: ZoneConfig, lines: Sequence[str], flags: Sequence[str]) -> np.ndarray:
    """Zones (if configured), grid, and a header panel above the frame. Returns a new image."""
    image = frame.copy()
    if zones.status != "NONE":
        draw_zones(image, zones.road, zones.warning_zone)
    draw_grid(image)
    width = image.shape[1]
    scale = max(0.4, min(0.7, width / 900))
    (_, text_h), _ = cv2.getTextSize("Ag", FONT, scale, 1)
    line_h = text_h + 10
    header = np.full((line_h * (len(lines) + len(flags)) + 8, width, 3), HEADER_COLOUR, dtype=np.uint8)
    for i, line in enumerate(lines):
        _text(header, line, (6, (i + 1) * line_h), scale, outline=False)
    for j, flag in enumerate(flags):
        top = (len(lines) + j) * line_h + 4
        cv2.rectangle(header, (0, top), (width - 1, top + line_h), FLAG_COLOUR, -1)
        _text(header, flag, (6, top + line_h - 6), scale, outline=False)
    return np.vstack([header, image])


def make_contact_sheet(images: Sequence[np.ndarray], columns: int = 3, tile_width: int = 480) -> np.ndarray:
    """Resize tiles to a common width and arrange them in rows (padded with dark tiles)."""
    tiles = []
    for image in images:
        height = round(image.shape[0] * tile_width / image.shape[1])
        tiles.append(cv2.resize(image, (tile_width, height), interpolation=cv2.INTER_AREA))
    tile_height = max(tile.shape[0] for tile in tiles)
    padded = [np.vstack([t, np.full((tile_height - t.shape[0], tile_width, 3), 20, np.uint8)]) for t in tiles]
    while len(padded) % columns:
        padded.append(np.full((tile_height, tile_width, 3), 20, np.uint8))
    rows = [np.hstack(padded[i:i + columns]) for i in range(0, len(padded), columns)]
    return np.vstack(rows)


# ---- video processing -----------------------------------------------------------------


def read_frames(video: Path, indices: Sequence[int]) -> dict[int, np.ndarray]:
    capture = cv2.VideoCapture(str(video))
    frames = {}
    try:
        for index in indices:
            capture.set(cv2.CAP_PROP_POS_FRAMES, index)
            ok, frame = capture.read()
            if ok:
                frames[index] = frame
    finally:
        capture.release()
    return frames


def preview_video(video: Path, run_dir: Path, frame_count_wanted: int, config_dir: Path = CONFIG_DIR) -> dict:
    """Write per-frame previews and a contact sheet for one video; return a summary."""
    capture = cv2.VideoCapture(str(video))
    if not capture.isOpened():
        raise OSError(f"Could not open video: {video}")
    fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    capture.release()

    zones = load_zone_config(video, config_dir)
    frames = read_frames(video, sample_frame_indices(total, frame_count_wanted))
    if not frames:
        raise OSError(f"No readable frames in {video}")
    ordered = sorted(frames)
    shifts = [estimate_camera_shift(frames[a], frames[b]) for a, b in zip(ordered, ordered[1:])]
    measured = [s for s in shifts if s is not None]
    camera_shift = max(measured) if measured else None

    rendered, written = [], []
    for index in ordered:
        lines, flags = header_lines(video.name, index, total - 1, fps, zones, camera_shift)
        image = render_preview(frames[index], zones, lines, flags)
        path = run_dir / preview_filename(video.stem, index, fps)
        write_png_exclusive(path, image)
        rendered.append(image)
        written.append(path)
    sheet_path = run_dir / f"{video.stem}_contact_sheet.png"
    write_png_exclusive(sheet_path, make_contact_sheet(rendered))
    return {
        "video": video.name,
        "frames": ordered,
        "fps": fps,
        "zone_status": zones.status,
        "config": zones.path,
        "camera_shift": camera_shift,
        "files": written,
        "contact_sheet": sheet_path,
    }


def _text(image: np.ndarray, text: str, origin, scale: float, outline: bool = True) -> None:
    if outline:
        cv2.putText(image, text, origin, FONT, scale, (0, 0, 0), 3, cv2.LINE_AA)
    cv2.putText(image, text, origin, FONT, scale, (255, 255, 255), 1, cv2.LINE_AA)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Draw configured zones on sample video frames (no detection).")
    parser.add_argument("videos", nargs="*", type=Path, help="Videos to preview (default: every video in videos/input).")
    parser.add_argument("--frames", type=int, default=6, help="Frames to sample per video (default: 6).")
    parser.add_argument("--output-root", type=Path, default=OUTPUT_ROOT, help="Parent folder for the new preview folder.")
    parser.add_argument("--config-dir", type=Path, default=CONFIG_DIR, help="Folder holding per-video zone configs.")
    args = parser.parse_args(argv)
    if args.frames < 1:
        print("Error: --frames must be at least 1.", file=sys.stderr)
        return 2

    videos = [v if v.is_absolute() else PROJECT_ROOT / v for v in args.videos] or sorted(
        p for p in INPUT_DIR.iterdir() if p.suffix.lower() in VIDEO_SUFFIXES
    )
    missing = [v for v in videos if not v.is_file()]
    if missing:
        print(f"Error: video not found: {missing[0]}", file=sys.stderr)
        return 1

    run_dir = create_run_dir(args.output_root)
    print(f"Preview folder: {run_dir}")
    for video in videos:
        try:
            summary = preview_video(video, run_dir, args.frames, args.config_dir)
        except (OSError, SettingsError) as error:
            print(f"  {video.name}: ERROR {error}", file=sys.stderr)
            continue
        shift = summary["camera_shift"]
        motion = "unmeasured" if shift is None else f"{shift:.1%}" + (" (motion)" if shift >= MOVING_CAMERA_THRESHOLD else "")
        print(f"  {summary['video']}: zones {summary['zone_status']}, camera shift {motion}, "
              f"frames {summary['frames']} -> {summary['contact_sheet'].name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
