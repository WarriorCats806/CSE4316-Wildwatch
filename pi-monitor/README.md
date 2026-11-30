# WildWatch Pi Monitor

This directory contains the optional edge-monitoring pipeline from the teammate branch. It runs separately from the React dashboard and from `../ai-service`.

Read [`docs/RUNNING.md`](docs/RUNNING.md) for the full setup, video/camera commands, Supabase device-token registration, and the Hailo AI HAT+ backend. A live Pi camera run also serves annotated frames to Overview on `http://127.0.0.1:8765`; open the hosted dashboard on the Pi and select **Connect Pi camera**. The stream is local to the Pi and stops with the monitor. On Raspberry Pi OS, the monitor uses a venv with `--system-site-packages` so it can see Picamera2 and HailoRT. The Pi dependency set and model code are intentionally isolated from `../ai-service` because they use different Python and PyTorch versions.

The model files are not included: place `NanoDetector_YOLOv5m_v1.pt` in `models/` for CPU inference and class names. Hailo mode also needs a compatible `NanoDetector_YOLOv5m_v1.hef` in `models/` and the Hailo runtime/device.
