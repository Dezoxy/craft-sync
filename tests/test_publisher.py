import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import publisher as pub


class FakeCraft:
    """Small Selected Documents API double. All IDs and content are synthetic."""
    def __init__(self):
        self.pages = {"page": [
            {"type": "text", "id": "managed", "markdown": "placeholder"},
            {"type": "text", "id": "manual", "markdown": "Handwritten note"}]}
        self.writes = []

    def request(self, method, path, *, query=None, body=None):
        if method == "GET" and path == "/blocks":
            assert query["maxDepth"] == 1
            page = query["id"]
            return {"id": page, "type": "page", "content": copy.deepcopy(self.pages[page])}
        self.writes.append((method, path))
        if method == "PUT" and path == "/blocks":
            update, = body["blocks"]
            assert update["id"] == "managed"
            self.pages["page"][0].update(update)
            return {"items": [self.pages["page"][0]]}
        if method == "POST" and path == "/blocks":
            assert body["position"] == {"position": "end", "pageId": "page"}
            added, = body["blocks"]
            page = dict(added, id="revision")
            self.pages["page"].append(page)
            self.pages["revision"] = []
            return {"items": [page]}
        if method == "POST" and path == "/upload":
            assert query == {"position": "end", "pageId": "revision"} and body.startswith(pub.PNG)
            self.pages["revision"].append({"type": "image", "id": "image"})
            return {"blockId": "image", "assetUrl": "https://example.invalid/picture"}
        raise AssertionError("Unexpected request")


class PublisherTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.stage = self.root / "stage"
        self.api = FakeCraft()
        self.targets = {"guide": {"page": "page", "block": "managed"}}
        self.plan = {"guide": {"markdown": "Guide"}}

    def sync(self):
        pub.reconcile(self.api, self.plan, self.targets, self.root)

    def diagram(self):
        self.plan["guide"]["image"] = "abc"
        (self.root / "abc.png").write_bytes(pub.PNG + b"fixture")

    def test_prepare_default_offline(self):
        (self.root / "guide.md").write_text("Guide\n")
        (self.root / "craft-sync.json").write_text(json.dumps({
            "entries": [{"key": "guide", "markdown": "guide.md"}]}))
        with patch("sys.argv", ["publisher.py", "prepare", "--root", str(self.root),
                                "--stage", str(self.stage)]), patch.object(pub, "Craft") as api:
            pub.main()
            api.assert_not_called()
        self.assertEqual(json.loads((self.stage / "plan.json").read_text()), self.plan)

    def test_source_boundary(self):
        (self.root / "guide.md").write_text("Safe")
        (self.root / "other.md").symlink_to(self.root / "guide.md")
        for name in ("../guide.md", ".git/info.md", "/guide.md", "other.md", "guide.txt"):
            with self.subTest(name=name), self.assertRaises(pub.SyncError):
                pub.source(self.root, name, ".md")

    def test_coverage_omits_unlisted_content(self):
        (self.root / "docs").mkdir()
        (self.root / "docs/omitted.md").write_text("Unlisted text")
        (self.root / "README.md").write_text("Intro")
        (self.root / "craft-sync.json").write_text(json.dumps({
            "entries": [{"key": "guide", "markdown": "README.md"}]}))
        report = io.StringIO()
        with redirect_stdout(report):
            pub.prepare(self.root, "craft-sync.json", self.stage)
        self.assertIn("1 README/docs Markdown files outside", report.getvalue())
        self.assertNotIn("omitted.md", report.getvalue())
        self.assertNotIn("Unlisted text", (self.stage / "plan.json").read_text())

    def test_missing_view_fails_preparation(self):
        with patch("subprocess.run"):
            with self.assertRaisesRegex(pub.SyncError, "view PNG missing"):
                pub.render("workspace {}", "Absent")

    def test_skip_unchanged_and_preserve_siblings(self):
        self.sync()
        self.sync()
        self.assertEqual(self.api.writes, [("PUT", "/blocks")])
        self.assertEqual(self.api.pages["page"][1]["markdown"], "Handwritten note")

    def test_preflight_all_targets(self):
        self.targets["second"] = {"page": "other", "block": "absent"}
        self.api.pages["other"] = []
        self.plan["second"] = {"markdown": "Other"}
        with self.assertRaisesRegex(pub.SyncError, "managed text block missing"):
            self.sync()
        self.assertFalse(self.api.writes)

    def test_reject_duplicate_ownership(self):
        self.targets["second"] = self.targets["guide"]
        self.plan["second"] = self.plan["guide"]
        with self.assertRaises(pub.SyncError):
            self.sync()
        self.assertFalse(self.api.writes)

    def test_image_and_synopsis(self):
        self.diagram()
        self.sync()
        self.sync()
        self.assertEqual(self.api.writes, [("POST", "/blocks"), ("POST", "/upload"), ("PUT", "/blocks")])
        self.assertIn("Guide\n\n[Current diagram](block://revision)", self.api.pages["page"][0]["markdown"])

    def test_resume_after_uncertain_mutations(self):
        for failing_path in ("/blocks", "/upload"):
            with self.subTest(path=failing_path):
                self.api = FakeCraft()
                self.diagram()
                real_request = self.api.request

                def lose_response(method, path, **kwargs):
                    response = real_request(method, path, **kwargs)
                    if method == "POST" and path == failing_path:
                        raise pub.SyncError("response lost")
                    return response

                with patch.object(self.api, "request", side_effect=lose_response):
                    with self.assertRaises(pub.SyncError):
                        self.sync()
                self.sync()
                self.assertEqual(len(self.api.pages["page"]), 3)
                self.assertEqual(len(self.api.pages["revision"]), 1)

    def test_refuse_ambiguous_revision(self):
        self.diagram()
        self.sync()
        self.api.pages["page"].append(self.api.pages["page"][-1])
        self.api.writes.clear()
        with self.assertRaisesRegex(pub.SyncError, "ambiguous"):
            self.sync()
        self.assertFalse(self.api.writes)

    def test_transport_contract(self):
        api = pub.Craft("https://connect.craft.do/links/example/api/v1", "synthetic")
        with patch.object(api.http, "open", return_value=io.BytesIO(b'{"blockId":"test"}')) as send:
            api.request("POST", "/upload", query={"position": "end", "pageId": "page"},
                        body=pub.PNG)
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, api.url + "/upload?position=end&pageId=page")
        self.assertEqual(request.data, pub.PNG)
        self.assertEqual(request.get_header("Content-type"), "image/png")
        self.assertEqual(request.get_header("Authorization"), "Bearer synthetic")
        self.assertIsNone(pub.NoRedirect().redirect_request())

    def test_refuse_foreign_origin(self):
        with self.assertRaises(pub.SyncError):
            pub.Craft("https://example.invalid/link/example/api/v1")


if __name__ == "__main__":
    unittest.main()
