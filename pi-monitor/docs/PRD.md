# Smart Wildlife Crossing Warning System — Product Requirements (draft)

Status: **v0.1 approved by the owner, 2026-11-12.**
Items marked **(Proposed)** are working defaults where the owner answered "unknown"; they can change as open questions are answered.

## 1. Summary

A solar-powered, pole-mounted camera unit detects and tracks wildlife near a road, computes a deterministic crossing-risk score per animal, flashes a warning light while an animal is a likely road hazard, and uploads crossing events to a login-protected web dashboard for wildlife researchers.

Class project, one developer. Built on the existing repository: NanoDetector YOLOv5m (`models/NanoDetector_YOLOv5m_v1.pt`), the Phase 1 pipeline in `src/`, and the React + Supabase dashboard in `dashboard/`. The constraints in `AGENTS.md` apply.

## 2. Milestones

| Milestone | Date | Must show |
| --- | --- | --- |
| M1 Progress demo | 2026-11-28 | Live camera footage processed with boxes, labels and tracking IDs; crossing events appear on the dashboard shortly after they happen. |
| M2 Feature complete (Proposed) | 2027-02-15 | Crossing-risk score, LED warning on breadboard, dashboard login and stats, Hailo acceleration, evaluation results. |
| M3 Off-grid integration (Proposed) | 2027-03-15 | Runs from solar + battery in the enclosure; 72-hour battery-only test passed. |
| M4 Final demo | 2027-03-30 | Live footage, a real light flashing, dashboard updating, running off-grid. |

## 3. Users and roles

| Role | Who | Can |
| --- | --- | --- |
| Admin | Project owner | Invite and remove users, view all data, delete records. |
| Researcher (Proposed) | Wildlife researchers / authorized officials | Log in and view stats, events and snapshots. Read-only. |

Researchers should be read-only rather than admins: they need to see data, not manage accounts or delete records. Sign-up is invite-only; the admin creates accounts.

## 4. Scope

### In scope
- Live detection and tracking from the Camera Module 3 Wide NoIR, day and night.
- Deterministic crossing-risk score and warning light control.
- Crossing counts per species, uploaded over Wi-Fi to the dashboard.
- Off-grid operation (solar + battery), remote access and health monitoring.

### Out of scope
- Real roadside deployment on a public road (requires road-authority permission; the owner has not confirmed it).
- Storing continuous video, or any images of people or vehicles.
- Training a new model architecture or replacing NanoDetector/YOLOv5.

## 5. Functional requirements

### Detection
- **FR-1** Run NanoDetector on live camera frames, day and night (night uses an 850 nm IR illuminator).
- **FR-2** Target classes, phase 1 (North Texas focus, Proposed): deer, unknown cervid, coyote, fox, unknown canid, bobcat, mountain lion, unknown cat, rabbit, lagomorph, domestic dog, turkey. All are already in the model.
- **FR-3** `human` and `vehicle` are never counted, uploaded or stored as images. They may still be used internally to suppress false alarms.
- **FR-4** Later classes come from the model's remaining classes. New species (raccoon, squirrel, feral hog) need retrained weights; see section 10.

### Tracking
- **FR-5** Each animal gets a persistent tracking ID. A herd of N animals counts as N tracks.

### Crossing-risk score
- **FR-6** Per track, compute a deterministic score from:
  - distance to the road edge
  - heading relative to the road
  - speed
  - time spent in the verge (dwell)

  The weights and thresholds live in `config/` and are logged with every event.
- **FR-7** **Crossing** = a tracked animal's position enters the road polygon. Each track is counted at most once.
- **FR-8** Warning target: the warning starts **≥ 5 s before** the animal enters the road, measured on the evaluation set. This is achievable mainly for walking or grazing animals; see risk R2.

### Warning light
- **FR-9** The light is on while any tracked animal is a hazard, meaning either:
  - its score is at or above the ON threshold, or
  - it is on the road.
- **FR-10** Turn-off rule (Proposed): the light goes off when no track has been a hazard for **10 s**. A track stops being a hazard when its score falls below a lower OFF threshold (hysteresis, to prevent flicker), it is moving away from the road, or it is lost.
- **FR-11** Fail-safe: if the detection software stops, the light turns **off** (a heartbeat timeout on the light controller).
- **FR-12** M1–M2 use an LED on a breadboard driven by Pi GPIO. M4 uses a 12 V amber beacon through a MOSFET driver. The light is on the same pole as the camera.

### Data and dashboard
- **FR-13** Upload only crossing events. Each one includes:
  - time (UTC)
  - species
  - confidence
  - track ID
  - score components
  - whether a warning fired, and its lead time
  - one snapshot cropped or blurred so no people or vehicles are kept
  Implemented 2026-11-18: the snapshot is a crop around the animal (box outlined, at most 480 px) with any person or vehicle in it blurred; it is stored in `detection_images` and shown in the record pop-up.
- **FR-14** Store events in a local queue on the device and upload them over Wi-Fi when connected (store-and-forward). No event is lost during an outage of up to 3 days.
- **FR-15** Dashboard login with Supabase Auth, invite-only. The current public read policy is replaced with authenticated, role-based access.
- **FR-16** Dashboard views:
  - crossings per species per day and per month
  - time-of-day heatmap
  - snapshot gallery
  - device health (last heartbeat, battery, temperature)
- **FR-17** Retention: raw events and snapshots are deleted after **30 days**. Proposed: keep daily per-species counts indefinitely so monthly stats survive the 30-day deletion.
- **FR-18** Ingestion from the device goes through a token-checked Supabase database function (`ingest_crossings`, called through the Supabase API) with a per-device token; the database stores only the token's SHA-256 fingerprint. No service-role key is kept on the device or in the browser. (Changed 2026-11-17 from "Edge Function": same protection, but plain SQL with no extra deployment tooling.)

### Operations
- **FR-19** Remote access to the device for updates (Proposed: Tailscale SSH).
- **FR-20** The device sends a heartbeat every 5 min (Proposed).
- **FR-21** Automatic restart after a crash or power loss (systemd service + hardware watchdog).

## 6. Non-functional requirements and acceptance criteria

All accuracy figures are measured on the project's own labelled test clips, with day and night reported separately. NanoDetector's training score (0.909 fitness) does not count as evidence.

| ID | Requirement | Target |
| --- | --- | --- |
| NFR-1 | Detection precision and recall, per phase-1 class | ≥ 0.90 |
| NFR-2 | Missed crossings (crossings without a warning) | ≤ 1 in 20 (≥ 95 % warned) |
| NFR-3 | False flashes (warning with no crossing or approach) | ≤ 1 per hour of footage |
| NFR-4 | Warning lead time before road entry | ≥ 5 s for ≥ 80 % of warned crossings (Proposed) |
| NFR-5 | Processing rate on the Pi (Proposed) | ≥ 10 FPS with Hailo; M1 may run slower on CPU |
| NFR-6 | Battery-only operation | ≥ 72 h |
| NFR-7 | Environment | Rain, snow and Texas summer heat; IP66+ enclosure, battery protected from freezing during charging |
| NFR-8 | Event upload delay when Wi-Fi is up | ≤ 60 s (Proposed) |

## 7. Hardware

- **Owned:** Raspberry Pi 5, Raspberry Pi AI HAT+ (26 TOPS), Camera Module 3 Wide NoIR, breadboard + LED.
- **To buy (≈ $1,000 budget):**
  - 850 nm IR illuminator
  - Pi 5 active cooler and RTC battery
  - USB SSD
  - IP66+ enclosure
  - 200 W panel
  - MPPT controller
  - 12 V 100 Ah LiFePO4 battery with low-temperature charge protection
  - 5 V 5 A converter
  - 12 V amber beacon + MOSFET driver
  - fuses and wiring

  The ESP32/LoRa link is not needed because the light is on the same pole.

## 8. Constraints

From `AGENTS.md`: keep YOLOv5 and NanoDetector, don't move existing media or weights, no package installs without approval, events go in `events/` and annotated video in `videos/output/`.

**Change needed:** `AGENTS.md` and the current Phase 1 behaviour describe warnings as zone-only. FR-6 to FR-10 replace that with a predictive score. `AGENTS.md` must be updated, with approval, before that work starts.

## 9. Risks

| ID | Risk | Mitigation |
| --- | --- | --- |
| R1 | NanoDetector must be compiled to Hailo `.hef` format. The compiler runs on x86 Linux only, not Windows or the Pi. | Try a compile early in WSL2 or Docker. If it isn't working by M1, run on the Pi CPU for M1. |
| R2 | 5 s lead time cannot be met for running animals. At 120° field of view and ~20–30 m night IR range, a running deer crosses the view in under 5 s. | Measure lead time; report walking and running separately; consider a narrower second camera later. |
| R3 | Wi-Fi is unlikely at an off-grid roadside. | Store-and-forward queue; phone hotspot for demos; LTE as a later option. |
| R4 | Night accuracy is unknown. | Collect and label night IR clips early. |
| R5 | Single developer, 16 days to M1. | M1 is limited to live footage + dashboard; everything else waits for M2. |
| R6 | Public road deployment needs permission. | Demo on campus or private land, or with the light pointed away from traffic. |

## 10. New species (raccoon, squirrel, feral hog)

These are not in NanoDetector's 25 classes. Adding them means fine-tuning NanoDetector on new labelled images. The result is a new weights file (for example `NanoDetector_YOLOv5m_v2.pt`); v1 is kept unchanged.

**What it takes:**
- About 1,000–2,000 labelled images per new class, including night IR camera-trap images. Sources: LILA.science camera-trap datasets, Open Images, your own footage.
- Replay images of the existing classes so the model does not forget them.
- A cloud GPU: Colab or Kaggle free tier.
- Re-evaluation and a Hailo re-compile.

**Effort:** roughly 2–3 weeks part-time. Feasible as a stretch goal between M2 and M3, not before M1.

**Recommendation:** prioritise raccoon and feral hog. Both are common, larger North Texas road hazards. Squirrels are small and fast, hard to detect at road distances, and rarely worth a driver warning; count-only at most.

## 11. Open questions

1. Site, mounting height and distance from camera to road.
2. Road-authority permission.
3. Who creates researcher accounts, and how many.
4. Light hold time after the hazard ends (Proposed 10 s).
5. Whether daily counts may be kept beyond 30 days.
6. Wi-Fi source at the final demo site.
