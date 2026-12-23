import tempfile
import unittest
from pathlib import Path

from code.benchmarks.msb.selection import select_cases


class SelectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ids = Path(tmp.name) / "ids"
        self.rows = [{"case_id": x} for x in ("a", "b", "c")]

    def test_formats_union_and_order(self):
        for raw in ('["c","a"]', '{"case_ids":["a","c"]}', 'c\n\na'):
            self.ids.write_text(raw)
            self.assertEqual(self.rows[::2], select_cases(self.rows, ["c"], self.ids))

    def test_empty_invalid_and_partial_matches_fail(self):
        for raw in ("", "[]", "{}", '["a",2]', '["a",""]', "a\nunknown", "["):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.ids.write_text(raw)
                select_cases(self.rows, ["a"], self.ids)
        with self.assertRaises(ValueError):
            select_cases([], [])
