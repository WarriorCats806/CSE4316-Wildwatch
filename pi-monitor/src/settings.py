"""Load and validate wildlife-crossing monitor settings from JSON files in config/.

A per-video file is merged on top of config/default.json: nested objects are merged
key by key, and any other value (including lists such as polygons) replaces the default.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = PROJECT_ROOT / "config"
DEFAULT_CONFIG = CONFIG_DIR / "default.json"

# Class names in index order, read from models/NanoDetector_YOLOv5m_v1.pt (model.names).
MODEL_CLASSES = (
    "human", "coyote", "fox", "mountain lion", "elk", "deer", "unknown canid", "domestic dog",
    "bear", "lagomorph", "bobcat", "pronghorn", "bighorn sheep", "unknown ungulate", "vehicle",
    "wolf", "moose", "cattle", "badger", "unknown cervid", "rabbit", "horse", "unknown cat",
    "turkey", "domestic sheep",
)

_SCHEMA = {
    "description": None,
    "location_label": None,
    "target_classes": None,
    "detection": {"confidence", "iou", "image_size"},
    "tracker": {"iou_threshold", "max_missed_frames", "min_hits", "class_aware"},
    "warning": {"cooldown_seconds", "hold_seconds"},
    "zones": {"road", "warning_zone"},
}


class SettingsError(ValueError):
    """Raised when a settings file is missing, malformed, or has invalid values."""


Point = tuple[float, float]


@dataclass(frozen=True)
class DetectionSettings:
    confidence: float
    iou: float
    image_size: int


@dataclass(frozen=True)
class TrackerSettings:
    iou_threshold: float
    max_missed_frames: int
    min_hits: int
    class_aware: bool


@dataclass(frozen=True)
class WarningSettings:
    cooldown_seconds: float
    hold_seconds: float


@dataclass(frozen=True)
class Settings:
    location_label: str
    target_classes: tuple[str, ...]
    detection: DetectionSettings
    tracker: TrackerSettings
    warning: WarningSettings
    road: tuple[Point, ...]
    warning_zone: tuple[Point, ...]
    sources: tuple[Path, ...]


def load_settings(path: Path | None = None, default_path: Path = DEFAULT_CONFIG) -> Settings:
    """Load the default settings, merge an optional per-video file on top, and validate."""
    data = _read_json(default_path)
    sources = [default_path]
    if path is not None:
        data = _merge(data, _read_json(path))
        sources.append(path)
    try:
        return _build(data, tuple(sources))
    except SettingsError as error:
        raise SettingsError(f"{' + '.join(p.name for p in sources)}: {error}") from None


def _read_json(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SettingsError(f"Settings file not found: {path}") from None
    except json.JSONDecodeError as error:
        raise SettingsError(f"{Path(path).name}: invalid JSON ({error})") from None
    if not isinstance(data, dict):
        raise SettingsError(f"{Path(path).name}: top level must be a JSON object")
    return data


def _merge(base: dict, override: dict) -> dict:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _build(data: dict, sources: tuple[Path, ...]) -> Settings:
    for key, value in data.items():
        if key not in _SCHEMA:
            raise SettingsError(f"unknown setting '{key}'")
        allowed = _SCHEMA[key]
        if allowed is not None:
            if not isinstance(value, dict):
                raise SettingsError(f"'{key}' must be an object")
            for sub_key in value:
                if sub_key not in allowed:
                    raise SettingsError(f"unknown setting '{key}.{sub_key}'")

    detection = _section(data, "detection")
    tracker = _section(data, "tracker")
    warning = _section(data, "warning")
    zones = _section(data, "zones")

    label = _require(data, "location_label")
    if not isinstance(label, str) or not label.strip():
        raise SettingsError("'location_label' must be a non-empty string")

    return Settings(
        location_label=label.strip(),
        target_classes=_target_classes(_require(data, "target_classes")),
        detection=DetectionSettings(
            confidence=_number(detection, "detection.confidence", 0.0, 1.0),
            iou=_number(detection, "detection.iou", 0.0, 1.0),
            image_size=_integer(detection, "detection.image_size", 32),
        ),
        tracker=TrackerSettings(
            iou_threshold=_number(tracker, "tracker.iou_threshold", 0.0, 1.0),
            max_missed_frames=_integer(tracker, "tracker.max_missed_frames", 0),
            min_hits=_integer(tracker, "tracker.min_hits", 1),
            class_aware=_boolean(tracker, "tracker.class_aware"),
        ),
        warning=WarningSettings(
            cooldown_seconds=_number(warning, "warning.cooldown_seconds", 0.0),
            hold_seconds=_number(warning, "warning.hold_seconds", 0.0),
        ),
        road=_polygon(zones, "zones.road"),
        warning_zone=_polygon(zones, "zones.warning_zone"),
        sources=sources,
    )


def _require(data: dict, key: str):
    if key not in data:
        raise SettingsError(f"missing required setting '{key}'")
    return data[key]


def _section(data: dict, key: str) -> dict:
    return {f"{key}.{name}": value for name, value in _require(data, key).items()}


def _number(section: dict, key: str, low: float, high: float | None = None) -> float:
    value = _require(section, key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SettingsError(f"'{key}' must be a number")
    if value < low or (high is not None and value > high):
        bounds = f"between {low} and {high}" if high is not None else f"at least {low}"
        raise SettingsError(f"'{key}' must be {bounds} (got {value})")
    return float(value)


def _integer(section: dict, key: str, low: int) -> int:
    value = _require(section, key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise SettingsError(f"'{key}' must be a whole number")
    if value < low:
        raise SettingsError(f"'{key}' must be at least {low} (got {value})")
    return value


def _boolean(section: dict, key: str) -> bool:
    value = _require(section, key)
    if not isinstance(value, bool):
        raise SettingsError(f"'{key}' must be true or false")
    return value


def _target_classes(value) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise SettingsError("'target_classes' must be a non-empty list")
    for name in value:
        if name not in MODEL_CLASSES:
            raise SettingsError(f"'target_classes' has '{name}', which is not a NanoDetector class")
    if len(set(value)) != len(value):
        raise SettingsError("'target_classes' contains duplicates")
    return tuple(value)


def _polygon(section: dict, key: str) -> tuple[Point, ...]:
    value = _require(section, key)
    if not isinstance(value, list) or len(value) < 3:
        raise SettingsError(f"'{key}' must be a list of at least 3 [x, y] points")
    points = []
    for point in value:
        if (
            not isinstance(point, list)
            or len(point) != 2
            or any(isinstance(c, bool) or not isinstance(c, (int, float)) for c in point)
        ):
            raise SettingsError(f"'{key}' has an invalid point {point!r}; use [x, y]")
        if not all(0.0 <= c <= 1.0 for c in point):
            raise SettingsError(f"'{key}' point {point!r} is outside the 0-1 frame range")
        points.append((float(point[0]), float(point[1])))
    area = sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1])) / 2
    if abs(area) < 1e-6:
        raise SettingsError(f"'{key}' has no area (points are repeated or in a line)")
    return tuple(points)
