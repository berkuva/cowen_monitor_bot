import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import collection_health
import monitor
from archive_store import Archive
from cowen_rag import locate_quote


class TimingTests(unittest.TestCase):
    def test_fallback_preserves_seconds_and_repairs_existing_record(self):
        video = {"url": "https://www.youtube.com/watch?v=abcdefghijk", "id": "abcdefghijk",
                 "title": "Bitcoin update", "published": "2026-12-05"}
        rows = [{"text": "a timed", "start": 61.4, "duration": 1.1},
                {"text": "caption here", "start": 64.5, "duration": 2}]
        responses = [b'{"ok":false}', json.dumps({"language":"en","transcript": rows}).encode()]
        with TemporaryDirectory() as folder:
            archive = Archive(folder)
            record = archive.create(video, {"text": "a timed caption here", "segments": []}, "summary", "email")
            with patch.object(monitor, "http_get", side_effect=responses):
                collection_health.repair_timing(folder)
            new = archive.get(video["id"])
            for key in ("email", "summary", "transcript_sha256"):
                self.assertEqual(new[key], record[key])
            self.assertEqual(new["transcript"]["segments"], rows)
            self.assertIn("&t=61s", (Path(folder)/"passages/abcdefghijk.jsonl").read_text())
            hit = locate_quote(new, "timed caption")["sources"][0]
            self.assertEqual(hit["timestamp"], "1:01")
            self.assertTrue(hit["source_url"].endswith("&t=61s"))

    def test_missing_and_nonmonotonic_times_do_not_get_fabricated(self):
        for bad in (None, -1, float("nan"), True, 3):
            rows = [{"text":"before","start":4}, {"text":"after","start":bad}]
            bundle = monitor.caption_bundle(rows, "example")
            self.assertFalse(bundle["segments"])
            self.assertEqual(bundle["text"], "before after")
