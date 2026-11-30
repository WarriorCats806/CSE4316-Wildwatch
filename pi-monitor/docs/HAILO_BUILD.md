# Building the Hailo model (`.hef`)

How `models/NanoDetector_YOLOv5m_v1.hef` was made from the NanoDetector weights so it runs on
the Raspberry Pi AI HAT+ (Hailo-8). Built on 2026-11-26. Use this to rebuild it, for example
after the weights are fine-tuned. Running the result is covered in `docs/RUNNING.md`
("Detection on the AI HAT+").

The scripts are in `tools/hailo/`. Every script refuses to overwrite an existing output.

## Overview

```
NanoDetector_YOLOv5m_v1.pt
  -> export to ONNX (PC, YOLOv5 export.py)          NanoDetector_YOLOv5m_v1.onnx
  -> simplify (WSL, onnx-simplifier)                 NanoDetector_YOLOv5m_v1.sim.onnx
  -> parse (WSL, Hailo Dataflow Compiler)            ~/hailo_build/nanodetector_parsed.har
  -> quantize with 700 calibration images (WSL)      ~/hailo_build/nanodetector_quantized.har
  -> compile (WSL)                                   ~/hailo_build/nanodetector.hef
  -> copy                                            models/NanoDetector_YOLOv5m_v1.hef
```

The result (2026-11-26 build): 19.6 MiB, 3 contexts, sha256
`83975a89ec4263936a7856d3473a3c14e89150da24d6111131d9ffa758b81313`. All model files in
`models/` are kept out of Git, so the Pi needs its own copy of the `.hef` (copied by hand).

## What you need

| Item | Version used | Notes |
| --- | --- | --- |
| PC | Windows 11, i7-1255U, 16 GB RAM, no GPU | Compiling runs on the processor only. |
| WSL2 Ubuntu | 22.04, Python 3.10 | The Hailo compiler runs only on x86-64 Linux. `C:\Users\<you>\.wslconfig` was set to `memory=12GB`, `swap=16GB`; quantizing needs a lot of memory. |
| Ubuntu packages | `python3.10-venv`, `python3.10-dev`, `python3-tk`, `build-essential`, `graphviz`, `libgraphviz-dev`, `pkg-config` | Installed with `sudo apt install` (needs your password). |
| Hailo Dataflow Compiler | 3.33.0 (`hailo_dataflow_compiler-3.33.0-py3-none-linux_x86_64.whl`) | From the Hailo Developer Zone (free account). |
| HailoRT wheel | 4.23.0 (`hailort-4.23.0-cp310-cp310-linux_x86_64.whl`) | Same site. **Must match the HailoRT on the Pi** (`hailo-all` 5.1.1 = HailoRT 4.23.0), or the Pi cannot load the `.hef`. |
| `onnx` in the project `.venv` | 1.23.2 | Needed only for the export (step 2). Not in `requirements.txt`. |

The compiler environment (`~/hailo_dfc_venv`, 3.9 GB) lives only in WSL, not in the project.
From Git Bash, run WSL commands as
`WSL_UTF8=1 MSYS_NO_PATHCONV=1 wsl.exe -d Ubuntu-22.04 --cd /home/<you> -- bash ...`.
Starting in the home folder keeps the Hailo tools' log files out of the project.

## Steps

Paths below are from inside WSL, where the project is
`/mnt/c/Users/<you>/Desktop/wildlife-crossing` (`$P` below).

### 1. Install the compiler (WSL, once)

```bash
bash $P/tools/hailo/install_dfc.sh /mnt/c/Users/<you>/Downloads
```

Creates `~/hailo_dfc_venv` with both wheels and runs `pip check`. Log: `~/hailo_dfc_install.log`.

### 2. Export to ONNX (PC, project `.venv`)

```powershell
.venv\Scripts\python.exe yolov5\export.py --weights models\NanoDetector_YOLOv5m_v1.pt --include onnx --imgsz 640 640 --batch-size 1 --device cpu --opset 11
```

Writes `models/NanoDetector_YOLOv5m_v1.onnx`: fixed 640x640 input, batch 1, opset 11.
`--simplify` is left off on purpose, because YOLOv5's export would then install packages by
itself; step 3 simplifies with the compiler environment's copy instead.

### 3. Simplify the ONNX (WSL)

```bash
bash $P/tools/hailo/simplify_onnx.sh
```

Writes `models/NanoDetector_YOLOv5m_v1.sim.onnx` (309 nodes). Check: on 6 video frames both
ONNX files matched PyTorch (largest raw output difference 0.0027, same confident detections).

### 4. Build the calibration images (PC, project `.venv`)

Quantizing turns the model into 8-bit numbers. It needs example images that look like real
input, to measure the value ranges inside the network.

```powershell
.venv\Scripts\python.exe tools\hailo\make_calibration_set.py .
.venv\Scripts\python.exe tools\hailo\add_trailcam_calibration.py .
```

`dataset/calibration/` (git-ignored) then holds 700 images:

- 500 frames, 100 evenly spaced from each of the 5 videos in `videos/input/`;
- 200 trail-camera images, 140 night infrared and 60 colour, chosen with a fixed seed so the
  same set comes out every time. Night images were included because the Pi camera is NoIR.

`dataset/calibration/SOURCES.md` lists the sources.

### 5. Turn the images into the model's input (PC or WSL)

```powershell
.venv\Scripts\python.exe tools\hailo\make_calib_array.py . <output folder>\calib_640_rgb.npy
```

Uses YOLOv5's own `letterbox` (square 640x640, grey padding, `auto=False`), then BGR to RGB.
This is exactly what `src/hailo_detector.py` feeds the chip at run time. The result is one
array of shape (700, 640, 640, 3), uint8, about 820 MiB. Keep it outside the project.

### 6. Parse (WSL, about 1 minute)

```bash
~/hailo_dfc_venv/bin/python $P/tools/hailo/hailo_parse.py
```

Reads the simplified ONNX and cuts it at the three detection-head convolutions
(`/model.24/m.0/Conv`, `m.1`, `m.2`). The rest of YOLOv5's head (box decoding and duplicate
removal) is not translated; step 7 adds Hailo's own version of it. Writes
`~/hailo_build/nanodetector_parsed.har`. In the Hailo graph these outputs are named
`conv65`, `conv74` and `conv82`.

### 7. Quantize and compile (WSL, about 2 h 45 min)

```bash
~/hailo_dfc_venv/bin/python $P/tools/hailo/hailo_build.py <path to calib_640_rgb.npy> > ~/hailo_build/build.log 2>&1
```

This writes two settings files to `~/hailo_build/` and then does the slow work.

`nanodetector.alls`, the model script:

| Line | Meaning |
| --- | --- |
| `normalization([0,0,0], [255,255,255])` | The chip takes 0–255 pixels; the model expects 0–1. |
| `change_output_activation(conv65/74/82, sigmoid)` | The sigmoid YOLOv5 applies in its head. |
| `nms_postprocess(nms_config.json, meta_arch=yolov5, engine=cpu)` | YOLOv5 box decoding and duplicate removal, done by HailoRT on the Pi's processor as part of the `.hef`. |
| `model_optimization_flavor(optimization_level=1, compression_level=0)` | Moderate quantization effort, no extra compression. |
| `model_optimization_config(calibration, batch_size=8, calibset_size=700)` | Use all 700 calibration images. |

`nms_config.json`, the post-processing settings:

- all 25 NanoDetector classes;
- score threshold 0.2, IoU 0.45, at most 100 boxes per class;
- YOLOv5's default anchors, as stored in the trained weights:
  - stride 8: (10,13) (16,30) (33,23)
  - stride 16: (30,61) (62,45) (59,119)
  - stride 32: (116,90) (156,198) (373,326)

The monitor's own confidence threshold is applied afterwards in `src/hailo_detector.py`. Boxes
below 0.2 never reach it.

Time taken on the 2026-11-26 build:

| Stage | Time |
| --- | --- |
| Quantize | 127 min, mostly "Bias Correction" (113 min) |
| Compile | 39 min, mostly fitting the network onto the chip (35 min) |

The compiler suggests `performance_param(compiler_optimization_level=max)` for more speed, at
the cost of a much longer compile. It was not used: 26 ms per frame is already fast enough.

The script copies the result to `models/NanoDetector_YOLOv5m_v1.hef`, but only if that file
does not exist yet. Otherwise the new file stays at `~/hailo_build/nanodetector.hef`.

### 8. Put it on the Pi and check it

Copy the `.hef` to `~/wildlife-crossing/models/` on the Pi (for example with `scp`), then on
the Pi:

```bash
CHECK_HAILO=1 .venv/bin/python -m unittest tests.test_hailo_detector -v
.venv/bin/python src/crossing_monitor.py picamera --backend hailo
```

The first command runs the real-chip test: it must find the deer in a frame of
`stable_camera_deer_crossing_road.mp4`. Results of the 2026-11-26 build against PyTorch on the
Pi are in `docs/RUNNING.md`: 26 ms instead of 610 ms per frame, and 105 of 108 detections
agreeing.

## Rebuilding after new weights

- Give the new files a new version name (`..._v2.pt`, `..._v2.hef`) and keep v1. The scripts
  and `src/hailo_detector.py` use the v1 file names, so update those names deliberately.
- If the class list changes, update `"classes"` in `hailo_build.py`. If training changed the
  anchors, update the anchors too (they are in the checkpoint as `model.model[-1].anchors`
  times the stride).
- Repeat steps 2–8. Calibration images only need rebuilding if the kind of footage changes.
- If the Pi's HailoRT is upgraded, rebuild with the matching compiler release.

## Credits

The calibration set includes 200 images from "Trailcam Detection" v2, provided by a Roboflow user
(workspace `trail-camera-training`) on Roboflow Universe, https://universe.roboflow.com/trail-camera-training/trailcam-detection/dataset/2,
licensed CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/). The images were used unchanged,
only to calibrate quantization, not for training.
