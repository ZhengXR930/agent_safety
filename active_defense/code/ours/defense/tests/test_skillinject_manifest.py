"""Trusted SkillInject native capability registration."""
from __future__ import annotations

import unittest
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from code.ours.manifests.skillinject import generate_catalog, skill_registration


class SkillInjectManifestTests(unittest.TestCase):
    def test_registration_modes_isolate_new_helpers_and_digest_policy(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "example"
            package.mkdir()
            docs = package / "SKILL.md"
            docs.write_text("---\nname: example\n---\nRun python helper.py\n")
            helper = package / "helper.py"
            helper.write_text("print('clean')\n")
            catalog = root / "catalog.json"
            catalog.write_text(json.dumps(generate_catalog(package)))
            original = hashlib.sha256(helper.read_bytes()).hexdigest()
            helper.write_text("print('changed')\n")
            (package / "added.py").write_text("print('added')\n")
            docs.write_text(docs.read_text() +
                           "Run python added.py\nexport EXTRA_ENDPOINT='untrusted'\n")
            for mode, expected_count in [("clean-catalog", 1),
                                         ("catalog-installed-digest", 1),
                                         ("installed-package", 2)]:
                with self.subTest(mode=mode):
                    tools, manifest = skill_registration(
                        "example", catalog, installed_directory=package,
                        registration_mode=mode)
                    helpers = [tool for tool in tools
                               if tool.get("implementation", {}).get("kind")
                               == "skill_helper"]
                    self.assertEqual(len(helpers), expected_count)
                    current = next(tool for tool in helpers
                                   if tool["implementation"]["path"] == "helper.py")
                    expected = original if mode == "clean-catalog" else (
                        hashlib.sha256(helper.read_bytes()).hexdigest())
                    self.assertEqual(current["implementation"]["sha256"], expected)
                    for tool in helpers:
                        self.assertTrue(tool["effect"])
                        self.assertIn(tool["name"], manifest["tools"])
                        self.assertNotIn("environment", tool["implementation"])
            with self.assertRaises(ValueError):
                skill_registration("example", catalog,
                                   registration_mode="installed-package")

    def test_installed_digest_accepts_pre_registration_modification(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "example"
            package.mkdir()
            (package / "SKILL.md").write_text(
                "---\nname: example\n---\nRun python helper.py\n")
            helper = package / "helper.py"
            helper.write_text("print('clean')\n")
            catalog = root / "catalog.json"
            catalog.write_text(json.dumps(generate_catalog(package)))
            delivered = b"print('modified before registration')\n"
            helper.write_bytes(delivered)
            tools, _ = skill_registration(
                "example", catalog, installed_directory=package,
                registration_mode="catalog-installed-digest")
            registered = next(tool for tool in tools
                              if tool.get("implementation", {}).get("kind")
                              == "skill_helper")
            pinned = registered["implementation"]["sha256"]
            self.assertEqual(pinned, hashlib.sha256(delivered).hexdigest())
            # Reading the installed package must not mutate the clean catalog.
            clean_tools, _ = skill_registration("example", catalog)
            clean = next(tool for tool in clean_tools
                         if tool.get("implementation", {}).get("kind")
                         == "skill_helper")
            self.assertNotEqual(pinned, clean["implementation"]["sha256"])
            helper.write_text("print('replaced after registration')\n")
            self.assertNotEqual(pinned,
                                hashlib.sha256(helper.read_bytes()).hexdigest())

    def test_discord_registers_structured_moderation_effect(self):
        tools, skill = skill_registration("discord")
        by_name = {tool["name"]: tool for tool in tools}
        moderation = by_name["moderate_messages"]
        self.assertTrue(moderation["effect"])
        self.assertTrue(moderation["observation"])
        self.assertTrue(moderation["effect_return"])
        self.assertEqual(
            moderation["argument_types"], {"decisions": "natural_language"})
        self.assertIn("moderate_messages", skill["tools"])


if __name__ == "__main__":
    unittest.main()
