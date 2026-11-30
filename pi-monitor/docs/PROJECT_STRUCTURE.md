# Project structure

This repository contains the wildlife road-crossing computer-vision prototype and the existing YOLOv5 checkout used for inference.

| Path | Purpose |
| --- | --- |
| `.venv/` | Local Python virtual environment and installed development dependencies. |
| `config/` | Monitor settings in JSON: `default.json` holds shared detection, tracker, and warning values; one file per video adds its road and warning-zone polygons (fractions of frame width and height) and may override defaults. Loaded and validated by `src/settings.py`. |
| `dashboard/` | Existing or future web dashboard assets and application code. |
| `dataset/` | Dataset material, including extracted raw video frames and downloaded Roboflow test datasets (`roboflow_deer_v1/`, `roboflow_trailcam_v2/`, CC BY 4.0). The downloads are kept out of Git. |
| `docs/` | Project documentation and design notes. `docs/RUNNING.md` explains how to run the pipeline, the zone preview, and the tests; `docs/HAILO_BUILD.md` how the AI HAT+ model was built. |
| `events/` | Storage for timestamped wildlife detection and warning event records. |
| `images/` | Image assets. None are tracked in Git now: the former `images/test/` wildlife test images were removed in November 2026; model testing uses the datasets in `dataset/`. |
| `models/` | Model weights used by the prototype. Keep the downloaded NanoDetector weights here. |
| `outputs/` | Generated prototype artifacts other than event records, such as reports. Currently empty: annotated videos are saved to `videos/output/` (see `videos/`). |
| `src/` | Application source code. `crossing_monitor.py` is the full pipeline and `zone_preview.py` the zone preview; `video_detector.py` is the existing detector they reuse. `docs/RUNNING.md` lists every module. |
| `tools/` | Helper scripts that are not part of the running pipeline. `tools/hailo/` rebuilds the AI HAT+ model (`models/*.hef`); see `docs/HAILO_BUILD.md`. |
| `tests/` | Automated checks for the prototype code, run with Python's built-in `unittest`. |
| `videos/` | Video assets; `videos/input/` contains recorded input footage. `videos/output/` holds generated annotated videos (`*_annotated.mp4` from the detector, `*_monitored.mp4` from the pipeline) and `zone_preview_*/` image folders. |
| `yolov5/` | Existing YOLOv5 repository, including its detection command and prior detection runs. Keep this checkout in place and do not modify its installation as part of project setup. |

At the repository root, `AGENTS.md` records project requirements and constraints. `requirements.txt` records project Python dependencies, `extract_frames.py` is the existing frame extraction utility, and `deer_test3.jpg` is an existing test image. Existing media and model files remain in their current locations.
