import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_platform.reports.replay import write_replay
from agent_platform.reports.storage import write_json


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        single = self.root / "single"
        artifacts = single / "artifacts"
        artifacts.mkdir(parents=True)
        self.frame = artifacts / "frame-0001.jpg"
        self.frame.write_bytes(b"frame")
        initial = {"frame": self.frame.name, "text": "</script>password=sensitive", "controls": []}
        browser = artifacts / "browser.json"
        write_json(browser, {"initial": initial})
        write_json(self.root / "report.json", {"project": "p", "sandbox_id": "s"})
        write_json(single / "plan.json", {"initial_frame": self.frame.name, "cases": [], "findings": []})
        manifest = {p.name: {"sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in (self.frame, browser)}
        write_json(single / "evidence.json", {
            "sandbox_id": "s", "cases": [], "artifacts": manifest, "processes": ["private logs"], "vision_calls": [],
        })
        self.combined = {"project": "p", "sandbox": {"sandbox_id": "s"}, "static": {},
                         "ai_summary": {"summary": "</script><script>example"}, "status": "incomplete"}

    def test_offline_review_keeps_text_inert_and_excludes_process_logs(self):
        html = write_replay(self.root, self.combined, {}).read_text(encoding="utf-8")
        self.assertNotIn("private logs", html)
        self.assertNotIn("sensitive", html)
        self.assertNotIn("</script><script>example", html)
        data = json.loads(html.split('id="data">', 1)[1].split("</script>", 1)[0])
        self.assertEqual(data["summary"], self.combined["ai_summary"])
        self.assertEqual(data["pages"][self.frame.name]["src"], "data:image/jpeg;base64,ZnJhbWU=")

    def test_mixed_or_altered_evidence_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Mixed run"):
            write_replay(self.root, {**self.combined, "project": "other"}, {})
        self.frame.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            write_replay(self.root, self.combined, {})
        self.assertFalse((self.root / "review.html").exists())
