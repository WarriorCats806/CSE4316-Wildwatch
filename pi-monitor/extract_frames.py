
from pathlib import Path
import cv2

project = Path(__file__).resolve().parent

videos = [
    "simulated_wildlife_road2.mp4",
    "simulated_wildlife_road3.mp4",
    "simulated_wildlife_road4.mp4",
]

output_root = project / "dataset" / "raw_frames"
output_root.mkdir(parents=True, exist_ok=True)

for video_name in videos:
    video_path = project / video_name

    if not video_path.exists():
        print(f"Missing video: {video_path}")
        continue

    cap = cv2.VideoCapture(str(video_path))

    if not cap.isOpened():
        print(f"Could not open: {video_name}")
        continue

    fps = cap.get(cv2.CAP_PROP_FPS)
    frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))

    if fps <= 0 or frame_count <= 0:
        print(f"Invalid video metadata: {video_name}")
        cap.release()
        continue

    output_dir = output_root / Path(video_name).stem
    output_dir.mkdir(parents=True, exist_ok=True)

    saved = 0

    # Sample one frame per second.
    for second in range(int(frame_count / fps) + 1):
        frame_number = int(second * fps)

        if frame_number >= frame_count:
            break

        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_number)
        ok, frame = cap.read()

        if not ok:
            continue

        output_path = output_dir / f"frame_{second:04d}.jpg"

        if cv2.imwrite(str(output_path), frame):
            saved += 1

    cap.release()
    print(f"{video_name}: saved {saved} frames to {output_dir}")

print("Frame extraction complete.")
