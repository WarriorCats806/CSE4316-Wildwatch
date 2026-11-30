"""Upload queued animal detections and crossings to the dashboard database (Supabase).

Takes pending confirmed ``detection`` and ``crossing`` records from the outbox (``events/outbox.sqlite3``) and sends them,
up to 50 (and about 1 MB) at a time, to the database function ``ingest_crossings``
(supabase/migrations/202611170001_add_crossing_ingest.sql). That function checks
this device's token and inserts the records; an id that is already there is never
overwritten, so a retried upload cannot create a duplicate.

* Inserted or already-present records are marked uploaded.
* Records the database refuses as invalid are set aside (``rejected``) with the reason.
* If the network or server fails, nothing is lost: records stay pending for the next try.

Settings come from ``.env.device`` in the project folder (git-ignored, keep it private):

    WILDLIFE_SUPABASE_URL=https://<project id>.supabase.co
    WILDLIFE_SUPABASE_KEY=sb_publishable_...      (the public key, never the secret one)
    WILDLIFE_DEVICE_ID=raspberrypi
    WILDLIFE_DEVICE_TOKEN=<this device's secret token>

Usage:
    python src/uploader.py            # upload every 15 seconds until Ctrl+C
    python src/uploader.py --once     # one pass, then exit

``crossing_monitor.py`` also runs this in the background (``BackgroundUploader``) during camera
runs, so a separate uploader terminal is not needed then.

Uses only the Python standard library.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from outbox import OUTBOX_PATH, Outbox

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEVICE_ENV_PATH = PROJECT_ROOT / ".env.device"
RPC_NAME = "ingest_crossings"
BATCH_SIZE = 50  # the database function accepts at most 100
MAX_BATCH_BYTES = 1_000_000  # snapshots make records ~20-60 KB, so also cap each request by size
DEFAULT_INTERVAL = 15.0
_URL_PATTERN = re.compile(r"^https://[a-z0-9-]+\.supabase\.co$")


class ConfigError(ValueError):
    pass


class UploadError(Exception):
    """The batch could not be delivered (network, authentication or server error)."""


@dataclass(frozen=True)
class UploadConfig:
    url: str
    key: str
    device_id: str
    token: str

    @property
    def endpoint(self) -> str:
        return f"{self.url}/rest/v1/rpc/{RPC_NAME}"


def load_config(path: Path = DEVICE_ENV_PATH) -> UploadConfig:
    if not Path(path).is_file():
        raise ConfigError(f"Upload settings file not found: {path} (see the uploader instructions in docs/RUNNING.md)")
    values: dict[str, str] = {}
    for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            name, value = line.split("=", 1)
            values[name.strip()] = value.strip().strip('"').strip("'")
    missing = [name for name in ("WILDLIFE_SUPABASE_URL", "WILDLIFE_SUPABASE_KEY", "WILDLIFE_DEVICE_ID",
                                 "WILDLIFE_DEVICE_TOKEN") if not values.get(name)]
    if missing:
        raise ConfigError(f"Missing in {path}: {', '.join(missing)}")
    url = values["WILDLIFE_SUPABASE_URL"].rstrip("/")
    key = values["WILDLIFE_SUPABASE_KEY"]
    if not _URL_PATTERN.match(url):
        raise ConfigError("WILDLIFE_SUPABASE_URL must look like https://<project id>.supabase.co")
    if key.startswith("sb_secret_") or _is_service_role_jwt(key):
        raise ConfigError("WILDLIFE_SUPABASE_KEY is a secret/service-role key. Never put it on the device; "
                          "use the publishable (public) key.")
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", values["WILDLIFE_DEVICE_ID"]):
        raise ConfigError("WILDLIFE_DEVICE_ID may only use letters, digits, '.', '_' and '-' (max 64)")
    return UploadConfig(url, key, values["WILDLIFE_DEVICE_ID"], values["WILDLIFE_DEVICE_TOKEN"])


def _is_service_role_jwt(key: str) -> bool:
    import base64

    parts = key.split(".")
    if len(parts) != 3 or not key.startswith("eyJ"):
        return False
    try:
        payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except ValueError:
        return False
    return payload.get("role") == "service_role"


def post_batch(config: UploadConfig, records: Sequence[dict], timeout: float = 20.0) -> dict:
    """Send one batch to the database function and return its result."""
    body = json.dumps({"p_device_id": config.device_id, "p_token": config.token, "p_records": list(records)},
                      allow_nan=False).encode("utf-8")
    request = urllib.request.Request(config.endpoint, data=body, method="POST", headers={
        "apikey": config.key,
        "Authorization": f"Bearer {config.key}",
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        try:
            detail = json.loads(error.read().decode("utf-8")).get("message", error.reason)
        except (ValueError, AttributeError):
            detail = error.reason
        raise UploadError(f"HTTP {error.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise UploadError(f"network: {getattr(error, 'reason', error)}") from None
    except ValueError:
        raise UploadError("server returned something that is not JSON") from None
    if not isinstance(result, dict) or not {"inserted", "duplicate", "rejected"} <= set(result):
        raise UploadError(f"unexpected server response: {str(result)[:200]}")
    return result


@dataclass
class UploadResult:
    uploaded: int = 0  # newly inserted in the database
    duplicates: int = 0  # already there (an earlier attempt got through); also marked uploaded
    rejected: int = 0
    error: str | None = None  # set when a batch could not be delivered; the rest waits

    @property
    def changed(self) -> bool:
        return bool(self.uploaded or self.duplicates or self.rejected or self.error)


PostFn = Callable[[UploadConfig, Sequence[dict]], dict]


def upload_once(outbox: Outbox, config: UploadConfig, post: PostFn = post_batch,
                batch_size: int = BATCH_SIZE, max_batches: int = 20,
                max_batch_bytes: int = MAX_BATCH_BYTES) -> UploadResult:
    """Send pending detections and crossings until empty, a batch fails, or the limit is reached."""
    result = UploadResult()
    for _ in range(max_batches):
        batch = _limit_size(outbox.pending(limit=batch_size), max_batch_bytes)
        if not batch:
            break
        ids = [record.id for record in batch]
        try:
            response = post(config, [record.payload for record in batch])
        except UploadError as error:
            outbox.mark_failed(ids, str(error))
            result.error = str(error)
            break
        inserted = [i for i in response["inserted"] if i in ids]
        duplicate = [i for i in response["duplicate"] if i in ids]
        rejected = {item.get("id"): item.get("error", "rejected") for item in response["rejected"]
                    if isinstance(item, dict) and item.get("id") in ids}
        outbox.mark_uploaded(inserted + duplicate)
        for record_id, reason in rejected.items():
            outbox.mark_rejected([record_id], f"rejected: {reason}")
        unanswered = set(ids) - set(inserted) - set(duplicate) - set(rejected)
        if unanswered:  # the server did not report on these: try them again later
            outbox.mark_failed(sorted(unanswered), "no result from server")
        result.uploaded += len(inserted)
        result.duplicates += len(duplicate)
        result.rejected += len(rejected)
        if unanswered:
            result.error = "server did not report on every record"
            break
    return result


def _limit_size(records: list, max_bytes: int) -> list:
    """The longest run of records (always at least one) whose JSON fits in ``max_bytes``."""
    kept, total = [], 0
    for record in records:
        size = len(json.dumps(record.payload))
        if kept and total + size > max_bytes:
            break
        kept.append(record)
        total += size
    return kept


def _stamp() -> str:
    return datetime.now().strftime("%H:%M:%S")


def format_result(result: UploadResult, counts: dict) -> str:
    line = (f"[{_stamp()}] uploaded {result.uploaded}, already there {result.duplicates}, "
            f"rejected {result.rejected} | queue: {counts['pending']} pending, "
            f"{counts['uploaded']} uploaded, {counts['rejected']} rejected")
    return line + (f" | will retry: {result.error}" if result.error else "")


class BackgroundUploader:
    """Upload passes on a background thread every ``interval`` seconds, plus a last pass on ``stop()``.

    The thread opens its own ``Outbox`` connection (SQLite connections belong to one thread);
    the queue file is shared safely with the monitor, which only adds records.
    A pass prints a line only when something changed, so a quiet queue stays quiet.
    """

    def __init__(self, outbox_path: Path, config: UploadConfig, interval: float = DEFAULT_INTERVAL,
                 post: PostFn = post_batch, log: Callable[[str], None] = print) -> None:
        self.outbox_path = Path(outbox_path)
        self.config = config
        self.interval = interval
        self._post = post
        self._log = log
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="uploader", daemon=True)
        self.total = UploadResult()

    def start(self) -> "BackgroundUploader":
        self._thread.start()
        return self

    def stop(self, timeout: float = 60.0) -> None:
        """Ask for a last pass (so the run's final crossings go out too) and wait for it."""
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout)
            if self._thread.is_alive():
                self._log("Uploader: still busy; unsent records stay queued for the next upload.")

    def _run(self) -> None:
        try:
            with Outbox(self.outbox_path) as outbox:
                while True:
                    last = self._stop.is_set()
                    try:
                        result = upload_once(outbox, self.config, self._post)
                    except Exception as error:  # noqa: BLE001 - never let uploading stop the monitor
                        result = UploadResult(error=f"{type(error).__name__}: {error}")
                    self.total.uploaded += result.uploaded
                    self.total.duplicates += result.duplicates
                    self.total.rejected += result.rejected
                    if result.changed:
                        self._log("Uploader: " + format_result(result, outbox.counts()))
                    if last:
                        return
                    self._stop.wait(self.interval)
        except Exception as error:  # noqa: BLE001 - e.g. the queue file cannot be opened
            self._log(f"Uploader stopped: {error}; records stay queued for the next upload.")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Upload queued detections and crossings to the dashboard database.")
    parser.add_argument("--once", action="store_true", help="Run one upload pass and exit.")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL,
                        help="Seconds between passes (default: %(default)s).")
    parser.add_argument("--outbox", type=Path, default=OUTBOX_PATH, help="Upload queue file.")
    parser.add_argument("--env", type=Path, default=DEVICE_ENV_PATH, help="Upload settings file.")
    args = parser.parse_args(argv)
    if args.interval < 1:
        print("Error: --interval must be at least 1 second.", file=sys.stderr)
        return 2
    try:
        config = load_config(args.env)
    except ConfigError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    print(f"Uploading records from {args.outbox} as device '{config.device_id}' to {config.url}")
    if not args.once:
        print(f"Checking every {args.interval:g} s. Press Ctrl+C to stop.")
    try:
        with Outbox(args.outbox) as outbox:
            while True:
                result = upload_once(outbox, config)
                counts = outbox.counts()
                if result.changed or args.once:
                    print(format_result(result, counts), flush=True)
                if args.once:
                    return 1 if result.error else 0
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print("Stopped.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
