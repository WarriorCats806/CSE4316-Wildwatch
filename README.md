# WildWatch Dashboard

A shared wildlife crossing dashboard for the Team 11 project. The frontend is a React and TypeScript app, demo data is local and fictional, and authenticated team members can read shared records from Supabase. The AI Analysis tab runs NanoDetector on uploaded media or a captured browser-camera frame. An optional Raspberry Pi monitor runs NanoDetector on camera/video frames, tracks crossings, and uploads privacy-filtered crossing records. The app does not control physical warning lights.

## Quick start

Requirements: Node.js 18+ and npm. (Vite and the local test command are pinned to support Node 18, including WSL distributions that still ship it.)

```bash
npm install
npm run dev
```

Open the local URL printed by Vite. Without Supabase environment variables, the app starts in **DEMO DATA** mode and shows fictional records. They are not live detections and are not written to a database.

## Tests and production build

```bash
npm test
npm run build
npm run preview
```

`npm run preview` serves the production build locally after `npm run build`.

## Run NanoDetector locally

The AI Analysis tab runs the NanoDetector YOLOv5m checkpoint on a test image or short video using the local computer. On Windows with Python 3.12, run the setup script from PowerShell:

```powershell
cd ai-service
.\setup.ps1
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000
```

In a second terminal at the repository root, run `npm run dev`, open **AI analysis**, and upload a JPEG, PNG, WebP, MP4, MOV, AVI, MKV, or WebM file. Videos must be at most 30 seconds and 100 MB; NanoDetector samples up to 30 frames (about one per second). The dashboard overlays detections at their sampled timestamps while the video plays. MP4 with H.264 is recommended for broad codec support. The setup script installs CUDA-enabled PyTorch 2.5.1 for local NVIDIA inference and the Python API dependencies. The first prediction downloads the approximately 169 MB weights file and pinned YOLOv5 code; later predictions reuse the local caches. Inference falls back to CPU if CUDA is unavailable. The confidence threshold defaults to the model publisher's 0.75 field setting and can be changed with `WILDLIFE_CONFIDENCE_THRESHOLD`.

This local test displays the predicted species, confidence, bounding boxes, device, and inference time or sampled video frames. It does not save uploaded media or predictions to Supabase. Configure `VITE_AI_SERVICE_URL` if the local inference service runs at a different URL. The adapter is selected by `WILDLIFE_MODEL=nanodetector`, allowing another model adapter to be added later without changing the dashboard response format.

### Manual browser-camera analysis on a Raspberry Pi

To run NanoDetector on the Pi itself, use 64-bit Raspberry Pi OS. Check that `uname -m` prints `aarch64`. The steps below install a project-managed Python 3.12 without replacing Raspberry Pi OS's system Python. Install the system prerequisites, clone the project, and set up the Python environment:

```bash
sudo apt update
sudo apt install -y git curl ca-certificates
git clone https://github.com/WarriorCats806/CSE4316-Wildwatch.git
cd CSE4316-Wildwatch/ai-service
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv python install 3.12
uv venv --python 3.12 .venv312
uv pip install --python .venv312/bin/python torch==2.5.1 torchvision==0.20.1
uv pip install --python .venv312/bin/python -r requirements.txt
```

The requirements pin `setuptools<82` because the YOLOv5 v7.0 model loader still imports `pkg_resources`, which setuptools removed in version 82. If you already created `.venv312`, update it with `uv pip install --python .venv312/bin/python -r requirements.txt` before restarting the service.

Start the local API from the `ai-service` folder. Use the exact HTTPS origin of the dashboard you open on the Pi:

```bash
export WILDLIFE_ALLOWED_ORIGINS="https://main.d1wl0p3x5eowy5.amplifyapp.com"
.venv312/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Keep this terminal open. Open the hosted dashboard in a current browser on the same Pi and sign in. In **AI analysis**, choose **Open live camera** and grant camera permission. Choose **Capture frame**, then run NanoDetector to analyze the still image. The browser must expose the attached camera; if the preview does not start, check that the camera is enabled and appears to the browser. The first prediction downloads the model weights and pinned YOLOv5 source; CPU inference on a Pi can be slow. The dashboard preview is live, but inference is on-demand and does not continuously analyze or record video.

### Continuous Raspberry Pi monitor

The optional edge monitor is in [`pi-monitor/`](pi-monitor/README.md). It supports camera/video detection, animal tracking, crossing-zone events, local queueing, and token-authenticated Supabase uploads. Follow [`pi-monitor/docs/RUNNING.md`](pi-monitor/docs/RUNNING.md) for camera, video, Hailo, zones, and device-token setup. Its Supabase migrations are listed below.

The Pi monitor and the browser-camera preview are separate workflows; stop one before opening the camera in the other. They also use separate Python environments: `ai-service/.venv312` is for the FastAPI image/video analysis endpoint (Python 3.12 and PyTorch 2.5.1); `pi-monitor/.venv` is for the continuous monitor (Raspberry Pi OS Python and the versions in `pi-monitor/requirements-pi.txt`, including PyTorch 2.14.1 for CPU inference and system Picamera2/Hailo packages). Do not install one component's requirements into the other environment. The Pi monitor keeps its own bundled YOLOv5 under `pi-monitor/yolov5`; it is not the online YOLOv5 copy used by `ai-service`.

Model files are not in Git. The Pi monitor needs `pi-monitor/models/NanoDetector_YOLOv5m_v1.pt` for CPU inference and to read class names; Hailo mode additionally needs `pi-monitor/models/NanoDetector_YOLOv5m_v1.hef`, built for the specific Hailo device. The HEF model is not included in the ZIP and requires a compatible Hailo AI HAT+.

### Use the hosted dashboard with a local service

The hosted HTTPS dashboard sends requests to `http://127.0.0.1:8000` on the computer viewing the page. Each user must install the Python service, start it, and keep its terminal open. In PowerShell, from the repository root, run:

```powershell
cd ai-service
$env:WILDLIFE_ALLOWED_ORIGINS = "https://your-branch.your-app-id.amplifyapp.com"
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Replace the example origin with the exact HTTPS origin in the browser address bar (scheme and hostname only; no path or trailing slash). If dependencies are not installed yet, run `cd ai-service; .\setup.ps1` once first. Check that `http://127.0.0.1:8000/health` returns a healthy response, then refresh the hosted AI Analysis page. Allow the browser's local-network access prompt if it appears. The app requests loopback access explicitly for browsers that require it.

## Interactive demo features

The Overview page is a static product preview with fictional wildlife examples. The high-risk indicator and virtual warning state represent the sample camera's 7:30 PM deer detection. System status is available in its own sidebar tab. There is no interactive wildlife simulator in this version. The overview preview does not control a real warning light or display the connected camera; use **AI analysis** for the browser camera preview and still capture.

The camera preview is a static presentation mock showing three fictional animals at 7:30 PM with example confidence and risk labels. It is not a live camera feed or GPS display. Dashboard analytics use the selected sample or Supabase records.

The recent detections table and detection history remain available for reviewing records. The camera snapshot examples are illustrative and are not stored in Supabase.

The System status tab reports the configured database connection, local image-analysis path, and last successful data refresh. Browser camera access is available in AI Analysis when the device and browser support it. In demo mode, the database status explicitly says it is displaying demo records.

In Detection history, **Export CSV** downloads every record matching the current search and filters (not only the visible page). In database mode, matching records are loaded from Supabase in pages before export. Demo records can also be exported.

## Shared database setup (Supabase)

1. One teammate creates a Supabase project and invites the rest of the group through the Supabase project access controls.
2. In the Supabase SQL Editor, run the migrations in timestamp order: [`202610180001_create_detections.sql`](supabase/migrations/202610180001_create_detections.sql), [`202611060001_require_authenticated_detections.sql`](supabase/migrations/202611060001_require_authenticated_detections.sql), [`202611170001_add_crossing_ingest.sql`](supabase/migrations/202611170001_add_crossing_ingest.sql), and [`202611180001_add_detection_images.sql`](supabase/migrations/202611180001_add_detection_images.sql). The first two set up the dashboard table and signed-in reads; the last two are needed only for Pi monitor uploads and authenticated snapshot reads. Browser writes remain disabled.
3. In **Project Settings → API**, copy the project URL and the public anon/publishable key.
4. Copy `.env.example` to `.env.local` and fill in the two values:

   ```dotenv
   VITE_SUPABASE_URL=https://your-project.supabase.co
   VITE_SUPABASE_ANON_KEY=your-public-anon-key
   ```

5. Optional: in the SQL Editor, run [`supabase/seed.sql`](supabase/seed.sql) to add seven clearly labeled fictional presentation records. The seed can be rerun safely and skips rows already inserted by ID.
6. In **Authentication → Sign In / Providers**, enable Email. In **Authentication → Users**, create or invite an account for each teammate. Teammates sign in with those credentials in WildWatch; account creation is managed from Supabase rather than the public app.
7. Restart `npm run dev`. The app requires sign-in in **DATABASE** mode. In **DEMO DATA** mode (when Supabase environment values are blank), the fictional preview remains open without an account. Add approved detection records using the Supabase Table Editor. Seed rows are fictional; keep them clearly labeled or omit the seed for a production database.

The table uses UTC `timestamptz`, nullable animal class, confidence, location, warning details, image reference, notes, and status. Confidence must be between 0 and 1. Authenticated users can read records; anonymous users cannot. The Pi stores only a SHA-256 hash of each device token in Supabase; the raw token stays in the git-ignored `.env.device` file. Do not put a service-role key in the frontend or on the device.

## Publish with AWS Amplify and GitHub

Amplify Hosting serves the Vite frontend from the group's GitHub repository. The checked-in [`amplify.yml`](amplify.yml) builds `dist`; Amplify rebuilds the site when changes reach the connected branch.

1. In AWS Amplify, choose **Deploy an app → GitHub**, then connect `WarriorCats806/CSE4316-Wildwatch` and the `main` branch. Authorize the AWS Amplify GitHub App for this repository only.
2. Keep the detected build settings (`npm ci`, `npm run build`, output directory `dist`).
3. Add `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` under the Amplify app's environment variables and redeploy. These are public browser settings; never put a Supabase service-role key in the frontend.
4. After Amplify creates the HTTPS domain, add it to Supabase **Authentication → URL Configuration** as the Site URL and an allowed redirect URL. Use **Authentication → Users** to invite the team.
5. Share the Amplify app with teammates who need deploy access. GitHub branches can provide separate preview deployments.

Amplify hosts the browser dashboard only. The manual AI Analysis service and optional Pi monitor run locally on their respective devices. To allow the hosted page to call the manual service, set `WILDLIFE_ALLOWED_ORIGINS` to the exact Amplify HTTPS origin. The Pi monitor uploads crossing records through the token-checked database function after its migrations are applied.

Amplify charges for usage outside the applicable free tier (including build minutes, stored assets, and data transfer). Check the account's current Free Tier and billing before leaving the app deployed. The repository's origin is `https://github.com/WarriorCats806/CSE4316-Wildwatch.git`.

## Project structure

- `src/ui/` — dashboard, responsive styling, history filters, and record detail view
- `src/backend.ts` — demo/data-source switch and Supabase queries
- `src/auth.ts` — Supabase email/password session and token refresh
- `src/ui/Login.tsx` — team sign-in screen
- `src/simulator.ts` — risk and scenario domain helpers retained for future integration
- `src/export.ts` — filtered CSV report formatting and download
- `src/ui/DemoFeatures.tsx` — static product preview, virtual light, camera mock, and analytics
- `src/ui/AIAnalysis.tsx` — local image upload and NanoDetector results view
- `ai-service/app.py` — model adapter and local Python inference API
- `pi-monitor/` — camera/video monitoring pipeline, tracker, crossing queue, Hailo adapter, and device uploader
- `amplify.yml` — AWS Amplify Hosting build settings
- `src/ui/SystemStatus.tsx` — database and preview pipeline status tab
- `src/types.ts` — detection schema, validation, and demo filtering
- `src/data.ts` — clearly labeled local fictional sample records
- `supabase/migrations/` — database schema and read policy

## Data and behavior notes

- History search, date range, animal, warning, and confidence filters are applied to the selected data source; database mode filters in Supabase and paginates newest-first.
- Summary, recent records, and the seven-day chart are calculated from returned records. No counts are presented as live telemetry.
- Missing values display as “Not available.” No GPS, species claims beyond the stored class, video, map, or hardware integration is assumed.
- This iteration does not add record creation to the browser. This avoids allowing anonymous public writes; a future ingestion service should validate and insert records on the server.
