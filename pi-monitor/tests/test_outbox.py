"""Tests for src/outbox.py. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v

Every test uses a queue file in a temporary folder, never events/outbox.sqlite3.
"""

import sys
import tempfile
import unittest
import uuid
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import outbox as ob  # noqa: E402


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "sub" / "outbox.sqlite3"
        self.box = ob.Outbox(self.path)

    def tearDown(self):
        self.box.close()
        self._tmp.cleanup()

    def test_default_location_is_the_events_folder(self):
        self.assertEqual(ob.OUTBOX_PATH, PROJECT_ROOT / "events" / "outbox.sqlite3")

    def test_add_assigns_a_uuid_and_keeps_order(self):
        first = self.box.add("crossing", {"animal_class": "deer"})
        second = self.box.add("crossing", {"animal_class": "fox"})
        uuid.UUID(first)  # raises if not a UUID
        pending = self.box.pending()
        self.assertEqual([r.id for r in pending], [first, second])
        self.assertEqual(pending[0].payload, {"animal_class": "deer", "id": first})
        self.assertEqual((pending[0].kind, pending[0].attempts, pending[0].last_error), ("crossing", 0, None))
        self.assertEqual(self.box.counts(), {"pending": 2, "uploaded": 0, "rejected": 0})

    def test_existing_id_is_kept_and_duplicates_rejected(self):
        record_id = str(uuid.uuid4())
        self.assertEqual(self.box.add("crossing", {"id": record_id}), record_id)
        with self.assertRaises(Exception):
            self.box.add("crossing", {"id": record_id})
        self.assertEqual(self.box.counts()["pending"], 1)

    def test_records_survive_closing_and_reopening(self):
        record_id = self.box.add("crossing", {"animal_class": "deer"})
        self.box.close()
        self.box = ob.Outbox(self.path)
        self.assertEqual([r.id for r in self.box.pending()], [record_id])

    def test_uploaded_records_leave_the_pending_list_but_are_kept(self):
        a = self.box.add("crossing", {"n": 1})
        b = self.box.add("crossing", {"n": 2})
        self.assertEqual(self.box.mark_uploaded([a]), 1)
        self.assertEqual(self.box.mark_uploaded([a]), 0)  # already uploaded: no change
        self.assertEqual([r.id for r in self.box.pending()], [b])
        self.assertEqual(self.box.counts(), {"pending": 1, "uploaded": 1, "rejected": 0})

    def test_failed_attempts_are_counted_and_stay_pending(self):
        a = self.box.add("crossing", {"n": 1})
        self.box.mark_failed([a], "network unreachable")
        self.box.mark_failed([a], "HTTP 503")
        record = self.box.pending()[0]
        self.assertEqual((record.attempts, record.last_error), (2, "HTTP 503"))

    def test_rejected_records_are_set_aside_and_do_not_block_the_queue(self):
        bad = self.box.add("crossing", {"n": 1})
        good = self.box.add("crossing", {"n": 2})
        self.assertEqual(self.box.mark_rejected([bad], "invalid input syntax for type uuid"), 1)
        self.assertEqual([r.id for r in self.box.pending(limit=1)], [good])
        self.assertEqual(self.box.mark_uploaded([bad]), 0)  # a rejected record is not marked uploaded later
        self.assertEqual(self.box.counts(), {"pending": 1, "uploaded": 0, "rejected": 1})

    def test_pending_filters_by_kind_and_limit(self):
        ids = [self.box.add("crossing", {"n": n}) for n in range(5)]
        self.box.add("heartbeat", {"ok": True})
        self.assertEqual([r.id for r in self.box.pending(limit=2, kind="crossing")], ids[:2])
        self.assertEqual(len(self.box.pending(kind="heartbeat")), 1)

    def test_a_second_connection_sees_new_records(self):
        """The uploader will run as its own process with its own connection."""
        with ob.Outbox(self.path) as uploader:
            record_id = self.box.add("crossing", {"n": 1})
            self.assertEqual([r.id for r in uploader.pending()], [record_id])
            uploader.mark_uploaded([record_id])
        self.assertEqual(self.box.counts(), {"pending": 0, "uploaded": 1, "rejected": 0})

    def test_invalid_input_rejected(self):
        with self.assertRaises(ValueError):
            self.box.add("", {"n": 1})
        with self.assertRaises(ValueError):
            self.box.add("crossing", {"confidence": float("nan")})
        self.assertEqual(self.box.counts(), {"pending": 0, "uploaded": 0, "rejected": 0})


if __name__ == "__main__":
    unittest.main()
