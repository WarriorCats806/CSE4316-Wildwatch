# Running the wildlife-crossing prototype

All commands are run from the project root with the project's virtual environment
(`.venv`, Python 3.11). No packages beyond those already installed are needed.

## What the prototype does (Phase 1)

It processes a **recorded** video frame by frame as if it were a camera feed, or an actual
camera (see [Camera feed](#camera-feed)):

1. Detects the target species with NanoDetector (YOLOv5m). The list is `target_classes` in
   `config/default.json`: deer, unknown cervid, coyote, fox, unknown canid, bobcat, mountain lion,
   unknown cat, rabbit, lagomorph, domestic dog and turkey (PRD FR-2). People and vehicles are
   never counted. The standalone `src/video_detector.py` script still shows deer, fox and dog only.
2. Tracks each animal across frames and gives it an ID.
3. Checks whether any part of each animal's box overlaps the configured warning zone. The box
   turns red as soon as any part of the animal reaches the zone and stays red until the whole
   box has left it, also where a zone edge runs diagonally.
4. Raises a **zone-triggered** warning when a tracked animal is in the warning zone.
5. Writes timestamped event records and an annotated video.

Limits to keep in mind:

- Warnings are zone-triggered only. There is **no trajectory prediction** yet.
- It is **not real time** on this CPU: about 2-4 frames per second against 30 fps video.
  Event timing uses video time (frame number / fps), so results do not depend on speed.
- Zones are fixed in image coordinates, so they are only meaningful for a **fixed camera**.

## Full pipeline

```bash
.venv/Scripts/python.exe src/crossing_monitor.py videos/input/stable_camera_deer_crossing_road.mp4
```

- A playback window opens; press `q` or `Esc` to stop safely (the processed part is kept).
- Add `--no-display` to run without the window, `--max-frames 30` for a short run,
  `--config <file>` to use a different settings file, `--device cpu` to pick the device.
- The video needs a settings file `config/<video name>.json` (see below).

Outputs, never overwriting earlier files:

| Output | Location |
| --- | --- |
| Annotated video | `videos/output/<video name>_monitored.mp4` (`_2`, `_3`, ... if it exists) |
| Event records | `events/<video name>_<UTC start time>.jsonl` |

## Camera feed

The same pipeline runs on a camera instead of a file:

```bash
# PC webcam (for testing); zones from an existing settings file
.venv/Scripts/python.exe src/crossing_monitor.py webcam --config config/stable_camera_deer_crossing_road.json

# Raspberry Pi camera (on the Pi), without a window, e.g. over SSH
python src/crossing_monitor.py picamera --no-display
```

- Sources: `picamera` (Raspberry Pi camera, through Picamera2), `webcam` or `webcam:N`
  (OpenCV camera N), or a video file path as before.
- The run continues until `q`/`Esc` in the window, **Ctrl+C** in the terminal, or `--max-frames`.
  Everything processed so far is kept, and open tracks end with `end_reason` `run_stopped`.
- Event timing uses the real clock: `video_time_s` is seconds since the run started and
  `recorded_at` / `detected_at` are the real UTC times of each event.
- Settings default to `config/picamera.json` or `config/webcamN.json`; pass `--config` otherwise.
  Zones for the Pi camera are defined once the camera is mounted.
- The annotated video is **not** saved by default for a camera, because a continuous
  recording would fill the disk. Add `--save-video` to record one; it plays back at the
  measured processing rate.
- `--camera-size 1280x720` (default) and `--camera-fps 30` (default) set what the camera is asked for.
- A `picamera` run also publishes annotated frames at `http://127.0.0.1:8765/stream.mjpg` with a status endpoint at `/health`. This endpoint binds to loopback only, so open the hosted dashboard in a browser on the Pi itself. On **Overview**, click **Connect Pi camera** and allow the browser's loopback/local-network permission if prompted. Set `WILDLIFE_CAMERA_ALLOWED_ORIGIN` only if you use a different dashboard origin.
- Picamera2 comes with Raspberry Pi OS. On the Pi, the Python environment must be created
  with `--system-site-packages` so it can see Picamera2; setup steps come with the Pi setup step.

Measured on this PC (CPU only, 1280x720 webcam): about 3.4 frames per second.
Measured on the Raspberry Pi 5 (CPU only, Pi camera at 1280x720): about 1.4 frames per second.

### Detection on the AI HAT+ (`--backend hailo`)

```bash
python src/crossing_monitor.py picamera --no-display --backend hailo
```

- Runs NanoDetector on the AI HAT+ (Hailo-8) from `models/NanoDetector_YOLOv5m_v1.hef`,
  the same weights compiled for the chip (8-bit, 640x640). The `.pt` file is still used for
  the class names. `--backend pytorch` (the processor) stays the default.
- If the chip, its driver or `hailo_platform` is missing (for example on the PC), the run
  prints why and uses PyTorch instead; the `Device:` line shows which one is running.
- Duplicate removal is built into the `.hef` (IoU 0.45) and it only reports confidences of
  0.2 or more; `detection.image_size` is ignored (always 640).
- Measured on the Raspberry Pi 5 (2026-11-26): detection 26 ms per frame instead of 610 ms;
  Pi camera at 1280x720 about **23 frames per second**; staged videos 12 FPS (1080x1920) and
  28 FPS (smaller video). On 114 sampled frames the chip and the processor agreed on 105 of
  108 detections (mean box overlap 0.92, confidence within 0.02 on average), and both counted
  the same crossings on the two test videos.
- HailoRT writes `hailort.log` in the folder it is started from (git-ignored).
- How the `.hef` was built, and how to rebuild it: `docs/HAILO_BUILD.md`.

## Crossings and the upload queue

A **crossing** is a tracked animal whose anchor point (bottom-centre of its box) enters the
`road` polygon. Each track counts once, however long it stays or if it leaves and returns;
every animal in a herd is its own track, so its own crossing. Each crossing is written to the
event log as a `crossing` record, with `warning_lead_s`: how many seconds before the crossing
that track's first warning fired (null if there was none).

Confirmed animal detections and crossings are added to a local upload queue, `events/outbox.sqlite3`, for the dashboard.
The queue is a SQLite file, so records survive Wi-Fi outages, crashes and power loss; uploaded
records are marked, never deleted. `src/uploader.py` sends them (see below).

- Camera runs queue confirmed animal detections and crossings by default; video-file runs do not, so test footage stays out
  of the dashboard statistics. Override with `--queue` or `--no-queue`.
- `--outbox <file>` uses a different queue file; `--device-id <name>` names this unit in
  queued records (default: the computer name, `raspberrypi` on the Pi).
- Each queued record has the dashboard `detections` fields plus `event_type`, `track_id`,
  `run_id`, `device_id`, `source_live` and `warning_lead_s`, and a UUID `id` so a retried
  upload cannot create a duplicate row.

Each queued detection and crossing also carries a **snapshot** (`src/snapshot.py`, PRD FR-13): a crop around
the animal, with its box outlined, at most 480 px on its longest side (typically 15-40 KB JPEG).
For privacy only the area around the animal is kept, and any person or vehicle inside the crop
is blurred first: the model also reports people and vehicles for this purpose only; they are never
tracked, logged or counted. The dashboard shows the snapshot when a record is opened.

The run summary prints the crossings per species and how many records the queue holds.

## Uploading detections and crossings to the dashboard

**Camera runs upload by themselves.** When the queue is on (the default for a camera) and
`.env.device` exists, `crossing_monitor.py` starts the uploader in the background: crossings
reach the dashboard within about 15 seconds, and a last pass runs when the run stops, so the
final crossings go out too. The run prints an `Upload:` line at the start and an `Uploader:`
line whenever records are sent. Without network the records simply stay queued.

- `--no-upload` keeps crossings queued on the device only (for example for a rehearsal you
  will upload later); `--no-queue` keeps them off the dashboard altogether.
- `--upload` makes missing or invalid upload settings an error instead of a note.
- Video-file runs do not queue (so do not upload) unless `--queue` is given.

The uploader can also run on its own, for example to send what an earlier run left queued:

```bash
python src/uploader.py            # upload every 15 s until Ctrl+C
python src/uploader.py --once     # one pass, then exit
```

It sends pending crossings in batches to the Supabase database function `ingest_crossings`
(created by `supabase/migrations/202611170001_add_crossing_ingest.sql` and extended for
snapshots by `202611180001_add_detection_images.sql`), which checks
the device's token and inserts the rows. Without network nothing is lost: records stay pending
and are retried on the next pass. A record the database refuses as invalid is set aside as
`rejected` with the reason, so it cannot block the queue. Sending the same record twice never
creates a second row.

Settings live in `.env.device` in the project folder. It is git-ignored and must stay private:

```dotenv
WILDLIFE_SUPABASE_URL=https://<project id>.supabase.co
WILDLIFE_SUPABASE_KEY=sb_publishable_...   # the public key; the uploader refuses a secret key
WILDLIFE_DEVICE_ID=raspberrypi
WILDLIFE_DEVICE_TOKEN=<random secret, generated on the device>
```

Registering a device: generate the token on the device, then add only its SHA-256 fingerprint
in the Supabase SQL Editor:
`insert into public.device_tokens (device_id, token_sha256) values ('<device id>', '<sha256 hex>');`
To stop a device uploading, set `revoked_at = now()` on its row.

The dashboard reloads its data every 15 seconds while its tab is open, so uploaded detections
and crossings appear without clicking Refresh.

## Zone preview (no detection)

Draws the configured zones and a coordinate grid on sample frames so zones can be checked
or designed before running the pipeline:

```bash
.venv/Scripts/python.exe src/zone_preview.py videos/input/stable_camera_deer_crossing_road.mp4 --frames 9
```

Images go to a new folder `videos/output/zone_preview_<UTC time>/`. Without arguments it
previews every video in `videos/input/`. The header's motion measurement is only a hint:
judge whether the camera is fixed by looking at the frames.

## Settings and zones

- `config/default.json`: shared values (target species, detection confidence, tracker and
  warning timing).
- `config/<video name>.json`: that video's `road` and `warning_zone` polygons, plus any
  overrides. Polygon points are `[x, y]` fractions of frame width and height, origin top-left.

| Video | Settings | Status |
| --- | --- | --- |
| `stable_camera_deer_crossing_road.mp4` | `config/stable_camera_deer_crossing_road.json` | Approved 2026-11-12. Fixed camera, staged scene (cut-out deer over a still photo). |
| `simulated_wildlife_road3.mp4` | `config/simulated_wildlife_road3.json` | Draft only. The camera moves, so fixed zones do not follow the road. |
| other videos in `videos/input/` | none | Moving or edited cameras; no zones defined. |

## Event records

One JSON object per line. Event types: `run_started`, `track_started`, `warning_triggered`
(`reason` is `entered` or `first_seen_inside`), `crossing` (`reason` is `entered_road` or
`first_seen_on_road`, plus `warning_lead_s`), `track_ended` (`end_reason` is `lost`,
`video_end`, or `run_stopped` for a camera run), `run_finished`. `run_started` also records
the `source` (description, whether it is a camera, whether video was saved). Each record has a UTC processing time (`recorded_at`); track
records also have `frame_index`, `video_time_s`, `track_id`, `animal_class`, `model_class`,
`confidence`, `bbox`, `zone`, and the dashboard's `detections` fields (`detected_at`,
`location_label`, `warning_triggered`, `warning_triggered_at`, `notes`). Crossings are
queued for the dashboard and uploaded by `src/uploader.py` (see
[Crossings and the upload queue](#crossings-and-the-upload-queue)).

## Original detection-only script

Unchanged, and still works on its own:

```bash
.venv/Scripts/python.exe src/video_detector.py videos/input/simulated_wildlife_road3.mp4
```

It saves `videos/output/<video name>_annotated.mp4` with boxes, labels and confidence only.

## Tests

```bash
.venv/Scripts/python.exe -m unittest discover -s tests
```

Tests use Python's built-in `unittest`, write only to temporary folders, and do not load
the model. To also run the three checks that load the real weights (about 30 seconds):

```bash
CHECK_MODEL=1 .venv/Scripts/python.exe -m unittest discover -s tests
```

In PowerShell, set the variable first: `$env:CHECK_MODEL = '1'`.

## Source modules

| Module | Role |
| --- | --- |
| `src/crossing_monitor.py` | Full pipeline command (video file or camera). |
| `src/frame_source.py` | Frame sources: video file, OpenCV webcam, Raspberry Pi camera. |
| `src/zone_preview.py` | Zone preview command. |
| `src/hailo_detector.py` | NanoDetector on the AI HAT+ (`--backend hailo`). |
| `src/video_detector.py` | Existing detector and detection-only playback (reused, unchanged). |
| `src/settings.py` | Loads and validates `config/*.json`. |
| `src/zones.py` | Zone geometry (point in polygon, bottom-centre of a box, box overlap). |
| `src/tracker.py` | IoU tracker with persistent IDs. |
| `src/warnings_logic.py` | Zone-triggered warning events and the warning-active state. |
| `src/crossings.py` | Crossing counter: a track entering the road, once per track. |
| `src/outbox.py` | SQLite upload queue for dashboard records (`events/outbox.sqlite3`). |
| `src/uploader.py` | Sends queued detections and crossings to the dashboard database (Supabase). |
| `src/snapshot.py` | Privacy-safe detection snapshot: crop, blur people/vehicles, JPEG. |
| `src/event_log.py` | JSON Lines event writer. |
| `src/overlay.py` | On-screen drawing. |
