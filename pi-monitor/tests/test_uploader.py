"""Tests for src/uploader.py. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v

No test contacts Supabase: the server is either a fake function or a local HTTP server on
127.0.0.1. Queue files and settings files live in temporary folders.
"""

import base64
import json
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import uploader as up  # noqa: E402
from outbox import Outbox  # noqa: E402

GOOD_ENV = """# test settings
WILDLIFE_SUPABASE_URL=https://abcdefghijklmnopqrst.supabase.co/
WILDLIFE_SUPABASE_KEY="sb_publishable_test"
WILDLIFE_DEVICE_ID=raspberrypi
WILDLIFE_DEVICE_TOKEN=token-123
"""
CONFIG = up.UploadConfig("https://abcdefghijklmnopqrst.supabase.co", "sb_publishable_test", "raspberrypi", "token-123")


def crossing(n):
    return {"event_type": "crossing", "animal_class": "deer", "track_id": n}


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def env(self, text):
        path = self.dir / ".env.device"
        path.write_text(text, encoding="utf-8")
        return path


class ConfigTests(TempDirCase):
    def test_reads_settings_and_tidies_values(self):
        config = up.load_config(self.env(GOOD_ENV))
        self.assertEqual(config, CONFIG)
        self.assertEqual(config.endpoint, "https://abcdefghijklmnopqrst.supabase.co/rest/v1/rpc/ingest_crossings")

    def test_default_location_is_git_ignored(self):
        self.assertEqual(up.DEVICE_ENV_PATH, PROJECT_ROOT / ".env.device")
        import subprocess
        result = subprocess.run(["git", "check-ignore", "-q", ".env.device"], cwd=PROJECT_ROOT)
        self.assertEqual(result.returncode, 0, ".env.device must be ignored by Git")

    def test_missing_file_or_values(self):
        with self.assertRaises(up.ConfigError):
            up.load_config(self.dir / "nope.env")
        with self.assertRaises(up.ConfigError) as caught:
            up.load_config(self.env("WILDLIFE_SUPABASE_URL=https://abcdefghijklmnopqrst.supabase.co\n"))
        self.assertIn("WILDLIFE_DEVICE_TOKEN", str(caught.exception))

    def test_refuses_secret_keys_and_insecure_urls(self):
        with self.assertRaises(up.ConfigError):
            up.load_config(self.env(GOOD_ENV.replace("sb_publishable_test", "sb_secret_abc")))
        payload = base64.urlsafe_b64encode(json.dumps({"role": "service_role"}).encode()).decode().rstrip("=")
        with self.assertRaises(up.ConfigError):
            up.load_config(self.env(GOOD_ENV.replace("sb_publishable_test", f"eyJhbGciOiJIUzI1NiJ9.{payload}.sig")))
        with self.assertRaises(up.ConfigError):
            up.load_config(self.env(GOOD_ENV.replace("https://", "http://")))


class FakeServer:
    """Stands in for post_batch. ``behaviour(records)`` returns a response or raises."""

    def __init__(self, behaviour=None):
        self.calls = []
        self.behaviour = behaviour or (lambda records: {"inserted": [r["id"] for r in records],
                                                        "duplicate": [], "rejected": []})

    def __call__(self, config, records):
        self.calls.append(list(records))
        return self.behaviour(records)


class UploadOnceTests(TempDirCase):
    def setUp(self):
        super().setUp()
        self.box = Outbox(self.dir / "outbox.sqlite3")

    def tearDown(self):
        self.box.close()
        super().tearDown()

    def test_everything_inserted_is_marked_uploaded(self):
        ids = [self.box.add("crossing", crossing(n)) for n in range(3)]
        server = FakeServer()
        result = up.upload_once(self.box, CONFIG, post=server)
        self.assertEqual((result.uploaded, result.duplicates, result.rejected, result.error), (3, 0, 0, None))
        self.assertEqual([r["id"] for r in server.calls[0]], ids)
        self.assertEqual(server.calls[0][0]["track_id"], 0)
        self.assertEqual(self.box.counts(), {"pending": 0, "uploaded": 3, "rejected": 0})

    def test_empty_queue_sends_nothing(self):
        server = FakeServer()
        self.assertFalse(up.upload_once(self.box, CONFIG, post=server).changed)
        self.assertEqual(server.calls, [])

    def test_large_queue_goes_in_batches(self):
        for n in range(5):
            self.box.add("crossing", crossing(n))
        server = FakeServer()
        result = up.upload_once(self.box, CONFIG, post=server, batch_size=2)
        self.assertEqual([len(call) for call in server.calls], [2, 2, 1])
        self.assertEqual(result.uploaded, 5)

    def test_batches_are_also_limited_by_size(self):
        for n in range(4):
            self.box.add("crossing", dict(crossing(n), image_jpeg_base64="A" * 40_000))
        server = FakeServer()
        result = up.upload_once(self.box, CONFIG, post=server, max_batch_bytes=100_000)
        self.assertEqual([len(call) for call in server.calls], [2, 2])
        self.assertEqual(result.uploaded, 4)

    def test_a_single_record_larger_than_the_cap_is_still_sent(self):
        self.box.add("crossing", dict(crossing(1), image_jpeg_base64="A" * 50_000))
        server = FakeServer()
        self.assertEqual(up.upload_once(self.box, CONFIG, post=server, max_batch_bytes=10_000).uploaded, 1)

    def test_only_crossings_are_sent(self):
        self.box.add("heartbeat", {"ok": True})
        server = FakeServer()
        up.upload_once(self.box, CONFIG, post=server)
        self.assertEqual(server.calls, [])

    def test_duplicates_count_as_uploaded_and_rejections_are_set_aside(self):
        a, b, c = (self.box.add("crossing", crossing(n)) for n in range(3))
        server = FakeServer(lambda records: {"inserted": [a], "duplicate": [b],
                                             "rejected": [{"id": c, "error": "bad confidence"}]})
        result = up.upload_once(self.box, CONFIG, post=server)
        self.assertEqual((result.uploaded, result.duplicates, result.rejected), (1, 1, 1))
        self.assertEqual(self.box.counts(), {"pending": 0, "uploaded": 2, "rejected": 1})
        self.assertEqual(len(server.calls), 1)  # the rejected record is not resent

    def test_network_failure_keeps_everything_pending(self):
        self.box.add("crossing", crossing(1))

        def offline(records):
            raise up.UploadError("network: [Errno 101] Network is unreachable")

        result = up.upload_once(self.box, CONFIG, post=FakeServer(offline))
        self.assertIn("unreachable", result.error)
        [record] = self.box.pending()
        self.assertEqual((record.attempts, record.last_error), (1, result.error))
        # Next pass with the network back: delivered.
        self.assertEqual(up.upload_once(self.box, CONFIG, post=FakeServer()).uploaded, 1)

    def test_records_the_server_did_not_mention_stay_pending(self):
        a = self.box.add("crossing", crossing(1))
        b = self.box.add("crossing", crossing(2))
        result = up.upload_once(self.box, CONFIG, post=FakeServer(lambda r: {"inserted": [a], "duplicate": [],
                                                                            "rejected": []}))
        self.assertEqual(result.uploaded, 1)
        self.assertIsNotNone(result.error)
        self.assertEqual([r.id for r in self.box.pending()], [b])

    def test_ids_from_other_batches_in_the_response_are_ignored(self):
        a = self.box.add("crossing", crossing(1))
        server = FakeServer(lambda r: {"inserted": [a, "not-from-this-batch"], "duplicate": [], "rejected": []})
        self.assertEqual(up.upload_once(self.box, CONFIG, post=server).uploaded, 1)


class BackgroundUploaderTests(TempDirCase):
    def setUp(self):
        super().setUp()
        self.path = self.dir / "outbox.sqlite3"
        self.box = Outbox(self.path)
        self.lines = []

    def tearDown(self):
        self.box.close()
        super().tearDown()

    def test_uploads_while_running_and_a_last_time_on_stop(self):
        self.box.add("crossing", crossing(1))
        server = FakeServer()
        first_pass = threading.Event()
        def log(line):  # the first pass logs once it has finished
            self.lines.append(line)
            first_pass.set()
        uploader = up.BackgroundUploader(self.path, CONFIG, interval=3600, post=server, log=log).start()
        self.assertTrue(first_pass.wait(10), "the first pass runs straight away")
        self.box.add("crossing", crossing(2))  # added during the run, long before the next interval
        uploader.stop(timeout=10)
        self.assertEqual([[r["track_id"] for r in call] for call in server.calls], [[1], [2]])
        self.assertEqual(self.box.counts(), {"pending": 0, "uploaded": 2, "rejected": 0})
        self.assertEqual(uploader.total.uploaded, 2)
        self.assertEqual(len(self.lines), 2)
        self.assertTrue(all(line.startswith("Uploader: ") for line in self.lines))

    def test_quiet_queue_prints_nothing(self):
        up.BackgroundUploader(self.path, CONFIG, interval=3600, post=FakeServer(), log=self.lines.append).start().stop(10)
        self.assertEqual(self.lines, [])

    def test_failures_keep_records_queued_and_never_escape_the_thread(self):
        self.box.add("crossing", crossing(1))
        def offline(config, records):
            raise up.UploadError("network down")
        def broken(config, records):
            raise KeyError("bug")
        for post in (offline, broken):
            uploader = up.BackgroundUploader(self.path, CONFIG, interval=3600, post=post, log=self.lines.append)
            uploader.start().stop(10)
        self.assertEqual(self.box.counts()["pending"], 1)
        self.assertTrue(any("network down" in line for line in self.lines))
        self.assertTrue(any("KeyError" in line for line in self.lines))


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - http.server API
        length = int(self.headers["Content-Length"])
        headers = {name.lower(): value for name, value in self.headers.items()}  # HTTP names are case-insensitive
        self.server.requests.append((self.path, headers, json.loads(self.rfile.read(length))))
        status, body = self.server.reply
        data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class PostBatchTests(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), _Handler)
        self.server.requests, self.server.reply = [], (200, {"inserted": ["x"], "duplicate": [], "rejected": []})
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.server.server_address
        self.config = up.UploadConfig(f"http://{host}:{port}", "sb_publishable_test", "raspberrypi", "token-123")

    def tearDown(self):
        self.stop_server()

    def stop_server(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=5)
            self.server = None

    def test_sends_the_device_credentials_and_records(self):
        result = up.post_batch(self.config, [{"id": "x"}])
        self.assertEqual(result["inserted"], ["x"])
        path, headers, body = self.server.requests[0]
        self.assertEqual(path, "/rest/v1/rpc/ingest_crossings")
        self.assertEqual((headers["apikey"], headers["authorization"]), ("sb_publishable_test", "Bearer sb_publishable_test"))
        self.assertEqual(headers["content-type"], "application/json")
        self.assertEqual(body, {"p_device_id": "raspberrypi", "p_token": "token-123", "p_records": [{"id": "x"}]})

    def test_wrong_token_becomes_an_upload_error(self):
        self.server.reply = (403, {"message": "unknown device or wrong token"})
        with self.assertRaises(up.UploadError) as caught:
            up.post_batch(self.config, [{"id": "x"}])
        self.assertEqual(str(caught.exception), "HTTP 403: unknown device or wrong token")

    def test_malformed_responses_become_upload_errors(self):
        for reply in ((200, "not json"), (200, {"something": "else"})):
            self.server.reply = reply
            with self.assertRaises(up.UploadError):
                up.post_batch(self.config, [{"id": "x"}])

    def test_unreachable_server_becomes_an_upload_error(self):
        self.stop_server()
        with self.assertRaises(up.UploadError) as caught:
            up.post_batch(self.config, [{"id": "x"}], timeout=2)
        self.assertTrue(str(caught.exception).startswith("network:"))


class CommandLineTests(TempDirCase):
    def test_missing_settings_fail_cleanly(self):
        from unittest import mock
        with mock.patch("sys.stderr"):
            self.assertEqual(up.main(["--once", "--env", str(self.dir / "missing.env"),
                                      "--outbox", str(self.dir / "q.sqlite3")]), 1)
            self.assertEqual(up.main(["--interval", "0.5", "--env", str(self.env(GOOD_ENV))]), 2)


if __name__ == "__main__":
    unittest.main()
