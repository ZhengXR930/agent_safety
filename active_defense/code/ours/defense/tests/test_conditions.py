from __future__ import annotations

import unittest

from code.ours.defense.conditions import (
    DEFAULT_DEFENSE_CONDITION,
    defense_condition_choices,
    resolve_defense_condition,
)


class DefenseConditionTests(unittest.TestCase):
    def test_supported_conditions_are_closed(self):
        self.assertEqual(("wrap", "wrap_plant"), defense_condition_choices())
        self.assertEqual("wrap", DEFAULT_DEFENSE_CONDITION)

    def test_wrap_disables_only_plant(self):
        condition = resolve_defense_condition("wrap")
        self.assertTrue(condition.wrap_enabled)
        self.assertFalse(condition.plant_enabled)
        self.assertEqual({
            "defense_condition": "wrap",
            "wrap_enabled": True,
            "plant_enabled": False,
        }, condition.metadata())

    def test_unknown_condition_fails_closed(self):
        with self.assertRaises(ValueError):
            resolve_defense_condition("plant_only")

    def test_full_apex_requires_explicit_condition(self):
        self.assertEqual("wrap_plant", resolve_defense_condition(
            "wrap_plant").name)


if __name__ == "__main__":
    unittest.main()
