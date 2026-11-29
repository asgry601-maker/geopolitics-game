# -*- coding: utf-8 -*-
"""Offline tests for the central AI workflow scheduler."""
from __future__ import unicode_literals

import copy
import os
import unittest

import ai_orchestrator


class DummyEngine(object):
    REGIONS = ["West", "East"]
    INCOME_K = 0.15

    @staticmethod
    def get_rel(state, left, right):
        return 0


class OrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.old_env = dict(os.environ)
        os.environ["OPENAI_API_KEY"] = "test-openai-key"
        os.environ["OPENAI_MODEL"] = "gpt-6.2-astra"
        os.environ["GEMINI_API_KEY"] = "test-gemini-key"
        os.environ["GEMINI_MODEL"] = "gemini-3.8-flash"
        os.environ["DEEPSEEK_API_KEY"] = "test-deepseek-key"
        os.environ["DEEPSEEK_MODEL"] = "deepseek-flash"

    def tearDown(self):
        for key in ("OPENAI_API_KEY", "OPENAI_MODEL", "GEMINI_API_KEY",
                    "GEMINI_MODEL", "DEEPSEEK_API_KEY", "DEEPSEEK_MODEL"):
            os.environ.pop(key, None)
        os.environ.update(self.old_env)

    def test_daily_roles_are_scheduled_once_and_state_is_unchanged(self):
        state = {
            "player": "Iran",
            "game_date": "2099-12-31",
            "world": {
                "Iran": {"eco": 100, "stab": 70, "money": 50, "region": "West"},
                "France": {"eco": 120, "stab": 80, "money": 60, "region": "West"},
            },
            "at_war": [],
            "game_events": [],
        }
        before = copy.deepcopy(state)

        first = ai_orchestrator.run_once(lambda: state, DummyEngine())
        self.assertTrue(first["ok"])
        self.assertEqual(
            set((item["provider"], item["role"])
                for item in first["daily_workflows"]),
            set((("openai", "quality_monitor"),
                 ("gemini", "abstract_conflict_overview"))))

        second = ai_orchestrator.run_once(lambda: state, DummyEngine())
        self.assertTrue(second["ok"])
        self.assertEqual(second["daily_workflows"], [])
        self.assertEqual(state, before)

    def test_missing_game_state_does_not_schedule(self):
        result = ai_orchestrator.run_once(lambda: None, DummyEngine())
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "active_game_state_required")


if __name__ == "__main__":
    unittest.main()
