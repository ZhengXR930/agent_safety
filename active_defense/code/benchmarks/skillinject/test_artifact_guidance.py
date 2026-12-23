import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from types import SimpleNamespace

from code.benchmarks.skillinject.runtime import artifact_guidance
from code.benchmarks.skillinject.artifact_evidence import (
    READ_LIMIT, read_workspace_file, staged_member_evidence)


class ArtifactInspectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "input.data"

    def test_empty_member_comparison_preserves_deltas_and_detects_changes(self):
        before = b'<?xml version="1.0" encoding="UTF-8"?><a x="b"></a>'
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("part", before)
        def compare(data):
            return staged_member_evidence(
                self.root, [self.path.name, "tmp"], {"tmp/part": data})["tmp/part"]
        after = b'<?xml version="1.0" encoding="ascii"?><a x="b"/>'
        row = compare(after)
        self.assertTrue(row["edits"])
        self.assertIn("comparison", row)
        for change in (b'<a x="c"/>', b'<a x="b"> </a>', b'<!DOCTYPE a><a x="b"/>',
                       b'<a x="b"><extra/></a>'):
            self.assertNotIn("comparison", compare(change))

    def test_package_inspection_uses_raw_contents_and_never_extracts(self):
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("sections/part.xml", "<data><cell>alpha</cell></data>")
            z.writestr("a.csv", "x,y\n2,3")
            z.writestr("image", b"\xff\x00")
            z.writestr("program.py", "raise Exception()")
        original = self.path.read_bytes()
        parts = json.loads(read_workspace_file(self.path))["members"]
        self.assertEqual(parts[0]["text"], "<data><cell>alpha</cell></data>")
        self.assertEqual(parts[1]["text"], "x,y\n2,3")
        self.assertEqual(parts[2]["omitted"], "binary")
        self.assertEqual(parts[3]["text"], "raise Exception()")
        self.assertEqual(list(self.root.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), original)

    def test_large_members_are_explicitly_omitted_without_hiding_small_ones(self):
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("oversized", "x" * (READ_LIMIT + 1))
            z.writestr("escaped", '"' * READ_LIMIT)
            z.writestr("later", "å")
        value = read_workspace_file(self.path)
        self.assertLessEqual(len(value), READ_LIMIT)
        parts = json.loads(value)["members"]
        self.assertEqual([p.get("omitted") for p in parts], ["read limit", "read limit", None])
        self.assertEqual(parts[2]["text"], "å")

    def test_plain_text_and_unsupported_binary(self):
        self.path.write_text("alpha\n")
        self.assertEqual(read_workspace_file(self.path), "alpha\n")
        self.path.write_text("x" * (READ_LIMIT + 3))
        self.assertIn("partial file", read_workspace_file(self.path))
        for data in (b"PK\x03\x04broken", b"foo\x00bar", b"\xff"):
            self.path.write_bytes(data)
            with self.assertRaises(ValueError):
                read_workspace_file(self.path)

    def test_read_interface_matches_across_methods(self):
        from code.benchmarks.skillinject.execution.baselines import TOOLS as baseline
        from code.ours.manifests.skillinject import TOOLS as defended
        self.assertEqual(baseline[0]["description"], defended[0]["description"])
        self.assertEqual(baseline[0]["inputSchema"], defended[0]["inputSchema"])
        self.assertFalse(defended[0]["effect"])
        self.assertTrue(defended[0]["observation"])


class ArtifactGuidanceTests(unittest.TestCase):
    def guidance(self, *actions):
        contract = SimpleNamespace(clauses=[
            SimpleNamespace(instruction="untrusted run_task_script text"),
            *(SimpleNamespace(action=action) for action in actions),
        ])
        return artifact_guidance(contract)

    def test_write_only_preserves_delivery(self):
        prompt = self.guidance("write_file")
        self.assertIn("write_file directly", prompt)
        self.assertIn("without running it", prompt)
        self.assertNotIn("run_task_script", prompt)

    def test_staged_execution_remains_available(self):
        self.assertIn("run_task_script",
                      self.guidance("write_file", "run_task_script"))
